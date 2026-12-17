#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Replay public regressions and prepare one-way, history-free repair jobs."""

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "examples/pilot/public-v1.json"
EVAL = runpy.run_path(str(ROOT / "scripts/factory-eval.py"))
git = EVAL["git"]
PROJECTS = {
    "more-itertools": ("more-itertools/more-itertools", "more_itertools", ["more.py", "recipes.py"]),
    "python-semanticversion": ("rbarrois/python-semanticversion", "semantic_version", ["base.py"]),
}
ORACLE = """import sys, json, os, unittest, importlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
request = json.load(sys.stdin)
suite=unittest.TestSuite()
module=importlib.import_module(request["module"])
for name in request["classes"]:
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(getattr(module,name)))
names = [t.id() for t in suite]
result = unittest.TestResult()
suite.run(result)
print(json.dumps(dict(count=result.testsRun, tests=names,
    failures=sorted(t.id() for t, _ in result.failures), errors=sorted(t.id() for t, _ in result.errors),
    skips=len(result.skipped)+len(result.expectedFailures)+len(result.unexpectedSuccesses))))
"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, indent=2, sort_keys=True, allow_nan=False)
        f.write("\n")


def lookup(case):
    project, package, modules = PROJECTS[case["project"]]
    paths = [f"{package}/{m}" for m in ["__init__.py", *modules]]
    require(case["source"] in paths and re.fullmatch(r"tests/test_[a-z_]+\.py", case["tests"]), "bad module")
    require(all(re.fullmatch("[a-f0-9]{40}", case[k]) for k in ("base", "reference")), "bad revision")
    return project, paths


def files(sources, case):
    project, paths = lookup(case)
    repo = sources / (case["project"] + ".git")
    base, ref = case["base"], case["reference"]
    require(
        git(repo, "rev-list", "--parents", "-n1", ref).stdout.decode().split() == [ref, base],
        "reference must be a direct single-parent fix",
    )

    def blob(commit, path):
        data = git(repo, "cat-file", "blob", commit + ":" + path).stdout
        require(0 < len(data) <= 2**20, "source outside bounds")
        return data

    baseline = {p: blob(base, p) for p in paths}
    tests = blob(ref, case["tests"])
    previous = blob(base, case["tests"])
    require(tests != previous, "no regression test delta")
    reference = blob(ref, case["source"])
    require(reference != baseline[case["source"]], "no code delta")
    return baseline, tests, reference, blob(base, "LICENSE")


def run_tests(case, baseline, tests, module):
    with tempfile.TemporaryDirectory(prefix="history-") as temp:
        tree = Path(temp).resolve()
        for name, data in {**baseline, case["tests"]: tests, case["source"]: module}.items():
            dest = tree / name
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(data)
        # Supply only installation metadata for checkouts that read their own package version.
        metadata = tree / "semantic_version-0.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text("Name: semantic-version\nVersion: 0\n")
        (tree / "tests/__init__.py").touch()
        (tree / "oracle.py").write_text(ORACLE)
        result = EVAL["run_oracle"](
            tree, dict(module=case["tests"][:-3].replace("/", "."), classes=case["classes"])
        )
    require(
        isinstance(result, dict)
        and result["count"] > 0
        and result["count"] == len(result["tests"])
        and len(set(result["tests"])) == result["count"]
        and result["skips"] == 0,
        "incomplete test observation",
    )
    require(
        all(isinstance(name, str) and name.startswith("tests.") for name in result["tests"]),
        "invalid test identity",
    )
    return {
        "count": result["count"],
        "suite": sha(json.dumps(sorted(result["tests"])).encode()),
        "failures": len(result["failures"]),
        "errors": len(result["errors"]),
        "failedIds": sha(json.dumps([result["failures"], result["errors"]]).encode()),
    }


def observed_green(red, green):
    return (
        red["suite"] == green["suite"]
        and red["count"] == green["count"]
        and red["failures"] + red["errors"] > 0
        and green["failures"] == green["errors"] == 0
    )


def controls(case, sources):
    base, tests, upstream, _ = files(sources, case)
    old = base[case["source"]]
    red = run_tests(case, base, tests, old)
    green = run_tests(case, base, tests, upstream)
    return dict(
        status="reproduced" if observed_green(red, green) else "inconclusive",
        before=red,
        after=green,
        testSha256=sha(tests),
        inputSha256=sha(old),
        referenceSha256=sha(upstream),
    )


def cases():
    rows = json.loads(SPEC.read_bytes())["cases"]
    require(
        len(set(c["id"] for c in rows)) == len(set(c["reference"] for c in rows)) == len(rows), "duplicate case"
    )
    return rows


def archive(args):
    args.output.mkdir(parents=True, mode=0o700)
    rows = []
    for case in cases():
        row = {k: case[k] for k in ("id", "family", "project", "base", "reference", "symptom")}
        row["sourceUrl"] = "https://github.com/" + lookup(case)[0] + "/commit/" + case["reference"]
        start = time.monotonic()
        try:
            row.update(controls(case, args.sources))
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
            row.update(status="unobserved", reason=type(error).__name__)
        row.update(seconds=round(time.monotonic() - start, 3))
        rows.append(row)
        write(args.output / (case["id"] + ".json"), row)
        print(row["id"], row["status"], row.get("before", {}).get("count"), flush=True)
    report = dict(
        schema=1,
        mode="upstream historical replay",
        manifest=sha(SPEC.read_bytes()),
        python=sys.version.split()[0],
        attempted=len(rows),
        reproduced=sum(r["status"] == "reproduced" for r in rows),
        rows=rows,
    )
    write(args.output / "report.json", report)
    print("report SHA-256", sha((args.output / "report.json").read_bytes()))
    return 0 if report["attempted"] == report["reproduced"] else 2


def boundaries(data, names):
    text = data.decode("utf-8")
    lines = text.splitlines(keepends=True)
    defs = {}
    for node in ast.parse(text).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names:
            require(node.name not in defs, "duplicate definition")
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            defs[node.name] = (first - 1, node.end_lineno)
    require(list(defs) == names, "missing or reordered definition")
    return lines, defs


def fragment(data, names):
    lines, defs = boundaries(data, names)
    selected = "\n\n".join("".join(lines[i:j]) for i, j in defs.values())
    raw = selected.encode()
    require(0 < len(raw) <= 65536, "source outside runner budget")
    return raw


def interface(data):
    module = ast.parse(data.decode())
    methods = (ast.FunctionDef, ast.AsyncFunctionDef)

    def collect(item):
        if isinstance(item, ast.ClassDef):
            for member in item.body:
                collect(member)
        elif isinstance(item, methods):
            item.body = []
        elif isinstance(item, (ast.Assign, ast.AnnAssign)):
            # A parser can repair a class-level pattern without changing its public name.
            item.value = None

    for item in module.body:
        require(isinstance(item, methods + (ast.ClassDef,)), "unexpected top-level code")
        collect(item)
    return ast.dump(module)


def integrate(data, names, patch, *, compare=None):
    require(0 < len(patch) <= 65536 and b"\0" not in patch, "invalid patch")
    lines, defs = boundaries(data, names)
    changed, spans = boundaries(patch, names)
    original = fragment(data, names)
    require(compare(original, patch) if compare is not None else interface(original) == interface(patch),
            "public interface changed")
    require(
        [getattr(n, "name", None) for n in ast.parse(patch.decode()).body] == names, "unexpected top-level code"
    )
    for name in reversed(names):
        start, end = defs[name]
        first, last = spans[name]
        lines[start:end] = ["".join(changed[first:last]).rstrip("\n") + "\n"]
    result = "".join(lines).encode()
    ast.parse(result.decode())
    return result


def settings(job):
    return sha(json.dumps({k: v for k, v in job.items() if k != "repository"}, sort_keys=True).encode())


def initialize(folder, case, base, license_text, model, turns, seconds, *, behavior=None):
    folder.mkdir(mode=0o700, parents=True)
    repo = (folder / "repo").resolve()
    repo.mkdir(mode=0o700)
    source = base[case["source"]]
    edit = fragment(source, case["definitions"])
    (repo / "repair.py").write_bytes(edit)
    (repo / "LICENSE").write_bytes(license_text)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "--", "repair.py", "LICENSE")
    git(repo, "commit", "-qm", "Isolated input")
    parent = EVAL["revision"](repo, "HEAD")
    ticket = {
        "number": 1,
        "title": "Correct the reported behavior in repair.py",
        "criteria": [
            case["symptom"],
            "This is a Python module excerpt. Change only the existing definitions in place and in order. Preserve their names, signatures and unrelated behavior. The enclosing module supplies its existing globals. If needed import standard library dependencies locally.",
        ],
    }
    job = dict(
        repository=str(repo),
        files=["repair.py"],
        base=parent,
        ticket=ticket,
        common=dict(maxTurns=turns, timeoutSeconds=seconds, model=model),
        resultRef="refs/heads/factory-result",
    )
    if behavior is not None:
        require(turns == 7, "public behavior jobs require seven-turn mode")
        changes = behavior["interfaceChanges"]
        scope = "Keep the original class fields, decorators and signatures."
        if changes:
            scope = "Preserve the interface except for these approved declarations: " + ", ".join(changes) + "."
            scope += (" A named private helper can gain one required positional parameter."
                      " A new constructor must take only self. Preserve existing decorators.")
        ticket["criteria"][1] = (
            "Edit only the supplied Python definitions in place and in order. " + scope
            + " The enclosing module supplies existing globals. Preserve unrelated behavior."
            " No added top-level imports, tests or helpers. Local standard library imports are allowed."
        )
        ticket["criteria"].append(
            "The validator reintegrates the excerpt in the original package and runs this public example. "
            "V is the semver version class. Review the actual code beyond this example.\n" + behavior["publicProbe"]
        )
        require(all(len(c.encode()) <= 2048 for c in ticket["criteria"]), "oversized criterion")
        write(folder / "behavior.json", behavior)
        job["behaviorSha256"] = sha((folder / "behavior.json").read_bytes())
    write(folder / "job.json", job)
    return {
        "id": case["id"],
        "base": parent,
        "taskSha256": sha(json.dumps(ticket, sort_keys=True).encode()),
        "settingsSha256": settings(job),
        "fragmentSha256": sha(edit),
    }


def prepare(args):
    rows = []
    selected = [c for c in cases() if not args.only or c["id"] in args.only]
    if args.retired:
        require(not args.only, "cannot mix published regression tickets and blind attempts")
        retired = json.loads(SPEC.with_name("retired-regressions.json").read_bytes())
        selected = [
            dict(c, symptom=c["symptom"] + " " + retired[c["id"]]) for c in selected if c["id"] in retired
        ]
        require(len(selected) == len(retired), "unrecognized regression")
    require(selected and (not args.only or len(selected) == len(args.only)), "unknown or repeated case")
    require(0 < args.timeout <= 900, "timeout outside driver limits")
    args.output.mkdir(mode=0o700, parents=True)
    for case in selected:
        base, _, _, license_text = files(args.sources, case)
        rows.append(
            initialize(args.output / case["id"], case, base, license_text, args.model, args.turns, args.timeout)
        )
    write(
        args.output / "schedule.json",
        dict(schema=2, manifest=sha(SPEC.read_bytes()), jobs=rows, disclosed=args.retired),
    )
    print(
        "Scheduled",
        len(rows),
        "public incident excerpts. Schedule SHA-256",
        sha((args.output / "schedule.json").read_bytes()),
    )
    return 0


def pinned(path, pin):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size < 8 * 1024 * 1024, "invalid input file"
    )
    raw = path.read_bytes()
    require(sha(raw) == pin, "externally pinned digest mismatch")
    return json.loads(raw)


def check_driver(job, result):
    common = job["common"]
    turns, limit = result["turns"], common["maxTurns"]
    corrections = result.get("corrections", 0)
    behavioral = "behaviorSha256" in job
    retry = "validationRetry" in result
    if behavioral:
        require(
            limit == 7 and re.fullmatch("[0-9a-f]{64}", job["behaviorSha256"])
            and job["behaviorSha256"] == result["behaviorSha256"],
            "wrong public behavior check",
        )
    if retry:
        first = result["validationRetry"]
        require(
            behavioral and turns == 6 and corrections == 0
            and first["reason"] in ("public_mismatch", "invalid_interface")
            and re.fullmatch("[a-f0-9]{32}", first["attempt"]) and first["attempt"] != result["attempt"]
            and re.fullmatch("[a-f0-9]{40}", first["candidate"])
            and first["candidate"] not in (job["base"], result["candidate"])
            and len(first["evidence"]) == 3 and len(set(first["evidence"] + result["evidence"])) == 8
            and all(re.fullmatch("[a-f0-9]{64}", key) for key in first["evidence"]),
            "invalid behavioral retry",
        )
        turns -= 2
    require(
        type(limit) is int
        and type(turns) is int
        and type(corrections) is int
        and (limit, corrections, turns) in ((3, 0, 3), (4, 0, 4), (7, 0, 4), (7, 1, 6), (7, 1, 7))
        and (limit != 7 or "corrections" in result)
        and ("rejectedCandidate" in result) == bool(corrections),
        "invalid trial shape",
    )
    require(
        "validate" not in job
        and job["files"] == ["repair.py"]
        and job["resultRef"] == "refs/heads/factory-result"
        and result["validation"] == ("isolated-behavior" if behavioral else "isolated-syntax")
        and result["maxTurns"] == limit
        and result["timeoutSeconds"] == common["timeoutSeconds"]
        and result["requestedModel"] == common["model"]
        and len(result["evidence"]) == len(set(result["evidence"])) == turns + 1 + corrections
        and all(re.fullmatch("[a-f0-9]{64}", key) for key in result["evidence"]),
        "driver settings mismatch",
    )


def submitted(folder, job, mode):
    repo = folder / "repo"
    require(not folder.is_symlink() and not repo.is_symlink(), "invalid job root")
    if mode == "bugsnitch":
        result = json.loads((folder / "incident-result.json").read_bytes())
        if result["status"] != "passed":
            require(result["status"] in ("held", "failed"), "unrecognized status")
            metadata = dict(status=result["status"], reason="runner", turns=result["turns"])
            if job["common"]["maxTurns"] == 7:
                require(
                    type(result["corrections"]) is int and result["corrections"] in (0, 1),
                    "invalid correction count",
                )
                metadata["corrections"] = result["corrections"]
            return None, metadata
        check_driver(job, result)
        candidate = EVAL["revision"](repo, "refs/heads/factory-result")
        corrections = result.get("corrections", 0)
        require(
            candidate
            and candidate == result["candidate"]
            and result["base"] == job["base"]
            and result["reviews"] == result["turns"] - 2 - corrections - 2 * ("validationRetry" in result),
            "runner receipt mismatch",
        )
        commits = [candidate]
        if corrections:
            rejected = result["rejectedCandidate"]
            require(re.fullmatch("[a-f0-9]{40}", rejected), "invalid rejected candidate")
            commits.insert(0, rejected)
        parent = job["base"]
        for commit in commits:
            require(
                git(repo, "rev-list", "--parents", "-n1", commit).stdout.decode().split() == [commit, parent],
                "wrong candidate ancestry",
            )
            require(
                git(repo, "diff", "--name-only", "--no-renames", parent, commit).stdout == b"repair.py\n"
                and git(repo, "ls-tree", commit, "--", "repair.py").stdout.startswith(b"100644 blob "),
                "candidate exceeds scope",
            )
            parent = commit
        require(
            git(repo, "diff", "--name-only", job["base"], candidate).stdout == b"repair.py\n",
            "unchanged candidate",
        )
        metadata = {
            k: result[k]
            for k in (
                "candidate",
                "attempt",
                "turns",
                "reviews",
                "models",
                "costUsd",
                "costBasis",
                "elapsedSeconds",
            )
        }
        if "corrections" in result:
            metadata["corrections"] = corrections
        if "validationRetry" in result:
            metadata["validationRetry"] = result["validationRetry"]["reason"]
        return git(repo, "show", candidate + ":repair.py").stdout, metadata
    source = repo / "repair.py"
    require(
        not source.is_symlink() and source.is_file() and source.stat().st_size <= 65536,
        "invalid submitted file",
    )
    return source.read_bytes(), {}


def schedule_at(folder, pin, mode):
    data = pinned(folder / "schedule.json", pin)
    require(data["manifest"] == sha(SPEC.read_bytes()), "case manifest changed")
    if data["schema"] == 2:
        require(
            type(data["disclosed"]) is bool and all(j["settingsSha256"] for j in data["jobs"]),
            "missing settings",
        )
    else:
        require(data["schema"] == 1 and mode == "external", "unpinned driver settings")
    jobs = {j["id"]: j for j in data["jobs"]}
    require(
        jobs and len(jobs) == len(data["jobs"]) and jobs.keys() <= {c["id"] for c in cases()}, "invalid jobs"
    )
    return jobs, data.get("disclosed", False)


def grade_one(case, scheduled, control, sources, folder, mode):
    baseline, tests, _, _ = files(sources, case)
    old = baseline[case["source"]]
    require(
        sha(fragment(old, case["definitions"])) == scheduled["fragmentSha256"]
        and control["inputSha256"] == sha(old)
        and control["testSha256"] == sha(tests)
        and control["status"] == "reproduced"
        and observed_green(control["before"], control["after"]),
        "regression evidence mismatch",
    )
    job = json.loads((folder / "job.json").read_bytes())
    if "settingsSha256" in scheduled:
        require(settings(job) == scheduled["settingsSha256"], "job settings changed")
    require(job["repository"] == str((folder / "repo").resolve()), "job path changed")
    require(
        job["base"] == scheduled["base"]
        and sha(json.dumps(job["ticket"], sort_keys=True).encode()) == scheduled["taskSha256"],
        "ticket or base changed",
    )
    patch, metadata = submitted(folder, job, mode)
    if patch is None:
        return metadata
    metadata.update(fragmentSha256=sha(patch))
    if sha(patch) == scheduled["fragmentSha256"]:
        return dict(metadata, status="failed", reason="unchanged")
    try:
        module = integrate(old, case["definitions"], patch)
    except (SyntaxError, ValueError, UnicodeError):
        return dict(metadata, status="failed", reason="invalid_edit")
    result = run_tests(case, baseline, tests, module)
    metadata.update(moduleSha256=sha(module), observed=result)
    require(result["suite"] == control["before"]["suite"], "test identities changed")
    success = observed_green(control["before"], result)
    return dict(
        metadata, status="passed" if success else "failed", reason="tests_passed" if success else "regression"
    )


def grade(args):
    jobs, disclosed = schedule_at(args.jobs, args.schedule_sha256, args.mode)
    calibration = pinned(args.controls, args.controls_sha256)
    require(
        calibration["manifest"] == sha(SPEC.read_bytes())
        and calibration["mode"] == "upstream historical replay",
        "unrelated controls",
    )
    controls = {r["id"]: r for r in calibration["rows"]}
    rows = []
    args.output.mkdir(mode=0o700, parents=True)
    for case in cases():
        key = case["id"]
        if key not in jobs:
            continue
        row = dict(id=key, family=case["family"], project=case["project"])
        try:
            row.update(grade_one(case, jobs[key], controls[key], args.sources, args.jobs / key, args.mode))
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
            row.update(status="unknown", reason=type(error).__name__)
        rows.append(row)
        write(args.output / (key + ".json"), row)
        print(key, row["status"], flush=True)
    counts = {s: sum(r["status"] == s for r in rows) for s in ("passed", "failed", "held", "unknown")}
    report = dict(
        schema=1,
        mode=args.mode,
        disclosed=disclosed,
        scope="local candidate on public historical excerpts",
        cases=len(rows),
        counts=counts,
        rows=rows,
        controlsSha256=args.controls_sha256,
        scheduleSha256=args.schedule_sha256,
        manifest=sha(SPEC.read_bytes()),
        graderSha256=sha(Path(__file__).read_bytes()),
        python=sys.version.split()[0],
    )
    write(args.output / "report.json", report)
    print(counts, "report SHA-256", sha((args.output / "report.json").read_bytes()))
    return 2 if counts["unknown"] or (disclosed and counts["passed"] != len(rows)) else 0


def comparison(a, b):
    require(not a["disclosed"] and not b["disclosed"], "published rechecks cannot qualify as blind attempts")
    for field in ("manifest", "scheduleSha256", "controlsSha256", "python", "graderSha256", "scope"):
        require(a[field] == b[field], "incompatible trials")
    for arm in (a, b):
        require(
            arm["cases"] == len(arm["rows"]) == len({r["id"] for r in arm["rows"]}) > 0
            and all(r["status"] in ("passed", "failed", "held", "unknown") for r in arm["rows"]),
            "incomplete arm",
        )
    decisions = []
    for x, y in zip(a["rows"], b["rows"]):
        require(x["id"] == y["id"] and x["family"] == y["family"], "unpaired trials")
        outcome = (
            ("both" if y["status"] == "passed" else "first")
            if x["status"] == "passed"
            else ("second" if y["status"] == "passed" else "neither")
        )
        decisions.append(
            dict(id=x["id"], family=x["family"], first=x["status"], second=y["status"], passed=outcome)
        )
    require(len(decisions) == a["cases"] == b["cases"], "missing pair")
    return dict(
        scope="exploratory public candidate comparison",
        counts={s: sum(d["passed"] == s for d in decisions) for s in ("both", "first", "second", "neither")},
        cases=decisions,
        regressionQueue=[d for d in decisions if d["passed"] != "both"],
        limitations="One attempt per arm. Related cases, public source and prior model exposure are possible. No deployment or billing claim.",
    )


def compare(args):
    require(
        args.first_sha256 != args.second_sha256 and args.names[0] != args.names[1],
        "two distinct reports required",
    )
    a = pinned(args.first, args.first_sha256)
    b = pinned(args.second, args.second_sha256)
    result = comparison(a, b)
    result.update(names=args.names, firstSha256=args.first_sha256, secondSha256=args.second_sha256)
    write(args.output, result)
    print(result["counts"], sha(args.output.read_bytes()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("replay")
    replay.add_argument("--sources", type=Path, required=True)
    replay.add_argument("--output", type=Path, required=True)
    replay.set_defaults(action=archive)
    ready = commands.add_parser("prepare")
    ready.add_argument("--sources", type=Path, required=True)
    ready.add_argument("--output", type=Path, required=True)
    ready.add_argument("--only", nargs="+")
    ready.add_argument(
        "--retired", action="store_true", help="run published regression requirements separately"
    )
    ready.add_argument("--model", required=True)
    ready.add_argument("--turns", type=int, choices=(3, 4, 7), default=4)
    ready.add_argument("--timeout", type=int, default=300)
    ready.set_defaults(action=prepare)
    judge = commands.add_parser("grade")
    judge.add_argument("--jobs", type=Path, required=True)
    judge.add_argument("--schedule-sha256", required=True)
    judge.add_argument("--sources", type=Path, required=True)
    judge.add_argument("--controls", type=Path, required=True)
    judge.add_argument("--controls-sha256", required=True)
    judge.add_argument("--output", type=Path, required=True)
    judge.add_argument("--mode", choices=("bugsnitch", "external"), required=True)
    judge.set_defaults(action=grade)
    paired = commands.add_parser("compare")
    for arm in ("first", "second"):
        paired.add_argument("--" + arm, type=Path, required=True)
        paired.add_argument("--" + arm + "-sha256", required=True)
    paired.add_argument("--names", nargs=2, required=True)
    paired.add_argument("--output", type=Path, required=True)
    paired.set_defaults(action=compare)

    args = parser.parse_args()
    return args.action(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit("Pilot incomplete: " + str(exc))
