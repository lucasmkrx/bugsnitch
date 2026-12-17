# SPDX-License-Identifier: MPL-2.0
"""Offline protocol test using the installed Bugsnitch runner and a scripted Codex."""
import importlib.util
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().with_name("incident-driver.py")
BINARY = Path(os.environ.get("BUGSNITCH_INCIDENT_BINARY", SCRIPT.parents[1] / "bin/bugsnitch")).resolve()
SPEC = importlib.util.spec_from_file_location("driver", SCRIPT)
driver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(driver)
FIXTURE = r'''
import json, os, sys, time
from pathlib import Path
if sys.argv[1:] == ["--version"]:
    print("codex-cli 0.171.0-alpha.13")
    sys.exit()
assert sys.argv[1:4] == ["app-server", "--listen", "stdio://"]
assert not any(k in os.environ for k in ("GH_TOKEN", "OPENAI_API_KEY", "BUGSNITCH_HOME", "FACTORY_JOB",
                                         "BUGSNITCH_GITHUB_READ_TOKEN", "SSH_AUTH_SOCK", "GIT_CONFIG_GLOBAL"))
assert {'forced_login_method="chatgpt"', 'model_provider="openai"', 'web_search="disabled"',
        'mcp_servers={}', 'shell_environment_policy.inherit="none"'} <= set(sys.argv)
disabled = {value for flag, value in zip(sys.argv, sys.argv[1:]) if flag == "--disable"}
assert {"apps", "plugins", "hooks", "shell_tool", "browser_use", "computer_use", "multi_agent",
        "multi_agent_v2", "code_mode", "in_app_browser"} <= disabled
assert Path(os.environ["CODEX_HOME"]) == Path(os.environ["HOME"]) / "fixture-profile"
tid = "private-thread-" + str(os.getpid())
turn = "private-turn"
def send(v):
    print(json.dumps(v), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if "id" not in req:
        continue
    method, params = req["method"], req["params"]
    if method == "initialize":
        result = {}
    elif method == "account/read":
        assert params["refreshToken"] is False
        result = {"account": {"type": "chatgpt"}}
    elif method == "mcpServerStatus/list":
        result = {"data": []}
    elif method == "model/list":
        result = {"data": [{"id": "fixture", "model": "fixture", "isDefault": True}]}
    elif method == "thread/start":
        assert params["sandbox"] == "read-only" and params["ephemeral"] and params["approvalPolicy"] == "never"
        directive = params["developerInstructions"]
        result = {"thread": {"id": tid}, "model": "fixture", "modelProvider": "openai",
                  "cwd": params["cwd"], "sandbox": {"type": "readOnly"}, "approvalPolicy": "never"}
    elif method == "turn/start":
        result = {"turn": {"id": turn}}
    else:
        sys.exit(1)
    send({"id": req["id"], "result": result})
    if method != "turn/start":
        continue
    prompt = params["input"][0]["text"]
    assert "HIDDEN_TEXT" not in prompt
    if mode == "hang":
        time.sleep(60)
    if "complete UTF-8 replacement" in directive:
        path = "LICENSE" if mode == "scope" else "repair.py"
        content = "invalid =\n" if mode == "syntax" else "def minutes(s): return s // 60\n"
        if mode == "behavior-repeat" or (mode == "behavior" and "public behavior check failed twice" not in prompt):
            content = "def minutes(s): return s // 61\n"
        if mode == "interface" and "first edit violated" not in prompt:
            content = "def minutes(s, extra=None): return s // 60\n"
        if mode in ("first", "second", "repeat") and "private finding" not in prompt:
            content = "def minutes(s): return s // 61\n"
        answer = json.dumps({"summary": "private patch", "edits": [{"path": path, "content": content}]})
    elif "Independently" in directive:
        findings = []
        deep = "test the reasoning" in directive
        if mode == "repeat" or mode == "dispute" and deep or (
            "// 61" in prompt and ((mode == "first" and not deep) or (mode == "second" and deep))
        ):
            findings.append({"severity": "important", "location": "repair.py", "rationale": "private finding"})
        answer = json.dumps({"summary": "private review", "findings": findings})
    else:
        answer = "private plan"
    common = {"threadId": tid, "turnId": turn}
    if mode != "unmetered":
        send({"method": "thread/tokenUsage/updated", "params": dict(common,
              tokenUsage={"total": {"inputTokens": 41, "outputTokens": 6}})})
    send({"method": "item/completed", "params": dict(common,
          item={"type": "agentMessage", "text": answer, "phase": "final_answer"})})
    send({"method": "turn/completed", "params": dict(common, turn={"id": turn, "status": "completed"})})
'''


