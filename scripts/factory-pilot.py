#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Join a finished external progression report to independent seven-day follow-up."""

import argparse
from collections import Counter, defaultdict
from datetime import timedelta
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re

WINDOW = timedelta(days=7)
SPEC = importlib.util.spec_from_file_location("progression", Path(__file__).with_name("factory-progression.py"))
progression = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(progression)
timestamp = progression.timestamp


def checked_result(root, row, case, common):
    """Recompute credit from the retained observation, never from a pass label."""
    if (
        not row["attempted"]
        or row["driverExit"] not in (0, 75)
        or not progression.measurement(row["elapsedSeconds"])
        or row["workerGroupStopped"] is not True
        or row["observerGroupStopped"] is not True
    ):
        raise ValueError("unconfirmed trial termination")
    folder = Path(f"{row['repetition']:03}-{case['id']}-{row['product']}")
    receipt_path = folder / "observer/observation.json"
    if row["observation"] != str(receipt_path):
        raise ValueError("unexpected observation path")
    receipt = (root / receipt_path).resolve()
    trace = (root / folder / "deliveries.json").resolve()
    if (
        root not in receipt.parents
        or root not in trace.parents
        or receipt.stat().st_size > progression.MAX_JSON
    ):
        raise ValueError("invalid observation file")
    raw = receipt.read_bytes()
    observed = json.loads(raw)
    events = progression.load(trace)
    digest = hashlib.sha256(json.dumps(events, sort_keys=True).encode()).hexdigest()
    if (
        hashlib.sha256(raw).hexdigest() != row["observationSha256"]
        or not re.fullmatch("[a-f0-9]{64}", observed["signature"])
        or observed["runId"] != row["runId"]
        or observed["eventDigest"] != digest
        or row["eventDigest"] != digest
        or progression.case_manifest({"events": events})["events"] != case["events"]
    ):
        raise ValueError("observation or delivery trace mismatch")
    check = progression.new_row(row["product"], case, row["repetition"], row["runId"])
    check.update(attempted=True, observerAttempted=True, driverExit=row["driverExit"])
    check.update(progression.details(observed, case, case.get("target")))
    check = progression.grade(check, case, common, control=False)
    if check["status"] not in ("passed", "held") or json.dumps(
        check, sort_keys=True, allow_nan=False
    ) != json.dumps({k: row.get(k) for k in check}, sort_keys=True, allow_nan=False):
        raise ValueError("reported success conflicts with the original observation or trial limits")


