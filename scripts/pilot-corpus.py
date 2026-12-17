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


def check(case, base, source, supervised=False):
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
        result = H["EVAL"]["run_oracle"](root, {}, supervised=supervised)
        require(
            isinstance(result, dict)
            and set(result) == {"error"}
            and (result["error"] is None or isinstance(result["error"], str)),
            "no observation",
        )
        return result["error"]


def allowances(case):
    changes = case.get("interfaceChanges", [])
    require(isinstance(changes, list) and len(changes) <= 8, "invalid interface allowances")
    for change in changes:
        require(isinstance(change, str), "invalid interface allowance")
        owner, dot, field = change.partition(".")
        require(owner in case["definitions"] and owner.isidentifier(), "unknown interface target")
        if dot:
            require(
                field.isidentifier() and (field == "__init__" or not field.startswith("__")),
                "invalid member allowance",
            )
        else:
            require(owner.startswith("_") and not owner.startswith("__"), "expected a private helper")
    require(len(changes) == len(set(changes)), "repeated interface allowance")
    return changes


def declaration(cls, field):
    """Only a single, direct field declaration or the constructor can be optional."""
    entries = []
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and field == "__init__" and node.name == field:
            entries.append(node)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name) and node.targets[0].id == field:
                entries.append(node)
        elif (
            isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == field
        ):
            entries.append(node)
    require(len(entries) <= 1, "duplicate optional declaration")
    return entries[0] if entries else None


def compatible(original, patch, changes):
    """Project away just the approved differences, then compare the strict interface."""
    old, new = ast.parse(original.decode()), ast.parse(patch.decode())
    old_defs, new_defs = ({getattr(node, "name", None): node for node in tree.body} for tree in (old, new))
    for change in changes:
        owner, dot, field = change.partition(".")
        before, after = old_defs[owner], new_defs[owner]
        if not dot:
            # A named private helper may gain one ordinary required parameter.
            require(
                isinstance(before, ast.FunctionDef) and isinstance(after, ast.FunctionDef), "not a helper"
            )
            previous = {arg.arg for arg in before.args.args}
            extra = [a for a in after.args.args if a.arg not in previous]
            if extra:
                require(len(extra) == 1 and extra[0].annotation is None, "invalid helper parameter")
                require(
                    after.args.args.index(extra[0]) < len(after.args.args) - len(after.args.defaults),
                    "extra parameter must be required",
                )
                after.args.args.remove(extra[0])
            continue
        require(isinstance(before, ast.ClassDef) and isinstance(after, ast.ClassDef), "not a class")
        prior, current = declaration(before, field), declaration(after, field)
        if prior is None and current is not None:
            if field == "__init__":
                require(isinstance(current, ast.FunctionDef), "invalid constructor")
                current.body = []
                expected = ast.parse("def __init__(self): pass").body[0]
                expected.body = []
                require(ast.dump(current) == ast.dump(expected), "constructor must take only self")
            else:
                require(field.startswith("_") and isinstance(current, ast.Assign), "expected a private field")
            after.body.remove(current)
        elif prior is not None and current is None:
            require(field != "__init__", "cannot remove constructor")
            before.body.remove(prior)
        for cls in (before, after):
            if not cls.body:
                cls.body.append(ast.Pass())
    return H["interface"](ast.unparse(old).encode()) == H["interface"](ast.unparse(new).encode())


def integrate_case(case, old, patch):
    """No reference code or private test is required by the public validator."""
    changes = allowances(case)
    if not changes:
        return H["integrate"](old, case["definitions"], patch)
    return H["integrate"](old, case["definitions"], patch, compare=lambda a, b: compatible(a, b, changes))


def calibrate(case, sources):
    base, reference, _ = files(sources, case)
    return calibrate_sources(case, base, reference)


def calibrate_sources(case, base, reference):
    old = base[case["source"]]
    fragment = H["fragment"](old, case["definitions"])
    excerpt = H["fragment"](reference, case["definitions"])
    require(fragment != excerpt, "unchanged selection")
    red, green = check(case, base, old), check(case, base, reference)
    record = dict(
        before=red,
        after=green,
        inputSha256=sha(old),
        testSha256=sha(case["probe"].encode()),
        referenceSha256=sha(reference),
        fragmentSha256=sha(fragment),
        reproduced=bool(red and not green),
    )
    if "publicProbe" in case:
        public = dict(case, probe=case["publicProbe"])
        record.update(
            publicBefore=check(public, base, old),
            publicAfter=check(public, base, reference),
            publicTestSha256=sha(public["probe"].encode()),
            excerptSha256=sha(excerpt),
        )
        # A green upstream file is insufficient when the missing behavior
        # depends on an edit outside the actual worker's assignment.
        try:
            assembled = integrate_case(case, old, excerpt)
        except (ValueError, SyntaxError):
            return dict(record, reproduced=False, excerptError="invalid_edit")
        record.update(
            excerptAfter=check(case, base, assembled),
            publicExcerptAfter=check(public, base, assembled),
        )
        record["reproduced"] = bool(
            record["reproduced"]
            and record["publicBefore"]
            and all(record[k] is None for k in ("publicAfter", "excerptAfter", "publicExcerptAfter"))
        )
    return record


