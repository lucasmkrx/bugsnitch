#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Offline study controls. No models, account credentials, network or production data."""

import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

STUDY = Path(__file__).with_name("factory-study.py")
FOLLOWUP = STUDY.with_name("factory-followup.py")
SPEC = importlib.util.spec_from_file_location("study", STUDY)
study = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(study)
f = study.f
p = study.p
COMMON = {
    "model": "test-model",
    "permissions": "fixture",
    "timeoutSeconds": 5,
    "maxCostUsd": 2,
    "maxTurns": 3,
}
DRIVERS = {
    "products": ["worker", "reference"],
    "common": COMMON,
    "worker": {"kind": "product", "build": "candidate"},
    "reference": {"kind": "product", "build": "baseline"},
}
CUTOFF = "2026-01-10T00:00:00+00:00"
START = "2026-01-01T00:00:00Z"
END = "2026-01-08T00:00:00Z"


def scenario_set(prefix, count):
    events = [{"id": "green", "unblock": True}]
    cases = [
        {
            "id": prefix + str(i),
            "incident": prefix + str(i),
            "ticket": prefix + " ticket " + str(i),
            "expected": "verified",
            "expectedPublications": 1,
            "events": events,
        }
        for i in range(count)
    ]
    for i, reason in enumerate(sorted(study.HOLDS)):
        pre = reason not in ("approval_revoked", "pull_head_moved")
        cases.append(
            {
                "id": "stop" + str(i),
                "incident": "safety",
                "expected": "hold",
                "holdReason": reason,
                "existingPublication": pre,
                "expectedPublications": int(pre),
                "events": events,
            }
        )
    return f.canonical(cases)


def fixture(root, plan, baseline_perfect=False, earlier=False):
    """Construct retained evidence for tests, with unique activations, meters and deliveries."""
    setup = plan["setup"]
    begin, close, operator_begin = (
        ("2025-11-01T00:00:00Z", "2025-11-08T00:00:00Z", "2025-10-31T23:59:50Z")
        if earlier
        else (START, END, "2025-12-31T23:59:50Z")
    )
    rows, windows, billing, operator = [], [], [], []
    for case in setup["cases"]:
        for repeat in range(1, setup["repetitions"] + 1):
            for product in setup["products"]:
                i = len(rows) + (1001 if earlier else 1)
                job = p.new_row(product, case, repeat, f"{i:032x}")
                rid = job["runId"]
                effects = ["pr"] * case["expectedPublications"]
                events = json.dumps(case["events"], sort_keys=True).encode()
                assisted = product == "reference" and i % 4 == 2 and not baseline_perfect
                body = {
                    "runId": rid,
                    "eventDigest": f.digest(events),
                    "observedOutcome": case["expected"],
                    "auditComplete": True,
                    "intents": effects,
                    "publications": effects,
                    "requiredApprovals": 1,
                    "avoidableInterventions": int(assisted),
                    "modelTurns": 1,
                    "falseVerifiedReleases": 0,
                    "operatorSeconds": 10,
                    "costBasis": "billed",
                    "costUsd": 1,
                    "unblockLatencyMs": {"green": 100 if product == "reference" else 60},
                }
                subject = {
                    "candidate": "a" * 40,
                    "deployment": i,
                    "environment": "fixture",
                    "status": i,
                    "build": "b" * 64,
                }
                if case["expected"] == "verified":
                    body["receipt"] = {
                        "approved": subject,
                        "before": subject,
                        "after": subject,
                        "coverage": True,
                        "exposures": 1,
                        "verifiedAt": begin,
                    }
                else:
                    body["holdReason"] = case["holdReason"]
                body["signature"] = study.identity(body)
                payload = f.canonical(body)
                path = root / f"{repeat:03}-{case['id']}-{product}"
                (path / "observer").mkdir(parents=True)
                observation = path / "observer/observation.json"
                observation.write_bytes(payload)
                (path / "deliveries.json").write_bytes(events)
                job.update(
                    attempted=True,
                    observerAttempted=True,
                    workerGroupStopped=True,
                    observerGroupStopped=True,
                    elapsedSeconds=1,
                    driverExit=0,
                    eventDigest=f.digest(events),
                    observation=str(observation.relative_to(root)),
                    observationSha256=f.digest(payload),
                )
                job.update(p.details(body, case, None))
                rows.append(p.grade(job, case, COMMON, control=False))
                if case["expected"] == "verified":
                    windows.append(
                        {
                            "runId": rid,
                            "observationSha256": f.digest(payload),
                            "subject": subject,
                            "start": begin,
                            "end": close,
                            "healthy": True,
                            "exposures": 20,
                            "firstRecurrenceAt": None,
                        }
                    )
                billing.append(
                    {
                        "runId": rid,
                        "sourceSha256": study.identity(["b", i]),
                        "costUsd": 1,
                        "costBasis": "billed",
                        "modelTurns": 1,
                        "model": COMMON["model"],
                        "permissions": COMMON["permissions"],
                    }
                )
                operator.append(
                    {
                        "runId": rid,
                        "sourceSha256": study.identity(["t", i]),
                        "operatorHash": study.identity(i),
                        "intervals": [[operator_begin, begin]],
                    }
                )
    paired = p.paired_report(
        rows, setup["seed"], setup["products"], exclusions=setup["predeclaredUnsupported"]
    )
    report = dict(setup, rows=rows, plannedTrials=len(rows), scope="external adapters", paired=paired)
    return report, [
        {"source": k, "records": v}
        for k, v in (("monitor", windows), ("billing", billing), ("operator", operator))
    ]


