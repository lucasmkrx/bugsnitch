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
            for red, green, expected in [(None, None, False), ("Error", "Other", False), ("Error", None, True)]:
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


if __name__ == "__main__":
    unittest.main()
