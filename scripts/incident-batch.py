#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Preflight or dispatch a pinned incident schedule sequentially. See docs/INCIDENT_BATCH.md."""

import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
H = runpy.run_path(str(HERE / "historical-pilot.py"))
DRIVER = HERE / "incident-driver.py"
sha, git = H["sha"], H["git"]
INTENT = "batch-intent.json"
RESULT = "incident-result.json"
DONE = "batch-finished.json"
EXITS = {"passed": 0, "held": 2, "failed": 1}


class Stop(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Stop(reason)


def read(path, limit=256 * 1024):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= limit, "invalid_file")

    def unique(items):
        data = dict(items)
        require(len(items) == len(data), "duplicate_field")
        return data

    raw = path.read_bytes()
    return json.loads(raw.decode(), object_pairs_hook=unique), sha(raw)


def persist(path, data):
    # A crash during either write leaves an ambiguous job. Never overwrite or retry it.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(data, stream, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def executable(path, root):
    target = path.resolve(strict=True)
    require(root not in target.parents and target.is_file() and os.access(target, os.X_OK), "invalid_binary")
    digest = hashlib.sha256()
    with target.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def runtime(args):
    if not args.allow_live and not (args.binary or args.codex or args.rates):
        return None
    require(args.binary and args.codex, "missing_binary")
    tools = dict(
        driverSha256=sha(DRIVER.read_bytes()),
        runnerSha256=executable(args.binary, args.jobs),
        launcherSha256=executable(args.codex, args.jobs),
        ratesSha256=read(args.rates)[1] if args.rates else None,
    )
    if any(args.jobs.glob("*/behavior.json")):
        tools["behaviorTools"] = {
            name: sha((HERE / name).read_bytes())
            for name in ("incident-behavior.py", "pilot-corpus.py", "historical-pilot.py", "factory-eval.py")
        }
    return tools


def validate(folder, item, rates):
    repo = folder / "repo"
    require(not any(p.is_symlink() for p in (folder, repo, repo / ".git")), "linked_job")
    require((repo / ".git").is_dir(), "missing_repo")
    job, _ = read(folder / "job.json")
    common = job["common"]
    ticket = job["ticket"]
    expected = {"base", "repository", "common", "ticket", "files", "resultRef"}
    if "behaviorSha256" in job:
        expected.add("behaviorSha256")
        require(common["maxTurns"] == 7 and
                read(folder / "behavior.json", 8 << 20)[1] == job["behaviorSha256"], "behavior_changed")
    require(
        set(job) == expected
        and job["repository"] == str(repo)
        and job["files"] == ["repair.py"]
        and job["resultRef"] == "refs/heads/factory-result"
        and H["settings"](job) == item["settingsSha256"]
        and sha(json.dumps(ticket, sort_keys=True).encode()) == item["taskSha256"]
        and set(ticket) == {"number", "title", "criteria"}
        and type(ticket["number"]) is int
        and ticket["number"] > 0
        and isinstance(ticket["title"], str)
        and ticket["title"].strip()
        and isinstance(ticket["criteria"], list)
        and ticket["criteria"]
        and all(isinstance(c, str) and c.strip() for c in ticket["criteria"]),
        "job_mismatch",
    )
    require(
        set(common) == {"model", "maxTurns", "timeoutSeconds"}
        and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", common["model"])
        and type(common["maxTurns"]) is int
        and common["maxTurns"] in (3, 4, 7)
        and type(common["timeoutSeconds"]) is int
        and 0 < common["timeoutSeconds"] <= 900,
        "invalid_limits",
    )
    if rates:
        row = read(rates)[0][common["model"]]
        for k in ("inputPerMillionUSD", "outputPerMillionUSD"):
            require(type(row[k]) in (int, float) and 0 <= row[k] <= 100000, "invalid_rates")
    source = repo / "repair.py"
    require(
        source.is_file() and not source.is_symlink() and 0 < source.stat().st_size <= 65536, "invalid_source"
    )
    require(
        re.fullmatch("[a-f0-9]{40}", job["base"])
        and git(repo, "rev-list", "--parents", "-n1", "HEAD").stdout.decode().strip()
        == job["base"]
        == item["base"]
        and not (repo / ".git/shallow").exists()
        and not git(repo, "remote").stdout
        and git(repo, "ls-tree", "-rz", "--name-only", "HEAD").stdout
        in (b"LICENSE\0repair.py\0", b"repair.py\0")
        and not git(
            repo, "--no-optional-locks", "-c", "core.fsmonitor=false", "status", "--porcelain", "--ignored"
        ).stdout
        and sha(git(repo, "cat-file", "blob", "HEAD:repair.py").stdout)
        == item["fragmentSha256"]
        == sha(source.read_bytes()),
        "snapshot_mismatch",
    )
    return job