class Driver(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "user.name=Trial",
                                        "-c", "user.email=trial@example.invalid", *args], cwd=self.repo,
                                       env=dict(self.env, GIT_CONFIG_GLOBAL=os.devnull), stderr=subprocess.DEVNULL,
                                       text=True).strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.repo = self.folder / "repo"
        self.repo.mkdir()
        (self.folder / "fixture-profile").mkdir()
        self.env = dict(PATH=os.defpath, HOME=str(self.folder), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        CODEX_HOME=str(self.folder / "fixture-profile"), SSH_AUTH_SOCK="private socket",
                        GH_TOKEN="private token", OPENAI_API_KEY="private key", FACTORY_JOB=str(self.folder / "job.json"))
        self.git("init", "-qb", "main")
        (self.repo / "repair.py").write_text("def minutes(s): return s // 100\n")
        (self.repo / "LICENSE").write_text("HIDDEN_TEXT\n")
        self.git("add", ".")
        self.git("commit", "-qm", "snapshot")
        self.job = dict(repository=str(self.repo), base=self.git("rev-parse", "HEAD"),
                        ticket=dict(number=1, title="private incident", criteria=["Round minutes down"]),
                        files=["repair.py"], common=dict(model="fixture", maxTurns=4, timeoutSeconds=45),
                        resultRef="refs/heads/factory-result")

    def run_job(self, mode="ok", opt_in=True, status=0):
        fake = self.folder / "codex-fixture"
        script = self.folder / "fixture server.py"
        script.write_text(f"mode = {mode!r}\n" + FIXTURE)
        # Avoid shebang length and whitespace limitations in toolcache paths.
        command = [sys.executable, "-I", "-S", "-B", str(script)]
        fake.write_text("#!/bin/sh\nexec " + shlex.join(command) + ' "$@"\n')
        fake.chmod(0o700)
        rates = self.folder / "rates.json"
        rates.write_text(json.dumps({"fixture": {"inputPerMillionUSD": 2, "outputPerMillionUSD": 10}}))
        job_path = self.folder / "job.json"
        if job_path.exists():
            self.assertEqual(json.loads(job_path.read_bytes()), self.job)
        else:
            job_path.write_text(json.dumps(self.job))
        command = [sys.executable, "-I", "-B", str(SCRIPT), "--binary", str(BINARY), "--codex", str(fake),
                   "--rates", str(rates)]
        result = subprocess.run(command + (["--allow-live"] if opt_in else []), capture_output=True,
                                cwd=self.repo, env=self.env, text=True, timeout=55)
        receipt = self.folder / "incident-result.json"
        raw = receipt.read_text() if receipt.exists() else ""
        self.assertEqual(result.returncode, status, (result.stderr, raw))
        self.assertNotIn("private", result.stdout + result.stderr + raw)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.job["base"])
        self.assertEqual(self.git("remote"), "")
        if status:
            self.assertFalse(self.git("for-each-ref", self.job["resultRef"]))
        return json.loads(raw) if raw else None

    def test_explicit_opt_in(self):
        self.assertIsNone(self.run_job(opt_in=False, status=2))

    def with_behavior(self, probe="assert V(60) == 1"):
        adapter = runpy.run_path(str(SCRIPT.with_name("incident-behavior.py")))
        case = dict(source="semver.py", definitions=["minutes"], project="python-semver", publicProbe=probe,
                    probe="HIDDEN_TEXT", reference="HIDDEN_TEXT")
        base = {"semver.py": (self.repo / "repair.py").read_bytes() + b"\nVersionInfo = minutes\n"}
        bundle = self.folder / "behavior.json"
        bundle.write_text(json.dumps(adapter["prepare"](case, base)))
        self.assertNotIn("HIDDEN_TEXT", bundle.read_text())
        self.job["behaviorSha256"] = driver.digest(bundle)
        self.job["common"]["maxTurns"] = 7
        return bundle

    def test_behavior_before_review(self):
        self.with_behavior()
        row = self.run_job()
        self.assertEqual((row["validation"], row["turns"]), ("isolated-behavior", 4))
        self.assertNotIn("validationRetry", row)

    def test_behavior_retry(self):
        self.with_behavior()
        row = self.run_job("behavior")
        self.assertEqual((row["validationRetry"]["reason"], row["turns"], row["reviews"]), ("public_mismatch", 6, 2))
        self.assertEqual(row["unmeteredTurns"], 0)
        self.assertEqual(sum(r["inputTokens"] for r in row["models"]), 41 * 6)
        h = runpy.run_path(str(SCRIPT.with_name("historical-pilot.py")))
        h["submitted"](self.folder, self.job, "bugsnitch")
        for field in ("behaviorSha256", "validationRetry"):
            with self.assertRaises((KeyError, ValueError)):
                h["check_driver"](self.job, {k: v for k, v in row.items() if k != field})

    def test_behavior_retry_invalid_interface(self):
        self.with_behavior()
        row = self.run_job("interface")
        self.assertEqual(row["validationRetry"]["reason"], "invalid_interface")

    def test_behavior_repeat_stops_before_review(self):
        self.with_behavior()
        row = self.run_job("behavior-repeat", status=1)
        self.assertEqual((row["turns"], row["reviews"], row["reason"]), (4, 0, "behavior_validation"))

    def test_behavior_tamper_stops_before_model(self):
        self.with_behavior().write_text("{}")
        self.assertEqual(self.run_job(status=1)["turns"], 0)

    def test_behavior_passing_base_stops_before_model(self):
        self.with_behavior("assert V(0) == 0")
        self.assertEqual(self.run_job(status=1)["turns"], 0)

    def test_reject_invalid_limits_before_spend(self):
        self.job["common"]["maxTurns"] = 5
        self.assertEqual(self.run_job(status=1)["turns"], 0)

    def test_reject_dirty_checkout(self):
        (self.repo / "secret").write_text("ignored")
        self.assertEqual(self.run_job(status=1)["reason"], "invalid_snapshot")

    def test_permits_and_issue_bridge(self):
        bridge = driver.setup_bridge(self.folder, self.job["ticket"], 3, Path("/usr/bin/true"), driver.clock() + 30)
        server = ["app-server", "--listen", "stdio://"]
        for operation, expected in [(["--version"], 0), (["app-server", "--listen", "tcp://"], 1),
                                    (server, 0), (server, 0), (server, 0), (server, 1), (["exec"], 1)]:
            self.assertEqual(subprocess.run([bridge / "codex", *operation], env=self.env).returncode, expected)
        self.assertNotEqual(subprocess.run([bridge / "gh", "api", "--method", "POST"], env=self.env).returncode, 0)

    def test_deadline_blocks_launch_before_permit(self):
        bridge = driver.setup_bridge(self.folder, self.job["ticket"], 3, Path("/usr/bin/true"), driver.clock() - 1)
        proc = subprocess.run([bridge / "codex", "app-server", "--listen", "stdio://"], env=self.env)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(list(self.folder.glob("permit-*")), [])

    def test_linux_prefers_system_python_over_toolcache(self):
        with mock.patch.object(sys, "platform", "linux"), mock.patch.object(sys, "executable", "/opt/ci/python"):
            self.assertEqual(driver.validation_python(), str(Path("/usr/bin/python3").resolve()))

    def test_isolated_command(self):
        self.job["validate"] = ["/bin/sh", "-c", "test -s repair.py && ! (echo changed >repair.py)"]
        self.assertEqual(self.run_job()["validation"], "isolated-command")

    def test_reviewed_candidate(self):
        # Any inherited Git config or credentials would break this offline run.
        (self.folder / ".gitconfig").write_text("[broken\n")
        self.env["GIT_CONFIG_GLOBAL"] = str(self.folder / ".gitconfig")
        row = self.run_job()
        self.assertEqual((row["status"], row["turns"], row["reviews"]), ("passed", 4, 2))
        self.assertEqual(row["candidate"], self.git("rev-parse", self.job["resultRef"]))
        self.assertIn("// 60", self.git("show", row["candidate"] + ":repair.py"))
        self.assertEqual(len(set(row["evidence"])), 5)
        self.assertEqual(row["models"][0]["inputTokens"], 164)
        self.assertEqual(row["costBasis"], "estimated")
        self.assertAlmostEqual(row["costUsd"], (164 * 2 + 24 * 10) / 1e6)

    def test_missing_metering(self):
        self.job["common"]["maxTurns"] = 3
        row = self.run_job("unmetered")
        self.assertEqual((row["turns"], row["reviews"], row["unmeteredTurns"]), (3, 1, 3))
        self.assertIsNone(row["costUsd"])

    def test_historical_submission(self):
        pilot = runpy.run_path(str(SCRIPT.with_name("historical-pilot.py")))
        case = dict(id="minutes", source="clock.py", definitions=["minutes"], symptom="Round minutes down")
        module = b"# HIDDEN_TEXT\ndef minutes(s): return s // 100\n"
        self.folder = self.folder / "minutes"
        scheduled = pilot["initialize"](self.folder, case, {"clock.py": module}, b"HIDDEN_TEXT\n",
                                        "fixture", 4, 45)
        self.repo = self.folder / "repo"
        job_path = self.folder / "job.json"
        self.env["FACTORY_JOB"] = str(job_path)
        self.job = json.loads(job_path.read_bytes())
        self.assertEqual(scheduled["settingsSha256"], pilot["settings"](self.job))
        row = self.run_job()
        patch, metadata = pilot["submitted"](self.folder, self.job, "bugsnitch")
        self.assertEqual(metadata["candidate"], row["candidate"])
        self.assertEqual(patch, b"def minutes(s): return s // 60\n")
        self.assertEqual((self.repo / "repair.py").read_bytes(), b"def minutes(s): return s // 100\n")
        self.assertEqual(pilot["integrate"](module, ["minutes"], patch), module.replace(b"100", b"60"))

    def test_review_blocks_export(self):
        row = self.run_job("dispute", status=2)
        self.assertEqual((row["reason"], row["turns"], row["reviews"]), ("review_correction", 4, 2))

    def test_correction_budget_unused_if_clear(self):
        self.job["common"]["maxTurns"] = 7
        row = self.run_job()
        self.assertEqual((row["corrections"], row["turns"], row["reviews"]), (0, 4, 2))
        self.assertNotIn("rejectedCandidate", row)
        pilot = runpy.run_path(str(SCRIPT.with_name("historical-pilot.py")))
        pilot["submitted"](self.folder, self.job, "bugsnitch")

    def assert_corrected(self, mode, turns):
        self.job["common"]["maxTurns"] = 7
        row = self.run_job(mode)
        self.assertEqual((row["corrections"], row["turns"], row["reviews"]), (1, turns, turns - 3))
        self.assertEqual(len(set(row["evidence"])), turns + 2)
        self.assertEqual(row["models"][0]["inputTokens"], 41 * turns)
        self.assertEqual(self.git("rev-parse", row["candidate"] + "^"), row["rejectedCandidate"])
        self.assertIn("// 61", self.git("show", row["rejectedCandidate"] + ":repair.py"))
        pilot = runpy.run_path(str(SCRIPT.with_name("historical-pilot.py")))
        patch, metadata = pilot["submitted"](self.folder, self.job, "bugsnitch")
        self.assertEqual(metadata["corrections"], 1)
        self.assertEqual(patch, b"def minutes(s): return s // 60\n")
        for changes in (dict(rejectedCandidate=self.job["base"]), dict(reviews=2),
                        dict(corrections=0), dict(evidence=row["evidence"][:-1])):
            (self.folder / "incident-result.json").write_text(json.dumps(dict(row, **changes)))
            with self.assertRaises(ValueError):
                pilot["submitted"](self.folder, self.job, "bugsnitch")

    def test_first_review_correction(self):
        self.assert_corrected("first", 6)

    def test_second_review_correction(self):
        self.assert_corrected("second", 7)

    def test_repeat_rejection_stops_before_another_correction(self):
        self.job["common"]["maxTurns"] = 7
        row = self.run_job("repeat", status=2)
        self.assertEqual((row["corrections"], row["turns"], row["reviews"]), (1, 5, 2))
        self.assertIsNone(row["candidate"])
        pilot = runpy.run_path(str(SCRIPT.with_name("historical-pilot.py")))
        patch, metadata = pilot["submitted"](self.folder, self.job, "bugsnitch")
        self.assertIsNone(patch)
        self.assertEqual((metadata["status"], metadata["corrections"]), ("held", 1))

    def test_fresh_validation_and_reviews_are_mandatory(self):
        trial = driver.Trial(None, self.folder, self.job)
        trial.limit, trial.base, trial.validation = 7, self.job["base"], ["test"]
        candidate = "b" * 40
        common = dict(BaseSHA=trial.base, CandidateSHA=candidate)
        implementation = dict(common, Phase="implement")
        check = dict(common, id="validation", Phase="validate", ExitCode=0, Command=trial.validation)
        first = dict(common, id="one", Phase="review", reviewBase=trial.base,
                     validationId=check["id"], reviewDepth="standard")
        second = dict(first, id="two", reviewDepth="deep", secondReviewOf=first["id"])
        good = [implementation, check, first, second]
        trial.check_round(good, candidate, rejected=False)
        for stale in (
            good[:-1],
            [implementation, dict(check, ExitCode=1), first, second],
            [implementation, check, dict(first, CandidateSHA="a" * 40), second],
            [implementation, check, dict(first, validationId="stale"), second],
            [*good[:-1], dict(second, secondReviewOf="stale")],
            [*good[:-1], dict(second, Findings=[dict(severity="important")])],
        ):
            with self.assertRaises(ValueError):
                trial.check_round(stale, candidate, rejected=False)
        with self.assertRaises(ValueError):
            trial.check_round(good, candidate, rejected=True)

    def test_scope_violation(self):
        self.assertEqual(self.run_job("scope", status=1)["turns"], 2)

    def test_invalid_source(self):
        self.assertEqual(self.run_job("syntax", status=1)["turns"], 2)

    def test_deadline(self):
        self.job["common"]["timeoutSeconds"] = 3
        row = self.run_job("hang", status=1)
        self.assertEqual(row["reason"], "timeout")
        self.assertLess(row["elapsedSeconds"], 7)


if __name__ == "__main__":
    unittest.main()
