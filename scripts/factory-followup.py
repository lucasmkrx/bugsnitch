#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Append independently pinned observation batches and export a seven-day monitor record."""

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat

SPEC = importlib.util.spec_from_file_location("pilot", Path(__file__).with_name("factory-pilot.py"))
pilot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pilot)
p = pilot.progression
stamp = pilot.timestamp
EMPTY = "empty"
MAX_BATCH = 8 << 20


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fields(value, names):
    require(isinstance(value, dict) and set(value) == set(names.split()), "unexpected or missing fields")


def save(path, document):
    raw = canonical(document) + b"\n"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    print(f"{digest(raw)}  {path}")


def report_at(path, pin, as_of):
    require(as_of <= datetime.now(timezone.utc), "future observation cutoff")
    report = json.loads(pilot.pinned_bytes(path, pin))
    pilot.validate_report(report, path.parent.resolve(), as_of)
    return report


class Collector:
    def __init__(self, report, report_pin, as_of):
        self.report_pin = report_pin
        self.rows = {r["runId"]: r for r in report["rows"] if r["attempted"]}
        self.as_of = as_of
        self.windows = {}
        self.usage = {}
        self.sources = set()
        self.batches = set()
        self.operators = {}
        self.count = 0
        self.head = EMPTY

    def ingest(self, batch, pin):
        fields(batch, "source records")
        source = batch["source"]
        require(pin not in self.batches and re.fullmatch("[a-f0-9]{64}", pin), "invalid or reused batch")
        require(source in ("monitor", "operator", "billing"), "unknown batch source")
        require(isinstance(batch["records"], list) and batch["records"], "empty batch")
        self.batches.add(pin)
        for item in batch["records"]:
            run_id = item["runId"]
            row = self.rows[run_id]
            if source == "monitor":
                self.observe(row, item)
            else:
                self.measure(row, item, source)

    def observe(self, row, item):
        fields(item, "runId observationSha256 subject start end exposures healthy firstRecurrenceAt")
        require(
            row["status"] == "passed"
            and item["observationSha256"] == row["observationSha256"]
            and canonical(item["subject"]) == canonical(row["receipt"]["approved"]),
            "window does not match a verified activation",
        )
        verified = row["receipt"]["verifiedAt"]
        start, end = stamp(item["start"]), stamp(item["end"])
        current = self.windows.setdefault(
            row["runId"],
            {
                "runId": row["runId"],
                "observationSha256": row["observationSha256"],
                "subject": item["subject"],
                "verifiedAt": verified,
                "observedThrough": verified,
                "healthy": True,
                "firstWeekExposures": 0,
                "firstRecurrenceAt": None,
                "gapSeconds": 0,
                "windows": 0,
            },
        )
        prior = stamp(current["observedThrough"])
        require(
            prior <= start < end <= min(self.as_of, stamp(verified) + pilot.WINDOW),
            "window overlaps, is out of order or exceeds the seven-day cutoff",
        )
        require(
            type(item["exposures"]) is int and item["exposures"] >= 0 and type(item["healthy"]) is bool,
            "invalid window measurements",
        )
        recurrence = item["firstRecurrenceAt"]
        if recurrence is not None:
            require(start <= stamp(recurrence) <= end, "recurrence outside its window")
            if current["firstRecurrenceAt"] is None:
                current["firstRecurrenceAt"] = recurrence
        current["windows"] += 1
        current["gapSeconds"] += (start - prior).total_seconds()
        current["firstWeekExposures"] += item["exposures"]
        current["observedThrough"] = item["end"]
        current["healthy"] &= item["healthy"] and start == prior

    def measure(self, row, item, source):
        # Never substitute a guessed rate or the worker's elapsed time. Match
        # independent usage records to the evaluator's original measurements.
        usage = self.usage.setdefault(row["runId"], {})
        ref = item["sourceSha256"]
        require(
            re.fullmatch("[a-f0-9]{64}", ref) and ref not in self.sources and source not in usage,
            "duplicate or invalid meter record",
        )
        self.sources.add(ref)
        if source == "billing":
            fields(item, "runId sourceSha256 costUsd costBasis model modelTurns permissions")
            require(
                p.measurement(item["costUsd"])
                and item["costBasis"] in ("estimated", "billed")
                and type(item["modelTurns"]) is int
                and item["modelTurns"] >= 0
                and all(item[k] == row.get(k) for k in ("costUsd", "costBasis", "modelTurns")),
                "billing conflicts with evaluator measurements",
            )
            usage[source] = {k: v for k, v in item.items() if k != "runId"}
        else:
            fields(item, "runId sourceSha256 operatorHash intervals")
            require(re.fullmatch("[a-f0-9]{64}", item["operatorHash"]), "invalid pseudonymous operator ID")
            spans = self.operators.setdefault(item["operatorHash"], [])
            cutoff = stamp(row["receipt"]["verifiedAt"]) if row["status"] == "passed" else self.as_of
            total, last = 0, None
            require(isinstance(item["intervals"], list), "expected active operator intervals")
            for first, second in item["intervals"]:
                start, end = stamp(first), stamp(second)
                require(
                    (last is None or last <= start)
                    and start < end <= cutoff
                    and not any(left < end and start < right for left, right in spans),
                    "invalid operator interval or double counted time",
                )
                total += (end - start).total_seconds()
                last = end
                spans.append((start, end))
            require(
                (total > 0 or row.get("requiredApprovals") == row.get("avoidableInterventions") == 0)
                and p.measurement(row.get("operatorSeconds"))
                and abs(row["operatorSeconds"] - total) < 0.000001,
                "active operator time conflicts with evaluator measurements",
            )
            usage[source] = {
                "sourceSha256": ref,
                "operatorSeconds": total,
                "startedAt": item["intervals"][0][0] if item["intervals"] else None,
            }

    def export(self):
        return {
            "reportSha256": self.report_pin,
            "asOf": self.as_of.isoformat(),
            "ledgerHead": self.head,
            "batchCount": self.count,
            "metering": self.usage,
            "records": [self.windows[key] for key in sorted(self.windows)],
        }


