#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Run one bounded, local Bugsnitch candidate trial. See docs/INCIDENT_DRIVER.md."""
import argparse
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve()
spec = importlib.util.spec_from_file_location("progression", SCRIPT.with_name("factory-progression.py"))
progression = importlib.util.module_from_spec(spec)
spec.loader.exec_module(progression)
REPOSITORY = "fixture/incident"
RESULT_REF = "refs/heads/factory-result"
ERRORS = progression.ERRORS + (RuntimeError,)


def require(ok):
    if not ok:
        raise ValueError("trial invariant failed")


def clock():
    # Python 3.9 on macOS gives time.monotonic() a per-process origin.
    # The permit launcher must compare against the driver's exact deadline.
    return time.clock_gettime(time.CLOCK_MONOTONIC)


def validation_python():
    # A hosted toolcache Python may depend on a private libpython directory
    # outside Bubblewrap's system mounts. Keep those mounts narrow.
    system = Path("/usr/bin/python3")
    if sys.platform.startswith("linux") and system.is_file():
        return str(system.resolve(strict=True))
    return str(Path(sys.executable).resolve(strict=True))


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def syntax_check(files):
    # Export only the approved source bytes, with fresh names. The compiler
    # never imports candidate packages. The grader gets a separate snapshot.
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp).resolve() / "source"
        scratch = source.parent / "scratch"
        source.mkdir()
        scratch.mkdir()
        for index, name in enumerate(files):
            path = Path.cwd() / name
            require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_size <= 65536)
            raw = path.read_bytes()
            require(raw.strip() and b"\0" not in raw)
            raw.decode("utf8")
            (source / str(index)).write_bytes(raw)
        verifier = source / "check.py"
        verifier.write_text(f"for i in range({len(files)}):\n    compile(open(str(i), 'rb').read(), str(i), 'exec')\n")
        cmd = progression.factory.sandbox_command(source, scratch, verifier)
        home = "/tmp" if sys.platform.startswith("linux") else str(scratch)
        subprocess.run(cmd, cwd=source, env={"PATH": os.defpath, "HOME": home, "TMPDIR": home},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, check=True)


def shim(path, code):
    command = [sys.executable, "-I", "-S", "-B", "-c", code]
    path.write_text("#!/bin/sh\nexec " + shlex.join(command) + ' "$@"\n')
    path.chmod(0o700)


def setup_bridge(folder, ticket, limit, codex, deadline):
    bridge = folder / "bridge"
    bridge.mkdir()
    number = ticket["number"]
    require(type(number) is int and number > 0)
    url = f"https://github.com/{REPOSITORY}/issues/{number}"
    stamp = "2026-01-01T00:00:00Z"
    issue = dict(id=number, number=number, state="open", title=ticket["title"], html_url=url, updated_at=stamp)
    route = ["api", "--hostname", "github.com", "--method", "GET", f"repos/{REPOSITORY}/issues/{number}"]
    record = folder / "issue.json"
    record.write_text(json.dumps(issue))
    shim(bridge / "gh", f"import sys\nif sys.argv[1:] != {route!r}: sys.exit(1)\nprint(open({str(record)!r}).read())")
    selection = dict(schema=1, repository=REPOSITORY, number=number, url=url, state="open",
                     title=ticket["title"], updatedAt=stamp, criteria=ticket["criteria"])
    (folder / "selection.json").write_text(json.dumps(selection))
    # The Go adapter opens one app-server per ephemeral, single-turn thread.
    # Reserve before exec. A failed connection also consumes its permit.
    shim(bridge / "codex", f"""import os, sys, time
def check_deadline():
    if time.clock_gettime(time.CLOCK_MONOTONIC) >= {deadline!r}:
        sys.exit(1)
check_deadline()
args = sys.argv[1:]
if args[:3] == ['app-server', '--listen', 'stdio://']:
    for i in range({limit}):
        try:
            with open({str(folder / 'permit-')!r} + str(i), 'x'):
                break
        except FileExistsError:
            continue
    else:
        sys.exit(1)
elif args != ['--version']:
    sys.exit(1)
check_deadline()
os.execv({str(codex)!r}, [{str(codex)!r}, *args])
""")
    if codex.suffix == ".js":
        node = Path(shutil.which("node") or "").resolve(strict=True)
        require(node.is_file() and Path.cwd() not in node.parents)
        (bridge / "node").symlink_to(node)
    return bridge