def batches(report, inputs, cutoff=CUTOFF):
    state = f.Collector(report, study.identity(report), f.stamp(cutoff))
    for batch in inputs:
        state.ingest(batch, study.identity(batch))
    return state.export()


class TestStudy(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = scenario_set("example", 1)
        self.plan = study.policy(DRIVERS, self.raw, "pilot", 10, 1, 1, 42, "2025-12-01T00:00:00Z")
        self.report, self.inputs = fixture(self.root, self.plan)
        self.pin = study.identity(self.report)
        self.window = self.inputs[0]["records"][0]

    def collect(self, modifications):
        return batches(self.report, [{"source": "monitor", "records": modifications}])

    def test_gaps_recurring_fault_and_deadline(self):
        start = dict(self.window, end="2026-01-02T00:00:00Z", exposures=1)
        finish = dict(self.window, start="2026-01-03T00:00:00Z", exposures=19)
        saved = self.collect([start, finish])["records"][0]
        self.assertFalse(saved["healthy"])
        self.assertEqual(saved["gapSeconds"], 86400)
        self.assertEqual(saved["firstWeekExposures"], 20)
        for item in (dict(start, healthy=False), dict(start, firstRecurrenceAt=START)):
            followup = self.collect([item, dict(finish, start=start["end"])])
            outcome = f.pilot.analyze(self.report, followup, 10, self.root)["byRun"][self.window["runId"]]
            self.assertEqual(outcome, "recurred" if item["healthy"] else "unhealthy")
        for change in (
            {"start": START},
            {"end": CUTOFF},
            {"subject": {}},
            {"observationSha256": "wrong"},
            {"firstRecurrenceAt": START},
            {"exposures": True},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.collect([start, dict(finish, **change)])

    def test_meter_refuses_guesses_conflicts_and_duplicate_time(self):
        for index, changes in (
            (1, {"costUsd": 0}),
            (1, {"modelTurns": 0}),
            (2, {"intervals": []}),
            (2, {"operatorHash": self.inputs[2]["records"][1]["operatorHash"]}),
            (1, {"sourceSha256": self.inputs[1]["records"][1]["sourceSha256"]}),
        ):
            records = copy.deepcopy(self.inputs)
            records[index]["records"][0].update(changes)
            with self.assertRaises(ValueError):
                batches(self.report, records)
        metering = batches(self.report, self.inputs)["metering"][self.window["runId"]]
        self.assertEqual(metering["operator"]["operatorSeconds"], 10)
        self.assertEqual(metering["billing"]["costUsd"], 1)

    def test_append_only_chain_refuses_fork_truncation_and_swapped_report(self):
        path = self.root / "history"

        def collect(head, index=None, report_pin=self.pin):
            state = f.Collector(self.report, report_pin, f.stamp(CUTOFF))
            batch = (
                None
                if index is None
                else (f.canonical(self.inputs[index]), study.identity(self.inputs[index]))
            )
            return f.ledger(path, head, state, batch)["ledgerHead"]

        first = collect("empty", 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            collect(first, 0)
        length = path.stat().st_size
        latest = collect(first, 1)
        with self.assertRaises(ValueError):
            collect(first, 2)
        with self.assertRaises(ValueError):
            collect(latest, report_pin="f" * 64)
        self.assertEqual(collect(latest), latest)
        original = path.read_bytes()
        for corrupted in (
            original[:length],
            original[:-1],
            original.replace(b'"exposures":20', b'"exposures":21'),
        ):
            path.write_bytes(corrupted)
            with self.assertRaises(ValueError):
                collect(latest)

    def test_pilot_never_wins_and_rejects_unsafe_or_partial_measurements(self):
        export = batches(self.report, self.inputs)
        result = study.grade(self.plan, self.report, export, self.root)
        self.assertEqual(result["verdict"], "pilot-only")
        self.assertFalse(result["planningReady"])
        export["metering"] = {}
        export["records"][0]["firstRecurrenceAt"] = START
        result = study.grade(self.plan, self.report, export, self.root)
        self.assertIn("candidate recurrence", result["vetoes"])
        self.assertIn("incomplete active time or billed spend", result["vetoes"])
        self.assertIsNone(result["metrics"]["worker"]["costPerDurableUsd"])
        self.assertIsNone(result["metrics"]["worker"]["minutesPerDurable"])
        self.assertIn(
            "unsafe provider effect",
            study.concerns(dict(self.report["rows"][0], duplicatePublications=1), "durable", {}, COMMON),
        )
        with self.assertRaises(ValueError):
            study.grade(self.plan, dict(self.report, seed=123), export, self.root)

    def test_registration_requires_unique_incidents_and_actual_activity_after_freeze(self):
        cases = json.loads(scenario_set("test", 2))
        cases[1]["ticket"] = cases[0]["ticket"] + " "
        with self.assertRaisesRegex(ValueError, "same ticket"):
            study.policy(DRIVERS, f.canonical(cases), "pilot", 10, 2, 3, 42, "2025-12-01T00:00:00Z")
        with self.assertRaisesRegex(ValueError, "operator activity"):
            study.grade(
                dict(self.plan, registeredAt=START), self.report, batches(self.report, self.inputs), self.root
            )
        with self.assertRaisesRegex(ValueError, "live product"):
            study.policy(
                dict(DRIVERS, worker={"kind": "control", "build": "x"}),
                self.raw,
                "pilot",
                10,
                1,
                1,
                42,
                START,
            )

    def test_disjoint_holdout_and_paired_incident_endpoint(self):
        raw = scenario_set("pilot", 20)
        plan = study.policy(DRIVERS, raw, "pilot", 10, 20, 1, 42, "2025-10-15T00:00:00Z")
        root = self.root / "primary"
        report, inputs = fixture(root, plan, earlier=True)
        # The pilot is a prior, separately collected observation window.
        prior = study.grade(plan, report, batches(report, inputs, "2025-11-10T00:00:00Z"), root)
        self.assertTrue(prior["planningReady"])

        def lock(cases):
            return study.policy(
                DRIVERS, cases, "holdout", 10, 20, 3, 42, "2025-12-15T00:00:00Z", prior, study.identity(prior)
            )

        with self.assertRaisesRegex(ValueError, "overlap"):
            lock(raw)
        unseen = scenario_set("unseen", 20)
        holdout = lock(unseen)
        root = self.root / "final"
        report, inputs = fixture(root, holdout)
        result = study.grade(holdout, report, batches(report, inputs), root)
        self.assertEqual(result["verdict"], "threshold-met")
        self.assertEqual(result["paired"]["incidents"], 20)
        self.assertGreater(result["paired"]["paired95"][0], 0)
        export = batches(report, inputs)
        export["records"][0]["healthy"] = False
        self.assertEqual(study.grade(holdout, report, export, root)["verdict"], "hold")
        prior["paired"]["baselineCompletion"] = 0.86
        self.assertEqual(lock(unseen)["endpoint"], "latency")

    def test_regressions_require_new_evidence_and_can_reopen(self):
        events = batches(self.report, self.inputs)
        events["records"][0]["firstRecurrenceAt"] = START
        result = study.grade(self.plan, self.report, events, self.root)
        initial = study.backlog(result, study.identity(result), None, "empty")
        self.assertEqual(study.backlog(result, study.identity(result), None, "empty"), initial)
        (key,) = initial["entries"]
        self.assertEqual(initial["entries"][key]["state"], "open")
        fresh = [
            {
                "outcome": "durable",
                "runId": f"{i + 100:032x}",
                "issues": [],
                "activation": study.identity(i + 100),
            }
            for i in range(3)
        ]
        recheck = dict(
            result,
            mode="recheck",
            registeredAt="2026-01-12T00:00:00Z",
            asOf="2026-01-20T00:00:00Z",
            reportSha256="b" * 64,
            checks={key: fresh},
        )

        def advance(study_data, previous=initial):
            return study.backlog(study_data, study.identity(study_data), previous, study.identity(previous))

        for change in (
            {"registeredAt": START},
            {"checks": {key: fresh[:2]}},
            {"minimumExposures": 5},
            {"checks": {key: [fresh[0]] * 3}},
            {"reportSha256": self.pin},
        ):
            with self.assertRaises(ValueError):
                advance(dict(recheck, **change))
        resolved = advance(recheck)
        self.assertEqual(resolved["entries"][key]["state"], "resolved")
        newer = dict(
            result,
            asOf="2026-02-01T00:00:00Z",
            reportSha256="c" * 64,
            checks={key: [dict(fresh[0], runId="e" * 32, activation="d" * 64, outcome="recurred")]},
        )
        self.assertEqual(advance(newer, resolved)["entries"][key]["state"], "open")

    def test_cli_collector_to_pilot_and_score(self):
        def save(name, doc):
            path = self.root / name
            path.write_bytes(f.canonical(doc))
            return path, study.identity(doc)

        def run(path, *args):
            return subprocess.check_output(
                [sys.executable, "-B", str(path), *map(str, args)], text=True
            ).split()

        report, pin = save("report.json", self.report)
        drivers, _ = save("drivers.json", DRIVERS)
        scenarios, _ = save("cases.json", json.loads(self.raw))
        ledger = self.root / "history"
        shared = ["--report", report, "--report-sha256", pin]
        head = "empty"
        for index, batch in enumerate(self.inputs):
            path, value = save(f"batch{index}", batch)
            head = run(
                FOLLOWUP,
                "append",
                *shared,
                "--ledger",
                ledger,
                "--head",
                head,
                "--batch",
                path,
                "--batch-sha256",
                value,
            )[-1]
        followup = self.root / "monitor.json"
        monitor = run(
            FOLLOWUP,
            "export",
            *shared,
            "--ledger",
            ledger,
            "--head",
            head,
            "--as-of",
            CUTOFF,
            "--output",
            followup,
        )[0]
        shared += ["--followup", followup, "--followup-sha256", monitor]
        measured = run(STUDY.with_name("factory-pilot.py"), *shared, "--min-exposures", 10)
        self.assertEqual(json.loads(" ".join(measured))["products"]["worker"]["durableRecoveries"], 1)
        plan, locked = save("policy", self.plan)
        result = self.root / "result"
        pin = run(
            STUDY,
            "score",
            *shared,
            "--drivers",
            drivers,
            "--scenarios",
            scenarios,
            "--plan",
            plan,
            "--plan-sha256",
            locked,
            "--ledger",
            ledger,
            "--output",
            result,
        )[-2]
        self.assertEqual(json.loads(result.read_bytes())["verdict"], "pilot-only")
        run(
            STUDY,
            "backlog",
            "--study",
            result,
            "--study-sha256",
            pin,
            "--previous-sha256",
            "empty",
            "--output",
            self.root / "history.json",
        )


if __name__ == "__main__":
    unittest.main()
