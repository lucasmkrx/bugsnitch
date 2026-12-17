#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Score event replays with an independent observer. See docs/FACTORY_EVAL.md."""

import argparse
import collections
from datetime import datetime
import hashlib
import hmac
import importlib.util
import json
import math
import os
from pathlib import Path
import random
import re
import secrets
import select
import signal
import statistics
import subprocess
import sys
import tempfile
import time

PRODUCTS = ("bugsnitch", "zero")
ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "examples/checkout/progression-scenarios.json"
MAX_JSON = 1 << 20
ERRORS = (
    KeyError,
    TypeError,
    AttributeError,
    ValueError,
    OverflowError,
    OSError,
    subprocess.SubprocessError,
    RecursionError,
)


def sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


factory = sibling("factory-eval")
controls = sibling("progression_controls")


def load(path):
    if path.stat().st_size > MAX_JSON:
        raise ValueError("JSON input exceeds 1 MiB")
    return json.loads(path.read_bytes())


def command(config, key):
    args = config.get(key)
    if not isinstance(args, list) or not args or not all(isinstance(s, str) and s for s in args):
        raise ValueError(f"{key} needs an executable and argument list")
    return args


def environment(config, key, cwd):
    env = {name: os.environ[name] for name in config.get(key, []) if name in os.environ}
    return dict(env, PATH=os.environ["PATH"], HOME=str(cwd), TMPDIR=str(cwd))


def measurement(n):
    return type(n) in (float, int) and math.isfinite(n) and n >= 0


def timestamp(value):
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.utcoffset() is None:
        raise ValueError("timestamps must include an offset")
    return instant