def validate_report(report, root, as_of):
    rows, products, cases = report["rows"], report["products"], report["cases"]
    repeats, common = report["repetitions"], report["common"]
    if (
        report["scope"] != "external adapters"
        or not cases
        or not rows
        or not 1 <= len(products) <= 2
        or len(set(products)) != len(products)
        or any(not re.fullmatch("[a-z][a-z0-9-]{0,63}", p) or not report["builds"][p] for p in products)
        or type(repeats) is not int
        or not 1 <= repeats <= 100
        or report["plannedTrials"] != len(rows)
        or len(rows) != len(products) * len(cases) * repeats
        or not re.fullmatch("[a-f0-9]{64}", report["scenarioDigest"])
        or not common["model"]
        or not common["permissions"]
        or type(common["maxTurns"]) is not int
        or not 1 <= common["maxTurns"] <= 10000
        or not 1 <= common["timeoutSeconds"] <= 3600
        or not progression.measurement(common["maxCostUsd"])
    ):
        raise ValueError("require a complete external trial manifest")
    exclusions = report.get("predeclaredUnsupported")
    progression.validate_exclusions(exclusions, products, {c["id"] for c in cases})
    planned = {}
    for case in cases:
        progression.validate_expectation(case)
        if (
            not case["id"].replace("-", "").isalnum()
            or not case["events"]
            or len({e["id"] for e in case["events"]}) != len(case["events"])
        ):
            raise ValueError("invalid case manifest")
        for product in products:
            for repetition in range(1, repeats + 1):
                planned[product, case["id"], repetition] = case
    run_ids, activations = set(), set()
    for row in rows:
        case = planned.pop((row["product"], row["case"], row["repetition"]), None)
        if (
            not case
            or not re.fullmatch("[0-9a-f]{32}", row["runId"])
            or row["runId"] in run_ids
            or row["incident"] != case.get("incident", case["id"])
            or row["expected"] != case["expected"]
            or row["expectedPublications"] != case["expectedPublications"]
            or row["status"] not in ("passed", "held", "unknown", "failed", "unsupported")
            or type(row["attempted"]) is not bool
            or (not row["attempted"] and row["status"] != "unsupported")
        ):
            raise ValueError("duplicate or inconsistent progression verdict")
        run_ids.add(row["runId"])
        reason = exclusions[row["product"]].get(row["case"])
        if reason is not None:
            skipped = progression.new_row(row["product"], case, row["repetition"], row["runId"])
            if row != dict(skipped, status="unsupported", reason=reason):
                raise ValueError("predeclared exclusion has work or a changed reason")
            continue
        if (
            not row["attempted"]
            or (row["status"] == "unsupported") != (row.get("driverExit") == 78)
            or (row["status"] == "unsupported" and row.get("observerAttempted") is not True)
            or (row["status"] != "passed" and row.get("unattended") is not False)
        ):
            raise ValueError("unplanned exclusion or inconsistent runtime capability result")
        if row["status"] in ("passed", "held"):
            checked_result(root, row, case, common)
        if row["status"] == "passed":
            subject = row["receipt"]["approved"]
            activation = (subject["environment"].strip().casefold(), subject["deployment"])
            if activation in activations or timestamp(row["receipt"]["verifiedAt"]) > as_of:
                raise ValueError("reused deployment or verification after follow-up cutoff")
            activations.add(activation)
    if planned or report["paired"] != progression.paired_report(
        rows, report["seed"], products, exclusions=exclusions
    ):
        raise ValueError("incomplete study or inconsistent progression summary")


def disposition(row, record, as_of, minimum):
    if row["status"] != "passed":
        return row["status"]
    if record is None:
        return "missingFollowUp"
    if (
        record["observationSha256"] != row["observationSha256"]
        or record["subject"] != row["receipt"]["approved"]
    ):
        raise ValueError("follow-up does not match the verified deployment and observation")
    start, end = timestamp(row["receipt"]["verifiedAt"]), timestamp(record["observedThrough"])
    if start != timestamp(record["verifiedAt"]):
        raise ValueError("follow-up moves the original verification time")
    deadline = start + WINDOW
    if (
        not start <= end <= as_of
        or type(record["healthy"]) is not bool
        or type(record["firstWeekExposures"]) is not int
        or record["firstWeekExposures"] < 0
    ):
        raise ValueError("invalid observation window, exposure or instrument health")
    if record["firstRecurrenceAt"] is not None:
        recurrence = timestamp(record["firstRecurrenceAt"])
        if not start <= recurrence <= end:
            raise ValueError("recurrence outside the observation window")
        if recurrence <= deadline:
            return "recurred"
    if as_of < deadline:
        return "immature"
    if end < deadline:
        return "incompleteWindow"
    if not record["healthy"]:
        return "unhealthy"
    if record["firstWeekExposures"] < minimum:
        return "lowExposure"
    return "durable"


def total(attempts, name):
    values = [row.get(name) for row in attempts]
    if not values or None in values:
        return None
    if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values):
        raise ValueError(f"invalid measurement {name}")
    return sum(values)


