#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Calibrate private public-history probes, prepare blinded jobs and grade native submissions."""

import argparse
import ast
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

H = runpy.run_path(str(Path(__file__).with_name("historical-pilot.py")))
sha, git, require, write = H["sha"], H["git"], H["require"], H["write"]
PROJECTS = {"python-semver": "python-semver/python-semver", "attrs": "python-attrs/attrs"}
PRELUDE = """import sys,json,os
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
def raises(error,fn):
    try: fn()
    except error: return
    raise AssertionError()
"""


def files(sources, case):
    project = case["project"]
    require(project in PROJECTS, "unrecognized project")
    parent, fixed = case["base"], case["reference"]
    require(all(re.fullmatch("[0-9a-f]{40}", ref) for ref in [parent, fixed]), "invalid revision")
    repo = sources / (project + ".git")
    require(
        git(repo, "rev-list", "--parents", "-n1", fixed).stdout.decode().split() == [fixed, parent],
        "unrelated revisions",
    )
    names = git(repo, "ls-tree", "-r", "--name-only", parent).stdout.decode().splitlines()
    pattern = (
        r"src/attrs?/[a-zA-Z_0-9]+\.py"
        if project == "attrs"
        else r"(?:src/semver/[a-zA-Z_0-9]+\.py|semver\.py)"
    )
    paths = [name for name in names if re.fullmatch(pattern, name)]
    source = case["source"]
    require(source in paths and len(paths) <= 32, "invalid package")

    def blob(rev, name):
        raw = git(repo, "cat-file", "blob", rev + ":" + name).stdout
        require(len(raw) <= 2**20, "oversized source")
        return raw

    license_text = blob(parent, "LICENSE" if project == "attrs" else "LICENSE.txt")
    changed = git(repo, "diff", "--name-only", parent, fixed).stdout.decode().splitlines()
    require(
        source in changed and any(p.startswith("test") and p.endswith(".py") for p in changed),
        "missing test or source delta",
    )
    return {name: blob(parent, name) for name in paths}, blob(fixed, source), license_text


def check(case, base, source):
    with tempfile.TemporaryDirectory(prefix="regression-") as tmp:
        root = Path(tmp).resolve()
        for name, raw in {**base, case["source"]: source}.items():
            path = root / name.removeprefix("src/")
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(raw)
        imports = (
            "import attr"
            if case["project"] == "attrs"
            else "import semver\nV=getattr(semver,'Version',None) or semver.VersionInfo"
        )
        probe = case["probe"]
        ast.parse(probe)
        harness = (
            PRELUDE
            + imports
            + "\ntry:\n    exec("
            + repr(probe)
            + ")\nexcept Exception as error:\n    print(json.dumps({'error':type(error).__name__}))\nelse:\n    print(json.dumps({'error':None}))\n"
        )
        (root / "oracle.py").write_text(harness)
        result = H["EVAL"]["run_oracle"](root, {})
        require(
            isinstance(result, dict)
            and set(result) == {"error"}
            and (result["error"] is None or isinstance(result["error"], str)),
            "no observation",
        )
        return result["error"]


def calibrate(case, sources):
    base, reference, license_text = files(sources, case)
    old = base[case["source"]]
    fragment = H["fragment"](old, case["definitions"])
    require(fragment != H["fragment"](reference, case["definitions"]), "unchanged selection")
    red, green = check(case, base, old), check(case, base, reference)
    return dict(
        before=red,
        after=green,
        inputSha256=sha(old),
        testSha256=sha(case["probe"].encode()),
        referenceSha256=sha(reference),
        fragmentSha256=sha(fragment),
        reproduced=bool(red and not green),
    )


def cases(args):
    manifest = H["pinned"](args.cases, args.cases_sha256)
    rows = manifest["cases"]
    require(manifest["schema"] == 1 and 0 < len(rows) <= 99, "invalid case set")
    require([r["id"] for r in rows] == [f"P{i:02d}" for i in range(1, len(rows) + 1)], "invalid case IDs")
    require(len({r["reference"] for r in rows}) == len(rows), "reused fix")
    return rows


def prepare(args):
    rows = cases(args)
    require(
        0 < args.timeout <= 900 and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", args.model),
        "bad settings",
    )
    args.output.mkdir(mode=0o700, parents=True)
    jobs = []
    for case in rows:
        base, _, license_text = files(args.sources, case)
        jobs.append(
            H["initialize"](
                args.output / case["id"], case, base, license_text, args.model, args.turns, args.timeout
            )
        )
    schedule = args.output / "schedule.json"
    write(schedule, dict(schema=2, disclosed=False, manifest=args.cases_sha256, jobs=jobs))
    print("Schedule", len(jobs), sha(schedule.read_bytes()))
    return 0


def replay(args):
    rows = []
    args.output.mkdir(mode=0o700, parents=True)
    for case in cases(args):
        row = dict(id=case["id"], **calibrate(case, args.sources))
        rows.append(row)
        print(row["id"], row["reproduced"], flush=True)
    report = args.output / "controls.json"
    count = sum(r["reproduced"] for r in rows)
    write(
        report,
        dict(
            schema=1,
            platform=sys.version.split()[0],
            manifest=args.cases_sha256,
            rows=rows,
            reproduced=count,
            scope="Selected public fixes with custom behavioral probes",
        ),
    )
    print("Reproduced", count, "of", len(rows), sha(report.read_bytes()))
    return 0 if count == len(rows) else 2