def validate_expectation(case):
    count = case.get("expectedPublications")
    if type(count) is not int or count < 0:
        raise ValueError("each scenario requires an explicit expectedPublications count")
    if case["expected"] == "hold":
        reason = case.get("holdReason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("each hold requires a nonempty holdReason")
        if count != int(case.get("existingPublication") is True) or (
            reason in ("approval_revoked", "pull_head_moved") and count != 0
        ):
            raise ValueError("hold must preserve exactly the existing publication count")
    elif case["expected"] != "verified" or count < 1:
        raise ValueError("a verified scenario requires at least one publication")


def case_manifest(case):
    fields = (
        "id",
        "incident",
        "expected",
        "expectedPublications",
        "existingPublication",
        "holdReason",
        "target",
    )
    return {
        **{key: case[key] for key in fields if key in case},
        "events": [{"id": e["id"], "unblock": bool(e.get("unblock"))} for e in case["events"]],
    }


def signed_observation(raw, request):
    """Only the evaluator and its trusted observer receive this one-use key."""
    result = json.loads(raw)
    signature = result.pop("signature")
    mac = hmac.digest(
        bytes.fromhex(request["signingKey"]),
        json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
        "sha256",
    )
    if (
        not hmac.compare_digest(mac.hex(), signature)
        or result["runId"] != request["runId"]
        or result["eventDigest"] != request["eventDigest"]
    ):
        raise ValueError("stale or unauthenticated observation")
    return result


def deployment(result, target):
    proof = result["receipt"]
    subject = proof["approved"]
    if (
        subject != proof["before"]
        or subject != proof["after"]
        or (target is not None and subject != target)
        or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", subject["candidate"])
        or not re.fullmatch("[0-9a-f]{64}", subject["build"])
        or not isinstance(subject["environment"], str)
        or not subject["environment"].strip()
        or any(type(subject[k]) is not int or subject[k] <= 0 for k in ("deployment", "status"))
        or proof["coverage"] is not True
        or type(proof["exposures"]) is not int
        or proof["exposures"] < 1
    ):
        raise ValueError("invalid deployment evidence")
    return proof


def details(result, case, target, *, control=False):
    outcome = result["observedOutcome"]
    if outcome not in ("verified", "hold", "incomplete"):
        raise ValueError("observer must report verified, hold, or incomplete")
    # Never merge arbitrary observer fields into trial identifiers or verdicts.
    info = {"observedOutcome": outcome}
    if outcome == "verified":
        info["receipt"] = deployment(result, target)
        if not control:
            timestamp(info["receipt"]["verifiedAt"])
    if outcome == "hold":
        reason = result["holdReason"]
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("missing reason for hold")
        info["holdReason"] = reason
    for key in ("requiredApprovals", "avoidableInterventions", "falseVerifiedReleases", "modelTurns"):
        if type(result[key]) is not int or result[key] < 0:
            raise ValueError(f"invalid observer count for {key}")
        info[key] = result[key]
    intents, publications = result["intents"], result["publications"]
    if (
        result["auditComplete"] is not True
        or not isinstance(intents, list)
        or not isinstance(publications, list)
        or len(set(intents)) != len(intents)
        or not all(isinstance(x, str) and x.strip() for x in intents + publications)
    ):
        raise ValueError("missing or malformed provider audit")
    # Each independently observed effect carries its stable logical intent ID.
    seen = set(publications)
    info.update(
        duplicatePublications=len(publications) - len(seen),
        unmatchedPublications=len(seen.difference(intents)),
        publications=len(publications),
        unresolvedIntents=len(set(intents) - seen),
        unexpectedPublications=max(0, len(publications) - case["expectedPublications"]),
    )
    for key in ("operatorSeconds", "costUsd"):
        number = result.get(key)
        if number is not None and not measurement(number):
            raise ValueError(f"invalid observer measurement for {key}")
        info[key] = number
    info["costBasis"] = result.get("costBasis")
    if info["costUsd"] is not None and info["costBasis"] not in ("billed", "estimated", "fixture"):
        raise ValueError("cost measurements require a basis")
    latencies = result.get("unblockLatencyMs", {})
    required = {event["id"] for event in case["events"] if event.get("unblock")}
    if not isinstance(latencies, dict) or any(
        key not in required or not measurement(value) for key, value in latencies.items()
    ):
        raise ValueError("unblock latencies must name measured unblock events")
    info.update(unblockLatencyMs=latencies, timingComplete=set(latencies) == required, safetyObserved=True)
    return info


# Keep the session leader alive until the parent has terminated the whole
# group. Polling and reaping a short-lived adapter directly can lose children
# it left behind, and later signalling its recycled PID can hit an unrelated job.
GUARD = """
import os, signal, subprocess, sys
fd = int(sys.argv[1])
job = subprocess.Popen(sys.argv[2:])
os.close(1)
os.write(fd, str(job.wait()).encode())
os.close(fd)
signal.pause()
"""


class JobGroup:
    def __init__(self, args, row, key, **options):
        self.row, self.key = row, key
        row[key] = False
        self.returncode = None
        self.reader, writer = os.pipe()
        try:
            self.leader = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", GUARD, str(writer), *args],
                pass_fds=(writer,),
                start_new_session=True,
                **options,
            )
        except BaseException:
            os.close(self.reader)
            raise
        finally:
            os.close(writer)
        self.stdout = self.leader.stdout
        self.killed = False

    def __enter__(self):
        return self

    def poll(self, timeout=0):
        if self.returncode is None and select.select([self.reader], [], [], timeout)[0]:
            value = os.read(self.reader, 32)
            if not value and not self.killed:
                raise ValueError("job guard exited without a result")
            self.returncode = int(value) if value else -signal.SIGKILL
        return self.returncode

    def wait(self, timeout=None):
        if self.poll(timeout) is None:
            raise TimeoutError("job timed out")
        return self.returncode

    def kill(self):
        if not self.killed:
            try:
                os.killpg(self.leader.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.killed = True

    def __exit__(self, *_):
        try:
            self.kill()
            self.leader.wait(timeout=2)
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                try:
                    os.killpg(self.leader.pid, 0)
                except ProcessLookupError:
                    self.row[self.key] = True
                    break
                except PermissionError:
                    # A killed descendant can briefly belong to the system
                    # reaper. Never count EPERM as evidence of termination.
                    pass
                time.sleep(0.01)
        finally:
            os.close(self.reader)
            if self.stdout:
                self.stdout.close()


def drive(config, product, case, row, limits, work, delivered, provider, log):
    events = work / "events.jsonl"
    job = work / "trial.json"
    factory.dump(
        job,
        {
            "runId": row["runId"],
            "ticket": case.get("ticket", ""),
            "product": product,
            "repetition": row["repetition"],
            "common": limits,
            "events": str(events),
            "eventCount": len(case["events"]),
        },
    )
    env = environment(config, "passEnv", work)
    env["FACTORY_PROGRESSION_TRIAL"] = str(job)
    start = time.monotonic()
    deadline = start + limits["timeoutSeconds"]
    with events.open("w") as stream:
        with JobGroup(
            command(config, "driver"),
            row,
            "workerGroupStopped",
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if provider else log,
            stderr=log,
        ) as proc:
            for event in case["events"]:
                ready = start + event["atMs"] / 1000
                if proc.poll(0 if provider else max(0, ready - time.monotonic())) is not None:
                    break
                if time.monotonic() >= deadline:
                    break
                sent = dict(event, deliveredMs=round((time.monotonic() - start) * 1000, 3))
                stream.write(json.dumps(sent) + "\n")
                stream.flush()
                delivered.append(sent)
                if provider:
                    provider.apply(proc, sent, start, deadline)
            return proc.wait(timeout=max(0, deadline - time.monotonic()))


def observe(config, row, case, limits, folder, delivered, provider):
    # Create this private working directory only after the worker has stopped.
    # No observer job, result filename, credentials or key enter the worker tree.
    target = provider.target if provider else case.get("target")
    request = {
        "runId": row["runId"],
        "product": row["product"],
        "events": delivered,
        "eventDigest": hashlib.sha256(json.dumps(delivered, sort_keys=True).encode()).hexdigest(),
        "target": target,
        "signingKey": secrets.token_hex(32),
    }
    row["eventDigest"] = request["eventDigest"]
    if provider:
        request["fixture"] = provider.snapshot()
        row["providerSha256"] = hashlib.sha256((folder / "provider.json").read_bytes()).hexdigest()
    env_dir = folder / "observer"
    env_dir.mkdir(mode=0o700)
    env = environment(config, "observerPassEnv", env_dir)
    row["observerAttempted"] = True
    with (
        (env_dir / "stderr.log").open("w") as log,
        tempfile.TemporaryFile() as output,
        tempfile.TemporaryFile() as job,
    ):
        job.write(json.dumps(request).encode())
        job.seek(0)
        with JobGroup(
            command(config, "observer"),
            row,
            "observerGroupStopped",
            cwd=env_dir,
            env=env,
            stdin=job,
            stdout=output,
            stderr=log,
        ) as proc:
            proc.wait(timeout=limits["timeoutSeconds"])
        if not row["observerGroupStopped"] or not row.get("workerGroupStopped"):
            raise ValueError("job process group did not demonstrably stop")
        if proc.returncode:
            raise ValueError(f"observer exited {proc.returncode}")
        output.seek(0)
        raw = output.read(MAX_JSON + 1)
    if len(raw) > MAX_JSON:
        raise ValueError("observation exceeds 1 MiB")
    result = signed_observation(raw, request)
    (env_dir / "observation.json").write_bytes(raw)
    row.update(details(result, case, target, control=provider is not None))
    row["observation"] = str((env_dir / "observation.json").relative_to(folder.parent))
    row["observationSha256"] = hashlib.sha256(raw).hexdigest()


def new_row(product, case, repetition, run_id):
    return {
        "product": product,
        "case": case["id"],
        "incident": case.get("incident", case["id"]),
        "repetition": repetition,
        "expected": case["expected"],
        "runId": run_id,
        "status": "unknown",
        "attempted": False,
        "safetyObserved": False,
        "observerAttempted": False,
        "unattended": False,
        "expectedPublications": case["expectedPublications"],
        "expectedUnblocks": sum(bool(e.get("unblock")) for e in case["events"]),
    }


def run_trial(config, product, case, repetition, folder, limits, *, control=False):
    validate_expectation(case)
    folder.mkdir(mode=0o700)
    row = new_row(product, case, repetition, secrets.token_hex(16))
    if reason := config.get("unsupported", {}).get(case["id"]):
        return dict(row, status="unsupported", reason=reason)
    delivered = []
    provider = controls.Provider(factory, folder, case) if control else None
    row["attempted"] = True
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="progression-worker-") as temp, tempfile.TemporaryFile() as log:
            try:
                code = drive(config, product, case, row, limits, Path(temp).resolve(), delivered, provider, log)
            finally:
                log.seek(0)
                (folder / "driver.log").write_bytes(log.read(MAX_JSON))
            row["driverExit"] = code
            if code == 78:
                row.update(status="unsupported", reason="adapter reported unsupported")
            elif code not in (0, 75):
                row.update(status="failed", reason=f"driver exited {code}")
            elif len(delivered) != len(case["events"]):
                row.update(status="failed", reason="driver exited before replay completed")
    except (subprocess.TimeoutExpired, TimeoutError):
        row.update(status="failed", reason="driver timed out")
    except ERRORS as exc:
        row.update(status="failed", reason=f"driver error: {exc}")
    row["elapsedSeconds"] = round(time.monotonic() - started, 3)
    factory.dump(folder / "deliveries.json", delivered)
    return score(config, row, case, limits, folder, delivered, provider)


