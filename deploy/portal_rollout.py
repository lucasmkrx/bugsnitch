#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""One guarded traffic transition on the existing Bugsnitch Cloud Run portal.

Run in a protected release job. A separate observer measures both revisions.
The candidate job gets neither the monitor token nor the observer key. This
controller cannot create revisions, change runtime options or deploy images.
"""

import argparse
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

SERVICE = "projects/bugsnitch/locations/us-central1/services/bugsnitch"
REPO = "lucasmkrx/bugsnitch"
SIGNER = REPO + "/.github/workflows/publish-portal.yml"
API = "https://run.googleapis.com/v2/" + SERVICE
GATE_PATH = "/api/v1/deployment-gates/"
REV = "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION"
HEX = r"[0-9a-f]{64}"
IMAGE = r"us-central1-docker\.pkg\.dev/bugsnitch/[a-z0-9._-]+/[a-z0-9._-]+@sha256:" + HEX
NO = "current-build recurrence"


def require(value, reason):
    if not value:
        raise ValueError(reason)


def number(n, low=0, high=2**63 - 1):
    return type(n) is int and low <= n <= high


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def unique(entries):
    doc = dict(entries)
    require(len(entries) == len(doc), "duplicate JSON field")
    return doc


def load(path):
    with path.open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536, "oversized rollout document")
    return json.loads(raw, object_pairs_hook=unique)


def fields(doc, names):
    require(isinstance(doc, dict) and set(doc) == set(names.split()), "unexpected or missing fields")


def serving_image(p, key):
    """Cloud Run resolves a signed OCI index to its Linux/amd64 manifest."""
    image = p[key]
    if p.get("version") != 2 or key not in p["indexes"]:
        return image
    raw = p["indexes"][key]
    require(isinstance(raw, str) and 0 < len(raw) <= 24576, "invalid index bytes")
    prefix, digest_hex = image.split("@sha256:")
    require(hashlib.sha256(raw.encode("utf-8")).hexdigest() == digest_hex, "index digest mismatch")
    index = json.loads(raw, object_pairs_hook=unique)
    require(
        isinstance(index, dict)
        and index.get("schemaVersion") == 2
        and index.get("mediaType") == "application/vnd.oci.image.index.v1+json"
        and isinstance(index.get("manifests"), list),
        "unsupported image index",
    )
    matches = []
    for item in index["manifests"]:
        require(isinstance(item, dict) and isinstance(item.get("platform"), dict), "missing platform")
        platform = item["platform"]
        if platform.get("os") == "linux" and platform.get("architecture") == "amd64":
            matches.append(item)
    require(len(matches) == 1, "expected exactly one Linux amd64 image")
    target = matches[0]
    require(
        target["mediaType"] == "application/vnd.oci.image.manifest.v1+json"
        and number(target["size"], 1)
        and re.fullmatch("sha256:" + HEX, target["digest"]),
        "invalid platform descriptor",
    )
    return prefix + "@" + target["digest"]


def validate_plan(p):
    require(isinstance(p, dict) and number(p.get("version"), 1, 2), "wrong plan version")
    extra = " indexes" if p["version"] == 2 else ""
    fields(
        p,
        "version service serviceUid revisionUid baselineUid revisionTag baselineTag controlOrigin observerKeySha256 candidate monitor deployment status revision image baseline priorImage startGeneration "
        "canary minSamples windowSeconds maxErrorBps maxIncreaseBps expiresAt rollbackCompatible" + extra,
    )
    require(p["service"] == SERVICE, "wrong service")
    if extra:
        require(
            isinstance(p["indexes"], dict) and set() < set(p["indexes"]) <= {"image", "priorImage"},
            "unrecognized index binding",
        )
    require(
        re.fullmatch(HEX, p["observerKeySha256"])
        and re.fullmatch(r"https://[a-z0-9][a-z0-9.-]*\.[a-z]{2,}", p["controlOrigin"])
        and p["controlOrigin"] not in ("https://bugsnitch.com", "https://www.bugsnitch.com")
        and not p["controlOrigin"].endswith(".run.app"),
        "require a dedicated control origin and pinned observer key",
    )
    require(
        re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", p["candidate"])
        and re.fullmatch(r"[a-f0-9]{32}", p["monitor"])
        and all(number(p[k], 1) for k in ("deployment", "status", "expiresAt", "startGeneration")),
        "invalid deployment subject",
    )
    for rev, img in [("revision", "image"), ("baseline", "priorImage")]:
        require(
            re.fullmatch(r"bugsnitch-[a-z0-9-]{1,52}[a-z0-9]", p[rev]) and re.fullmatch(IMAGE, p[img]),
            "expected pinned portal revisions and image digests",
        )
    require(p["revision"] != p["baseline"] and p["image"] != p["priorImage"], "no distinct control")
    require(
        serving_image(p, "image").split("@")[1] != serving_image(p, "priorImage").split("@")[1],
        "identical resolved images",
    )
    uids = [p[k] for k in ("serviceUid", "revisionUid", "baselineUid")]
    require(
        all(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", uid) for uid in uids) and len(set(uids)) == 3,
        "pin distinct service and revision identities",
    )
    require(
        p["revisionTag"] != p["baselineTag"]
        and all(re.fullmatch(r"[a-z][a-z0-9-]{0,62}", p[k]) for k in ("revisionTag", "baselineTag")),
        "pin distinct revision tags",
    )
    require(
        number(p["canary"], 1, 10)
        and number(p["minSamples"], 1)
        and number(p["windowSeconds"], 1, 86400)
        and number(p["maxErrorBps"], 0, 10000)
        and number(p["maxIncreaseBps"], 0, 10000)
        and type(p["rollbackCompatible"]) is bool,
        "invalid rollout limits",
    )


def seal(event, key):
    require(re.fullmatch(HEX, key), "expected a 32-byte journal key in hex")
    return hmac.new(
        bytes.fromhex(key), b"bugsnitch-portal-journal-v1\0" + encode(event), hashlib.sha256
    ).hexdigest()


def provenance(p):
    return {
        "subject": "oci://ghcr.io/" + REPO + "@" + p["image"].split("@")[1],
        "source": p["candidate"],
        "ref": "refs/heads/main",
        "signer": SIGNER,
    }


def verify_provenance(p):
    """Require a trusted GitHub-hosted build of exactly the reviewed commit."""
    policy = provenance(p)
    env = {k: os.environ[k] for k in ("HOME", "PATH", "GH_TOKEN", "DOCKER_CONFIG") if k in os.environ}
    env.update(GH_HOST="github.com", GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    result = subprocess.run(
        [
            "gh",
            "attestation",
            "verify",
            policy["subject"],
            "--repo",
            REPO,
            "--signer-workflow",
            policy["signer"],
            "--source-digest",
            policy["source"],
            "--source-ref",
            policy["ref"],
            "--deny-self-hosted-runners",
        ],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=45,
    )
    require(result.returncode == 0, "portal build provenance unavailable or invalid")


def signature(metrics, args):
    result = subprocess.run(
        ["openssl", "dgst", "-sha256", *args],
        input=b"bugsnitch-portal-observation-v1\0" + encode(metrics),
        capture_output=True,
        timeout=10,
        env={"PATH": os.environ["PATH"]},
    )
    require(result.returncode == 0, "observation signature check failed")
    return result.stdout


def validate_observation(p, signed, public_key, now):
    fields(signed, "metrics signature")
    m = signed["metrics"]
    require(sha256_key(public_key) == p["observerKeySha256"], "unexpected observer key")
    with tempfile.TemporaryDirectory() as tmp:
        pub, sig = Path(tmp) / "observer.pem", Path(tmp) / "signature"
        pub.write_bytes(public_key)
        sig.write_bytes(bytes.fromhex(signed["signature"]))
        signature(m, ["-verify", pub, "-signature", sig])
    fields(m, "plan generation percent startedAt endedAt candidate control coverage identityStable")
    require(
        m["plan"] == digest(p)
        and number(m["generation"], 1)
        and number(m["percent"], 0, 100)
        and m["percent"] in (0, p["canary"], 100),
        "measurement is for another plan or traffic split",
    )
    require(
        number(m["startedAt"], 1)
        and number(m["endedAt"], 1)
        and m["startedAt"] <= m["endedAt"] <= now < p["expiresAt"]
        and now - m["endedAt"] <= 120,
        "expired plan or stale measurement",
    )
    require(type(m["coverage"]) is bool and type(m["identityStable"]) is bool, "invalid coverage")
    for target in ("candidate", "control"):
        sample = m[target]
        fields(sample, "samples failures probePassed")
        require(
            number(sample["samples"])
            and number(sample["failures"], 0, sample["samples"])
            and type(sample["probePassed"]) is bool,
            "invalid sample",
        )
    return m


def sha256_key(public_key):
    require(
        public_key.startswith(b"-----BEGIN PUBLIC KEY-----") and len(public_key) < 8192,
        "expected a PEM public key",
    )
    return hashlib.sha256(public_key).hexdigest()


def decide(p, m, gate, recovering=False):
    """Use exact counts. Both cohorts must cover the same window and generation."""
    pct = m["percent"]
    c, b = m["candidate"], m["control"]
    if not m["coverage"] or not m["identityStable"]:
        return "hold", "incomplete coverage or unstable identity"

    def bad(sample):
        return not sample["probePassed"] or sample["failures"] * 10000 > p["maxErrorBps"] * sample["samples"]

    if bad(b) or b["samples"] < p["minSamples"]:
        return "hold", "control recovery unproven"
    if recovering:
        if pct == 0 and m["endedAt"] - m["startedAt"] >= p["windowSeconds"]:
            return "recovered", "restored control passed fresh probes"
        return "hold", "waiting for control recovery"
    rollback = "rollback" if pct and p["rollbackCompatible"] else "hold"
    # A project-wide hold can originate from a different monitor. It never
    # suffices for rollback without a separate, signed failure on this revision.
    if (
        gate.get("allowed") is False
        and gate.get("reason") == NO
        and number(gate.get("holdId"), 1)
        and not c["probePassed"]
    ):
        return rollback, "recurrence with independent candidate failure"
    if (
        gate.get("allowed") is not True
        or gate.get("reason") != "Verified in environment"
        or gate.get("holdId", 0) != 0
    ):
        return "hold", "current deployment gate did not pass"
    if not c["probePassed"]:
        return rollback, "candidate journey failed"
    if c["samples"] < p["minSamples"] or m["endedAt"] - m["startedAt"] < p["windowSeconds"]:
        return "hold", "insufficient exposure"
    excess = (c["failures"] * b["samples"] - b["failures"] * c["samples"]) * 10000
    if bad(c) or excess > p["maxIncreaseBps"] * b["samples"] * c["samples"]:
        return rollback, "candidate error budget exceeded"
    if pct == 0:
        return "canary", "verified staging revision"
    if pct == p["canary"]:
        return "promote", "canary within budget"
    return "verified", "full rollout passed fresh probes"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(url, token, method="GET", body=None):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    req = Request(url, data=encode(body) if body else None, headers=headers, method=method)
    try:
        response = build_opener(NoRedirect()).open(req, timeout=15)
    except HTTPError as e:
        if e.code != 409 or GATE_PATH not in url:
            raise RuntimeError(f"provider returned HTTP {e.code}") from None
        response = e
    with response:
        result = json.loads(response.read(2**20), object_pairs_hook=unique)
        if GATE_PATH in url:
            require(result.get("allowed") is (response.code == 200), "inconsistent deployment verdict")
        return result


def verify_service(p, s, revisions):
    require(
        s["name"] == SERVICE
        and s["uid"] == p["serviceUid"]
        and s["etag"]
        and s.get("reconciling") is not True
        and s["generation"] == s["observedGeneration"]
        and s["terminalCondition"]["state"] == "CONDITION_SUCCEEDED",
        "service is changing or unhealthy",
    )
    for name, image in [
        (p["revision"], serving_image(p, "image")),
        (p["baseline"], serving_image(p, "priorImage")),
    ]:
        r = revisions[name]
        require(
            r["name"] == SERVICE + "/revisions/" + name
            and r["uid"] == p["revisionUid" if name == p["revision"] else "baselineUid"]
            and len(r["containers"]) == 1
            and r["containers"][0]["name"] == "portal"
            and r["containers"][0]["image"] == image
            and any(c["type"] == "Ready" and c["state"] == "CONDITION_SUCCEEDED" for c in r["conditions"]),
            "portal revision identity or readiness mismatch",
        )

    def split(targets):
        result = {}
        tags = set()
        for target in targets:
            rev = target["revision"]
            if rev.startswith(SERVICE + "/revisions/"):
                rev = rev[len(SERVICE + "/revisions/") :]
            require(
                rev in revisions and target.get("type") == REV and rev not in result,
                "unexpected, automatic or duplicate traffic target",
            )
            require(number(target.get("percent", 0), 0, 100), "invalid allocation")
            require(
                target.get("tag") and target["tag"] not in tags, "require separate control and candidate tags"
            )
            tags.add(target["tag"])
            result[rev] = (target.get("percent", 0), target["tag"])
        require(len(tags) == 2 and sum(v[0] for v in result.values()) == 100, "allocation incomplete")
        return result

    actual = split(s["trafficStatuses"])
    require(actual == split(s["traffic"]), "traffic has not converged")
    require(
        actual[p["revision"]][1] == p["revisionTag"] and actual[p["baseline"]][1] == p["baselineTag"],
        "traffic tags differ from the approved plan",
    )
    return actual[p["revision"]][0]


def configuration(service):
    # Do not persist configuration values such as environment variables.
    names = (
        "uid",
        "template",
        "ingress",
        "invokerIamDisabled",
        "defaultUriDisabled",
        "binaryAuthorization",
        "scaling",
        "iapEnabled",
        "customAudiences",
        "launchStage",
        "latestCreatedRevision",
        "latestReadyRevision",
    )
    return digest({k: service.get(k) for k in names})


def traffic(p, s, pct):
    tags = {t["revision"].rsplit("/", 1)[-1]: t["tag"] for t in s["traffic"] if t.get("tag")}
    result = []
    for revision, amount in ((p["revision"], pct), (p["baseline"], 100 - pct)):
        if amount or revision in tags:
            target = {"type": REV, "revision": revision, "percent": amount}
            if revision in tags:
                target["tag"] = tags[revision]
            result.append(target)
    return {"name": SERVICE, "etag": s["etag"], "traffic": result}


def record(path, event):
    # One exclusive, durable intent per observed generation. An interrupted
    # request is never resent merely because no HTTP response was received.
    with path.open("xb") as f:
        f.write(encode(event) + b"\n")
        f.flush()
        os.fsync(f.fileno())
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def history(p, directory, key, public_key):
    """Recompute past decisions. Reject missing, reordered or rewritten intents."""
    prior = None
    for offset, path in enumerate(sorted(directory.glob("intent-*.json"))):
        event = load(path)
        generation = p["startGeneration"] + offset
        require(
            path.name == f"intent-{generation:020d}.json"
            and event["plan"] == digest(p)
            and event["generation"] == generation
            and event["shadow"] is False
            and event["previous"] == digest(prior),
            "discontinuous release journal",
        )
        signature = event.pop("signature")
        require(hmac.compare_digest(signature, seal({"intent": event}, key)), "changed release intent")
        event["signature"] = signature
        m = validate_observation(p, event["observation"], public_key, event["observedAt"])
        expected = prior["target"] if prior else 0
        require(
            m["generation"] == generation
            and re.fullmatch(HEX, event["configuration"])
            and (not prior or event["configuration"] == prior["configuration"])
            and m["percent"] == event["from"] == expected
            and (not prior or (prior["action"] != "rollback" and prior["observedAt"] <= m["startedAt"])),
            "invalid traffic history",
        )
        action, reason = decide(p, m, event["gate"])
        target = {"rollback": 0, "promote": 100, "canary": p["canary"]}.get(action)
        require(
            target is not None
            and event["provenance"] == (provenance(p) if action in ("canary", "promote") else None)
            and target == event["target"]
            and (action, reason) == (event["action"], event["reason"]),
            "rollout replay failed",
        )
        prior = event
    return prior


def replay(p, directory, key, public_key, receipt_digest):
    """Validate a retained final measurement without contacting any provider."""
    validate_plan(p)
    require(re.fullmatch(HEX, receipt_digest), "expected the archived terminal receipt digest")
    last = history(p, directory, key, public_key)
    require(last and last["action"] in ("promote", "rollback"), "no terminal rollout intent")
    event = load(directory / f"observation-{receipt_digest}.json")
    require(
        digest(event) == receipt_digest and event["previous"] == digest(last) and event["plan"] == digest(p),
        "terminal receipt does not match journal",
    )
    signature = event.pop("signature")
    require(hmac.compare_digest(signature, seal({"observation": event}, key)), "changed terminal measurement")
    m = validate_observation(p, event["observation"], public_key, event["observedAt"])
    require(
        m["generation"] == last["generation"] + 1 == event["generation"]
        and event["configuration"] == last["configuration"]
        and m["percent"] == last["target"] == event["from"]
        and m["startedAt"] >= last["observedAt"],
        "unexpected terminal observation",
    )
    action, reason = decide(p, m, event["gate"], last["action"] == "rollback")
    require(
        action in ("recovered", "verified") and (action, reason) == (event["action"], event["reason"]),
        "terminal measurement does not establish recovery",
    )
    return {"historicalDecision": action, "generation": m["generation"], "plan": digest(p)}


def step(
    p,
    signed,
    directory,
    approval,
    key,
    cloud,
    gate_token,
    public_key,
    control_origin,
    call=request,
    clock=time.time,
):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return transition(
            p, signed, directory, approval, key, cloud, gate_token, public_key, control_origin, call, clock
        )


def transition(p, signed, directory, approval, key, cloud, gate_token, public_key, control_origin, call, clock):
    validate_plan(p)
    require(control_origin == p["controlOrigin"], "gate host is not the configured independent control plane")
    plan_id = digest(p)
    if approval:
        require(approval == plan_id, "plan differs from operator authorization")
    m = validate_observation(p, signed, public_key, int(clock()))
    service = call(API, cloud)
    revisions = {name: call(API + "/revisions/" + name, cloud) for name in [p["revision"], p["baseline"]]}
    pct = verify_service(p, service, revisions)
    config = configuration(service)
    generation = int(service["generation"])
    require(pct == m["percent"] and generation == m["generation"], "measure the current traffic generation")
    last = history(p, directory, key, public_key)
    if last:
        require(last["plan"] == plan_id, "use the original plan and release journal")
        if generation == last["generation"]:
            raise ValueError("unresolved traffic intent, reconcile with Cloud Run before continuing")
        require(
            generation == last["generation"] + 1
            and config == last["configuration"]
            and pct == last["target"]
            and last["observedAt"] <= m["startedAt"],
            "unexpected provider transition",
        )
    else:
        require(
            pct == 0 and generation == p["startGeneration"],
            "release must begin with the approved staged candidate",
        )
    # Never let an old green result override a more recent adverse result.
    marks = sorted(directory.glob(f"sample-{generation:020d}-*.json"))
    mark = {"plan": plan_id, "generation": generation, "endedAt": m["endedAt"], "digest": digest(m)}
    if marks:
        prior = load(marks[-1])
        require(
            prior["seal"] == seal(prior["mark"], key)
            and prior["mark"]["plan"] == plan_id
            and (prior["mark"] == mark or prior["mark"]["endedAt"] < m["endedAt"]),
            "superseded or conflicting observation",
        )
    mark_path = directory / f"sample-{generation:020d}-{m['endedAt']:020d}.json"
    if not mark_path.exists():
        record(mark_path, {"mark": mark, "seal": seal(mark, key)})
    recovering = bool(last and last["action"] == "rollback")
    subject = {k: p[k] for k in ("candidate", "deployment", "status")}
    subject["build"] = p["image"].split("@sha256:")[1]
    gate = {} if recovering else call(control_origin + GATE_PATH + p["monitor"], gate_token, "POST", subject)
    action, reason = decide(p, m, gate, recovering)
    proof = None
    if action in ("canary", "promote"):
        verify_provenance(p)
        proof = provenance(p)
        # Provenance lookup may be slow. Recheck authority before journaling.
        gate = call(control_origin + GATE_PATH + p["monitor"], gate_token, "POST", subject)
        action, reason = decide(p, m, gate)
    now = int(clock())
    require(now < p["expiresAt"] and 0 <= now - m["endedAt"] <= 120, "stale after gate check")
    decision = {
        "configuration": config,
        "provenance": proof,
        "plan": plan_id,
        "previous": digest(last),
        "generation": generation,
        "from": pct,
        "action": action,
        "reason": reason,
        "observedAt": now,
        "observation": signed,
        "gate": gate,
        "shadow": not bool(approval),
    }
    targets = {"rollback": 0, "promote": 100, "canary": p["canary"]}
    if approval and action in targets:
        decision["target"] = targets[action]
        decision["signature"] = seal({"intent": decision}, key)
        patch = traffic(p, service, decision["target"])
        record(directory / f"intent-{generation:020d}.json", decision)
        dispatch = int(clock())
        require(
            now <= dispatch < p["expiresAt"] and dispatch - m["endedAt"] <= 120,
            "authorization or measurement expired before dispatch",
        )
        call(API + "?updateMask=traffic", cloud, "PATCH", patch)
        # Submission is never final proof. A subsequent invocation must see
        # the next provider generation and independently measure its behavior.
    else:
        decision["signature"] = seal({"observation": decision}, key)
        path = directory / f"observation-{digest(decision)}.json"
        if not path.exists():
            record(path, decision)
    return decision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--observation", type=Path)
    parser.add_argument("--journal", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", metavar="APPROVED_PLAN_SHA256")
    mode.add_argument("--plan-id", action="store_true")
    mode.add_argument("--replay", metavar="RECEIPT_SHA256")
    parser.add_argument("--observer-public-key", type=Path)
    mode.add_argument(
        "--sign-samples", type=Path, help="sign measured telemetry inside the trusted observer job only"
    )
    args = parser.parse_args()
    p = load(args.plan)
    validate_plan(p)
    if args.plan_id:
        print(digest(p))
        return 0
    if not args.observer_public_key:
        parser.error("supply --observer-public-key")
    public_key = args.observer_public_key.read_bytes()
    if args.replay:
        if not args.journal:
            parser.error("supply --journal")
        print(
            encode(
                replay(p, args.journal, os.environ["BUGSNITCH_JOURNAL_KEY"], public_key, args.replay)
            ).decode()
        )
        return 0
    if args.sign_samples:
        m = load(args.sign_samples)
        private = os.environ["BUGSNITCH_OBSERVER_PRIVATE_KEY_FILE"]
        signed = {"metrics": m, "signature": signature(m, ["-sign", private]).hex()}
        validate_observation(p, signed, public_key, int(time.time()))
        print(encode(signed).decode())
        return 0
    if not args.observation or not args.journal:
        parser.error("supply --observation and --journal")
    verdict = step(
        p,
        load(args.observation),
        args.journal,
        args.apply,
        os.environ["BUGSNITCH_JOURNAL_KEY"],
        os.environ["CLOUD_RUN_ACCESS_TOKEN"],
        os.environ["BUGSNITCH_GATE_TOKEN"],
        public_key,
        os.environ["BUGSNITCH_CONTROL_ORIGIN"],
    )
    print(encode({"decision": verdict, "receiptSha256": digest(verdict)}).decode())
    return 0 if verdict["action"] in ("verified", "recovered") else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        ValueError,
        OSError,
        KeyError,
        IndexError,
        TypeError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(f"Portal rollout held ({type(error).__name__}): {error}")
