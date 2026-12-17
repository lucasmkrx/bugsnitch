# SPDX-License-Identifier: MPL-2.0
"""Offline contract tests for the public production monitor."""

import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location("health", Path(__file__).with_name("production-health.py"))
health = importlib.util.module_from_spec(spec)
spec.loader.exec_module(health)
PIN = "c" * 64


class AnonymousTransport(unittest.TestCase):
    def test_resolve_runtime_before_creating_disposable_browser_profile(self):
        runtime = str(Path(__file__).resolve())
        with (
            patch.object(health.subprocess, "check_output", return_value=runtime + "\n") as resolve,
            patch.object(health.subprocess, "run") as launch,
        ):
            launch.return_value.returncode = 1
            with self.assertRaises(health.ContractFailure):
                health.browser()
            self.assertEqual(resolve.call_args[0][0], ["node", "-p", "process.execPath"])
            self.assertEqual(launch.call_args[0][0][0], runtime)
            env = launch.call_args[1]["env"]
            self.assertEqual(set(env), {"PATH", "HOME", "TMPDIR"})
            self.assertEqual(env["HOME"], env["TMPDIR"])
            self.assertFalse(Path(env["HOME"]).exists())

    def test_never_reads_anonymous_workspace_body_or_follows_redirect(self):
        for status in (401, 200, 302):
            response = MagicMock(code=status)
            with patch.object(health, "build_opener") as opener:
                opener.return_value.open.return_value = response
                if status == 401:
                    self.assertIsNone(health.fetch("/api/v1/state", 401))
                else:
                    with self.assertRaises(health.ContractFailure):
                        health.fetch("/api/v1/state", 401)
                request = opener.return_value.open.call_args[0][0]
                self.assertEqual(request.full_url, "https://bugsnitch.com/api/v1/state")
                self.assertEqual(request.get_method(), "GET")
                self.assertEqual(set(dict(request.header_items())), {"Cache-control"})
                self.assertIsInstance(opener.call_args[0][1], health.NoRedirect)
                response.read.assert_not_called()


def fixtures(path, expected=200):
    return {
        ("/readyz", 200): b'{"status":"ready","protocol":1}',
        ("/api/v1/state", 401): None,
        ("/", 200): b'<script type="module" src="/assets/home-abc.js"></script>',
        ("/app/", 200): b'<script src="/assets/app-def.js" type="module"></script>',
        ("/assets/home-abc.js", 200): b"homepage()",
        ("/assets/app-def.js", 200): b"app()",
    }[(path, expected)]


class Probe(unittest.TestCase):
    def setUp(self):
        fetch = patch.object(health, "fetch", side_effect=fixtures)
        browser = patch.object(health, "browser")
        self.fetch, self.browser = fetch.start(), browser.start()
        self.addCleanup(fetch.stop)
        self.addCleanup(browser.stop)

    def test_valid_portal(self):
        data = health.observe()
        self.assertEqual(data["state"], "passed")
        self.assertEqual(set(data), health.FIELDS)
        self.assertTrue(health.is_hash(data["clientSha256"]))
        self.browser.assert_called_once_with()
        self.assertEqual(self.fetch.call_count, 10)

    def test_never_fetch_nonlocal_asset_or_start_browser_without_fingerprint(self):
        for value in (
            "https://other.invalid/entry.js",
            "/api/private",
            "/assets/../admin.js",
            "//host/abc.js",
            "",
        ):
            self.fetch.side_effect = lambda path, expected=200: (
                f'<script type="module" src="{value}"></script>'.encode()
                if path == "/"
                else fixtures(path, expected)
            )
            self.assertEqual(health.observe()["state"], "unknown")
        self.browser.assert_not_called()

    def test_invalid_protocol_or_public_workspace_fails(self):
        self.fetch.side_effect = [b'{"status":"ready","protocol":true}']
        self.assertEqual(health.observe()["state"], "failed")
        self.fetch.side_effect = [fixtures("/readyz"), health.ContractFailure()]
        data = health.observe()
        self.assertEqual((data["check"], data["state"]), ("state-denial", "failed"))
        self.browser.assert_not_called()

    def test_browser_failure_or_timeout_does_not_leak_page_content(self):
        for failure, state in (
            (health.ContractFailure("private"), "failed"),
            (subprocess.TimeoutExpired("private", 2), "unknown"),
        ):
            self.browser.side_effect = failure
            data = health.observe()
            self.assertEqual(data["state"], state)
            self.assertNotIn("private", json.dumps(data))

    def test_changed_asset_during_probe_is_uncertain(self):
        def change():
            self.fetch.side_effect = lambda path, expected=200: (
                b"updated()" if path == "/assets/app-def.js" else fixtures(path, expected)
            )

        self.browser.side_effect = change
        data = health.observe()
        self.assertEqual((data["state"], data["check"]), ("unknown", "identity"))

    def test_clock_jump_is_uncertain(self):
        with patch.object(health.time, "time", side_effect=[8000, 7999]):
            self.assertEqual(health.observe()["state"], "unknown")