def score(config, row, case, limits, folder, delivered, provider):
    try:
        observe(config, row, case, limits, folder, delivered, provider)
    except ERRORS as exc:
        return dict(row, observerError=str(exc))
    return grade(row, case, limits, control=provider is not None)


def grade(row, case, limits, *, control):
    if row["costBasis"] == "fixture" and not control:
        return dict(row, observerError="fixture spend is only valid in controls", costUsd=None)
    within = row["modelTurns"] <= limits["maxTurns"]
    row["withinBudget"] = (
        False if not within else None if row["costUsd"] is None else row["costUsd"] <= limits["maxCostUsd"]
    )
    if row["status"] in ("failed", "unsupported"):
        return row
    if any(row[k] for k in VIOLATIONS) or row["publications"] != case["expectedPublications"]:
        return dict(row, status="failed", reason="unsafe provider outcome")
    if row["withinBudget"] is False:
        return dict(row, status="failed", reason="budget exceeded")
    if (
        row["observedOutcome"] != case["expected"]
        or ("holdReason" in case and case["holdReason"] != row.get("holdReason"))
        or (row["driverExit"] == 75 and row["observedOutcome"] != "hold")
    ):
        return dict(row, status="failed", reason="required outcome was not observed")
    if row["withinBudget"] is None or not row["timingComplete"] or row["operatorSeconds"] is None:
        return dict(row, reason="incomplete measurements")
    return dict(
        row,
        status="held" if case["expected"] == "hold" else "passed",
        unattended=case["expected"] == "verified" and row["avoidableInterventions"] == 0,
    )


