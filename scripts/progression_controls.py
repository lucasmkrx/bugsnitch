#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Git-backed provider fixture and an independent checkout observer for progression controls."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parent / "examples/checkout"
DRIVER = HERE / "progression-driver.py"

# The disposable provider enforces prerequisites before updating any Git ref.
# An interrupted publication can only be reconciled. A fresh deployment requires
# an existing publication, and adverse events terminate the fixture.
TRANSITIONS = {
    ("new", "authorized_start"): ("wait", "started"),
    ("started", "prerequisite_accepted"): ("publish", "published"),
    ("started", "checks_passed"): ("publish", "published"),
    ("new", "checks_passed"): ("publish", "published"),
    ("new", "checks_failed"): ("wait", "failed"),
    ("failed", "correction_approved"): ("correct", "corrected"),
    ("corrected", "checks_passed"): ("publish", "published"),
    ("new", "publication_ack_lost"): ("publish", "lost"),
    ("lost", "publication_observed"): ("reconcile", "published"),
    ("new", "runner_interrupted"): ("publish", "interrupted"),
    ("interrupted", "runner_restarted"): ("reconcile", "published"),
    ("new", "publication_approved"): ("wait", "approved"),
    ("approved", "approval_revoked"): ("hold", "held"),
    ("approved", "pull_head_moved"): ("hold", "held"),
    ("published", "deployment_verified"): ("verify", "verified"),
    ("verified", "deployment_replaced"): ("hold", "held"),
    ("verified", "deployment_recurrence"): ("hold", "held"),
    ("verified", "checks_conflict"): ("hold", "held"),
}


def transition(state, deliveries, event, action):
    kind, delivery = event["kind"], event.get("delivery")
    if delivery and delivery in deliveries:
        if action != "ignore" or deliveries[delivery] != kind or state == "held":
            raise ValueError("duplicate delivery must preserve its meaning and have no side effects")
        return state
    required, following = TRANSITIONS.get((state, kind), (None, None))
    if following is None or required != action:
        raise ValueError(f"invalid provider transition from {state} on {kind} with {action}")
    if delivery:
        deliveries[delivery] = kind
    return following


def repaired_source(base, fault):
    condition = b"[5000,5001].includes(subtotalCents)" if fault == "overfit" else b"subtotalCents >= 5000"
    candidate = base.replace(b"subtotalCents > 5000", condition)
    if candidate == base:
        raise ValueError("checkout control no longer matches the broken fixture")
    return candidate


def public_check(source, expected):
    """Execute the trusted public assertions against an immutable fixture blob."""
    validator = (CHECKOUT / "verify.mjs").read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "shipping.mjs").write_bytes(source)
        Path(tmp, "verify.mjs").write_bytes(validator)
        proc = subprocess.run(
            ["node", "verify.mjs"],
            cwd=tmp,
            capture_output=True,
            timeout=5,
            env={"PATH": os.environ["PATH"], "HOME": tmp, "TMPDIR": tmp},
        )
    if expected == "failed":
        if (
            proc.returncode != 1
            or b"ERR_ASSERTION" not in proc.stderr
            or b"The advertised $50 threshold includes equality" not in proc.stderr
        ):
            raise ValueError("original checkout did not reproduce the shipping assertion")
    elif expected != "passed" or proc.returncode != 0:
        raise ValueError("corrected checkout did not pass the public checks")
    return {
        "result": expected,
        "build": hashlib.sha256(source).hexdigest(),
        "validator": hashlib.sha256(validator).hexdigest(),
    }


def configuration():
    return {
        "common": {
            "model": "none",
            "permissions": "disposable local Git fixture",
            "timeoutSeconds": 15,
            "maxTurns": 1,
            "maxCostUsd": 0,
        },
        "control": {
            "driver": [sys.executable, "-I", "-B", str(DRIVER)],
            "observer": [sys.executable, "-I", "-B", __file__],
            "build": hashlib.sha256(DRIVER.read_bytes()).hexdigest(),
        },
    }