def verify(folder, job, tools, code):
    result, pin = read(folder / RESULT)
    state = result["status"]
    turns, limit = result["turns"], job["common"]["maxTurns"]
    require(
        result["schema"] == 1
        and code == EXITS[state]
        and type(turns) is int
        and 0 <= turns <= limit
        and re.fullmatch("[a-z_]{1,64}", result["reason"])
        and type(result["elapsedSeconds"]) in (int, float)
        and math.isfinite(result["elapsedSeconds"])
        and result["elapsedSeconds"] >= 0,
        "receipt_mismatch",
    )
    if state == "passed":
        require(
            result["runnerSha256"] == tools["runnerSha256"]
            and result["launcherSha256"] == tools["launcherSha256"],
            "binary_mismatch",
        )
        H["submitted"](folder, job, "bugsnitch")
    else:
        require(not H["EVAL"]["revision"](folder / "repo", job["resultRef"]), "unexpected_candidate")
    estimated = result["costUsd"]
    if estimated is not None:
        require(
            result["costBasis"] == "estimated"
            and type(estimated) in (float, int)
            and math.isfinite(estimated)
            and estimated >= 0,
            "invalid_cost",
        )
    return dict(
        receiptSha256=pin,
        status=state,
        reason=result["reason"],
        turns=turns,
        elapsedSeconds=result["elapsedSeconds"],
        estimatedUsd=estimated,
    )


def dispatch(args, folder, job, lock):
    cmd = [
        sys.executable,
        "-I",
        "-B",
        str(DRIVER),
        "--binary",
        str(args.binary.resolve()),
        "--codex",
        str(args.codex.resolve()),
        "--allow-live",
    ]
    if args.rates:
        cmd.extend(["--rates", str(args.rates.resolve())])
    env = {
        k: os.environ[k] for k in ("PATH", "HOME", "USER", "CODEX_HOME", "XDG_RUNTIME_DIR") if k in os.environ
    }
    env["FACTORY_JOB"] = str(folder / "job.json")
    # The child inherits the advisory lock even if its caller dies mid-trial.
    return subprocess.run(
        cmd,
        cwd=folder / "repo",
        env=env,
        pass_fds=(lock,),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=job["common"]["timeoutSeconds"] + 30,
    ).returncode