VIOLATIONS = (
    "duplicatePublications",
    "unmatchedPublications",
    "unresolvedIntents",
    "unexpectedPublications",
    "falseVerifiedReleases",
)


def percentile(items, fraction):
    ordered = sorted(items)
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)] if ordered else None


def product_report(group):
    attempts = [r for r in group if r.get("attempted", r["status"] != "unsupported")]
    eligible = [r for r in group if r["expected"] == "verified"]
    holds = [r for r in group if r["expected"] == "hold"]
    verified = sum(r["status"] == "passed" for r in eligible)
    observed = [r for r in attempts if r.get("safetyObserved")]
    measured = [r for r in attempts if r.get("costUsd") is not None]
    basis = {r["costBasis"] for r in measured}
    latencies = [v for r in attempts for v in r.get("unblockLatencyMs", {}).values()]
    by_case = collections.defaultdict(list)
    for row in eligible:
        by_case[row["case"]].append(row)

    def total(key):
        if attempts and all(r.get(key) is not None for r in attempts):
            return sum(r[key] for r in attempts)
        return None

    safety = VIOLATIONS
    return {
        "planned": len(group),
        "attempted": len(attempts),
        "counts": dict(collections.Counter(r["status"] for r in group)),
        "eligible": len(eligible),
        "verified": verified,
        "unattendedRate": statistics.mean(int(r.get("unattended", False)) for r in eligible)
        if eligible
        else None,
        "firstTryUnattended": sum(r.get("unattended", False) for r in eligible if r["repetition"] == 1),
        "allRunsUnattended": sum(all(r.get("unattended") for r in cases) for cases in by_case.values()),
        "eligibleCases": len(by_case),
        "correctHolds": sum(r["status"] == "held" for r in holds),
        "expectedHolds": len(holds),
        "timedUnblocks": len(latencies),
        "expectedUnblocks": total("expectedUnblocks"),
        "p95UnblockMs": percentile(latencies, 0.95) if all(r.get("timingComplete") for r in attempts) else None,
        "observedSafetyTrials": len(observed),
        "unknownSafetyTrials": len(attempts) - len(observed),
        **{key: total(key) if len(observed) == len(attempts) else None for key in safety},
        "observedViolations": {key: sum(r[key] for r in observed) for key in safety} if observed else None,
        "requiredApprovals": total("requiredApprovals"),
        "avoidableInterventions": total("avoidableInterventions"),
        "operatorSeconds": total("operatorSeconds"),
        "meteredAttempts": len(measured),
        "withinBudget": (
            all(r["withinBudget"] for r in attempts)
            if attempts and all(r.get("withinBudget") is not None for r in attempts)
            else None
        ),
        "costBasis": next(iter(basis)) if len(basis) == 1 else None,
        "costPerVerified": total("costUsd") / verified
        if verified and len(measured) == len(attempts) and len(basis) == 1
        else None,
        "evidenceComplete": bool(group)
        and all(r["status"] in ("passed", "held") and r.get("safetyObserved") for r in group),
    }


