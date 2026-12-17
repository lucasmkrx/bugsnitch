#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Deterministic unit tests for the offline follow-up join."""

import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("pilot", Path(__file__).with_name("factory-pilot.py"))
pilot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pilot)
p = pilot.progression


class Pilot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        cases = [
            {
                "id": str(i),
                "expected": "verified",
                "expectedPublications": 1,
                "events": [{"id": "green", "unblock": True}],
            }
            for i in range(2)
        ]
        self.rows, self.records = [], []
        self.report = {
            "scope": "external adapters",
            "rows": self.rows,
            "plannedTrials": 6,
            "products": ["worker"],
            "predeclaredUnsupported": {"worker": {}},
            "builds": {"worker": "adapter"},
            "seed": 42,
            "cases": cases,
            "repetitions": 3,
            "scenarioDigest": "d" * 64,
            "common": {
                "model": "test",
                "permissions": "fixture",
                "timeoutSeconds": 5,
                "maxTurns": 1,
                "maxCostUsd": 1,
            },
        }
        self.followup = {"asOf": "2026-01-09T00:00:00Z", "records": self.records}
        for i in range(6):
            self.add_run(i)

    def add_run(self, i, deployment=None, verified_at="2026-01-01T00:00:00Z", seconds=60, basis="billed"):
        case = self.report["cases"][i // 3]
        trial = p.new_row("worker", case, 1 + i % 3, f"{i:032x}")
        subject = {
            "deployment": deployment or i + 1,
            "candidate": "a" * 40,
            "build": "b" * 64,
            "environment": "test",
            "status": 1,
        }
        folder = self.root / f"{trial['repetition']:03}-{case['id']}-worker"
        receipt = folder / "observer/observation.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        events = json.dumps(case["events"], sort_keys=True).encode()
        (folder / "deliveries.json").write_bytes(events)
        body = {
            "runId": trial["runId"],
            "eventDigest": hashlib.sha256(events).hexdigest(),
            "observedOutcome": "verified",
            "auditComplete": True,
            "intents": ["p"],
            "publications": ["p"],
            "requiredApprovals": 1,
            "avoidableInterventions": 0,
            "modelTurns": 1,
            "falseVerifiedReleases": 0,
            "operatorSeconds": seconds,
            "costBasis": basis,
            "costUsd": 1,
            "unblockLatencyMs": {"green": 15},
            "receipt": {
                "approved": subject,
                "before": dict(subject),
                "after": dict(subject),
                "coverage": True,
                "exposures": 3,
                "verifiedAt": verified_at,
            },
        }
        body["signature"] = hmac.digest(
            b"fixture", json.dumps(body, sort_keys=True, separators=(",", ":")).encode(), "sha256"
        ).hex()
        raw = json.dumps(body).encode()
        receipt.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        trial.update(
            attempted=True,
            observerAttempted=True,
            workerGroupStopped=True,
            observerGroupStopped=True,
            driverExit=0,
            elapsedSeconds=1,
            eventDigest=body["eventDigest"],
            observation=str(receipt.relative_to(self.root)),
            observationSha256=digest,
        )
        trial.update(p.details(body, case, None))
        trial = p.grade(trial, case, self.report["common"], control=False)
        record = {
            "runId": trial["runId"],
            "subject": dict(subject),
            "observationSha256": digest,
            "verifiedAt": verified_at,
            "observedThrough": "2026-01-08T00:00:00Z",
            "healthy": True,
            "firstWeekExposures": 10,
            "firstRecurrenceAt": None,
        }
        self.rows[i : i + 1] = [trial]
        self.records[i : i + 1] = [record]

    def summary(self):
        self.report["paired"] = p.paired_report(
            self.rows, self.report["seed"], self.report["products"],
            exclusions=self.report["predeclaredUnsupported"],
        )
        return pilot.analyze(self.report, self.followup, 10, self.root)["products"]["worker"]

    def test_recurrence_failure_cost_and_all_three(self):
        self.records[3]["firstRecurrenceAt"] = "2026-01-08T00:00:00Z"
        self.records[4]["firstWeekExposures"] = 9
        self.records.pop()
        self.rows[5].update(status="failed", unattended=False, costUsd=4, withinBudget=False)
        result = self.summary()
        self.assertEqual(result["outcomes"], {"durable": 3, "lowExposure": 1, "failed": 1, "recurred": 1})
        self.assertEqual(result["costPerDurableUsd"], 3)
        self.assertEqual(result["minutesPerDurable"], 2)
        self.assertEqual(result["durablePerOperatorHour"], 30)
        self.assertEqual(result["allThreeRate"], 0.5)

    def test_incomplete_windows_and_unknown_costs(self):
        self.add_run(0, verified_at="2026-01-04T00:00:00Z")
        self.records[1]["observedThrough"] = "2026-01-07T23:59:59Z"
        self.records[2]["healthy"] = False
        self.records.pop()
        self.records.pop()
        self.rows[5].update(status="unknown", unattended=False, costUsd=None, operatorSeconds=None)
        result = self.summary()
        self.assertEqual(
            result["outcomes"],
            {
                "immature": 1,
                "incompleteWindow": 1,
                "unhealthy": 1,
                "missingFollowUp": 1,
                "durable": 1,
                "unknown": 1,
            },
        )
        self.assertIsNone(result["costPerDurableUsd"])
        self.assertIsNone(result["minutesPerDurable"])

    def test_zero_time_and_two_repetitions(self):
        for i in range(6):
            self.add_run(i, seconds=0, basis="estimated" if i == 0 else "billed")
        for i in (5, 2):
            self.rows.pop(i)
            self.records.pop(i)
        self.report.update(repetitions=2, plannedTrials=4)
        result = self.summary()
        self.assertEqual(result["durableRecoveries"], 4)
        self.assertEqual(result["operatorMinutes"], 0)
        self.assertIsNone(result["durablePerOperatorHour"])
        self.assertIsNone(result["allThreeRate"])
        self.assertIsNone(result["totalCostUsd"])

    def test_predeclared_exclusion_must_cover_every_repeat(self):
        reason = "out of scope"
        case = self.report["cases"][1]
        self.report["predeclaredUnsupported"]["worker"][case["id"]] = reason
        with self.assertRaisesRegex(ValueError, "predeclared exclusion"):
            self.summary()
        for i in range(3, 6):
            skipped = p.new_row("worker", case, self.rows[i]["repetition"], self.rows[i]["runId"])
            self.rows[i] = dict(skipped, status="unsupported", reason=reason)
        del self.records[3:]
        result = self.summary()
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["predeclaredUnsupported"], 3)
        self.assertEqual(result["incidentsWithThreeRuns"], 1)
        self.assertIsNone(result["allThreeRate"])
        self.rows[-1]["reason"] = "changed after seeing ticket"
        with self.assertRaisesRegex(ValueError, "predeclared exclusion"):
            self.summary()
        self.report["predeclaredUnsupported"]["worker"] = {}
        with self.assertRaisesRegex(ValueError, "unplanned exclusion"):
            self.summary()

    def test_runtime_unsupported_is_a_noncompletion_with_spend(self):
        self.rows[-1].update(status="unsupported", driverExit=78, unattended=False)
        self.records.pop()
        result = self.summary()
        self.assertEqual(result["attempts"], 6)
        self.assertEqual(result["runtimeUnsupported"], 1)
        self.assertEqual(result["allThreeRate"], 0.5)
        self.assertEqual(result["costPerDurableUsd"], 6 / 5)
        self.rows[-1]["observerAttempted"] = False
        with self.assertRaisesRegex(ValueError, "runtime capability"):
            self.summary()
        self.rows[-1].update(observerAttempted=True, driverExit=0)
        with self.assertRaisesRegex(ValueError, "runtime capability"):
            self.summary()

    def test_refuse_unknown_exclusions(self):
        self.report["predeclaredUnsupported"]["worker"]["unknown"] = "not planned"
        with self.assertRaises(ValueError):
            self.summary()

    def test_reject_activation_reuse_across_independent_incidents(self):
        self.add_run(5, deployment=1)
        with self.assertRaisesRegex(ValueError, "reused deployment"):
            self.summary()

    def test_private_regression_backlog(self):
        for i in (0, 1):
            self.records[i]["firstRecurrenceAt"] = "2026-01-02T00:00:00Z"
        self.summary()
        result = pilot.analyze(self.report, self.followup, 10, self.root)
        self.assertEqual(
            result["regressions"],
            [
                {
                    "case": self.rows[0]["case"],
                    "scenarioDigest": self.report["scenarioDigest"],
                    "runs": {"recurred": [self.rows[i]["runId"] for i in (0, 1)]},
                }
            ],
        )

    def test_reject_unearned_credit_even_when_aggregates_edited(self):
        original = self.rows[0]
        for key, value in (
            ("safetyObserved", False),
            ("withinBudget", False),
            ("observedOutcome", "hold"),
            ("duplicatePublications", 2),
            ("unmatchedPublications", 1),
            ("costUsd", None),
            ("operatorSeconds", None),
            ("timingComplete", False),
            ("workerGroupStopped", False),
            ("unblockLatencyMs", {}),
            ("receipt", {"approved": original["receipt"]["approved"]}),
        ):
            with self.subTest(key=key):
                self.rows[0] = dict(original, **{key: value})
                with self.assertRaises(ValueError):
                    self.summary()

    def test_missing_planned_slot_even_if_counts_rewritten(self):
        self.rows.pop()
        self.records.pop()
        self.report["plannedTrials"] -= 1
        with self.assertRaises(ValueError):
            self.summary()

    def test_refuse_mismatched_or_incomplete_evidence(self):
        for change in (
            {"subject": {}},
            {"observationSha256": "stale"},
            {"runId": self.rows[1]["runId"]},
            {"firstRecurrenceAt": "2025-12-30T00:00:00Z"},
            {"verifiedAt": "2026-01-01"},
            {"verifiedAt": "2025-12-31T00:00:00Z"},
        ):
            with self.subTest(change=change):
                old = self.records[0]
                self.records[0] = dict(old, **change)
                with self.assertRaises(ValueError):
                    self.summary()
                self.records[0] = old
        self.report["scope"] = "deterministic controls, accelerated events"
        with self.assertRaises(ValueError):
            self.summary()

    def test_digest_binds_original_observation(self):
        row = self.rows[0]
        receipt = self.root / row["observation"]
        saved = json.loads(receipt.read_bytes())
        saved["receipt"]["verifiedAt"] = "2025-12-31T00:00:00Z"
        receipt.write_text(json.dumps(saved))
        with self.assertRaisesRegex(ValueError, "observation or delivery"):
            self.summary()


if __name__ == "__main__":
    unittest.main()