def cases(args):
    manifest = H["pinned"](args.cases, args.cases_sha256)
    rows = manifest["cases"]
    schema = manifest["schema"]
    require(
        type(schema) is int and schema in (1, 2) and isinstance(rows, list) and 0 < len(rows) <= 99,
        "invalid case set",
    )
    ids = [r["id"] for r in rows]
    if schema == 1:
        require(ids == [f"P{i:02d}" for i in range(1, len(rows) + 1)], "invalid case IDs")
        require(
            all("publicProbe" not in r and "interfaceChanges" not in r for r in rows),
            "behavior profiles require schema 2",
        )
    else:
        require(
            all(re.fullmatch(r"[FP](?:0[1-9]|[1-9][0-9])", key) for key in ids)
            and ids == sorted(set(ids))
            and len({key[0] for key in ids}) == 1,
            "expected an ordered fresh or regression cohort",
        )
        for case in rows:
            definitions = case["definitions"]
            require(
                isinstance(definitions, list)
                and 0 < len(definitions) <= 32
                and all(isinstance(name, str) and name.isidentifier() for name in definitions)
                and len(set(definitions)) == len(definitions),
                "invalid definition list",
            )
            allowances(case)
            public, private = case.get("publicProbe"), case.get("probe")
            require(
                isinstance(public, str)
                and public.strip()
                and len(public.encode()) <= 1600
                and isinstance(private, str)
                and private.strip()
                and ast.dump(ast.parse(public)) != ast.dump(ast.parse(private)),
                "expected distinct probes",
            )
    require(len({r["reference"] for r in rows}) == len(rows), "reused fix")
    return rows


def behavior(case, base):
    adapter = runpy.run_path(str(Path(__file__).with_name("incident-behavior.py")))
    return adapter["prepare"](case, base)


def prepare(args):
    rows = cases(args)
    require(
        0 < args.timeout <= 900 and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", args.model),
        "bad settings",
    )
    public = "publicProbe" in rows[0]
    if public:
        require(args.turns == 7, "public checks require seven-turn mode")
        # Do not create even one worker checkout until all reference
        # excerpts clear the same restrictions and both sets of probes.
        for case in rows:
            require(calibrate(case, args.sources)["reproduced"], "case failed behavioral calibration")
    args.output.mkdir(mode=0o700, parents=True)
    jobs = []
    for case in rows:
        base, _, license_text = files(args.sources, case)
        jobs.append(
            H["initialize"](
                args.output / case["id"],
                case,
                base,
                license_text,
                args.model,
                args.turns,
                args.timeout,
                behavior=behavior(case, base) if public else None,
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
            schema=2 if "publicBefore" in rows[0] else 1,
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
        and controls["schema"] == (2 if "publicProbe" in rows[0] else 1)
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
    require(("behaviorSha256" in job) == ("publicProbe" in case), "wrong validation mode")
    receipt = folder / "incident-result.json"
    require(not receipt.is_symlink(), "linked receipt")
    if "publicProbe" not in case and not receipt.exists():
        return dict(status="unknown", reason="missing_receipt")
    base, reference, _ = files(args.sources, case)
    if "publicProbe" in case:
        bundle = H["pinned"](folder / "behavior.json", job["behaviorSha256"])
        expected = behavior(case, base)
        expected_bytes = (json.dumps(expected, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
        require(
            bundle == expected
            and job["behaviorSha256"] == sha(expected_bytes)
            and job["common"]["maxTurns"] == 7
            and control["publicBefore"]
            and control["publicAfter"] is None
            and control["publicExcerptAfter"] is None
            and control["excerptAfter"] is None
            and control["publicTestSha256"] == sha(case["publicProbe"].encode())
            and control["excerptSha256"] == sha(H["fragment"](reference, case["definitions"])),
            "behavior controls or bundle changed",
        )
    old = base[case["source"]]
    require(
        control["inputSha256"] == sha(old)
        and control["referenceSha256"] == sha(reference)
        and scheduled["fragmentSha256"]
        == control["fragmentSha256"]
        == sha(H["fragment"](old, case["definitions"])),
        "mismatched control",
    )
    if not receipt.exists():
        return dict(status="unknown", reason="missing_receipt")
    patch, metadata = H["submitted"](folder, job, "bugsnitch")
    if patch is None:
        return metadata
    metadata.update(fragmentSha256=sha(patch))
    if sha(patch) == scheduled["fragmentSha256"]:
        return dict(metadata, status="failed", reason="unchanged")
    try:
        candidate = integrate_case(case, old, patch)
    except (ValueError, UnicodeError, SyntaxError):
        return dict(metadata, status="failed", reason="invalid_edit")
    if "publicProbe" in case and check(dict(case, probe=case["publicProbe"]), base, candidate) is not None:
        return dict(metadata, status="failed", reason="public_regression", moduleSha256=sha(candidate))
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
    counts = {
        name: sum(r["status"] == name for r in rows) for name in ("passed", "failed", "held", "unknown")
    }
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
    except (ValueError, TypeError, KeyError, SyntaxError, OSError, subprocess.SubprocessError) as exc:
        sys.exit("Corpus incomplete: " + type(exc).__name__)