class Trial:
    def __init__(self, args, folder, job):
        self.args, self.folder, self.job = args, folder, job
        self.repo, self.clone = Path.cwd(), folder / "clone"
        self.start = clock()
        self.failed_checks = []
        self.receipt = dict(schema=1, status="failed", reason="invalid_job", base=None,
                            candidate=None, attempt=None, turns=0, reviews=0, models=[],
                            unmeteredTurns=0, costUsd=None, costBasis=None, evidence=[])
        self.env = dict(PATH=os.defpath, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file", GIT_NO_REPLACE_OBJECTS="1",
                        HOME=str(folder), LANG="C", TMPDIR=str(folder))

    def remaining(self):
        remaining = self.deadline - clock()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def git(self, repo, *args):
        cmd = ["git", "--literal-pathspecs", "-c", "core.hooksPath=" + os.devnull,
               "-c", "core.fsmonitor=false", "-C", str(repo), *args]
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, env=self.env, check=True,
                              timeout=min(15, self.remaining())).stdout.decode().rstrip("\n")

    def guarded(self, command, directory):
        # The guard keeps a group leader alive even if the npm launcher exits.
        # Kill all descendants before reading or returning any stage output.
        state = {}
        with tempfile.TemporaryFile(dir=self.folder) as output:
            self.remaining()
            with progression.JobGroup(command, state, "stopped", cwd=directory, env=self.env,
                                      stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL) as child:
                code = child.wait(self.remaining())
            self.remaining()
            require(state["stopped"])
            output.seek(0)
            raw = output.read(4 * 1024 * 1024 + 1)
            require(len(raw) <= 4 * 1024 * 1024)
            return code, json.loads(raw) if raw.strip() else {}

    def cli(self, operation, *args):
        code, data = self.guarded([str(self.binary), operation, *args], self.clone)
        if operation in ("local-start", "local-retry") and re.fullmatch("[0-9a-f]{32}", data.get("id", "")):
            self.receipt["attempt"] = data["id"]
        if operation == "local-continue":
            phases = [item["phase"] for item in data.get("evidence", [])]
            self.receipt["reviews"] = phases.count("review")
            if self.limit == 7:
                self.receipt["corrections"] = max(0, phases.count("implement") - 1)
            if (code == 1 and "behaviorSha256" in self.job and data.get("reasonCode") == "task_failed"
                    and data.get("state") == "failed" and data.get("phase") == "validate"):
                return data
        if code and data.get("reasonCode") in ("provider_rate_limited", "provider_unavailable",
                                               "model_unavailable", "sign_in_required", "allowance_exhausted"):
            self.receipt["reason"] = data["reasonCode"]
        require(code == 0)
        return data

    def prepare(self):
        job, common = self.job, self.job["common"]
        self.limit, timeout = common["maxTurns"], common["timeoutSeconds"]
        require(type(self.limit) is int and self.limit in (3, 4, 7))
        if self.limit == 7:
            self.receipt["corrections"] = 0
        require(type(timeout) is int and 0 < timeout <= 900)
        self.deadline = self.start + timeout
        self.model = common["model"]
        require(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", self.model))
        self.receipt.update(maxTurns=self.limit, timeoutSeconds=timeout, requestedModel=self.model)
        self.base, self.files = job["base"], job["files"]
        require(job["repository"] == str(self.repo) and job["resultRef"] == RESULT_REF)
        require(re.fullmatch("[0-9a-f]{40}", self.base))
        require(isinstance(self.files, list) and 1 <= len(self.files) <= 32 and len(set(self.files)) == len(self.files))
        require(all(re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.py", name) for name in self.files))
        self.receipt.update(base=self.base, reason="invalid_snapshot")
        meta = self.repo / ".git"
        require(meta.is_dir() and not meta.is_symlink() and not (meta / "shallow").exists())
        require(self.git(self.repo, "rev-list", "--parents", "-n1", "HEAD") == self.base)
        require(not self.git(self.repo, "remote") and not self.git(self.repo, "status", "--porcelain", "--ignored"))
        require(not self.git(self.repo, "for-each-ref", "--format=%(refname)", RESULT_REF))
        tree = self.git(self.repo, "ls-tree", "-rz", "HEAD").rstrip("\0").split("\0")
        require(all(entry.startswith(("100644 blob ", "100755 blob ")) for entry in tree))
        require(set(self.files) <= {entry.split("\t", 1)[1] for entry in tree})
        self.clone.mkdir()
        self.git(self.clone, "init", "-q", "-b", "main")
        self.git(self.clone, "fetch", "--no-tags", str(self.repo), self.base)
        self.git(self.clone, "reset", "--hard", self.base)
        self.git(self.clone, "remote", "add", "origin", "https://github.com/" + REPOSITORY + ".git")
        self.git(self.clone, "config", "remote.origin.pushurl", "disabled://incident-trial")
        self.receipt["reason"] = "invalid_configuration"
        if self.args.rates:
            require(self.args.rates.stat().st_size <= 256 * 1024)
            rates = json.loads(self.args.rates.read_text())[self.model]
            for key in ("inputPerMillionUSD", "outputPerMillionUSD"):
                require(type(rates[key]) in (int, float) and math.isfinite(rates[key]) and 0 <= rates[key] <= 100000)
            self.args.rates = self.folder / "rates.json"
            self.args.rates.write_text(json.dumps({self.model: rates}))
        self.binary = self.args.binary.resolve(strict=True)
        codex = self.args.codex.resolve(strict=True)
        for path in (self.binary, codex):
            require(self.repo not in path.parents and path.is_file() and os.access(path, os.X_OK))
        self.receipt.update(runnerSha256=digest(self.binary), launcherSha256=digest(codex))
        bridge = setup_bridge(self.folder, job["ticket"], self.limit, codex, self.deadline)
        stage = dict(provider="codex", model=self.model, reasoning=common.get("reasoning") or "", timeoutSeconds=timeout)
        self.validation = [validation_python(), "-I", "-S", "-B", str(SCRIPT), "--syntax", *self.files]
        config = dict(files=self.files, stages={name: stage for name in ("plan", "implement", "review")},
                      reviewDepth="standard" if self.limit == 3 else "deep",
                      validate=self.validation, validationTimeoutSeconds=min(timeout, 20))
        if self.limit == 7:
            config.update(autoCorrect=True, reviewCorrectionLimit=1)
        if "behaviorSha256" in job:
            self.receipt["reason"] = "behavior_preflight"
            bundle = self.repo.parent / "behavior.json"
            require(self.limit == 7 and "validate" not in job and self.files == ["repair.py"])
            require(not bundle.is_symlink() and bundle.is_file() and bundle.stat().st_size <= 8 << 20)
            require(digest(bundle) == job["behaviorSha256"])
            # Use a private copy outside the writable candidate repository.
            sealed = self.folder / "behavior.json"
            shutil.copyfile(bundle, sealed)
            self.validation = [validation_python(), "-I", "-S", "-B", str(SCRIPT.with_name("incident-behavior.py")),
                               str(sealed), job["behaviorSha256"]]
            require(self.guarded(self.validation, self.clone)[0] == 40)
            config.update(validate=self.validation, validationTimeoutSeconds=min(timeout, 30))
            self.receipt.update(validation="isolated-behavior", behaviorSha256=job["behaviorSha256"])
        elif "validate" in job:
            self.validation = job["validate"]
            require(isinstance(self.validation, list) and self.validation and Path(self.validation[0]).is_absolute())
            validator = Path(self.validation[0]).resolve(strict=True)
            require(self.repo not in validator.parents)
            self.validation[0] = str(validator)
            config.update(validate=self.validation, validationSandbox="isolated")
        else:
            self.receipt["reason"] = "syntax_preflight"
            require(self.guarded(self.validation, self.clone)[0] == 0)
        self.receipt["reason"] = "registration"
        self.receipt.setdefault("validation", "isolated-command" if "validate" in job else "isolated-syntax")
        self.env.update({key: os.environ[key] for key in ("HOME", "USER", "CODEX_HOME", "XDG_RUNTIME_DIR") if key in os.environ})
        self.env.update(PATH=str(bridge) + os.pathsep + os.defpath,
                        BUGSNITCH_HOME=str(self.folder / "runner"), BUGSNITCH_GITHUB_AUTH="gh")
        self.register(config)

    def register(self, config):
        self.config = config
        (self.folder / "config.json").write_text(json.dumps(config))
        self.cli("project-add", "--workspace", "personal", "--repository", REPOSITORY, "--path",
                 str(self.clone), "--config", str(self.folder / "config.json"))

    def usage(self):
        args = ["--rates", str(self.args.rates.resolve(strict=True))] if self.args.rates else []
        usage = self.cli("local-usage", "--id", self.receipt["attempt"], *args)
        require(usage["attemptId"] == self.receipt["attempt"])
        models = list(self.previous_usage) if self.failed_checks and self.receipt["attempt"] != self.failed_checks[0]["attempt"] else []
        for row in usage["models"]:
            require(row["model"] == self.model)
            models.append({key: row[key] for key in ("model", "meteredTurns", "inputTokens",
                                                     "outputTokens", "estimatedUSD") if key in row})
        metered = sum(entry["meteredTurns"] for entry in models)
        self.receipt.update(models=models, unmeteredTurns=self.receipt["turns"] - metered)
        require(self.receipt["unmeteredTurns"] >= usage["unmeteredTurns"])
        if models and not self.receipt["unmeteredTurns"] and all("estimatedUSD" in row for row in models):
            self.receipt.update(costUsd=sum(row["estimatedUSD"] for row in models), costBasis="estimated")

    def check_round(self, artifacts, candidate, *, rejected):
        reviews = artifacts[2:]
        require(len(reviews) in (1, 2) if rejected else len(reviews) == (1 if self.limit == 3 else 2))
        require([item["Phase"] for item in artifacts] == ["implement", "validate"] + ["review"] * len(reviews))
        require(all(item["BaseSHA"] == self.base and item["CandidateSHA"] == candidate for item in artifacts))
        check = artifacts[1]
        require(check["ExitCode"] == 0 and check["Command"] == self.validation)
        if "validate" in self.job:
            require(check["validationSandbox"] == "isolated")
        for index, review in enumerate(reviews):
            require(review["reviewBase"] == self.base and review["validationId"] == check["id"])
            require(review["reviewDepth"] == ("standard" if not index else "deep"))
            require(review.get("secondReviewOf") == (reviews[0]["id"] if index else None))
            levels = {f["severity"] for f in review.get("Findings", [])}
            require(levels <= {"minor", "important"})
            require(("important" in levels) == (rejected and index == len(reviews) - 1))

    def check_evidence(self, summary):
        attempt = self.cli("local-show", "--id", self.receipt["attempt"])
        candidate = summary["candidateSha"]
        require(re.fullmatch("[a-f0-9]{40}", candidate) and candidate != self.base)
        require(attempt["id"] == summary["id"] == self.receipt["attempt"] and attempt["baseSha"] == self.base)
        require(attempt["candidateSha"] == candidate and attempt["version"] == summary["version"])
        require(attempt["state"] == "completed" and attempt["phase"] == "wrap_up")
        artifacts = attempt["Artifacts"]
        require(all(re.fullmatch("[a-f0-9]{64}", item["id"]) for item in artifacts))
        require(len({item["id"] for item in artifacts}) == len(artifacts))
        turns = [item for item in artifacts if item["Phase"] != "validate"]
        if self.failed_checks:
            require(attempt["PreviousAttempt"] == self.failed_checks[0]["attempt"])
            turns = self.previous_turns + turns
        require(len({item["Thread"] for item in turns}) == len(turns) == self.receipt["turns"] <= self.limit)
        require(all(item["Thread"] and item["Turn"] and item["Model"] == self.model for item in turns))
        require(len(artifacts) >= 4 and artifacts[0]["Phase"] == "plan")
        require(not artifacts[1].get("reviewCorrectionOf"))
        corrections = self.receipt.get("corrections", 0)
        require(corrections == attempt["Rounds"] and corrections in (0, 1))
        current = artifacts[1:]
        if corrections:
            # The last four artifacts must all belong to the corrected commit.
            prior, current = current[:-4], current[-4:]
            require(self.limit == 7 and len(prior) in (3, 4))
            rejected = prior[0]["CandidateSHA"]
            require(re.fullmatch("[a-f0-9]{40}", rejected) and rejected not in (self.base, candidate))
            self.check_round(prior, rejected, rejected=True)
            require(current[0]["reviewCorrectionOf"] == prior[-1]["id"])
            self.receipt["rejectedCandidate"] = rejected
        self.check_round(current, candidate, rejected=False)
        require(self.receipt["reviews"] == len(turns) - 2 - corrections - 2 * len(self.failed_checks))
        self.receipt["evidence"] = [item["id"] for item in artifacts]
        return candidate

    def export(self, candidate):
        parent = self.base
        for commit in [self.receipt.get("rejectedCandidate"), candidate]:
            if commit is None:
                continue
            require(self.git(self.clone, "rev-list", "--parents", "-n1", commit) == commit + " " + parent)
            changes = self.git(self.clone, "diff", "--no-renames", "--name-only", "-z", parent, commit, "--")
            require(changes and set(changes.rstrip("\0").split("\0")) <= set(self.files))
            require(not self.git(self.clone, "diff", "--summary", parent, commit, "--"))
            parent = commit
        require(self.git(self.clone, "diff", "--name-only", self.base, candidate, "--"))
        require(self.git(self.repo, "rev-parse", "HEAD") == self.base)
        self.git(self.repo, "fetch", "--no-write-fetch-head", "--no-tags", str(self.clone), candidate)
        self.git(self.repo, "update-ref", "--no-deref", RESULT_REF, candidate, "0" * 40)

    def behavioral_retry(self, summary):
        """A reproducible first validation mismatch permits one fresh attempt.

        No failed candidate, process output, or private test enters the prompt.
        Both attempts share one wall clock, account and permit directory.
        """
        row = self.receipt
        require("behaviorSha256" in self.job and not self.failed_checks and row["turns"] == 2)
        first = self.cli("local-show", "--id", row["attempt"])
        require(first["id"] == summary["id"] == row["attempt"] and first["baseSha"] == self.base)
        require(first["state"] == "failed" and first["phase"] == "validate"
                and first["version"] == summary["version"] and first["reasonCode"] == "task_failed")
        artifacts = first["Artifacts"]
        require([a["Phase"] for a in artifacts] == ["plan", "implement", "validate"])
        check = artifacts[-1]
        code = check["ExitCode"]
        require(code in (40, 41) and check["Command"] == self.validation
                and first["Message"] == f"validation exited {code}")
        head = first["candidateSha"]
        require(re.fullmatch("[a-f0-9]{40}", head) and head == summary["candidateSha"] != self.base)
        require(all(a["CandidateSHA"] == head for a in artifacts[1:]))
        require(self.git(self.clone, "rev-list", "--parents", "-n1", head) == head + " " + self.base)
        self.previous_turns = artifacts[:2]
        self.usage()
        self.previous_usage = row["models"]
        failure = "public_mismatch" if code == 40 else "invalid_interface"
        self.failed_checks.append(dict(attempt=row["attempt"], candidate=head, reason=failure,
                                       evidence=[a["id"] for a in artifacts]))
        row["validationRetry"] = self.failed_checks[0]
        # The replacement gets two independent reviews, but cannot also
        # spend a second correction. Keep every other setting identical.
        self.register(dict(self.config, autoCorrect=False, reviewCorrectionLimit=0))
        plan = self.cli("local-retry", "--id", first["id"], "--issue", str(self.folder / "selection.json"),
                        "--reason", failure)
        require(plan["state"] == "waiting" and plan["reasonCode"] == "plan_review_required"
                and plan["phase"] == "implement" and plan["baseSha"] == self.base
                and plan["id"] == row["attempt"] != first["id"])
        feedback = ("The public behavior check failed twice. Trace the supplied example on the original code."
                    if code == 40 else "The first edit violated the declared interface. Check signatures and scope.")
        return self.cli("local-continue", "--id", plan["id"], "--version", str(plan["version"]),
                        "--feedback", feedback)

    def run(self):
        row = self.receipt
        try:
            self.prepare()
            row["reason"] = "planning"
            plan = self.cli("local-start", "--repository", REPOSITORY, "--issue", str(self.folder / "selection.json"))
            require(row["attempt"] and plan["state"] == "waiting" and plan["phase"] == "implement"
                    and plan["baseSha"] == self.base and plan["reasonCode"] == "plan_review_required")
            row["reason"] = "implementation_or_validation"
            summary = self.cli("local-continue", "--id", row["attempt"], "--version", str(plan["version"]))
            row["turns"] = len(list(self.folder.glob("permit-*")))
            if summary["state"] == "failed":
                row["reason"] = "behavior_validation"
                if row["turns"] == 2:
                    summary = self.behavioral_retry(summary)
                    row["turns"] = len(list(self.folder.glob("permit-*")))
                if summary["state"] == "failed":
                    return
            if summary["state"] == "waiting":
                row.update(status="held", reason="review_correction" if summary.get("reasonCode") == "review_correction" else "waiting")
                return
            row["reason"] = "review_evidence"
            candidate = self.check_evidence(summary)
            row["reason"] = "usage"
            self.usage()
            row["reason"] = "export"
            self.export(candidate)
            row.update(status="passed", reason="reviewed_candidate", candidate=candidate)
        except (TimeoutError, subprocess.TimeoutExpired):
            row.update(status="failed", reason="timeout")
        except ERRORS:
            row["status"] = "failed"
        finally:
            row["turns"] = len(list(self.folder.glob("permit-*")))
            if row["status"] != "passed":
                row["unmeteredTurns"] = row["turns"]
                if row["attempt"] and row["reason"] != "timeout":
                    try:
                        self.usage()
                    except ERRORS:
                        pass
            row["elapsedSeconds"] = round(clock() - self.start, 3)


def main():
    if sys.argv[1:2] == ["--syntax"]:
        syntax_check(sys.argv[2:])
        return 0
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--codex", required=True, type=Path)
    parser.add_argument("--allow-live", required=True, action="store_true",
                        help="authorize sharing selected files and spending signed-in ChatGPT allowance")
    parser.add_argument("--rates", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    job_path = Path(os.environ["FACTORY_JOB"]).resolve(strict=True)
    require(job_path.parent == Path.cwd().parent and job_path.stat().st_size <= 256 * 1024)
    job = json.loads(job_path.read_text())
    receipt = job_path.with_name("incident-result.json")
    with receipt.open("x") as stream, tempfile.TemporaryDirectory(prefix="bugsnitch-incident-") as temp:
        trial = Trial(args, Path(temp).resolve(), job)
        trial.run()
        json.dump(trial.receipt, stream, sort_keys=True)
        stream.write("\n")
        return {"passed": 0, "failed": 1, "held": 2}[trial.receipt["status"]]


if __name__ == "__main__":
    def interrupt(*_):
        raise InterruptedError

    signal.signal(signal.SIGTERM, interrupt)
    try:
        sys.exit(main())
    except ERRORS:
        sys.exit("Incident driver rejected its input or could not initialize.")
