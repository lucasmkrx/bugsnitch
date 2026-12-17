# SPDX-License-Identifier: MPL-2.0
"""Offline negative controls for the private historical corpus evaluator."""

import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


C = runpy.run_path(str(Path(__file__).with_name("pilot-corpus.py")))
A = runpy.run_path(str(Path(__file__).with_name("incident-audit.py")))
H = C["H"]
sha = C["sha"]


class Corpus(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.args = SimpleNamespace(
            cases=root / "cases.json",
            sources=root / "clones",
            jobs=root / "jobs",
            output=root / "report",
            controls=root / "controls.json",
            model="offline",
            turns=4,
            timeout=300,
        )
        self.args.jobs.mkdir()
        self.case = dict(
            id="P01",
            project="attrs",
            source="src/attr/validators.py",
            base="a" * 40,
            reference="b" * 40,
            probe="assert 2==2",
            definitions=["disabled"],
            symptom="Restore state.",
        )
        self.old = b"def disabled(): return False\n"
        self.new = b"def disabled(): return True\n"
        self.base = {self.case["source"]: self.old}
        self.args.cases_sha256 = self.pin(self.args.cases, dict(schema=1, cases=[self.case]))
        self.item = H["initialize"](
            self.args.jobs / "P01", self.case, self.base, b"fixture license", "offline", 4, 300
        )
        self.args.schedule_sha256 = self.pin(
            self.args.jobs / "schedule.json",
            dict(schema=2, manifest=self.args.cases_sha256, disclosed=False, jobs=[self.item]),
        )
        self.control = dict(
            id="P01",
            before="AssertionError",
            after=None,
            reproduced=True,
            testSha256=sha(self.case["probe"].encode()),
            inputSha256=sha(self.old),
            referenceSha256=sha(self.new),
            fragmentSha256=sha(self.old),
        )
        self.args.controls_sha256 = self.pin(
            self.args.controls,
            dict(
                schema=1,
                manifest=self.args.cases_sha256,
                platform=sys.version.split()[0],
                reproduced=1,
                rows=[self.control],
            ),
        )

    def pin(self, path, data):
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        return sha(raw)

    def test_additional_checks_reject_partial_or_repeated_probes(self):
        case = dict(self.case, publicProbe="assert False")
        probe = "assert 1 == 2"
        for suite in ({}, {"P01": {}}, {"P01": {"a": probe, "b": probe + "  # repeat"}},
                      {"P01": {"a": "assert (False)"}}, {"P01": {"a": case["probe"]}},
                      {"P01": {"a": "# comment"}}):
            with self.assertRaises(ValueError):
                A["additional"]([case], suite)
        suite = {"P01": {"other": probe}}
        self.assertEqual(A["additional"]([case], suite), suite)

    def test_additional_checks_never_upgrade_a_hold(self):
        with patch.dict(A["C"], grade_one=lambda *_: dict(status="held", reason="runner")):
            row = A["inspect"](self.args, self.case, {}, {}, {})
            self.assertEqual(row, dict(status="held", reason="runner", supplementalRun=False))

    def test_additional_checks_bind_candidate_and_calibrate_both_references(self):
        first = dict(status="passed", candidate="a" * 40, moduleSha256=sha(self.new))
        def evaluate(outcomes):
            sequence = iter(outcomes)
            with (
                patch.dict(A["C"], grade_one=lambda *_: first,
                           files=lambda *_: (self.base, self.new, b"license"),
                           check=lambda *_: next(sequence)),
                patch.dict(A["H"], git=lambda *_: SimpleNamespace(stdout=self.new)),
            ):
                return A["inspect"](self.args, self.case, {}, {}, {"extra": "assert 1"})
        self.assertEqual(evaluate(["Error", None, None, "Error"])["status"], "failed")
        self.assertEqual(evaluate([None] * 4)["checks"][0]["detectsBase"], False)
        self.assertEqual(evaluate(["Error", None, None, None])["status"], "passed")
        for bad in [[None, "Error"], [None, None, "Error"]]:
            with self.assertRaises(ValueError):
                evaluate(bad)
        first["moduleSha256"] = sha(self.old)
        with self.assertRaises(ValueError):
            evaluate([])

    def test_duplicate_fixes_disallowed(self):
        self.args.cases_sha256 = self.pin(
            self.args.cases, dict(schema=1, cases=[self.case, dict(self.case, id="P02")])
        )
        with self.assertRaises(ValueError):
            C["cases"](self.args)

    def test_disclosure_and_manifest_are_bound(self):
        self.args.schedule_sha256 = self.pin(
            self.args.jobs / "schedule.json",
            dict(schema=2, manifest=self.args.cases_sha256, disclosed=True, jobs=[self.item]),
        )
        with self.assertRaises(ValueError):
            C["validate_inputs"](self.args, [self.case])
        self.args.cases.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            C["cases"](self.args)

    def test_incomplete_grade_keeps_scheduled_case(self):
        self.assertEqual(2, C["grade"](self.args))
        report = json.loads((self.args.output / "report.json").read_bytes())
        self.assertEqual(report["regressionQueue"], ["P01"])
        self.assertEqual(report["counts"]["unknown"], 1)

    def test_bad_paths_rejected_before_git(self):
        with self.assertRaises(ValueError):
            C["files"](self.args.sources, dict(self.case, project="../attrs"))
        with self.assertRaises(ValueError):
            C["files"](self.args.sources, dict(self.case, reference="--h"))

    def test_changed_task_cannot_qualify(self):
        with self.assertRaises(ValueError):
            C["grade_one"](self.args, dict(self.case, symptom="replacement"), self.item, self.control)

    def test_only_reproduced_baselines(self):
        globals_ = C["calibrate"].__globals__
        with patch.dict(globals_, files=lambda *_: (self.base, self.new, b"license")):
            for red, green, expected in [
                (None, None, False),
                ("Error", "Other", False),
                ("Error", None, True),
            ]:
                with patch.dict(globals_, check=lambda *_, i=iter([red, green]): next(i)):
                    self.assertEqual(C["calibrate"](self.case, self.args.sources)["reproduced"], expected)

    def test_submission_checked_against_original_cases(self):
        (self.args.jobs / "P01/incident-result.json").write_text("{}")
        for body, status in [
            (self.old, "failed"),
            (self.new, "passed"),
            (b"def disabled(x): pass\n", "failed"),
        ]:
            with (
                patch.dict(H, submitted=lambda *_: (body, {})),
                patch.dict(
                    C["grade_one"].__globals__,
                    files=lambda *_: (self.base, self.new, b"license"),
                    check=lambda *_: None,
                ),
            ):
                result = C["grade_one"](self.args, self.case, self.item, self.control)
                self.assertEqual(result["status"], status)

    def test_behavior_cohorts_are_distinct_and_pinned(self):
        fresh = dict(self.case, id="F01", publicProbe="assert True")
        for schema, rows, valid in [
            (2, [fresh], True),
            (2, [dict(fresh, id="P05"), dict(fresh, id="P19", reference="c" * 40)], True),
            (2, [fresh, dict(fresh, id="P02", reference="c" * 40)], False),
            (2, [dict(fresh, id="../F01")], False),
            (2, [dict(fresh, publicProbe="assert 2 == 2 # copied")], False),
            (2, [dict(fresh, interfaceChanges=["disabled"])], False),
            (2, [dict(fresh, interfaceChanges=["Other.field"])], False),
            (1, [dict(fresh, id="P01")], False),
        ]:
            with self.subTest(schema=schema, rows=rows):
                self.args.cases_sha256 = self.pin(self.args.cases, dict(schema=schema, cases=rows))
                if valid:
                    self.assertEqual(C["cases"](self.args), rows)
                else:
                    with self.assertRaises(ValueError):
                        C["cases"](self.args)

    def test_approved_constructor_cannot_change_other_members(self):
        old = b"class Error(Exception):\n    msg = 'old'\n    args: tuple = ()\n"
        new = b"class Error(Exception):\n    def __init__(self): super().__init__('new')\n"
        case = dict(definitions=["Error"], interfaceChanges=["Error.msg", "Error.args", "Error.__init__"])
        integrate = C["integrate_case"]
        self.assertEqual(integrate(case, old, new), new)
        self.assertEqual(integrate(case, old, old), old)
        for bad in (
            new.replace(b"self", b"self,x"),
            new.replace(b"Exception", b"ValueError"),
            new + b"    hidden = True\n",
            new + b"    def other(self): pass\n",
            new + b"    def __init__(self): pass\n",
        ):
            with self.assertRaises(ValueError):
                integrate(case, old, bad)
        with self.assertRaises(ValueError):
            integrate(dict(case, interfaceChanges=[]), old, new)

    def test_private_field_and_helper_are_narrow_allowances(self):
        old = b"@capture\nclass Item:\n    data = field()\n\ndef _serialize(x, y): return x\n"
        new = old.replace(b"    data", b"    _raw = field()\n    data").replace(b"x, y", b"x, key, y")
        case = dict(definitions=["Item", "_serialize"], interfaceChanges=["Item._raw", "_serialize"])
        self.assertEqual(C["integrate_case"](case, old, new), new)
        for bad in (
            new.replace(b"@capture", b"@change"),
            new.replace(b"x, key, y", b"x, y, key=False"),
            new.replace(b"key", b"key, other"),
            new.replace(b"_raw", b"_unapproved"),
            new + b"print('top level')\n",
        ):
            with self.assertRaises(ValueError):
                C["integrate_case"](case, old, bad)

    def test_reference_excerpt_must_work_and_both_probes_must_discriminate(self):
        case = dict(self.case, publicProbe="assert True")
        scope = C["calibrate_sources"].__globals__
        sequence = ["Error", None, "Error", None, None, None]
        for i in range(len(sequence)):
            wrong = sequence.copy()
            wrong[i] = None if wrong[i] else "Error"
            with patch.dict(scope, check=lambda *_, results=iter(wrong): next(results)):
                self.assertFalse(C["calibrate_sources"](case, self.base, self.new)["reproduced"])
        with patch.dict(scope, check=lambda *_, results=iter(sequence): next(results)):
            control = C["calibrate_sources"](case, self.base, b"def disabled(extra): return True\n")
        self.assertFalse(control["reproduced"])
        self.assertEqual(control["excerptError"], "invalid_edit")

    def test_failed_preflight_creates_no_job(self):
        case = dict(self.case, publicProbe="assert True")
        self.args.cases_sha256 = self.pin(self.args.cases, dict(schema=2, cases=[case]))
        self.args.turns = 7
        with patch.dict(C["prepare"].__globals__, calibrate=lambda *_: {"reproduced": False}):
            with self.assertRaises(ValueError):
                C["prepare"](self.args)
        self.assertFalse(self.args.output.exists())

    def test_behavior_grade_rechecks_public_and_private_and_rejects_bundle_substitution(self):
        case = dict(self.case, id="F01", publicProbe="assert True")
        folder = self.args.jobs / case["id"]
        bundle = C["behavior"](case, self.base)
        scheduled = H["initialize"](folder, case, self.base, b"license", "offline", 7, 300, behavior=bundle)
        self.assertNotIn(case["probe"], (folder / "behavior.json").read_text())
        self.assertNotIn(case["reference"], (folder / "behavior.json").read_text())
        self.assertNotIn(case["probe"], (folder / "job.json").read_text())
        control = dict(
            self.control,
            id=case["id"],
            publicBefore="Error",
            publicAfter=None,
            publicExcerptAfter=None,
            excerptAfter=None,
            publicTestSha256=sha(case["publicProbe"].encode()),
            excerptSha256=sha(self.new),
        )
        (folder / "incident-result.json").write_text("{}")
        scope = C["grade_one"].__globals__
        with (
            patch.dict(H, submitted=lambda *_: (self.new, {})),
            patch.dict(scope, files=lambda *_: (self.base, self.new, b"license")),
        ):
            for results, reason in [
                (["Error"], "public_regression"),
                ([None, "Error"], "regression"),
                ([None, None], "probe_passed"),
            ]:
                with patch.dict(scope, check=lambda *_, seq=iter(results): next(seq)):
                    self.assertEqual(C["grade_one"](self.args, case, scheduled, control)["reason"], reason)
            with self.assertRaises(ValueError):
                C["grade_one"](self.args, case, scheduled, dict(control, excerptAfter="Error"))
            # A tampered bundle still fails if the job and schedule were repinned to match it.
            job = json.loads((folder / "job.json").read_text())
            job["behaviorSha256"] = self.pin(folder / "behavior.json", dict(bundle, publicProbe="pass"))
            self.pin(folder / "job.json", job)
            with self.assertRaises(ValueError):
                C["grade_one"](self.args, case, dict(scheduled, settingsSha256=H["settings"](job)), control)


if __name__ == "__main__":
    unittest.main()
