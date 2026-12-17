#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Exercise real product paths with scripted models and disposable providers.

The independent replay trusts the current checkout and a manifest digest
supplied from outside the bundle. It never executes a retained candidate.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from factory_report import render

ROOT = Path(__file__).resolve().parents[1]
PROGRESSION = [sys.executable, "-B", "scripts/factory-progression.py"]
SUITES = {
    "repair": (
        "./internal/runner",
        ["TestValidationRepairRehearsal", "TestValidationRepairStops", "TestSignoffRechecksRetainedEvidence"],
    ),
    "checkout": ("./internal/incidents", ["TestCheckoutAcceptance"]),
    "order": ("./internal/incidents", ["TestGitHubDeploymentMonitor"]),
    "queue": ("./internal/integration", ["TestProtectedQueueReconcilesAndChecksSignedGroup"]),
    "board": ("./cmd/bugsnitch-domain", ["TestBoardStatusFollowsPickupAndVerifiedHandover"]),
}
EXTRA = {
    "deploy/test_portal_rollout.py": (
        "Cloud Run traffic, rollback and build provenance",
        [sys.executable, "-B"],
        rb"(?m)^Ran ([1-9][0-9]*) tests? in [^\n]+\n\nOK\s*\Z",
    ),
    "web/tests/checkout-oracle.test.mjs": (
        "Checkout mutation and incomplete observations",
        ["node", "--test", "--test-reporter=tap"],
        rb"(?m)^# pass ([1-9][0-9]*)\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0$",
    ),
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def write(path, obj):
    with path.open("xb") as f:
        f.write(encode(obj) + b"\n")


def read(path):
    check(
        path.is_file() and not path.is_symlink() and path.stat().st_size < 16 << 20,
        "missing or invalid " + str(path),
    )
    return json.loads(path.read_bytes())


def identifiers(ids, width):
    return len(set(ids)) == len(ids) and all(
        isinstance(i, str) and re.fullmatch("[0-9a-f]{%d}" % width, i) for i in ids
    )


def grade_repair(data):
    check(
        data["version"] == 1
        and data["verified"] is True
        and data["check"] == "label.fixed"
        and data["failures"] == 2
        and data["reviews"] == len(data["reviewIds"]) == 2
        and data["turns"] == 5
        and identifiers([data["attempt"]], 32)
        and identifiers([data["firstCandidate"], data["candidate"]], 40)
        and identifiers(
            [data["adapterSha256"], data["fingerprint"], data["validationId"], *data["reviewIds"]], 64
        ),
        "expected two matching failures and two distinct passing reviews on a new candidate",
    )
    check(data["values"] == ["wrong", "fixed"], "unrecognized repair fixture")
    first, repeated, final = data["checks"]
    check(
        first == repeated
        and first["candidateSha"] == data["firstCandidate"]
        and final["candidateSha"] == data["candidate"]
        and first["registrySha256"] == final["registrySha256"]
        and first["validatorSha256"] == final["validatorSha256"] == data["adapterSha256"]
        and first["outcome"] == "behavior_mismatch"
        and first["check"] == data["check"]
        and first["fingerprint"]
        == data["fingerprint"]
        == sha((first["registrySha256"] + ":behavior_mismatch:label.fixed").encode())
        and final["outcome"] == "passed"
        and final["passed"] == [data["check"]],
        "inconsistent validation receipts",
    )
    reviews = data["reviewEvidence"]
    check(
        [r["id"] for r in reviews] == data["reviewIds"] and len({r["thread"] for r in reviews}) == 2,
        "missing second reviewer",
    )
    for review in reviews:
        (probe,) = review["probes"]
        check(
            review["validation"] == data["validationId"]
            and review["candidate"] == data["candidate"]
            and probe["check"] == data["check"]
            and probe["result"] == "supported"
            and probe["probe"].strip(),
            "missing independent counterexample review",
        )


def grade_checkout(data):
    check(
        data["kind"] == "scripted-checkout"
        and data["schema"] == 1
        and data["draft"] == 18
        and data["issue"] == 7
        and data["creates"] == 1
        and data["recoveredAfterWorkerDeath"] is True
        and data["staleEvent"] == "verified"
        and data["activeRecurrence"] == "hold"
        and identifiers([data["base"], data["candidate"]], 40)
        and identifiers([data["attempt"], data["monitor"]], 32),
        "incomplete recovery or unbound checkout subject",
    )
    for field, path in [
        ("validator", "examples/checkout/verify.mjs"),
        ("oracle", "web/tests/checkout-oracle.mjs"),
    ]:
        check(data[field] == sha((ROOT / path).read_bytes()), "changed checkout " + field)
    evidence = data["evidence"]
    check(
        data["reviewDepth"] == "deep"
        and data["implementationThread"] != data["reviewThread"]
        and [e["phase"] for e in evidence] == ["plan", "implement", "validate", "review", "review"]
        and all(e["candidateSha"] == data["candidate"] for e in evidence[1:])
        and evidence[2]["exitCode"] == 0
        and not any(e.get("importantFindings", 0) for e in evidence[3:]),
        "candidate lacks validation and independent review",
    )
    # Recompute the expected digest using Python, independent of the JS observer.
    expected = sha(
        json.dumps(
            {"fees": [500] * 5000 + [0] * 95001, "invalid": ["RangeError"] * 7}, separators=(",", ":")
        ).encode()
    )
    checks = data["checks"]
    check(len(checks) == 2 and identifiers([checks[0]["build"]], 64), "missing deployment pair")
    for deployment, item in enumerate(checks, 1):
        check(
            item
            == dict(
                build=checks[0]["build"],
                candidate=data["candidate"],
                deployment=deployment,
                integerCases=100001,
                invalidCases=7,
                resultDigest=expected,
            ),
            "missing or incorrect independent verification for activation " + str(deployment),
        )


def run_suite(name, folder):
    pkg, tests = SUITES[name]
    env = dict(
        os.environ,
        BUGSNITCH_TEST_ISOLATED_VALIDATOR="1",
        BUGSNITCH_TEST_DSN=os.environ["BUGSNITCH_TEST_DATABASE_URL"],
    )
    if name == "repair":
        env["BUGSNITCH_REPAIR_RECEIPT"] = str(folder / "repair.json")
    if name == "checkout":
        env.update(BUGSNITCH_TEST_CHECKOUT="1", BUGSNITCH_CHECKOUT_RECEIPT=str(folder / "checkout.json"))
    command = ["go", "test", "-json", "-count=1", "-timeout", "5m", "-run", "^(" + "|".join(tests) + ")$", pkg]
    result = subprocess.run(command, env=env, stdout=subprocess.PIPE, timeout=330)
    events = [json.loads(line) for line in result.stdout.splitlines()]
    passed = {e.get("Test") for e in events if e["Action"] == "pass"}
    if result.returncode or not passed.issuperset(tests) or any(e["Action"] == "skip" for e in events):
        for e in events[-45:]:
            print(e.get("Output", "").rstrip(), file=sys.stderr)
        raise ValueError("failed or skipped required tests in " + name)
    return [
        {"package": pkg, "test": e["Test"], "result": "pass", "seconds": e["Elapsed"]}
        for e in events
        if e["Action"] == "pass" and e.get("Test") in tests
    ]


def run_extra(path):
    label, command, pattern = EXTRA[path]
    start = time.monotonic()
    result = subprocess.run(
        [*command, path],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=90,
        env=dict(os.environ, PYTHON_COLORS="0", NO_COLOR="1"),
    )
    match = re.search(pattern, result.stdout)
    if result.returncode or not match:
        print(result.stdout.decode(errors="replace")[-4000:], file=sys.stderr)
        raise ValueError("failed, empty or skipped tests in " + path)
    return {
        "package": path,
        "test": label,
        "count": int(match[1]),
        "seconds": round(time.monotonic() - start, 3),
        "result": "pass",
        "sha256": sha((ROOT / path).read_bytes()),
    }


def run(folder):
    check(os.getenv("BUGSNITCH_TEST_DATABASE_URL"), "use make factory-acceptance with a disposable database")
    folder.mkdir(mode=0o700, parents=True)
    results = []
    for name in SUITES:
        print("Checking", name, flush=True)
        results += run_suite(name, folder)
    subprocess.run(
        PROGRESSION + ["--controls", "--output", str(folder / "controls")],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    results.extend(run_extra(path) for path in EXTRA)
    write(folder / "suites.json", results)
    manifest = {
        "version": 2,
        "scope": "scripted models and disposable providers",
        "created": int(time.time()),
        "files": hashes(folder),
    }
    path = folder / "manifest.json"
    write(path, manifest)
    return sha(path.read_bytes())


def hashes(folder):
    # The progression report in turn pins the individual observations and
    # its replayer verifies fixture actions and all original delivery times.
    names = ["checkout.json", "repair.json", "suites.json", "controls/report.json"]
    files = {}
    for name in names:
        path = folder / name
        read(path)
        files[name] = sha(path.read_bytes())
    return files


def replay(folder, anchor, report=None):
    path = folder / "manifest.json"
    manifest = read(path)
    check(
        identifiers([anchor], 64) and sha(path.read_bytes()) == anchor,
        "manifest does not match the externally retained SHA-256",
    )
    check(manifest["version"] == 2 and manifest["files"] == hashes(folder), "changed evidence")
    expected = [(pkg, test) for pkg, names in SUITES.values() for test in names]
    expected.extend((path, extra[0]) for path, extra in EXTRA.items())
    tests = read(folder / "suites.json")
    check(
        sorted((t["package"], t["test"]) for t in tests if t["result"] == "pass") == sorted(expected)
        and len(tests) == len(expected),
        "missing required suite",
    )
    for t in tests:
        if t["package"] in EXTRA:
            check(
                type(t["count"]) is int
                and t["count"] > 0
                and t["sha256"] == sha((ROOT / t["package"]).read_bytes()),
                "changed test suite",
            )
    repair = read(folder / "repair.json")
    checkout = read(folder / "checkout.json")
    grade_repair(repair)
    grade_checkout(checkout)
    subprocess.run(PROGRESSION + ["--replay", str(folder / "controls")], check=True)
    if report:
        html = render(manifest, anchor, repair, checkout, tests, read(folder / "controls/report.json"))
        with report.open("x", encoding="utf-8") as output:
            output.write(html)
    print("Scripted repair", repair["candidate"], "passed after one correction and two independent reviews")
    print(
        "Checkout", checkout["candidate"], "recovered one draft and verified 100,008 cases on each activation"
    )
    print("Active recurrence held. No production changes or live model calls.")
    print("Evidence", folder)
    print("Retain this SHA-256 outside the bundle", anchor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run").add_argument("--output", required=True, type=Path)
    verify = commands.add_parser("replay")
    verify.add_argument("directory", type=Path)
    verify.add_argument("--sha256", required=True)
    verify.add_argument(
        "--report", type=Path, help="write a new offline HTML report after verifying the evidence"
    )
    args = parser.parse_args()
    folder = (args.output if args.command == "run" else args.directory).resolve()
    output = args.report.absolute() if args.command == "replay" and args.report else None
    os.chdir(ROOT)
    if args.command == "run":
        replay(folder, run(folder), folder / "index.html")
    else:
        replay(folder, args.sha256, output)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit("Rehearsal incomplete: " + str(error))