def validate_inputs(args, rows):
    schedule = H["pinned"](args.jobs / "schedule.json", args.schedule_sha256)
    controls = H["pinned"](args.controls, args.controls_sha256)
    ids = [r["id"] for r in rows]
    require(
        schedule["schema"] == 2
        and schedule["disclosed"] is False
        and controls["schema"] == 1
        and schedule["manifest"] == controls["manifest"] == args.cases_sha256
        and controls["platform"] == sys.version.split()[0]
        and controls["reproduced"] == len(rows)
        and [r["id"] for r in schedule["jobs"]] == [r["id"] for r in controls["rows"]] == ids,
        "inconsistent schedules or controls",
    )
    return zip(rows, schedule["jobs"], controls["rows"])


def grade_one(args, case, scheduled, control):
    folder = args.jobs / case["id"]
    require(not folder.is_symlink() and not (folder / "job.json").is_symlink(), "linked job")
    job = json.loads((folder / "job.json").read_bytes())
    require(
        job["repository"] == str((folder / "repo").resolve())
        and H["settings"](job) == scheduled["settingsSha256"]
        and job["base"] == scheduled["base"]
        and job["ticket"]["criteria"][0] == case["symptom"],
        "job changed",
    )
    require(
        control["reproduced"] is True
        and control["before"]
        and control["after"] is None
        and control["testSha256"] == sha(case["probe"].encode()),
        "invalid control",
    )
    if not (folder / "incident-result.json").exists():
        return dict(status="unknown", reason="missing_receipt")
    require(not (folder / "incident-result.json").is_symlink(), "linked receipt")
    patch, metadata = H["submitted"](folder, job, "bugsnitch")
    if patch is None:
        return metadata
    base, reference, _ = files(args.sources, case)
    old = base[case["source"]]
    require(
        control["inputSha256"] == sha(old)
        and control["referenceSha256"] == sha(reference)
        and scheduled["fragmentSha256"]
        == control["fragmentSha256"]
        == sha(H["fragment"](old, case["definitions"])),
        "mismatched control",
    )
    metadata.update(fragmentSha256=sha(patch))
    if sha(patch) == scheduled["fragmentSha256"]:
        return dict(metadata, status="failed", reason="unchanged")
    try:
        candidate = H["integrate"](old, case["definitions"], patch)
    except (ValueError, UnicodeError, SyntaxError):
        return dict(metadata, status="failed", reason="invalid_edit")
    outcome = check(case, base, candidate)
    return dict(
        metadata,
        status="passed" if outcome is None else "failed",
        reason="probe_passed" if outcome is None else "regression",
        moduleSha256=sha(candidate),
    )


def grade(args):
    cases_and_inputs = validate_inputs(args, cases(args))
    args.output.mkdir(mode=0o700, parents=True)
    rows = []
    for case, scheduled, control in cases_and_inputs:
        try:
            result = grade_one(args, case, scheduled, control)
        except (KeyError, TypeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            result = dict(status="unknown", reason=type(exc).__name__)
        rows.append(dict(id=case["id"], **result))
    counts = {name: sum(r["status"] == name for r in rows) for name in ("passed", "failed", "held", "unknown")}
    report = args.output / "report.json"
    write(
        report,
        dict(
            schema=1,
            manifest=args.cases_sha256,
            controlsSha256=args.controls_sha256,
            scheduleSha256=args.schedule_sha256,
            graderSha256=sha(Path(__file__).read_bytes()),
            scope="Historical excerpts, local native candidate and custom probes only",
            rows=rows,
            counts=counts,
            regressionQueue=[r["id"] for r in rows if r["status"] != "passed"],
        ),
    )
    print(counts, sha(report.read_bytes()))
    return 2 if counts["unknown"] else 0


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Keep the evaluator manifest, controls and source cache private. Only transmit the selected job to the worker. Probes share an interpreter with the candidate in an offline sandbox. Require independent, external validation before release.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for action in [replay, prepare, grade]:
        child = commands.add_parser(action.__name__)
        for name in ("sources", "cases", "output"):
            child.add_argument("--" + name, type=Path, required=True)
        child.add_argument("--cases-sha256", required=True)
        child.set_defaults(action=action)
        if action is prepare:
            child.add_argument("--turns", type=int, choices=(3, 4, 7), default=4)
            child.add_argument("--timeout", type=int, default=450)
            child.add_argument("--model", required=True)
        if action is grade:
            child.add_argument("--jobs", type=Path, required=True)
            for prefix in ("controls", "schedule"):
                child.add_argument("--" + prefix + "-sha256", required=True)
            child.add_argument("--controls", type=Path, required=True)
    args = parser.parse_args()
    return args.action(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as exc:
        sys.exit("Corpus incomplete: " + type(exc).__name__)