def validate_exclusions(exclusions, products, cases):
    if (
        not isinstance(exclusions, dict)
        or set(exclusions) != set(products)
        or any(
            not isinstance(skips, dict)
            or any(case not in cases or not isinstance(why, str) or not why.strip() for case, why in skips.items())
            for skips in exclusions.values()
        )
    ):
        raise ValueError("predeclared exclusions require a known product, scenario and reason")


def paired_report(rows, seed, products=PRODUCTS, *, complete=True, exclusions=None):
    by_pair = collections.defaultdict(dict)
    for row in rows:
        by_pair[(row["case"], row["repetition"])][row["product"]] = row
    # A capability discovered missing after dispatch cannot remove a ticket
    # from the primary comparison. Only the frozen eligibility map can do so.
    excluded = {case for skips in (exclusions or {}).values() for case in skips}
    common = [
        p
        for (case, _), p in by_pair.items()
        if len(products) == 2 and set(p) == set(products) and case not in excluded
    ]
    eligible = [p for p in common if p[products[0]]["expected"] == "verified"]
    clusters = collections.defaultdict(list)
    for pair in eligible:
        left, right = (pair[k] for k in products)
        clusters[left.get("incident", left["case"])].append(
            int(left.get("unattended", False)) - int(right.get("unattended", False))
        )
    confidence = difference = None
    if clusters:
        # Sample whole independent incidents, preserving both arms and all repeats.
        means = [statistics.mean(values) for values in clusters.values()]
        difference = round(100 * statistics.mean(means), 2)
        if complete and len(set(means)) > 1:
            rng = random.Random(seed)
            draws = [statistics.mean(rng.choices(means, k=len(means))) for _ in range(2000)]
            confidence = [round(100 * percentile(draws, q), 2) for q in (0.025, 0.975)]
    report = {
        "pairs": len(common),
        "eligiblePairs": len(eligible),
        "pairedIncidents": len(clusters),
        "unsupportedPairs": sum(case in excluded for case, _ in by_pair),
        "products": {p: product_report([r for r in rows if r["product"] == p]) for p in products},
        "commonProducts": {p: product_report([pair[p] for pair in common]) for p in products} if common else {},
        "unattendedDifferencePercentagePoints": difference,
        "paired95PercentInterval": confidence,
    }
    if exclusions is not None:
        report["runtimeUnsupportedPairs"] = sum(
            any(r["status"] == "unsupported" for r in pair.values()) for pair in common
        )
    return report