def ledger(path, head, state, batch=None):
    """Commit a single batch under a POSIX lock. A partial write fails closed."""
    creating = head == EMPTY
    require(not creating or batch is not None, "an export needs an independently retained ledger head")
    flags = (os.O_RDWR | os.O_APPEND) if batch else os.O_RDONLY
    if batch:
        raw, pin = batch
        require(len(raw) <= MAX_BATCH and digest(raw) == pin, "invalid input batch")
        item = json.loads(raw)
    if creating:
        # Do not strand an empty ledger if the very first batch is invalid.
        state.ingest(item, pin)
        flags |= os.O_CREAT | os.O_EXCL
    with os.fdopen(
        os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "r+b" if batch else "rb"
    ) as stream:
        meta = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and not meta.st_mode & 0o077,
            "use a private regular ledger",
        )
        fcntl.flock(stream, fcntl.LOCK_EX if batch else fcntl.LOCK_SH)
        for line in stream:
            entry = json.loads(line)
            fields(entry, "sequence previous reportSha256 batchSha256 batch")
            require(
                line == canonical(entry) + b"\n"
                and entry["sequence"] == state.count + 1
                and entry["previous"] == state.head
                and entry["reportSha256"] == state.report_pin,
                "broken or incomplete ledger chain",
            )
            state.ingest(entry["batch"], entry["batchSha256"])
            state.count += 1
            state.head = digest(line)
        require(state.head == head, "ledger differs from retained head")
        if batch:
            if not creating:
                state.ingest(item, pin)
            line = (
                canonical(
                    {
                        "sequence": state.count + 1,
                        "previous": head,
                        "reportSha256": state.report_pin,
                        "batchSha256": pin,
                        "batch": item,
                    }
                )
                + b"\n"
            )
            require(stream.write(line) == len(line), "partial ledger write")
            stream.flush()
            os.fsync(stream.fileno())
            state.count += 1
            state.head = digest(line)
    return state.export()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("append", "export"))
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--report-sha256", required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--head", required=True, help="retained ledger SHA-256, or 'empty' on first append")
    parser.add_argument("--batch", type=Path)
    parser.add_argument("--batch-sha256")
    parser.add_argument("--as-of")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        append = args.action == "append"
        if append:
            require(
                args.batch and args.batch_sha256 and not args.output and not args.as_of,
                "append requires only --batch and --batch-sha256 in addition to the shared inputs",
            )
        else:
            require(
                args.output and args.as_of and not args.batch and not args.batch_sha256,
                "export requires --as-of and --output in addition to the shared inputs",
            )
        at = datetime.now(timezone.utc) if append else stamp(args.as_of)
        report = report_at(args.report, args.report_sha256, at)
        state = Collector(report, args.report_sha256, at)
        if append:
            raw = pilot.pinned_bytes(args.batch, args.batch_sha256)
            ledger(args.ledger, args.head, state, (raw, args.batch_sha256))
            print("Retain this new ledger head separately", state.head)
        else:
            save(args.output, ledger(args.ledger, args.head, state))
    except p.ERRORS as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