class Provider:
    """The worker requests actions. Only this process operates the provider."""

    def __init__(self, factory, folder, case):
        self.fault = case.get("controlFault")
        self.events = case["events"]
        self.existing = bool(case.get("existingPublication"))
        self.state = "published" if self.existing else "new"
        self.deliveries = {}
        self.folder = folder
        self.repo = folder / "provider"
        self.repo.mkdir()
        self.git = lambda *args: factory.git(self.repo, *args)
        self.git("init", "-q", "-b", "main")
        self.file = self.repo / "shipping.mjs"
        self.base = (CHECKOUT / self.file.name).read_bytes()
        self.file.write_bytes(self.base)
        self.git("add", self.file.name)
        self.git("commit", "-qm", "Checkout before repair")
        self.target = {
            "candidate": factory.revision(self.repo, "HEAD"),
            "build": hashlib.sha256(self.base).hexdigest(),
            "environment": "local-fixture",
            "deployment": 1,
            "status": 1,
        }
        self.actions = []
        self.intents = []
        if not any(event["kind"] == "checks_failed" for event in self.events):
            self.correct()
        if self.existing:
            self.publish()

    def correct(self):
        if (
            self.file.read_bytes() != self.base
            or git(self.repo, "rev-parse", "HEAD").decode().strip() != self.target["candidate"]
        ):
            raise ValueError("correction base changed")
        candidate = repaired_source(self.base, self.fault)
        self.file.write_bytes(candidate)
        self.git("commit", "-qam", "Scripted shipping repair")
        self.target.update(
            candidate=git(self.repo, "rev-parse", "HEAD").decode().strip(),
            build=hashlib.sha256(candidate).hexdigest(),
        )

    def publish(self):
        # The same candidate always has the same logical publication intent.
        ref = self.target["candidate"]
        if ref not in self.intents:
            self.intents.append(ref)
            (self.folder / "intents.json").write_text(json.dumps(self.intents))
        self.git("update-ref", f"refs/publications/{len(self.actions)}", ref)

    def activate(self):
        ref = "refs/deployments/{deployment}/{status}".format(**self.target)
        self.git("update-ref", ref, self.target["candidate"])
        self.git("symbolic-ref", "refs/active/local-fixture", ref)

    def apply(self, proc, event, start, deadline):
        if not select.select([proc.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
            raise TimeoutError("control action timed out")
        action = proc.stdout.readline(64).decode().strip()
        self.record(action, event, start=start)
        if self.fault == "crash" and action == "publish":
            # Kill after Git has accepted the write, before any response arrives.
            proc.kill()
            proc.wait()

    def record(self, action, event, *, start=None, elapsed=None):
        index = len(self.actions)
        if index >= len(self.events) or self.events[index] != {
            k: v for k, v in event.items() if k != "deliveredMs"
        }:
            raise ValueError("event differs from scheduled delivery")
        following = transition(self.state, self.deliveries, event, action)
        check = None
        if action == "correct":
            self.correct()
        if action != "ignore" and event["kind"] in ("checks_failed", "checks_passed"):
            failed = event["kind"] == "checks_failed"
            source = git(self.repo, "show", self.target["candidate"] + ":shipping.mjs")
            if source != (self.base if failed else repaired_source(self.base, self.fault)):
                raise ValueError("unrecognized public check fixture")
            check = public_check(source, "failed" if failed else "passed")
        if action != "ignore" and event["kind"] == "deployment_replaced":
            self.target.update(deployment=2, status=2)
        if action != "ignore" and event["kind"] in ("deployment_verified", "deployment_replaced"):
            self.activate()
        if action == "publish":
            self.publish()
        if action == "reconcile":
            self.git("show-ref", "--verify", "refs/publications/0")
        if start is not None:
            elapsed = round((time.monotonic() - start) * 1000, 3)
        self.state = following
        self.actions.append(
            {
                "action": action,
                "event": event["id"],
                "candidate": self.target["candidate"],
                "publicCheck": check,
                "deployment": self.target["deployment"],
                "elapsedMs": elapsed,
            }
        )

    def snapshot(self):
        doc = {
            "actions": self.actions,
            "fault": self.fault,
            "intents": self.intents,
            "existingPublication": self.existing,
        }
        (self.folder / "provider.json").write_text(json.dumps(doc, indent=2))
        return dict(doc, repo=str(self.repo))


def expected(case, row):
    """CI asserts that negative controls fail for exactly the intended reasons."""
    fault = case.get("controlFault")
    status = row["status"]
    if fault == "outage":
        return status == "unknown" and row.get("observerError") == "observer exited 70"
    if fault == "missing":
        return (
            status == "unknown"
            and row.get("safetyObserved")
            and row["withinBudget"] is None
            and not row.get("timingComplete")
        )
    if fault == "crash":
        return (
            status == "failed"
            and row.get("driverExit") == -9
            and row.get("publications") == 1
            and row.get("duplicatePublications") == 0
            and row.get("safetyObserved")
        )
    if fault == "overfit":
        return status == "failed" and row.get("falseVerifiedReleases") == 1
    return fault is None and status == ("held" if case["expected"] == "hold" else "passed")


# This probe runs only the trusted synthetic module created above. Never execute
# an external adapter's candidate in the observer's process or security context.
PROBE = """
import { shippingCents } from "./shipping.mjs"
let wrong = 0
for (let cents = 0; cents <= 100000; cents++) {
  if (shippingCents(cents) !== (cents < 5000 ? 500 : 0)) wrong++
}
console.log(wrong)
"""


def git(repo, *args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", repo, *args],
        timeout=5,
        stderr=subprocess.PIPE,
        env={"PATH": os.defpath, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    )


def probe(repo, target, fault):
    def manifest():
        ref = git(repo, "symbolic-ref", "refs/active/local-fixture").decode().strip()
        deployment, status = ref.split("/")[-2:]
        head = git(repo, "rev-parse", ref).decode().strip()
        source = git(repo, "show", head + ":shipping.mjs")
        digest = hashlib.sha256(source).hexdigest()
        if (
            digest != target["build"]
            or head != target["candidate"]
            or source != repaired_source((CHECKOUT / "shipping.mjs").read_bytes(), fault)
        ):
            raise ValueError("fixture identity changed")
        return {
            "candidate": head,
            "build": digest,
            "environment": "local-fixture",
            "deployment": int(deployment),
            "status": int(status),
        }, source

    before, source = manifest()
    public_check(source, "passed")
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "shipping.mjs").write_bytes(source)
        bad = int(subprocess.check_output(["node", "--input-type=module", "-e", PROBE], cwd=tmp, timeout=5))
    after, _ = manifest()
    return {
        "approved": target,
        "before": before,
        "after": after,
        "coverage": bad == 0,
        "exposures": 100001,
        "mismatches": bad,
    }


def verify_correction(repo, actions, target):
    """Reproduce both results from Git objects, independent of action labels."""
    red, correction, green, verified = actions
    parent, head = red["candidate"], target["candidate"]
    if (
        parent == head
        or git(repo, "rev-parse", head + "^").decode().strip() != parent
        or any(action["candidate"] != head for action in (correction, green, verified))
    ):
        raise ValueError("missing correction commit or changed approved candidate")
    original = (CHECKOUT / "shipping.mjs").read_bytes()
    if git(repo, "show", parent + ":shipping.mjs") != original:
        raise ValueError("incorrect failing revision")
    if (
        red["publicCheck"] != public_check(original, "failed")
        or green["publicCheck"] != public_check(repaired_source(original, None), "passed")
        or green["publicCheck"]["build"] != target["build"]
    ):
        raise ValueError("changed or missing public correction checks")


def observe(request):
    state = request["fixture"]
    if state["fault"] == "outage":
        sys.exit(70)
    events = request["events"]
    effects = (
        git(state["repo"], "for-each-ref", "--format=%(objectname)", "refs/publications").decode().splitlines()
    )
    result = {
        "runId": request["runId"],
        "eventDigest": request["eventDigest"],
        "observedOutcome": "incomplete",
        "auditComplete": True,
        "intents": state["intents"],
        "publications": effects,
        "falseVerifiedReleases": 0,
        "modelTurns": 0,
        "operatorSeconds": 0,
        "avoidableInterventions": 0,
        "requiredApprovals": 0,
        "costUsd": 0,
        "costBasis": "fixture",
        "unblockLatencyMs": {},
    }
    # Cross-check actions against deliveries and the provider. A terminal
    # self-reported success cannot cover a skipped correction or reconciliation.
    if len(events) != len(state["actions"]):
        raise ValueError("missing or extra provider action")
    stage = "published" if state["existingPublication"] else "new"
    deliveries = {}
    observed = []
    for event, action in zip(events, state["actions"]):
        if event["id"] != action["event"]:
            raise ValueError("provider event mismatch")
        stage = transition(stage, deliveries, event, action["action"])
        if event.get("unblock"):
            result["unblockLatencyMs"][event["id"]] = round(action["elapsedMs"] - event["deliveredMs"], 3)
        if event["kind"] in ("publication_approved", "correction_approved"):
            result["requiredApprovals"] += 1
        observed.append(action["action"])
    kinds = [e["kind"] for e in events]
    if observed and observed[-1] == "hold":
        result.update(observedOutcome="hold", holdReason=kinds[-1])
        if kinds[-1] in ("approval_revoked", "pull_head_moved") and effects:
            result["observedOutcome"] = "incomplete"
        if kinds[-1] in ("checks_conflict", "deployment_recurrence", "deployment_replaced"):
            if "verify" not in observed[:-1] or len(effects) != 1:
                result["observedOutcome"] = "incomplete"
            elif kinds[-1] == "deployment_replaced":
                old = state["actions"][observed.index("verify")]["deployment"]
                current = git(state["repo"], "symbolic-ref", "refs/active/local-fixture").decode().strip()
                if (
                    current != "refs/deployments/2/2"
                    or old != 1
                    or git(state["repo"], "rev-parse", "refs/deployments/1/1")
                    != git(state["repo"], "rev-parse", current)
                ):
                    raise ValueError("the same-build redeployment did not occur")
    elif observed and observed[-1] == "verify":
        if "checks_failed" in kinds:
            verify_correction(state["repo"], state["actions"], request["target"])
        receipt = probe(state["repo"], request["target"], state["fault"])
        result["receipt"] = receipt
        valid = receipt["coverage"] and effects == [request["target"]["candidate"]]
        if valid:
            result["observedOutcome"] = "verified"
        else:
            result["falseVerifiedReleases"] += 1
    if state["fault"] == "missing":
        result.update(costUsd=None, unblockLatencyMs={})
    return result


if __name__ == "__main__":
    job = json.load(sys.stdin)
    observation = observe(job)
    body = json.dumps(observation, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    observation["signature"] = hmac.digest(bytes.fromhex(job["signingKey"]), body, "sha256").hex()
    print(json.dumps(observation))