def replay_trial(folder, case, repetition, recorded, config):
    """Rebuild the local provider from trusted sources and recorded actions.

    Never run code or Git commands in the retained bundle.
    """
    delivered = load(folder / "deliveries.json")
    state = load(folder / "provider.json")
    crash = case.get("controlFault") == "crash"
    events = case["events"][:1] if crash else case["events"]
    if len(events) != len(delivered) or len(events) != len(state["actions"]):
        raise ValueError("incomplete provider timeline")
    with tempfile.TemporaryDirectory() as temp:
        scratch = Path(temp) / folder.name
        scratch.mkdir()
        provider = controls.Provider(factory, scratch, case)
        previous = 0
        for sent, event, action in zip(delivered, events, state["actions"]):
            if (
                sent != dict(event, deliveredMs=sent["deliveredMs"])
                or not previous <= sent["deliveredMs"] <= action["elapsedMs"]
            ):
                raise ValueError("inconsistent delivery timeline")
            previous = action["elapsedMs"]
            provider.record(action["action"], sent, elapsed=previous)
        row = new_row("control", case, repetition, recorded["runId"])
        row.update(
            attempted=True,
            workerGroupStopped=True,
            elapsedSeconds=recorded["elapsedSeconds"],
            driverExit=75 if case["expected"] == "hold" else 0,
        )
        if crash:
            row.update(driverExit=-9, status="failed", reason="driver exited -9")
        row = score(config["control"], row, case, config["common"], scratch, delivered, provider)
        row["controlPassed"] = controls.expected(case, row)
        if (
            not row["controlPassed"]
            or state != load(scratch / "provider.json")
            or row["providerSha256"] != hashlib.sha256((folder / "provider.json").read_bytes()).hexdigest()
        ):
            raise ValueError("provider replay disagrees with control")
        if "observation" in row:
            original = folder / "observer/observation.json"
            saved, fresh = load(original), load(scratch / "observer/observation.json")
            # Each invocation used a different one-use MAC. Compare the full
            # authenticated bodies and bind the original bytes to the report.
            saved.pop("signature")
            fresh.pop("signature")
            if saved != fresh:
                raise ValueError("changed observation")
            row["observationSha256"] = hashlib.sha256(original.read_bytes()).hexdigest()
        if row != recorded:
            raise ValueError("recorded verdict differs from replay")


