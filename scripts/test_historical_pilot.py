# SPDX-License-Identifier: MPL-2.0
"""Contract, negative controls and clock tests. No network or upstream trees needed."""

import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

D = runpy.run_path(str(Path(__file__).with_name("pilot-delivery.py")))
H = D["history"]
sha, encode = D["sha"], D["encode"]


class Historical(unittest.TestCase):
    def test_public_corpus_and_retired_requirements(self):
        cases = H["cases"]()
        self.assertEqual(len(cases), 26)
        for case in cases:
            H["lookup"](case)
            self.assertNotEqual(case["base"], case["reference"])
            self.assertTrue(case["classes"] and case["definitions"])
        retired = json.loads(H["SPEC"].with_name("retired-regressions.json").read_bytes())
        self.assertTrue(retired.keys() <= {c["id"] for c in cases})
        self.assertIn("n must be at least 0", retired["H02"])
        self.assertIn("new Version", retired["H21"])

    def test_isolate_only_named_body(self):
        original = b"prefix = 42\n@dec\ndef f(n=1): return n\nz = 3\n"
        valid = b"@dec\ndef f(n=1): return n+1\n"
        self.assertEqual(H["integrate"](original, ["f"], valid), original.replace(b"return n", b"return n+1"))
        for invalid in (
            b"x=2\n" + valid,
            valid + valid,
            valid.replace(b"@dec", b"@bad"),
            valid.replace(b"n=1", b"n=2"),
            b"class f: pass\n",
            b"",
        ):
            with self.assertRaises(ValueError):
                H["integrate"](original, ["f"], invalid)

    def test_nested_parser_rule_can_change_without_altering_signature(self):
        original = b"class C:\n class Inner:\n  rule = 'a'\n  def parse(self, s): return s\n"
        edit = original.replace(b"'a'", b"'b'").replace(b"return s", b"return s.strip()")
        self.assertEqual(H["integrate"](original, ["C"], edit), edit)
        for bad in (edit.replace(b"parse(", b"other("), edit.replace(b"rule", b"replacement")):
            with self.assertRaises(ValueError):
                H["integrate"](original, ["C"], bad)

    def test_same_questions_and_actual_failure_required(self):
        red = dict(suite="A", count=10, failures=1, errors=0)
        green = dict(red, failures=0)
        self.assertTrue(H["observed_green"](red, green))
        for after in (red, dict(green, suite="B"), dict(green, count=9), dict(green, errors=1)):
            self.assertFalse(H["observed_green"](red, after))
        self.assertFalse(H["observed_green"](green, green))

    def test_driver_settings_and_evidence_bound(self):
        job = dict(
            files=["repair.py"],
            common=dict(maxTurns=4, timeoutSeconds=90, model="m"),
            resultRef="refs/heads/factory-result",
        )
        result = dict(
            turns=4,
            maxTurns=4,
            timeoutSeconds=90,
            requestedModel="m",
            validation="isolated-syntax",
            evidence=[str(i) * 64 for i in range(5)],
        )
        H["check_driver"](job, result)
        self.assertEqual(H["settings"](job), H["settings"](dict(job, repository="/path")))
        for changes in (
            dict(turns=3, maxTurns=3),
            dict(requestedModel="x"),
            dict(timeoutSeconds=45),
            dict(evidence=["a" * 64] * 5),
            dict(validation="isolated-command"),
        ):
            with self.assertRaises(ValueError):
                H["check_driver"](job, dict(result, **changes))
        changed = dict(job, validate=["true"])
        self.assertNotEqual(H["settings"](job), H["settings"](changed))
        with self.assertRaises(ValueError):
            H["check_driver"](changed, result)

    def test_legacy_schedule_can_only_replay_external_attempts(self):
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path)
            raw = encode(dict(schema=1, manifest=sha(H["SPEC"].read_bytes()), jobs=[{"id": "H02"}]))
            (folder / "schedule.json").write_bytes(raw)
            H["schedule_at"](folder, sha(raw), "external")
            for pin, mode in ((sha(raw), "bugsnitch"), ("b" * 64, "external")):
                with self.assertRaises(ValueError):
                    H["schedule_at"](folder, pin, mode)

    def test_pairing_counts_every_attempt(self):
        rows = [
            dict(id=str(i), family="one", status=s)
            for i, s in enumerate(["passed", "failed", "held", "unknown"])
        ]
        a = dict(
            manifest="M",
            scheduleSha256="S",
            controlsSha256="C",
            python="3",
            graderSha256="G",
            scope="trial",
            disclosed=False,
            rows=rows,
            cases=4,
        )
        b = dict(a, rows=[dict(r, status="passed") for r in rows])
        result = H["comparison"](a, b)
        self.assertEqual(len(result["regressionQueue"]), 3)
        self.assertEqual(result["counts"]["second"], 3)
        for change in [
            dict(disclosed=True),
            dict(scheduleSha256="other"),
            dict(rows=rows[:-1]),
            dict(rows=list(reversed(rows))),
        ]:
            with self.assertRaises(ValueError):
                H["comparison"](a, dict(b, **change))

    def test_changed_build_or_unauthorized_scope_blocks_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = {"more_itertools/" + f: b"data" for f in ["__init__.py", "more.py", "recipes.py"]}
            root, files = D["build"](Path(tmp), package)
            D["verify_files"](root, files)
            (root / "more_itertools/more.py").write_bytes(b"drift")
            with self.assertRaises(ValueError):
                D["verify_files"](root, files)
            with self.assertRaises(ValueError):
                D["build"](Path(tmp), dict(package, extra=b"unexpected"))

    def test_independent_probe_requires_same_activation_and_real_booleans(self):
        subject = dict(build="b", activation="a")
        url = "http://127.0.0.1:12345"
        for data, end in (
            ([0, 1, 0, 1, 1], subject),
            (D["EXPECTED"], dict(subject, activation="b")),
            ([False] * 5, subject),
        ):
            with patch.dict(D["stage"], fetch=lambda _, i=iter([subject, data, end]): encode(next(i))):
                with self.assertRaises(ValueError):
                    D["observe"](url, subject)


