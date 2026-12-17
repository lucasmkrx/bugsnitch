# SPDX-License-Identifier: MPL-2.0
"""Offline dispatch smoke tests against a temporary driver double. No provider process."""

import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
B = runpy.run_path(str(HERE / "incident-batch.py"))
H = B["H"]
DRIVER = r"""
from pathlib import Path
import hashlib, os, json, runpy, sys
repo = Path.cwd()
folder = repo.parent
intent = json.loads((folder / "batch-intent.json").read_text())
assert "OPENAI_API_KEY" not in os.environ
assert sys.argv[-1]=="--allow-live"
job = json.loads(Path(os.environ["FACTORY_JOB"]).read_text())
assert job["repository"]==str(repo)
with (folder / "invocations").open("a") as stream:
    stream.write("attempt\n")
mode = (folder.parent.parent / "mode").read_text()
if mode == "interrupt":
    sys.exit(3)
result = dict(schema=1, turns=3, elapsedSeconds=0.5, status=mode, reason="provider_unavailable",
              costUsd=None, costBasis=None)
if mode == "passed":
    H = runpy.run_path(HISTORY)
    git = H["git"]
    (repo / "repair.py").write_text("def f(x): return x // 60\n")
    git(repo, "add", "--", "repair.py")
    git(repo, "commit", "-qm", "candidate")
    candidate=H["EVAL"]["revision"](repo,"HEAD")
    git(repo,"update-ref",job["resultRef"],candidate)
    git(repo,"restore","-s",job["base"],"--worktree","--staged","repair.py")
    git(repo,"update-ref","HEAD",job["base"])
    result.update(**intent["tools"],base=job["base"],attempt="x",candidate=candidate,reason="reviewed_candidate",
                  reviews=1,models=[],validation="isolated-syntax",requestedModel="double",maxTurns=3,
                  timeoutSeconds=30,evidence=[str(i)*64 for i in range(4)])
with (folder / "incident-result.json").open("x") as stream:
    json.dump(result,stream)
sys.exit({"passed":0, "failed":1, "held":2}[mode])
"""