def coordinate(args, report, lock):
    schedule, digest = read(args.jobs / "schedule.json", 8 * 1024 * 1024)
    require(digest == args.schedule_sha256, "schedule_mismatch")
    items = schedule["jobs"]
    require(
        schedule["schema"] == 2
        and type(schedule["disclosed"]) is bool
        and re.fullmatch("[0-9a-f]{64}", schedule["manifest"])
        and isinstance(items, list)
        and items,
        "invalid_schedule",
    )
    ids = [i["id"] for i in items]
    require(
        all(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name) for name in ids)
        and len({s.lower() for s in ids}) == len(ids),
        "invalid_ids",
    )
    tools = runtime(args)
    report.update(
        scheduleSha256=digest,
        disclosed=schedule["disclosed"],
        jobs=len(items),
        plannedTurns=0,
        tools=tools,
        turnLimit=args.max_turns,
    )
    planned = []
    prior_tools = None
    acknowledged = set()
    for item in items:
        key = item["id"]
        report["checking"] = key
        folder = args.jobs / key
        job = validate(folder, item, args.rates)
        report["plannedTurns"] += job["common"]["maxTurns"]
        row = dict(id=key, status="pending", **job["common"])
        report["audit"].append(row)
        files = {p.name for p in folder.iterdir()} & {INTENT, RESULT, DONE}
        if files:
            require(not planned and files == {INTENT, RESULT, DONE}, "ambiguous_prior_state")
            intent, intent_pin = read(folder / INTENT)
            done, _ = read(folder / DONE)
            prior_tools = prior_tools or tools or intent["tools"]
            require(
                intent["scheduleSha256"] == digest
                and intent["id"] == key
                and intent["tools"] == prior_tools
                and done["intentSha256"] == intent_pin,
                "prior_intent_mismatch",
            )
            row.update(verify(folder, job, prior_tools, done["exitCode"]))
            require(row["receiptSha256"] == done["receiptSha256"], "receipt_changed")
            if row["status"] != "passed":
                require(row["receiptSha256"] in args.acknowledge_stop, "prior_stop")
                acknowledged.add(row["receiptSha256"])
                row["acknowledged"] = True
        else:
            require(not H["EVAL"]["revision"](folder / "repo", job["resultRef"]), "unrecorded_candidate")
            planned.append((folder, job, item, row))
    report.pop("checking")
    require(acknowledged == set(args.acknowledge_stop), "unknown_acknowledgment")
    require(report["plannedTurns"] <= args.max_turns, "turn_budget_exceeded")
    if args.limit is not None:
        require(args.limit > 0, "invalid_limit")
    if not args.allow_live:
        return "dry-run"
    for folder, job, item, row in planned[: args.limit]:
        report["checking"] = item["id"]
        require(
            runtime(args) == tools
            and validate(folder, item, args.rates) == job
            and read(args.jobs / "schedule.json", 8 * 1024 * 1024)[1] == digest
            and not ({p.name for p in folder.iterdir()} & {INTENT, RESULT, DONE})
            and not H["EVAL"]["revision"](folder / "repo", job["resultRef"]),
            "preflight_changed",
        )
        persist(
            folder / INTENT,
            dict(
                scheduleSha256=digest,
                id=item["id"],
                tools=tools,
                started=int(time.time()),
                acknowledged=sorted(acknowledged),
            ),
        )
        row.update(status="reserved")
        code = dispatch(args, folder, job, lock)
        row.update(verify(folder, job, tools, code))
        with (folder / RESULT).open("rb") as receipt:
            os.fsync(receipt.fileno())
        persist(
            folder / DONE,
            dict(
                intentSha256=read(folder / INTENT)[1],
                exitCode=code,
                receiptSha256=row["receiptSha256"],
                finished=int(time.time()),
            ),
        )
        if code:
            return row["status"]
        report.pop("checking")
    return "paused" if any(row["status"] == "pending" for row in report["audit"]) else "finished"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--jobs", type=Path, required=True)
    p.add_argument("--schedule-sha256", required=True)
    p.add_argument("--max-turns", type=int, required=True, help="maximum planned turns over all scheduled jobs")
    p.add_argument("--limit", type=int, help="pause after this many new attempts")
    p.add_argument(
        "--acknowledge-stop",
        action="append",
        default=[],
        metavar="SHA256",
        help="accept a completed held or failed receipt and continue with untouched jobs",
    )
    for key in ("binary", "codex", "rates"):
        p.add_argument("--" + key, type=Path)
    p.add_argument(
        "--allow-live",
        action="store_true",
        help="authorize sharing selected inputs and consuming signed-in allowance",
    )
    args = p.parse_args(argv)
    report = dict(schema=1, live=args.allow_live, billedUsd=None, billing="unavailable", audit=[])
    try:
        root = args.jobs.resolve(strict=True)
        require(root.is_dir() and not args.jobs.is_symlink(), "invalid_root")
        args.jobs = root
        fd = os.open(root, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            report["state"] = coordinate(args, report, fd)
        finally:
            os.close(fd)
    except (
        Stop,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
        RecursionError,
        subprocess.SubprocessError,
        KeyboardInterrupt,
    ) as error:
        report.update(state="stopped", reason=str(error) if isinstance(error, Stop) else type(error).__name__)
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0 if report["state"] in ("dry-run", "finished", "paused") else 2


if __name__ == "__main__":
    sys.exit(main())
