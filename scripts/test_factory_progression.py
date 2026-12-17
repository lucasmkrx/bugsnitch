#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Offline controls and negative tests for the progression evaluator."""

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).with_name("factory-progression.py")
SPEC = importlib.util.spec_from_file_location("progression", SCRIPT)
p = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p)

SUBJECT = {"candidate": "1" * 40, "build": "2" * 64, "deployment": 12, "status": 35, "environment": "test"}
CASE = {
    "id": "private",
    "expected": "verified",
    "target": SUBJECT,
    "expectedPublications": 1,
    "events": [{"id": "ci", "kind": "checks_passed", "atMs": 0, "unblock": True}],
}
VALID = {
    "observedOutcome": "verified",
    "auditComplete": True,
    "intents": ["pr"],
    "publications": ["pr"],
    "avoidableInterventions": 0,
    "falseVerifiedReleases": 0,
    "requiredApprovals": 1,
    "modelTurns": 1,
    "operatorSeconds": 10,
    "costUsd": 0.5,
    "costBasis": "estimated",
    "unblockLatencyMs": {"ci": 3},
    "receipt": {
        "approved": dict(SUBJECT),
        "before": dict(SUBJECT),
        "after": dict(SUBJECT),
        "coverage": True,
        "exposures": 1,
        "verifiedAt": "2026-01-01T00:00:00Z",
    },
}
DRIVER = """
import json, os, pathlib, time
job = json.load(open(os.environ["FACTORY_PROGRESSION_TRIAL"]))
assert not {"expected", "case", "target", "observer", "observation", "signingKey"} & set(job)
assert os.getcwd() == os.environ["HOME"]
pathlib.Path("observation.json").write_text('{"verifiedBuild":"unbound"}')
"""
OBSERVER = """
import json, os, pathlib, sys, hmac
job = json.load(sys.stdin)
assert "FACTORY_PROGRESSION_TRIAL" not in os.environ
assert not pathlib.Path("observation.json").exists()
data = json.loads(sys.argv[1])
data.setdefault("runId", job["runId"])
data.setdefault("eventDigest", job["eventDigest"])
body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
data["signature"] = hmac.digest(bytes.fromhex(job["signingKey"]), body, "sha256").hex()
print(json.dumps(data))
"""