class Batch(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        home = Path(work.name).resolve()
        self.mode = home / "mode"
        self.mode.write_text("passed")
        driver = home / "stub.py"
        driver.write_text("HISTORY = " + repr(str(HERE / "historical-pilot.py")) + "\n" + DRIVER)
        replace = patch.dict(B["main"].__globals__, DRIVER=driver)
        replace.start()
        self.addCleanup(replace.stop)
        self.root = home / "jobs"
        rows = []
        for key in ("P01", "P02"):
            case = dict(id=key, source="file.py", definitions=["f"], symptom="Report whole minutes")
            rows.append(
                H["initialize"](
                    self.root / key, case, {"file.py": b"def f(x): return x\n"}, b"license", "double", 3, 30
                )
            )
        self.schedule = dict(schema=2, manifest="a" * 64, jobs=rows, disclosed=False)
        self.save()
        self.live = ["--binary", sys.executable, "--codex", sys.executable, "--allow-live"]

    def save(self):
        raw = json.dumps(self.schedule).encode()
        (self.root / "schedule.json").write_bytes(raw)
        self.pin = H["sha"](raw)

    def invoke(self, *flags, budget=6):
        command = ["--jobs", str(self.root), "--schedule-sha256", self.pin, "--max-turns", str(budget), *flags]
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), patch.dict(os.environ, OPENAI_API_KEY="must-not-leak"):
            code = B["main"](command)
        result = json.loads(buffer.getvalue())
        self.assertEqual(code, 0 if result["state"] in ("dry-run", "finished", "paused") else 2)
        return result

    def test_read_only_dry_run(self):
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*") if p.is_file()}
        report = self.invoke()
        self.assertEqual(report["state"], "dry-run")
        self.assertEqual(report["plannedTurns"], 6)
        self.assertIsNone(report["billedUsd"])
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob("*") if p.is_file()})

    def test_whole_schedule_before_spending(self):
        self.assertEqual(self.invoke(*self.live, budget=5)["reason"], "turn_budget_exceeded")
        self.assertEqual(self.invoke(*self.live, "--limit", "1", budget=3)["reason"], "turn_budget_exceeded")
        (self.root / "P02/repo/repair.py").write_text("changed")
        self.assertEqual(self.invoke(*self.live)["reason"], "snapshot_mismatch")
        self.assertFalse(list(self.root.glob("*/batch-intent.json")))

    def test_budget_reserves_worst_case_for_corrections(self):
        path = self.root / "P02/job.json"
        job = json.loads(path.read_text())
        for limit in (6, 7, 8):
            job["common"]["maxTurns"] = limit
            path.write_text(json.dumps(job))
            self.schedule["jobs"][1]["settingsSha256"] = H["settings"](job)
            self.save()
            if limit == 7:
                self.assertEqual(self.invoke(budget=10)["plannedTurns"], 10)
                self.assertEqual(self.invoke(*self.live, budget=9)["reason"], "turn_budget_exceeded")
            else:
                self.assertEqual(self.invoke(budget=20)["reason"], "invalid_limits")
        self.assertFalse(list(self.root.glob("*/batch-intent.json")))

    def test_pinned_job_and_scope(self):
        path = self.root / "P02/job.json"
        job = json.loads(path.read_text())
        job["common"]["maxTurns"] = 4
        path.write_text(json.dumps(job))
        self.assertEqual(self.invoke(*self.live)["reason"], "job_mismatch")
        job["validate"] = ["/bin/true"]
        self.schedule["jobs"][1]["settingsSha256"] = H["settings"](job)
        path.write_text(json.dumps(job))
        self.save()
        self.assertEqual(self.invoke(*self.live)["reason"], "job_mismatch")
        self.assertFalse(list(self.root.glob("*/batch-intent.json")))

    def test_bad_schedule(self):
        self.pin = "b" * 64
        self.assertEqual(self.invoke(*self.live)["reason"], "schedule_mismatch")
        self.schedule["schema"] = 1
        self.save()
        self.assertEqual(self.invoke(*self.live)["reason"], "invalid_schedule")
        self.schedule["schema"] = 2
        for key in ("p01", "../bad"):
            self.schedule["jobs"][1]["id"] = key
            self.save()
            self.assertEqual(self.invoke(*self.live)["reason"], "invalid_ids")

    def test_exclusion(self):
        fd = os.open(self.root, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(self.invoke(*self.live)["state"], "stopped")
        self.assertFalse(list(self.root.glob("*/batch-intent.json")))

    def test_pause_resume_and_no_repeat(self):
        a = self.invoke(*self.live, "--limit", "1")
        self.assertEqual(a["state"], "paused", a)
        self.assertEqual([row["status"] for row in a["audit"]], ["passed", "pending"])
        for _ in range(2):
            result = self.invoke(*self.live)
            self.assertEqual(result["state"], "finished", result)
        for key in ("P01", "P02"):
            self.assertEqual((self.root / key / "invocations").read_text(), "attempt\n")

    def test_changed_receipt(self):
        self.assertEqual(self.invoke(*self.live, "--limit", "1")["state"], "paused")
        with (self.root / "P01/incident-result.json").open("a") as f:
            f.write(" ")
        self.assertEqual(self.invoke(*self.live)["reason"], "receipt_changed")
        self.assertFalse((self.root / "P02/invocations").exists())

    def test_driver_stopped_after_intent(self):
        self.mode.write_text("interrupt")
        self.assertEqual(self.invoke(*self.live)["state"], "stopped")
        self.assertEqual(self.invoke(*self.live)["reason"], "ambiguous_prior_state")
        self.assertEqual((self.root / "P01/invocations").read_text(), "attempt\n")

    def test_preexisting_receipt_stops_dispatch(self):
        (self.root / "P02/incident-result.json").touch()
        self.assertEqual(self.invoke(*self.live)["reason"], "ambiguous_prior_state")
        self.assertFalse(list(self.root.glob("*/invocations")))

    def test_provider_error(self):
        self.mode.write_text("failed")
        report = self.invoke(*self.live)
        self.assertEqual(report["state"], "failed", report)
        self.assertEqual(report["audit"][0]["reason"], "provider_unavailable")
        self.assertEqual(self.invoke(*self.live)["reason"], "prior_stop")
        self.assertFalse((self.root / "P02/invocations").exists())

    def test_review_hold(self):
        self.mode.write_text("held")
        report = self.invoke(*self.live)
        self.assertEqual(report["state"], "held")
        self.assertEqual(self.invoke(*self.live)["reason"], "prior_stop")
        self.assertFalse((self.root / "P02/invocations").exists())
        self.assertEqual(self.invoke(*self.live, "--acknowledge-stop", "f" * 64)["reason"], "prior_stop")
        self.mode.write_text("passed")
        result = self.invoke(*self.live, "--acknowledge-stop", report["audit"][0]["receiptSha256"])
        self.assertEqual(result["state"], "finished")
        self.assertEqual([row["status"] for row in result["audit"]], ["held", "passed"])
        self.assertTrue(result["audit"][0]["acknowledged"])
        self.assertEqual((self.root / "P01/invocations").read_text(), "attempt\n")

    def test_unrecognized_acknowledgment(self):
        report = self.invoke(*self.live, "--acknowledge-stop", "b" * 64)
        self.assertEqual(report["reason"], "unknown_acknowledgment")
        self.assertFalse(list(self.root.glob("*/invocations")))


if __name__ == "__main__":
    unittest.main()