class Weekly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.start = 100000 * health.INTERVAL
        self.end = self.start + health.WEEK
        self.contract = health.probe_hash()

    def sample(self, idx, slot=None, offset=780, **overrides):
        path = self.root / str(idx) / "receipt.json"
        path.parent.mkdir(exist_ok=True)
        at = self.start + (idx if slot is None else slot) * health.INTERVAL + offset
        row = dict(
            schema=1,
            origin=health.ORIGIN,
            clientSha256=PIN,
            probeSha256=self.contract,
            state="passed",
            check="complete",
            startedAt=at,
            finishedAt=at + 10,
        )
        row.update(overrides)
        path.write_text(json.dumps(row))
        return path

    def assess(self, now=None):
        return health.assess(self.root, self.start, PIN, now or self.end)

    def test_no_data_is_incomplete(self):
        data = self.assess()
        self.assertEqual(data["missingElapsedSlots"], 336)
        self.assertEqual(data["state"], "incomplete")

    def test_full_week_and_no_claim_of_user_traffic(self):
        for i in range(336):
            self.sample(i)
        result = self.assess()
        self.assertEqual((result["state"], result["coveredSlots"]), ("complete-synthetic", 336))
        self.assertIsNone(result["userExposures"])
        self.assertEqual(self.assess(self.end - 1)["state"], "in-progress")
        self.sample(4, slot=3)
        self.assertEqual(self.assess()["missingElapsedSlots"], 1)
        self.assertEqual(self.assess()["state"], "incomplete")
        self.sample(4, offset=1770)
        result = self.assess()
        self.assertEqual(result["coveredSlots"], 336)
        self.assertGreater(result["longestGapSeconds"], 2700)
        self.assertEqual(result["state"], "incomplete")

    def test_wrong_or_missing_identity_and_malformed_evidence(self):
        self.sample(0, clientSha256=None)
        self.sample(1, clientSha256="d" * 64)
        self.sample(2, probeSha256="0" * 64)
        self.sample(3, state="unknown", check="identity")
        self.sample(4).write_text('{"schema": 1, "schema": 2}')
        self.sample(5, finishedAt=self.start)
        self.sample(6, schema=True)
        result = self.assess()
        self.assertEqual(result["state"], "incomplete")
        self.assertEqual(result["uncertain"], 4)
        self.assertEqual(result["invalidFiles"], 3)
        self.assertEqual(result["coveredSlots"], 0)

    def test_failed_probe_survives_later_retries(self):
        for i in (6, -1, 1, 336):
            self.sample(i, state="failed", check="browser")
        self.sample(99, slot=1)
        result = self.assess()
        self.assertEqual((result["state"], result["failures"]), ("failed", 2))
        self.assertEqual(result["firstFailureAt"], self.start + health.INTERVAL + 780)

    def test_reject_invalid_window_or_pin(self):
        for start, pin in ((self.start + 1, PIN), (self.end + 1800, PIN), (self.start, "a")):
            with self.assertRaises(ValueError):
                health.assess(self.root, start, pin, self.end)


if __name__ == "__main__":
    unittest.main()
