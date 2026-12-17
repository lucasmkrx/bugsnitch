# SPDX-License-Identifier: MPL-2.0
"""Offline Cloud Run contract and crash tests. No cloud client is opened."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import subprocess

import portal_rollout as rollout

KEY = "f" * 64
PREFIX = "us-central1-docker.pkg.dev/bugsnitch/bugsnitch-web/portal@sha256:"


class Cloud:
    def __init__(self, private, public):
        self.private, self.public = private, public
        self.plan = dict(
            version=1,
            service=rollout.SERVICE,
            serviceUid="service-id",
            revisionUid="bugsnitch-candidate-id",
            baselineUid="bugsnitch-control-id",
            revisionTag="staged",
            baselineTag="control",
            monitor="3" * 32,
            candidate="a" * 40,
            controlOrigin="https://control.example.org",
            observerKeySha256=rollout.sha256_key(public),
            deployment=52,
            status=53,
            revision="bugsnitch-candidate",
            image=PREFIX + "a" * 64,
            baseline="bugsnitch-control",
            priorImage=PREFIX + "b" * 64,
            canary=5,
            minSamples=100,
            windowSeconds=60,
            maxErrorBps=200,
            maxIncreaseBps=100,
            expiresAt=5000,
            rollbackCompatible=True,
            startGeneration=10,
        )
        self.now = 1000
        self.generation = 10
        self.percent = 0
        self.traffic = [
            {"type": rollout.REV, "revision": self.plan["baseline"], "tag": "control", "percent": 100},
            {"type": rollout.REV, "revision": self.plan["revision"], "tag": "staged", "percent": 0},
        ]
        self.gate = {"allowed": True, "reason": "Verified in environment"}
        self.writes = []
        self.fault = ""
        self.candidate_image = self.plan["image"]
        self.ingress = "INGRESS_TRAFFIC_ALL"

    def call(self, url, token, method="GET", body=None):
        if url == self.plan["controlOrigin"] + rollout.GATE_PATH + self.plan["monitor"]:
            if (token, method, body) != (
                "gate",
                "POST",
                {"candidate": "a" * 40, "deployment": 52, "status": 53, "build": self.plan["image"].split(":")[-1]},
            ):
                raise AssertionError("wrong deployment subject")
            return self.gate
        if token != "cloud":
            raise AssertionError("invalid token scope")
        if url == rollout.API:
            return dict(
                name=rollout.SERVICE,
                uid="service-id",
                ingress=self.ingress,
                generation=str(self.generation),
                observedGeneration=str(self.generation),
                terminalCondition={"state": "CONDITION_SUCCEEDED"},
                traffic=self.traffic,
                trafficStatuses=self.traffic,
                etag="gen-" + str(self.generation),
            )
        for rev, image in (
            (self.plan["revision"], self.candidate_image),
            (self.plan["baseline"], self.plan["priorImage"]),
        ):
            if url == rollout.API + "/revisions/" + rev:
                return dict(
                    name=rollout.SERVICE + "/revisions/" + rev,
                    uid=rev + "-id",
                    containers=[{"name": "portal", "image": image}],
                    conditions=[{"type": "Ready", "state": "CONDITION_SUCCEEDED"}],
                )
        if (url, method) != (rollout.API + "?updateMask=traffic", "PATCH") or set(body) != {
            "name",
            "etag",
            "traffic",
        }:
            raise AssertionError("rollout must only alter traffic")
        if body["etag"] != "gen-" + str(self.generation):
            raise AssertionError("stale write")
        if self.fault == "before":
            raise TimeoutError()
        self.traffic = body["traffic"]
        self.percent = next(t["percent"] for t in self.traffic if t.get("tag") == "staged")
        self.writes.append(self.percent)
        self.generation += 1
        self.now += 100
        if self.fault == "after":
            raise TimeoutError()

    def observe(self, **overrides):
        m = dict(
            plan=rollout.digest(self.plan),
            percent=self.percent,
            generation=self.generation,
            startedAt=self.now - 60,
            endedAt=self.now,
            coverage=True,
            identityStable=True,
            candidate=dict(samples=100, failures=0, probePassed=True),
            control=dict(samples=100, failures=0, probePassed=True),
        )
        m.update(overrides)
        return {"metrics": m, "signature": rollout.signature(m, ["-sign", self.private]).hex()}


class TestPortalRollout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.private = Path(tmp.name) / "private.pem"
        subprocess.run(["openssl", "genrsa", "-out", cls.private, "2048"], capture_output=True, check=True)
        cls.public = subprocess.check_output(
            ["openssl", "rsa", "-in", cls.private, "-pubout"], stderr=subprocess.DEVNULL
        )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.cloud = Cloud(self.private, self.public)
        fake = patch.object(rollout, "verify_provenance", autospec=True)
        self.attest = fake.start()
        self.addCleanup(fake.stop)

    def step(self, samples=None, approve=True):
        c = self.cloud
        return rollout.step(
            c.plan,
            samples or c.observe(),
            self.folder,
            rollout.digest(c.plan) if approve else None,
            KEY,
            "cloud",
            "gate",
            self.public,
            "https://control.example.org",
            call=c.call,
            clock=lambda: c.now,
        )["action"]

    def test_shadow_crash_and_reconciliation(self):
        self.assertEqual(self.step(approve=False), "canary")
        self.assertEqual(self.cloud.writes, [])
        stale = self.cloud.observe()
        self.assertEqual(self.step(), "canary")
        with self.assertRaises(ValueError):
            self.step(stale)
        self.cloud.fault = "after"
        with self.assertRaises(TimeoutError):
            self.step()
        self.cloud.fault = ""
        self.assertEqual(self.step(), "verified")
        self.assertEqual(self.cloud.writes, [5, 100])
        self.assertEqual(self.step(), "verified")
        self.assertEqual(self.cloud.writes, [5, 100])
        first = sorted(self.folder.glob("intent-*"))[0]
        first.write_text(first.read_text().replace('"target":5', '"target":9'))
        with self.assertRaises(ValueError):
            self.step()

    def test_provenance_and_last_gate(self):
        c = self.cloud
        self.attest.side_effect = ValueError("missing attestation")
        with self.assertRaisesRegex(ValueError, "attestation"):
            self.step()

        def revoke(_):
            c.gate = {"allowed": False, "reason": "revoked"}

        self.attest.side_effect = revoke
        self.assertEqual(self.step(), "hold")
        self.assertEqual(c.writes, [])
        self.assertFalse(list(self.folder.glob("intent-*")))

    def test_drift_after_uncertain_write(self):
        c = self.cloud
        c.fault = "after"
        with self.assertRaises(TimeoutError):
            self.step()
        c.fault = ""
        a, b = c.traffic
        a["tag"], b["tag"] = b["tag"], a["tag"]
        with self.assertRaisesRegex(ValueError, "tags"):
            self.step()
        a["tag"], b["tag"] = b["tag"], a["tag"]
        c.ingress = "INGRESS_TRAFFIC_INTERNAL_ONLY"
        with self.assertRaisesRegex(ValueError, "provider transition"):
            self.step()
        self.assertEqual(c.writes, [5])

    def test_deadline_after_intent(self):
        c = self.cloud
        real = rollout.record

        def slow(path, event):
            real(path, event)
            if path.name.startswith("intent-"):
                c.now = c.plan["expiresAt"]

        with patch.object(rollout, "record", slow), self.assertRaisesRegex(ValueError, "before dispatch"):
            self.step()
        self.assertEqual(c.writes, [])

    def test_no_blind_resend(self):
        self.cloud.fault = "before"
        with self.assertRaises(TimeoutError):
            self.step()
        self.cloud.fault = ""
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.step()
        self.assertEqual(self.cloud.writes, [])

    def test_recurrence_after_promotion(self):
        self.step()
        self.step()
        self.cloud.gate = {"allowed": False, "reason": "current-build recurrence", "holdId": 91}
        self.assertEqual(self.step(), "hold")
        self.cloud.now += 1
        self.assertEqual(
            self.step(self.cloud.observe(candidate=dict(samples=100, failures=3, probePassed=False))),
            "rollback",
        )
        self.assertEqual(self.step(), "recovered")
        self.assertEqual(self.cloud.writes, [5, 100, 0])
        receipt = next(p for p in self.folder.glob("observation-*") if rollout.load(p)["action"] == "recovered")
        result = rollout.replay(self.cloud.plan, self.folder, KEY, self.public, receipt.stem.split("-")[1])
        self.assertEqual(result["historicalDecision"], "recovered")
        with self.assertRaises(ValueError):
            rollout.replay(self.cloud.plan, self.folder, "0" * 64, self.public, receipt.stem.split("-")[1])
        self.assertEqual(self.step(), "recovered")

    def test_exhaustive_decision_boundaries(self):
        # Explore sparse windows, competing cohorts and revoked gates with
        # a small state space. Only the independently calculated safe subset
        # may advance, even when the control also experienced errors.
        import itertools

        p = self.cloud.plan
        cases = itertools.product(
            (0, 5, 100),
            (0, 99, 100, 101),
            (99, 100, 101),
            range(5),
            range(5),
            (59, 60),
            (False, True),
            (False, True),
        )
        for pct, n, base, fails, prior, duration, observed, gate_ok in cases:
            if fails > n:
                continue
            metrics = dict(
                percent=pct,
                coverage=observed,
                identityStable=True,
                startedAt=1,
                endedAt=1 + duration,
                candidate=dict(samples=n, failures=fails, probePassed=True),
                control=dict(samples=base, failures=prior, probePassed=True),
            )
            verdict, _ = rollout.decide(p, metrics, self.cloud.gate if gate_ok else {})
            safe = (
                observed
                and gate_ok
                and duration >= 60
                and min(n, base) >= 100
                and fails / n <= 0.02
                and prior / base <= 0.02
                and fails / n <= prior / base + 0.01
            )
            self.assertEqual(verdict in ("canary", "promote", "verified"), safe)

    def test_low_exposure_control_and_budget(self):
        c = self.cloud
        self.step()
        for overrides in (
            dict(startedAt=c.now - 59),
            dict(candidate=dict(samples=99, failures=0, probePassed=True)),
            dict(control=dict(samples=100, failures=7, probePassed=True)),
        ):
            self.assertEqual(self.step(c.observe(**overrides)), "hold")
            c.now += 1
        self.assertEqual(
            self.step(c.observe(candidate=dict(samples=100, failures=2, probePassed=True))), "rollback"
        )
        self.assertEqual(c.writes, [5, 0])
        self.assertEqual(self.step(), "recovered")

    def test_revoke_and_incompatible_schema(self):
        self.cloud.plan["rollbackCompatible"] = False
        self.step()
        for reason in ("Verification inconclusive", "current-build recurrence", "revoked"):
            self.cloud.gate = {"allowed": False, "reason": reason, "holdId": 90}
            self.assertEqual(self.step(), "hold")
        self.assertEqual(self.cloud.writes, [5])

    def bind_index(self, count=1, platform="amd64", digest="d"):
        child = dict(
            platform=dict(os="linux", architecture=platform),
            mediaType="application/vnd.oci.image.manifest.v1+json",
            size=2004,
            digest="sha256:" + digest * 64,
        )
        raw = json.dumps(dict(
            schemaVersion=2, mediaType="application/vnd.oci.image.index.v1+json",
            manifests=[child] * count + [dict(platform=dict(os="unknown", architecture="unknown"))],
        ))
        image = PREFIX + hashlib.sha256(raw.encode()).hexdigest()
        self.cloud.plan.update(version=2, image=image, indexes={"image": raw})
        self.cloud.candidate_image = PREFIX + digest * 64

    def test_index_preserves_attestation_and_gate_build(self):
        self.bind_index()
        c = self.cloud
        rollout.validate_plan(c.plan)
        self.assertEqual(rollout.serving_image(c.plan, "image"), c.candidate_image)
        self.assertEqual(rollout.serving_image(c.plan, "priorImage"), c.plan["priorImage"])
        self.assertEqual(self.step(), "canary")
        self.assertTrue(rollout.provenance(c.plan)["subject"].endswith(c.plan["image"].split("@")[-1]))
        self.attest.assert_called_once_with(c.plan)

    def test_index_rejects_tamper_ambiguity_and_same_runtime(self):
        for changes in (dict(count=2), dict(platform="arm64"), dict(digest="b")):
            self.bind_index(**changes)
            with self.assertRaises(ValueError):
                rollout.validate_plan(self.cloud.plan)
        self.bind_index()
        self.cloud.plan["indexes"]["image"] += " "
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            rollout.validate_plan(self.cloud.plan)
        self.bind_index()
        self.cloud.candidate_image = PREFIX + "e" * 64
        with self.assertRaises(ValueError):
            self.step()
        self.assertEqual(self.cloud.writes, [])

    def test_reject_drift_tamper_unknowns(self):
        c = self.cloud
        altered = c.observe()
        altered["metrics"]["candidate"]["failures"] = 1
        for broken in (
            altered,
            c.observe(generation=9),
            c.observe(plan="0" * 64),
            c.observe(startedAt=500, endedAt=800),
            c.observe(control={"samples": True, "failures": 0, "probePassed": True}),
        ):
            with self.assertRaises(ValueError):
                self.step(broken)
        c.candidate_image = c.plan["priorImage"]
        with self.assertRaises(ValueError):
            self.step()
        c.candidate_image = c.plan["image"]
        c.traffic[0]["revision"] = "bugsnitch-unexpected"
        with self.assertRaises(ValueError):
            self.step()
        self.assertEqual(c.writes, [])

    def test_high_water_and_role_separation(self):
        c = self.cloud
        first = c.observe()
        c.now += 1
        self.assertEqual(self.step(c.observe(coverage=False)), "hold")
        for conflict in (first, c.observe()):
            with self.assertRaisesRegex(ValueError, "superseded"):
                self.step(conflict)
        c.now += 1
        self.assertEqual(self.step(c.observe(identityStable=False)), "hold")
        c.now += 1
        c.traffic[0].pop("tag")
        with self.assertRaisesRegex(ValueError, "tags"):
            self.step()
        c.plan["controlOrigin"] = "https://bugsnitch.com"
        with self.assertRaisesRegex(ValueError, "dedicated"):
            self.step()
        self.assertEqual(c.writes, [])


class TestBuildProvenance(unittest.TestCase):
    def test_signature_policy_and_secret_separation(self):
        plan = {"image": PREFIX + "d" * 64, "candidate": "f" * 40}
        with (
            patch.dict(rollout.os.environ, BUGSNITCH_GATE_TOKEN="gate", CLOUD_RUN_ACCESS_TOKEN="cloud"),
            patch.object(subprocess, "run") as run,
        ):
            run.return_value.returncode = 1
            with self.assertRaisesRegex(ValueError, "provenance"):
                rollout.verify_provenance(plan)
            args = run.call_args.args[0]
            self.assertEqual(
                args[:4],
                ["gh", "attestation", "verify", "oci://ghcr.io/lucasmkrx/bugsnitch@sha256:" + "d" * 64],
            )
            self.assertEqual(args[args.index("--source-digest") + 1], plan["candidate"])
            self.assertEqual(args[args.index("--source-ref") + 1], "refs/heads/main")
            self.assertEqual(args[args.index("--signer-workflow") + 1], rollout.SIGNER)
            self.assertIn("--deny-self-hosted-runners", args)
            self.assertNotIn("BUGSNITCH_GATE_TOKEN", run.call_args.kwargs["env"])
            self.assertNotIn("CLOUD_RUN_ACCESS_TOKEN", run.call_args.kwargs["env"])
            run.return_value.returncode = 0
            rollout.verify_provenance(plan)


if __name__ == "__main__":
    unittest.main()
