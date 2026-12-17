#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Offline controls for the local staging supervisor and observer."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("stage", Path(__file__).with_name("factory-stage.py"))
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)


class StageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.files = {"web/dist" + page + "index.html": stage.sha(page.encode()) for page in stage.PAGES}
        self.targets = [
            dict(origin=f"http://127.0.0.1:880{i}", activation=str(i) * 32, build=stage.sha(stage.encode(self.files)))
            for i in (1, 2)
        ]

    def journey(self, argv, env, timeout):
        self.assertNotIn("DATABASE_URL", env)
        self.assertNotIn("BUGSNITCH_OWNER_TOKEN", env)
        self.assertNotIn("BUGSNITCH_PROBE_ORIGIN", env)
        return stage.encode(dict(origin=argv[-1], probePassed=True, widths=[1440, 360], guides=stage.GUIDES))

    def test_requires_two_distinct_loopback_activations(self):
        for key in ("origin", "activation"):
            targets = [self.targets[0], {**self.targets[1], key: self.targets[0][key]}]
            with self.assertRaises(ValueError):
                stage.check_subject(targets, self.files)
        for origin in ("https://bugsnitch.com", "http://127.0.0.1:1/", "http://127.0.0.1:123@host:80"):
            with self.assertRaises(ValueError):
                stage.loopback(origin)

    def test_stale_served_page_rejected(self):
        replies = [stage.encode(self.targets[0]), b'{"protocol":1,"status":"ready"}', b"stale"]
        with patch.object(stage, "fetch", side_effect=replies), self.assertRaisesRegex(ValueError, "served page"):
            stage.check_identity(self.targets[0], self.files)

    def test_activated_build_changes_during_journey(self):
        calls = []

        def fetch(url):
            for target in self.targets:
                if url.startswith(target["origin"]):
                    path = url[len(target["origin"]):]
                    if path == "/" + stage.IDENTITY:
                        calls.append(url)
                        if len(calls) == 4:
                            return stage.encode({**target, "activation": "c" * 32})
                        return stage.encode(target)
                    if path == "/readyz":
                        return b'{"protocol":1,"status":"ready"}'
                    return path.encode()
            self.fail("unexpected origin")

        with patch.dict(os.environ, DATABASE_URL="fixture", BUGSNITCH_OWNER_TOKEN="fixture", BUGSNITCH_PROBE_ORIGIN="fixture"):
            with patch.object(stage, "fetch", side_effect=fetch), patch.object(stage, "run", side_effect=self.journey):
                with self.assertRaisesRegex(ValueError, "Serving identity changed"):
                    stage.observe(self.targets, self.files, self.home)
        self.assertEqual(len(calls), 4)

    def test_partial_chrome_result_rejected(self):
        with patch.object(stage, "check_identity"), patch.object(stage, "run", return_value=b'{"probePassed":true}'):
            with self.assertRaisesRegex(ValueError, "Incomplete anonymous journey"):
                stage.observe(self.targets, self.files, self.home)

    def test_signature_key_and_receipt_bound(self):
        receipt = dict(
            version=1, scope="local anonymous release journeys", started=1, finished=2,
            files=self.files, targets=self.targets, widths=[1440, 360], guides=stage.GUIDES,
            identityStable=True, readiness=200, anonymousState=401, supervisorReportedOwnerIsolation=True,
        )
        proof = stage.sign(self.home, receipt, self.home)
        pin = proof["observerSha256"]
        self.assertFalse((self.home / "observer.key").exists())
        self.assertEqual(stage.verify(self.home, pin), proof["receiptSha256"])
        with self.assertRaisesRegex(ValueError, "Unexpected observer key"):
            stage.verify(self.home, "0" * 64)
        (self.home / "receipt.json").write_bytes(stage.encode({**receipt, "finished": 3}) + b"\n")
        with self.assertRaises(subprocess.CalledProcessError):
            stage.verify(self.home, pin)

    def test_error_shuts_down_started_child(self):
        with self.assertRaisesRegex(RuntimeError, "failed probe"):
            with stage.process([sys.executable, "-c", "import time; time.sleep(60)"], stage.clean(self.home)) as child:
                raise RuntimeError("failed probe")
        self.assertIsNotNone(child.poll())


if __name__ == "__main__":
    unittest.main()