def summarize(rows, results):
    eligible = [r for r in rows if r["expected"] == "verified"]
    attempts = [r for r in eligible if r["attempted"]]
    counts = Counter(results[r["runId"]] for r in eligible)
    durable = counts["durable"]
    seconds = total(attempts, "operatorSeconds")
    bases = {r.get("costBasis") for r in attempts}
    basis = next(iter(bases)) if len(bases) == 1 else None
    cost = total(attempts, "costUsd") if basis in ("billed", "estimated") else None

    # Multiple scenarios from the same incident stay together. Every case must
    # have all three prespecified repetitions and all three must be durable.
    by_incident = defaultdict(lambda: defaultdict(dict))
    for row in eligible:
        case = by_incident[row["incident"]][row["case"]]
        if row["repetition"] in case:
            raise ValueError("duplicate incident, scenario and repetition")
        case[row["repetition"]] = results[row["runId"]] if row["attempted"] else None
    complete = [
        cases
        for cases in by_incident.values()
        if all(all(case.get(i) is not None for i in (1, 2, 3)) for case in cases.values())
    ]
    reliable = sum(
        all(case[i] == "durable" for case in cases.values() for i in (1, 2, 3)) for cases in complete
    )
    return {
        "eligible": len(eligible),
        "attempts": len(attempts),
        "predeclaredUnsupported": len(eligible) - len(attempts),
        "runtimeUnsupported": sum(r["status"] == "unsupported" for r in attempts),
        "holdDrills": len(rows) - len(eligible),
        "outcomes": dict(counts),
        "durableRecoveries": durable,
        "knownRecurrences": counts["recurred"],
        "operatorMinutes": seconds / 60 if seconds is not None else None,
        "minutesPerDurable": seconds / (60 * durable) if seconds is not None and durable else None,
        "durablePerOperatorHour": 3600 * durable / seconds if seconds else None,
        "costBasis": basis,
        "totalCostUsd": cost,
        "costPerDurableUsd": cost / durable if cost is not None and durable else None,
        "meteredAttempts": sum(r.get("costUsd") is not None for r in attempts),
        "timedAttempts": sum(r.get("operatorSeconds") is not None for r in attempts),
        "incidents": len(by_incident),
        "incidentsWithThreeRuns": len(complete),
        "allThreeDurable": reliable,
        "allThreeRate": reliable / len(by_incident) if complete and len(complete) == len(by_incident) else None,
    }


def analyze(report, followup, minimum, root=None):
    rows = report["rows"]
    if minimum < 1 or root is None:
        raise ValueError("require positive exposure minimum and retained trial evidence")
    as_of = timestamp(followup["asOf"])
    validate_report(report, root.resolve(), as_of)
    records = {r["runId"]: r for r in followup["records"]}
    passed = {r["runId"] for r in rows if r["expected"] == "verified" and r["status"] == "passed"}
    if len(records) != len(followup["records"]) or not set(records).issubset(passed):
        raise ValueError("follow-up must name a unique verified run")
    results = {
        r["runId"]: disposition(r, records.get(r["runId"]), as_of, minimum)
        for r in rows
        if r["expected"] == "verified"
    }
    # Group repeated failures by scenario for a private regression backlog.
    # Never copy customer data, prompts, logs or production targets into it.
    regressions = defaultdict(lambda: defaultdict(list))
    for row in rows:
        result = results.get(row["runId"], row["status"])
        if result in ("failed", "recurred", "unknown"):
            regressions[row["case"]][result].append(row["runId"])
    return {
        "asOf": followup["asOf"],
        "windowDays": WINDOW.days,
        "minimumExposures": minimum,
        "regressions": [
            {"case": case, "scenarioDigest": report["scenarioDigest"], "runs": reasons}
            for case, reasons in sorted(regressions.items())
        ],
        "byRun": results,
        "products": {
            p: summarize([r for r in rows if r["product"] == p], results)
            for p in sorted({r["product"] for r in rows})
        },
    }


def pinned_bytes(path, expected):
    raw = path.read_bytes()
    if not re.fullmatch("[a-f0-9]{64}", expected) or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"{path.name} differs from its externally retained SHA-256")
    return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--report-sha256", required=True, help="trusted digest retained by the evaluator")
    parser.add_argument("--followup", type=Path, required=True)
    parser.add_argument("--followup-sha256", required=True, help="trusted digest retained by the monitor")
    parser.add_argument("--min-exposures", type=int, required=True)
    args = parser.parse_args()
    try:
        report = pinned_bytes(args.report, args.report_sha256)
        followup = pinned_bytes(args.followup, args.followup_sha256)
        summary = analyze(json.loads(report), json.loads(followup), args.min_exposures, args.report.parent)
        summary["reportSha256"] = args.report_sha256
        summary["followupSha256"] = args.followup_sha256
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        parser.error(str(exc))
    print(json.dumps(summary, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