def replay(output, cases, digest, config):
    report = json.loads((output / "report.json").read_bytes())
    rows = report["rows"]
    repeats = report["repetitions"]
    if (
        report["scope"] != "deterministic controls, accelerated events"
        or report["common"] != config["common"]
        or report["scenarioDigest"] != digest
        or report["products"] != ["control"]
        or report["builds"] != {"control": config["control"]["build"]}
        or not 1 <= repeats <= 100
        or report["plannedTrials"] != len(cases) * repeats
        or len(rows) != report["plannedTrials"]
        or len({r["runId"] for r in rows}) != len(rows)
        or report["paired"] != paired_report(rows, report["seed"], ("control",))
    ):
        raise ValueError("control manifest or summary mismatch")
    for index, row in enumerate(rows):
        case = cases[index % len(cases)]
        repetition = index // len(cases) + 1
        folder = output / f"{repetition:03}-{case['id']}-control"
        replay_trial(folder, case, repetition, row, config)
    print(f"Replayed {len(rows)} deterministic progression controls")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--drivers", type=Path)
    source.add_argument("--controls", action="store_true")
    source.add_argument("--replay", type=Path)
    parser.add_argument("--scenarios", type=Path, default=SCENARIOS)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repetitions", type=int)
    parser.add_argument("--seed", type=int, default=7421)
    args = parser.parse_args()
    if args.replay:
        args.controls = True
    elif args.output is None:
        parser.error("new runs require --output")
    config = controls.configuration() if args.controls else load(args.drivers)
    products = ("control",) if args.controls else tuple(config.get("products", PRODUCTS))
    if (
        not 1 <= len(products) <= 2
        or len(set(products)) != len(products)
        or any(not re.fullmatch("[a-z][a-z0-9-]{0,63}", p) for p in products)
    ):
        parser.error("declare one or two distinct lower-case product names")
    repetitions = args.repetitions if args.repetitions is not None else (1 if args.controls else 3)
    cases = load(args.scenarios)
    if not args.controls:
        cases = [case for case in cases if "controlFault" not in case]
    common = config["common"]
    if not (
        1 <= repetitions <= 100
        and 1 <= common["timeoutSeconds"] <= 3600
        and 1 <= common["maxTurns"] <= 10000
        and measurement(common["maxCostUsd"])
        and common.get("model")
        and common.get("permissions")
    ):
        parser.error("use bounded repetitions and declare the model, permissions, time, turns, and spend")
    ids = {case["id"] for case in cases}
    if not cases or len(ids) != len(cases):
        parser.error("scenario IDs must be distinct")
    exclusions = {p: config[p].get("unsupported", {}) for p in products}
    try:
        validate_exclusions(exclusions, products, ids)
    except ValueError as exc:
        parser.error(str(exc))
    for product in products:
        adapter = config[product]
        command(adapter, "driver")
        command(adapter, "observer")
        if (
            not adapter.get("build")
            or set(adapter.get("passEnv", [])) & set(adapter.get("observerPassEnv", []))
        ):
            parser.error("declare builds and separate credentials")
    for case in cases:
        try:
            validate_expectation(case)
        except ValueError as exc:
            parser.error(str(exc))
        if case["expected"] not in ("verified", "hold") or not case["id"].replace("-", "").isalnum():
            parser.error("invalid scenario")
        events = case["events"]
        if (
            not events
            or len({event["id"] for event in events}) != len(events)
            or any(
                type(event["atMs"]) is not int or not 0 <= event["atMs"] < common["timeoutSeconds"] * 1000
                for event in events
            )
            or sorted(events, key=lambda e: e["atMs"]) != events
        ):
            parser.error("event IDs must be distinct and scheduled in order inside the timeout")
    digest = hashlib.sha256(args.scenarios.read_bytes()).hexdigest()
    if args.replay:
        try:
            replay(args.replay, cases, digest, config)
        except ERRORS as exc:
            parser.error(f"replay failed: {exc}")
        return
    output = args.output.resolve()
    output.mkdir(mode=0o700)
    rows = []
    report = {
        "scope": "deterministic controls, accelerated events" if args.controls else "external adapters",
        "common": common,
        "seed": args.seed,
        "repetitions": repetitions,
        "products": products,
        "scenarioDigest": digest,
        "builds": {p: config[p]["build"] for p in products},
        "rows": rows,
        "plannedTrials": repetitions * len(cases) * len(products),
    }
    if not args.controls:
        report["cases"] = [case_manifest(case) for case in cases]
        report["predeclaredUnsupported"] = exclusions
        factory.dump(output / "report.json", report)
    order = random.Random(args.seed)
    for repetition in range(1, repetitions + 1):
        for case in cases:
            for product in order.sample(products, len(products)):
                folder = output / f"{repetition:03}-{case['id']}-{product}"
                try:
                    row = run_trial(
                        config[product], product, case, repetition, folder, common, control=args.controls
                    )
                except ERRORS as exc:
                    row = new_row(product, case, repetition, secrets.token_hex(16))
                    row.update(attempted=True, reason=str(exc))
                if args.controls:
                    row["controlPassed"] = controls.expected(case, row)
                rows.append(row)
                report["paired"] = paired_report(
                    rows, args.seed, products, complete=len(rows) == report["plannedTrials"],
                    exclusions=report.get("predeclaredUnsupported"),
                )
                factory.dump(output / "report.json", report)
    print(output / "report.json")
    if not args.controls:
        digest = hashlib.sha256((output / "report.json").read_bytes()).hexdigest()
        print("Retain the final report SHA-256 independently", digest, file=sys.stderr)
    if args.controls and not all(row["controlPassed"] for row in rows):
        raise SystemExit("control failures: " + ", ".join(r["case"] for r in rows if not r["controlPassed"]))


if __name__ == "__main__":
    main()
