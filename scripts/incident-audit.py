#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Require additional private regression and compatibility checks on a complete cohort."""

import argparse
import ast
from pathlib import Path
import runpy
import subprocess
import sys

C = runpy.run_path(str(Path(__file__).with_name("pilot-corpus.py")))
H, require, sha = C["H"], C["require"], C["sha"]
ERRORS = (KeyError, TypeError, ValueError, SyntaxError, OSError, subprocess.SubprocessError)


def additional(cases, probes):
    """Do not count renamed copies of the public example or primary test."""
    require(isinstance(probes, dict) and set(probes) == {c["id"] for c in cases}, "incomplete suite")
    for case in cases:
        checks = probes[case["id"]]
        require(isinstance(checks, dict) and 1 <= len(checks) <= 16, "invalid suite")
        seen = {ast.dump(ast.parse(case[key])) for key in ("publicProbe", "probe")}
        for source in checks.values():
            require(isinstance(source, str) and len(source.encode()) <= 16384, "invalid test")
            tree = ast.parse(source)
            normalized = ast.dump(tree)
            require(tree.body and normalized not in seen, "empty or repeated test")
            seen.add(normalized)
    return probes


def inspect(args, case, scheduled, control, probes):
    primary = C["grade_one"](args, case, scheduled, control)
    if primary["status"] != "passed":
        return dict(status=primary["status"], reason=primary["reason"], supplementalRun=False)
    base, reference, _ = C["files"](args.sources, case)
    old = base[case["source"]]
    scoped = C["integrate_case"](case, old, H["fragment"](reference, case["definitions"]))
    # Read by the immutable object ID already checked by the primary grader.
    repo = args.jobs / case["id"] / "repo"
    patch = H["git"](repo, "show", primary["candidate"] + ":repair.py").stdout
    candidate = C["integrate_case"](case, old, patch)
    require(sha(candidate) == primary["moduleSha256"], "different module")
    checks = []
    for probe in probes.values():
        private = dict(case, probe=probe)
        broken = C["check"](private, base, old)
        require(C["check"](private, base, reference) is None and C["check"](private, base, scoped) is None,
                "invalid reference control")
        passed = C["check"](private, base, candidate) is None
        checks.append(dict(sha256=sha(probe.encode()), detectsBase=broken is not None, passed=passed))
    ok = all(row["passed"] for row in checks)
    return dict(status="passed" if ok else "failed", reason="verified" if ok else "supplemental_regression",
                supplementalRun=True, checks=checks, candidate=primary["candidate"], moduleSha256=sha(candidate))


def audit(args):
    cases = C["cases"](args)
    probes = additional(cases, H["pinned"](args.probes, args.probes_sha256))
    rows = []
    for case, item, control in C["validate_inputs"](args, cases):
        try:
            result = inspect(args, case, item, control, probes[case["id"]])
        except ERRORS as error:
            result = dict(status="unknown", reason=type(error).__name__)
        rows.append(dict(id=case["id"], **result))
    counts = {name: sum(r["status"] == name for r in rows) for name in ("passed", "failed", "held", "unknown")}
    report = dict(schema=1, manifest=args.cases_sha256, controlsSha256=args.controls_sha256,
                  scheduleSha256=args.schedule_sha256, probesSha256=args.probes_sha256,
                  graderSha256=sha(Path(__file__).read_bytes()), counts=counts, rows=rows)
    H["write"](args.output, report)
    print(counts, sha(args.output.read_bytes()))
    return 0 if counts["passed"] == len(cases) else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("sources", "cases", "jobs", "controls", "probes", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("cases", "schedule", "controls", "probes"):
        parser.add_argument("--" + name + "-sha256", required=True)
    return audit(parser.parse_args())


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ERRORS as error:
        sys.exit("Audit incomplete: " + type(error).__name__)