class Watch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.subject = dict(build="release", activation="activation")
        record = dict(
            startedWatch=True,
            synthetic=True,
            events=[dict(action="restore-clean-activation", passed=True, observed=100, subject=self.subject)],
        )
        raw = encode(record)
        self.pin = self.head = sha(raw)
        (self.folder / "delivery.json").write_bytes(raw)
        self.log = self.folder / "synthetic.jsonl"

    def sample(self, elapsed, passed=True, at=None, gap=False):
        if at is None:
            at = 100 + elapsed
        probe = dict(
            subject=self.subject,
            observed=at,
            inputSha256=sha(encode(D["SAMPLES"])),
            values=[not passed, *D["EXPECTED"][1:]],
            passed=passed,
        )
        raw = encode(
            dict(
                at=at,
                elapsed=elapsed,
                previous=self.head,
                probe=probe,
                userExposures=None,
                synthetic=True,
                gap=gap,
                status="healthy" if passed else "recurrence",
            )
        )
        with self.log.open("ab") as file:
            file.write(raw + b"\n")
        self.head = sha(raw)

    def state(self, now):
        return D["watch_status"](self.folder, self.pin, self.head, now)["state"]

    def test_truncation_or_mutation_detected(self):
        self.sample(0)
        first = self.log.read_bytes()
        self.sample(900)
        self.assertEqual(self.state(1000), "in-progress")
        self.log.write_bytes(first)
        with self.assertRaises(ValueError):
            self.state(1000)
        self.log.write_bytes(first.replace(b"healthy", b"recurrence"))
        with self.assertRaises(ValueError):
            self.state(1000)

    def test_missing_interval_or_clock_jump_is_incomplete(self):
        self.sample(0)
        self.assertEqual(self.state(1100), "incomplete")
        self.sample(60, at=100 + D["WEEK"], gap=True)
        self.assertEqual(self.state(100 + D["WEEK"]), "incomplete")

    def test_detects_recurrence(self):
        self.sample(0, False)
        self.assertEqual(self.state(100), "recurrence")

    def test_completion_requires_both_clocks(self):
        for elapsed in range(0, D["WEEK"] + 1, D["INTERVAL"]):
            self.sample(max(0, elapsed - 1), at=100 + elapsed)
        self.assertEqual(self.state(100 + D["WEEK"]), "in-progress")
        self.sample(D["WEEK"], at=101 + D["WEEK"])
        self.assertEqual(self.state(101 + D["WEEK"]), "complete-synthetic")


if __name__ == "__main__":
    unittest.main()
