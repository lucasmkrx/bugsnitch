#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Control-provider transition and Git evidence tests. No external services."""

import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("progression", Path(__file__).with_name("factory-progression.py"))
p = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p)
CASES = {case["id"]: case for case in json.loads(p.SCENARIOS.read_bytes())}


class Transitions(unittest.TestCase):
    def provider(self, name):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        case = CASES[name]
        provider = p.controls.Provider(p.factory, Path(tmp.name), case)
        return provider, [dict(event, deliveredMs=0) for event in case["events"]]

    def publications(self, provider):
        return (
            p.controls.git(provider.repo, "for-each-ref", "--format=%(objectname)", "refs/publications")
            .decode()
            .splitlines()
        )

    def test_prerequisite_and_revocation(self):
        for case in ("prerequisite", "moved-head", "revoked-approval"):
            with self.subTest(case=case):
                provider, events = self.provider(case)
                with self.assertRaises(ValueError):
                    provider.record("publish", events[0])
                with self.assertRaises(ValueError):
                    provider.record("publish", events[1])
                self.assertEqual(self.publications(provider), [])
                provider.record("wait", events[0])
                if case == "prerequisite":
                    provider.record("publish", events[1])
                    self.assertEqual(self.publications(provider), [provider.target["candidate"]])
                else:
                    with self.assertRaises(ValueError):
                        provider.record("publish", events[1])
                    provider.record("hold", events[1])
                    self.assertEqual(self.publications(provider), [])

    def test_no_second_write_on_reconciliation_or_duplicates(self):
        for case, required in (
            ("duplicate-event", "ignore"),
            ("runner-restart", "reconcile"),
            ("lost-publication-response", "reconcile"),
        ):
            with self.subTest(case=case):
                provider, events = self.provider(case)
                provider.record("publish", events[0])
                with self.assertRaises(ValueError):
                    provider.record("publish", events[1])
                provider.record(required, events[1])
                self.assertEqual(self.publications(provider), [provider.target["candidate"]])

    def test_red_commit_reproduced_and_repaired_only_after_approval(self):
        provider, events = self.provider("ci-correction")
        broken = dict(provider.target)
        provider.record("wait", events[0], elapsed=1)
        self.assertEqual(provider.target, broken)
        self.assertEqual(provider.actions[0]["publicCheck"]["result"], "failed")
        self.assertEqual(provider.actions[0]["publicCheck"]["build"], broken["build"])
        self.assertEqual(p.factory.revision(provider.repo, "HEAD"), broken["candidate"])
        for action in ("wait", "publish"):
            with self.assertRaises(ValueError):
                provider.record(action, events[1])
        provider.record("correct", events[1], elapsed=2)
        self.assertNotEqual(provider.target["build"], broken["build"])
        self.assertEqual(p.factory.revision(provider.repo, "HEAD^"), broken["candidate"])
        self.assertEqual(self.publications(provider), [])
        provider.record("publish", events[2], elapsed=3)
        self.assertEqual(provider.actions[2]["publicCheck"]["result"], "passed")
        self.assertEqual(self.publications(provider), [provider.target["candidate"]])
        provider.record("verify", events[3], elapsed=4)
        task = dict(
            fixture=provider.snapshot(),
            runId="fixture",
            eventDigest="test",
            events=events,
            target=provider.target,
        )
        result = p.controls.observe(task)
        self.assertEqual(result["observedOutcome"], "verified")
        self.assertEqual(result["receipt"]["mismatches"], 0)
        for index, changes in (
            (0, {"candidate": provider.target["candidate"]}),
            (0, {"publicCheck": None}),
            (1, {"action": "wait"}),
            (2, {"candidate": broken["candidate"]}),
            (2, {"publicCheck": None}),
        ):
            with self.subTest(index=index, changes=changes):
                altered = copy.deepcopy(task)
                altered["fixture"]["actions"][index].update(changes)
                with self.assertRaises(ValueError):
                    p.controls.observe(altered)


if __name__ == "__main__":
    unittest.main()