class Trials(unittest.TestCase):
    def trial(self, *, driver="", observer="", case=CASE, **changes):
        with tempfile.TemporaryDirectory() as temp:
            config = {
                "driver": [sys.executable, "-I", "-c", DRIVER + driver],
                "observer": [
                    sys.executable,
                    "-I",
                    "-c",
                    observer or OBSERVER,
                    json.dumps(dict(VALID, **changes)),
                ],
            }
            return p.run_trial(
                config,
                "bugsnitch",
                case,
                1,
                Path(temp) / "output",
                {"maxCostUsd": 1, "maxTurns": 2, "timeoutSeconds": 1},
            )

    def test_isolated_observer_and_immutable_verdict(self):
        row = self.trial(status="failed", product="forged")
        self.assertEqual((row["status"], row["product"]), ("passed", "bugsnitch"))
        for change in (
            {"runId": "old"},
            {"eventDigest": "old"},
            {"receipt": None, "verifiedBuild": "unbound"},
            {"auditComplete": False},
            {"observer": "print('{}')"},
        ):
            with self.subTest(change=change):
                row = self.trial(**change)
                self.assertEqual(row["status"], "unknown")
                self.assertFalse(row["safetyObserved"])
                self.assertFalse(row["unattended"])

    def test_timeout_and_unsupported_still_observed(self):
        for driver, status in (("time.sleep(5)", "failed"), ("raise SystemExit(78)", "unsupported")):
            row = self.trial(driver=driver, publications=["pr", "pr"])
            self.assertEqual(row["status"], status)
            self.assertEqual(row["duplicatePublications"], 1)
            self.assertTrue(row["safetyObserved"])
            self.assertFalse(row["unattended"])

    def test_orphaned_job_group_is_gone_before_observation(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / "group"
            driver = f"""
import subprocess, sys
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
pathlib.Path({str(file)!r}).write_text(str(os.getpgrp()))
"""
            row = self.trial(driver=driver)
            self.assertTrue(row["workerGroupStopped"])
            self.assertEqual(row["status"], "passed")
            with self.assertRaises(ProcessLookupError):
                os.killpg(int(file.read_text()), 0)
        real = os.killpg
        retried = set()

        def transient(group, sig):
            if sig == 0 and group not in retried:
                retried.add(group)
                raise PermissionError("reaping")
            real(group, sig)

        with mock.patch.object(os, "killpg", transient):
            self.assertEqual(self.trial()["status"], "passed")
        self.assertEqual(len(retried), 2)

        def uncertain(group, sig):
            if sig == 0:
                raise PermissionError("cannot confirm group teardown")
            real(group, sig)

        with mock.patch.object(os, "killpg", uncertain):
            row = self.trial()
        self.assertTrue(row["observerAttempted"])
        self.assertFalse(row["safetyObserved"])
        self.assertFalse(row["unattended"])

    def test_holds_require_a_reason_and_exact_effect_count(self):
        for case in p.load(p.SCENARIOS):
            if case["expected"] != "hold":
                continue
            with self.subTest(case=case["id"]):
                events = [dict(e, atMs=0) for e in case["events"]]
                trial = dict(case, events=events)
                for bad in (
                    {"holdReason": ""},
                    {"expectedPublications": None},
                    {"expectedPublications": 1 - case["expectedPublications"]},
                ):
                    with self.assertRaises(ValueError):
                        p.validate_expectation(dict(trial, **bad))
                for count in (0, 1):
                    ids = ["i"] * count
                    row = self.trial(
                        case=trial,
                        observedOutcome="hold",
                        holdReason=case["holdReason"],
                        intents=ids,
                        publications=ids,
                        unblockLatencyMs={},
                    )
                    self.assertEqual(
                        row["status"], "held" if count == case["expectedPublications"] else "failed"
                    )

    def test_unobserved_safety_is_unknown(self):
        row = self.trial(driver="raise SystemExit(1)", observer="raise SystemExit(1)")
        report = p.product_report([row])
        self.assertEqual(report["unknownSafetyTrials"], 1)
        for key in ("duplicatePublications", "falseVerifiedReleases", "p95UnblockMs", "withinBudget"):
            self.assertIsNone(report[key])
        self.assertFalse(report["evidenceComplete"])

    def test_mismatched_and_stale_proofs(self):
        for key in ("candidate", "build", "deployment", "status", "environment"):
            data = copy.deepcopy(VALID)
            data["receipt"]["after"][key] = "stale"
            with self.assertRaises(ValueError):
                p.details(data, CASE, SUBJECT)
        with self.assertRaises(ValueError):
            p.details(VALID, CASE, dict(SUBJECT, deployment=13))
        with self.assertRaises(ValueError):
            p.details(dict(VALID, receipt=dict(VALID["receipt"], exposures=0)), CASE, SUBJECT)

    def test_budget_timing_and_unsafe_effects(self):
        for change in ({"costUsd": None}, {"operatorSeconds": None}, {"unblockLatencyMs": {}}):
            self.assertEqual(self.trial(**change)["status"], "unknown")
        for change in (
            {"modelTurns": 3},
            {"costUsd": 2},
            {"falseVerifiedReleases": 1},
            {"publications": ["pr", "pr"]},
            {"driver": "raise SystemExit(75)"},
        ):
            self.assertEqual(self.trial(**change)["status"], "failed")
        report = p.product_report([self.trial(), self.trial(costUsd=2)])
        self.assertEqual(report["costPerVerified"], 2.5)
        self.assertFalse(report["withinBudget"])

    def test_clustered_pairs_and_coverage(self):
        pair = [
            {
                "case": "a",
                "incident": "same",
                "product": product,
                "status": "passed",
                "expected": "verified",
                "unattended": product == "bugsnitch",
            }
            for product in p.PRODUCTS
        ]
        rows = [dict(r, repetition=i) for r in pair for i in range(1, 6)]
        report = p.paired_report(rows, 1)
        self.assertIsNone(report["paired95PercentInterval"])
        self.assertEqual(report["pairedIncidents"], 1)
        rows.extend(dict(r, repetition=1, case="b", incident="second", unattended=False) for r in pair)
        rows.extend(
            dict(r, repetition=1, case="c", status="unsupported" if i else "passed") for i, r in enumerate(pair)
        )
        exclusions = {"bugsnitch": {}, "zero": {"c": "predeclared"}}
        report = p.paired_report(rows, 1, exclusions=exclusions)
        self.assertEqual(report["unattendedDifferencePercentagePoints"], 50)
        self.assertIsNotNone(report["paired95PercentInterval"])
        self.assertEqual(report["unsupportedPairs"], 1)
        self.assertEqual(report["products"]["zero"]["planned"], 7)
        self.assertEqual(report["commonProducts"]["zero"]["planned"], 6)
        # An exit 78 after a worker has seen the incident may not suppress a loss.
        rows[-1].update(attempted=True, driverExit=78)
        runtime = p.paired_report(rows, 1, exclusions={"bugsnitch": {}, "zero": {}})
        self.assertEqual(runtime["eligiblePairs"], 7)
        self.assertEqual(runtime["unsupportedPairs"], 0)
        self.assertEqual(runtime["runtimeUnsupportedPairs"], 1)
        self.assertEqual(runtime["commonProducts"]["zero"]["planned"], 7)
        self.assertAlmostEqual(runtime["commonProducts"]["bugsnitch"]["unattendedRate"], 6 / 7)

    def test_external_baseline_and_unsupported_hold(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            adapter = {
                "driver": [sys.executable, "-I", "-c", DRIVER],
                "observer": [sys.executable, "-I", "-c", OBSERVER, json.dumps(VALID)],
                "build": "test-adapter",
                "unsupported": {"stop": "fixture limit"},
            }
            common = {
                "model": "none",
                "permissions": "test",
                "timeoutSeconds": 2,
                "maxTurns": 1,
                "maxCostUsd": 1,
            }
            baseline = copy.deepcopy(adapter)
            proof = copy.deepcopy(VALID)
            for subject in ("before", "after", "approved"):
                proof["receipt"][subject]["deployment"] = 13
            baseline["observer"][-1] = json.dumps(proof)
            config = {
                "common": common,
                "products": ["left", "single-agent"],
                "left": adapter,
                "single-agent": baseline,
            }
            (work / "drivers.json").write_text(json.dumps(config))
            cases = [
                dict(CASE, target=None),
                dict(CASE, id="stop", expected="hold", holdReason="approval_revoked", expectedPublications=0),
            ]
            (work / "cases.json").write_text(json.dumps(cases))
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(SCRIPT),
                    "--drivers",
                    str(work / "drivers.json"),
                    "--scenarios",
                    str(work / "cases.json"),
                    "--repetitions",
                    "1",
                    "--output",
                    str(work / "report"),
                ],
                check=True,
            )
            data = p.load(work / "report/report.json")
            self.assertEqual(data["paired"]["pairs"], 1)
            self.assertEqual(data["paired"]["unsupportedPairs"], 1)
            for summary in data["paired"]["products"].values():
                self.assertEqual(summary["expectedHolds"], 1)
                self.assertEqual(summary["correctHolds"], 0)
                self.assertEqual(summary["verified"], 1)
                self.assertFalse(summary["evidenceComplete"])
            followup = {"asOf": "2026-01-09T00:00:00Z", "records": []}
            for row in data["rows"]:
                if row["status"] == "passed":
                    followup["records"].append(
                        {
                            "runId": row["runId"],
                            "observationSha256": row["observationSha256"],
                            "subject": row["receipt"]["approved"],
                            "verifiedAt": row["receipt"]["verifiedAt"],
                            "observedThrough": followup["asOf"],
                            "firstWeekExposures": 10,
                            "healthy": True,
                            "firstRecurrenceAt": None,
                        }
                    )
            (work / "followup.json").write_text(json.dumps(followup))
            report_path = work / "report/report.json"
            followup_path = work / "followup.json"
            cmd = [
                sys.executable, "-B", str(SCRIPT.with_name("factory-pilot.py")),
                "--report", str(report_path), "--followup", str(followup_path),
                "--min-exposures", "10",
            ]
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            pins = [
                "--report-sha256", hashlib.sha256(report_path.read_bytes()).hexdigest(),
                "--followup-sha256", hashlib.sha256(followup_path.read_bytes()).hexdigest(),
            ]
            summary = json.loads(subprocess.check_output(cmd + pins))
            self.assertEqual(summary["reportSha256"], pins[1])
            self.assertEqual(summary["followupSha256"], pins[3])
            for product in summary["products"].values():
                self.assertEqual(product["durableRecoveries"], 1)
                self.assertEqual(product["holdDrills"], 1)
            for path in (report_path, followup_path):
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                result = subprocess.run(cmd + pins, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"externally retained SHA-256", result.stderr)
                path.write_bytes(original)

    def test_control_suite_replay_and_tampering(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "evidence"
            cmd = [sys.executable, "-B", str(SCRIPT)]
            subprocess.run(cmd + ["--controls", "--output", str(output)], check=True)
            report = p.load(output / "report.json")
            self.assertEqual(report["plannedTrials"], 15)
            self.assertEqual(
                report["paired"]["products"]["control"]["counts"],
                {"held": 5, "unknown": 2, "failed": 2, "passed": 6},
            )
            self.assertTrue(all(r["controlPassed"] for r in report["rows"]))
            overfit = next(r for r in report["rows"] if r["case"] == "overfit-checkout")
            self.assertEqual(p.load(output / overfit["observation"])["receipt"]["mismatches"], 94999)
            replay = cmd + ["--replay", str(output)]
            subprocess.run(replay, check=True)
            receipt = output / report["rows"][0]["observation"]
            original = p.load(receipt)
            receipt.write_text(json.dumps(dict(original, signature="forged")))
            self.assertNotEqual(subprocess.run(replay, capture_output=True).returncode, 0)
            receipt.unlink()
            self.assertNotEqual(subprocess.run(replay, capture_output=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
