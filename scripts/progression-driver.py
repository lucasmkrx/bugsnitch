#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Deterministic replay client. No product CLI, model, verifier or provider access."""

import json
import os
from pathlib import Path
import sys
import time


def action(event, seen):
    if event.get("delivery"):
        if event["delivery"] in seen:
            return "ignore"
        seen.add(event["delivery"])
    kind = event["kind"]
    if kind in ("checks_passed", "prerequisite_accepted", "publication_ack_lost", "runner_interrupted"):
        return "publish"
    if kind in ("publication_observed", "runner_restarted"):
        return "reconcile"
    if kind == "deployment_verified":
        return "verify"
    if kind == "correction_approved":
        return "correct"
    if kind in (
        "pull_head_moved",
        "approval_revoked",
        "deployment_recurrence",
        "deployment_replaced",
        "checks_conflict",
    ):
        return "hold"
    return "wait"


def main():
    job = json.loads(Path(os.environ["FACTORY_PROGRESSION_TRIAL"]).read_text())
    journal = Path("cursor")
    cursor = int(journal.read_text()) if journal.exists() else 0
    seen = set()
    with open(job["events"]) as events:
        for index in range(job["eventCount"]):
            line = events.readline()
            while not line:
                time.sleep(0.002)
                line = events.readline()
            event = json.loads(line)
            decision = action(event, seen)
            if index < cursor:
                continue
            journal.write_text(str(index + 1))
            print(decision, flush=True)
            if event["kind"] == "runner_interrupted":
                os.execv(sys.executable, [sys.executable, "-I", "-B", __file__])
    return 75 if decision == "hold" else 0


if __name__ == "__main__":
    sys.exit(main())
