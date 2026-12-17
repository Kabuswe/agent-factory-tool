"""All writes and subprocess git operations are confined to temporary folders."""

import contextlib
import copy
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import af
from agent_factory import antigravity, claudex, codex, config, digest, doctor, export, gitsync, paths, runstate, schedule, status, triage

SOURCE = Path(__file__).resolve().parent.parent



class CaptureTests(unittest.TestCase):
	def setUp(self):

		self.temporary = tempfile.TemporaryDirectory(prefix="af-test-")

		self.addCleanup(self.temporary.cleanup)

		self.base = Path(self.temporary.name)
		self.root = self.base / "repo"
		self.local = self.base / "home"
		self.fixture = self.base / "fixture"

		self.root.mkdir()

		shutil.copytree(SOURCE / "config", self.root / "config")

		shutil.copytree(SOURCE / "tests" / "fixtures", self.fixture)

		self.environment = patch.dict(os.environ, {"AF_HOME": str(self.local), "AF_TEST_FIXTURE": str(self.fixture), "GIT_AUTHOR_NAME": "AF Test", "GIT_AUTHOR_EMAIL": "af@example.invalid", "GIT_COMMITTER_NAME": "AF Test", "GIT_COMMITTER_EMAIL": "af@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_TERMINAL_PROMPT": "0"})

		self.environment.start()

		self.addCleanup(self.environment.stop)

		self.git("init", "--initial-branch=main")

		self.machine = paths.initialize(self.root)
		self.directory = paths.machine_dir(self.root)
		self.config = config.load(self.root)
		self.config["claudex"]["command"] = [sys.executable, str(SOURCE / "tests" / "fake_claudex.py")]
		self.config["antigravity"]["brain_dir"] = str(self.base / "antigravity-brain")
		self.config["persist"]["auto_commit"] = False
		self.config["notify"]["on_failure"] = "none"
		self.config["export"]["session_id_pattern"] = "session-[a-z]"



	def git(self, *args):

		result = subprocess.run(["git", *args], cwd=self.root, capture_output=True, timeout=30, check=True)

		return result.stdout.decode("utf-8").strip()



	def capture(self, **kwargs):
		return export.capture(self.config, self.root, **kwargs)



	def ledger(self):
		return runstate.ledger(self.directory / "ledger.jsonl")



	def rows(self):
		return json.loads((self.fixture / "sessions.json").read_text(encoding="utf-8"))



	def save_rows(self, rows):
		(self.fixture / "sessions.json").write_text(json.dumps(rows), encoding="utf-8")



	def test_missing_tools_doctor_has_fixes(self):

		settings = copy.deepcopy(self.config)
		settings["models"] = dict(primary="codex", model="test", fallback="claude", fallback_model="haiku")

		settings["claudex"]["command"] = [str(self.base / "missing")]

		with patch.object(doctor, "command", return_value=(False, "")):

			checks = doctor.check(settings, self.root)

		by_name = {row["check"]: row for row in checks}

		for name, status in (("claudex", "fail"), ("codex", "fail"), ("claude", "fail"), ("git", "fail"), ("providers", "fail")):
			self.assertEqual(by_name[name]["status"], status, name)

			self.assertTrue(by_name[name]["fix"])

		self.assertTrue((self.directory / "health.json").exists())



	def test_first_and_second_export(self):

		first = self.capture()
		second = self.capture()

		self.assertEqual(first["processed"], 2)

		self.assertEqual(second["processed"], 0)

		self.assertEqual(len(self.ledger()), 2)

		self.assertEqual(len(list((self.local / "raw").glob("*/*/*.json"))), 2)

		self.assertEqual(len((self.fixture / "calls.jsonl").read_text(encoding="utf-8").splitlines()), 2)



	def test_changed_fingerprint_and_unchanged_hash(self):
		self.capture()

		rows = self.rows()

		rows[0]["message_count"] += 1

		self.save_rows(rows)

		(self.fixture / "session-a.json").write_text('{"records":["new transcript"]}', encoding="utf-8")

		changed = self.capture()

		self.assertEqual(changed["processed"], 1)

		self.assertEqual(changed["versions"], 1)

		self.assertEqual(self.ledger()[-1]["version"], 2)

		rows[0]["duration_ms"] += 1

		self.save_rows(rows)

		refreshed = self.capture()

		self.assertEqual(refreshed["processed"], 1)

		self.assertEqual(refreshed["versions"], 0)

		self.assertEqual(self.ledger()[-1]["version"], 2)

		self.assertEqual(self.capture()["processed"], 0)



	def test_grouping_and_helper_metadata(self):
		self.capture()

		parent, helper = self.ledger()

		self.assertEqual(parent["files"], 2)

		self.assertEqual(parent["message_count"], 3)

		self.assertEqual(parent["models"], ["model-a"])

		self.assertFalse(parent["is_helper"])

		self.assertTrue(helper["is_helper"])

		self.assertEqual(helper["parent_session_id"], "parent-b")

		self.assertEqual(helper["message_count"], 0)



	def test_crash_after_finished_item_resumes(self):
		def crash(count):
			if count == 1:
				raise RuntimeError("injected crash")

		with self.assertRaises(RuntimeError):
			self.capture(after_item=crash)

		state = runstate.read_json(self.directory / "state.json")

		self.assertEqual(len(self.ledger()), 1)

		self.assertTrue(state["last_error"])

		self.assertEqual(state["pending_count"], 1)

		self.assertFalse((self.local / "lock").exists())

		self.assertEqual(self.capture()["processed"], 1)

		self.assertEqual(len(self.ledger()), 2)



	def test_crash_after_ledger_before_snapshot(self):

		original = runstate.atomic_json

		def interrupt(path, value):
			if path.name == "state.json" and (self.directory / "ledger.jsonl").exists() and value.get("current") is None:
				raise KeyboardInterrupt()

			original(path, value)

		with patch.object(runstate, "atomic_json", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
			self.capture()

		self.assertEqual(self.capture()["processed"], 1)

		self.assertEqual(len(self.ledger()), 2)



	def test_live_and_stale_lock(self):
		with runstate.Lock(self.directory, "owner"):
			with self.assertRaises(runstate.Locked):
				self.capture()

			with patch.object(paths, "data_root", return_value=self.root), patch.object(config, "load", return_value=self.config), contextlib.redirect_stderr(io.StringIO()):
				self.assertEqual(af.main(["export", "--no-commit"]), 3)

		runstate.atomic_json(self.local / "lock", {"pid": os.getpid(), "host": socket.gethostname(), "started": "2000-01-01T00:00:00+00:00"})

		self.capture()

		logs = "".join(path.read_text(encoding="utf-8") for path in self.directory.glob("log-*.jsonl"))

		self.assertIn("stale lock taken over", logs)

		self.assertFalse((self.local / "lock").exists())



	def test_dead_pid_lock_taken_over(self):
		runstate.atomic_json(self.local / "lock", {"pid": 99999999, "host": socket.gethostname(), "started": paths.now()})

		self.assertEqual(self.capture()["processed"], 2)



	def test_exited_owner_with_open_handle_is_stale(self):

		# A killed run whose handle is still held (as by a parent or scheduler) must not block the next run.
		owner = subprocess.Popen([sys.executable, "-c", "pass"])

		owner.wait()

		runstate.atomic_json(self.local / "lock", {"pid": owner.pid, "host": socket.gethostname(), "started": paths.now()})

		self.assertFalse(runstate.alive(owner.pid))
		self.assertEqual(self.capture()["processed"], 2)



	def test_second_process_gets_exit_three(self):
		# The other process uses copied code and the same temporary local home.
		shutil.copytree(SOURCE / "agent_factory", self.root / "agent_factory", ignore=shutil.ignore_patterns("__pycache__"))

		shutil.copy2(SOURCE / "af.py", self.root / "af.py")

		with runstate.Lock(self.directory, "first-process"):

			result = subprocess.run([sys.executable, str(self.root / "af.py"), "export", "--no-commit"], env=os.environ.copy(), cwd=self.root, capture_output=True, timeout=10)

		self.assertEqual(result.returncode, 3)

		self.assertIn(b"Another capture run", result.stderr)



	def test_data_boundary_and_scoped_commit(self):
		(self.root / "unrelated.txt").write_text("staged user work", encoding="utf-8")

		self.git("add", "unrelated.txt")

		self.capture()

		self.assertTrue(gitsync.sync(self.root, self.machine, "export", 2, self.config, "test"))

		committed = self.git("ls-tree", "-r", "--name-only", "HEAD").splitlines()

		self.assertTrue(committed)

		self.assertTrue(all(name.startswith(f"machines/{self.machine}/") for name in committed))

		self.assertIn("unrelated.txt", self.git("diff", "--cached", "--name-only"))

		for name in committed:

			content = self.git("show", f"HEAD:{name}")

			self.assertNotIn("TRANSCRIPT_SENTINEL_93a7", content)

			self.assertNotIn("denied-project", content)

			self.assertNotIn("/private/", content)

		self.assertTrue(all(row["project_label"].startswith("p-") for row in self.ledger()))



	def test_gitsync_no_change_and_failure(self):
		self.capture()

		gitsync.sync(self.root, self.machine, "export", 2, self.config, "first")

		self.config["persist"]["auto_push"] = False

		gitsync.sync(self.root, self.machine, "export", 0, self.config, "second")

		first = self.git("rev-parse", "HEAD")

		gitsync.sync(self.root, self.machine, "export", 0, self.config, "third")

		self.assertEqual(first, self.git("rev-parse", "HEAD"))

		with patch.object(gitsync, "git", side_effect=RuntimeError("secret path or transcript")):
			self.assertFalse(gitsync.sync(self.root, self.machine, "export", 0, self.config, "failed"))

		state = runstate.read_json(self.directory / "state.json")

		self.assertIn("git sync failed", state["git_error"])

		self.assertNotIn("secret path", json.dumps(state))



	def test_gitsync_preserves_staged_modification(self):

		unrelated = self.root / "unrelated.txt"

		unrelated.write_text("baseline", encoding="utf-8")
		self.git("add", "unrelated.txt")
		self.git("commit", "-m", "test baseline", "--", "unrelated.txt")
		unrelated.write_text("staged modification", encoding="utf-8")
		self.git("add", "unrelated.txt")
		self.capture()

		self.config["persist"]["auto_push"] = False

		self.assertTrue(gitsync.sync(self.root, self.machine, "export", 2, self.config, "scoped"))
		self.assertEqual(self.git("show", "HEAD:unrelated.txt"), "baseline")
		self.assertEqual(self.git("show", ":unrelated.txt"), "staged modification")
		self.assertTrue(all(name.startswith(f"machines/{self.machine}/") for name in self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()))



	def test_schedule_is_data_and_never_installed(self):
		with patch.object(schedule.subprocess, "run") as runner:

			task = schedule.definition(self.config, self.root)
			text = schedule.xml(task)
			preview = schedule.preview(self.config, self.root)

			runner.assert_not_called()

		self.assertEqual(task["daily_time"], "09:00")

		self.assertTrue(task["at_logon"])

		self.assertTrue(task["ac_power_only"])

		self.assertIn("CalendarTrigger", text)

		self.assertIn("LogonTrigger", text)

		self.assertIn("DisallowStartIfOnBatteries>true", text)

		self.assertIn("agent-factory-run" if os.name == "nt" else "run", preview)



	def test_logon_trigger_is_scoped_to_current_user(self):

		# An unscoped logon trigger means "any user" and schtasks refuses it without admin rights.
		with patch.dict(os.environ, {"USERDOMAIN": "HOST", "USERNAME": "alice"}):

			text = schedule.xml(schedule.definition(self.config, self.root))

		self.assertIn("<LogonTrigger><Enabled>true</Enabled><UserId>HOST\\alice</UserId></LogonTrigger>", text)
		self.assertIn("<Principal id=\"Author\"><UserId>HOST\\alice</UserId>", text)



	def test_status_stable(self):
		self.capture()

		status.generate(self.root)

		first = (self.root / "STATUS.md").read_bytes()

		status.generate(self.root)

		self.assertEqual(first, (self.root / "STATUS.md").read_bytes())



	def test_init_repairs_and_config_overrides(self):
		(self.local / "raw").rmdir()

		(self.local / "config.toml").write_text('[export]\nmax_items_per_run = 1\n', encoding="utf-8")

		self.assertEqual(paths.initialize(self.root), self.machine)

		self.assertTrue((self.local / "raw").is_dir())

		self.assertEqual(config.load(self.root)["export"]["max_items_per_run"], 1)

		self.config["export"]["max_items_per_run"] = 1

		self.assertEqual(self.capture()["pending"], 1)

		self.assertEqual(self.capture()["processed"], 1)



	def test_bad_export_does_not_leak_output(self):
		(self.fixture / "session-a.json").write_text("TRANSCRIPT_SENTINEL_93a7 invalid JSON", encoding="utf-8")

		result = self.capture()

		self.assertEqual(result["failed"], 1)
		self.assertEqual(result["processed"], 1)
		self.assertEqual(len(self.ledger()), 1)

		for path in self.directory.glob("*"):
			self.assertNotIn("TRANSCRIPT_SENTINEL_93a7", path.read_text(encoding="utf-8"))



	def test_failing_session_does_not_block_queue_and_is_quarantined(self):
		(self.fixture / "fail").touch()

		for attempt in range(export.QUARANTINE_AFTER):
			self.assertEqual(self.capture()["failed"], 2)

		quarantined = self.capture()

		self.assertEqual(quarantined["failed"], 0)
		self.assertEqual(quarantined["quarantined"], 2)
		self.assertEqual(len(self.ledger()), 0)

		(self.fixture / "fail").unlink()

		rows = self.rows()

		rows[0]["message_count"] += 1

		self.save_rows(rows)

		# A changed fingerprint releases only that session from quarantine.
		released = self.capture()

		self.assertEqual(released["processed"], 1)
		self.assertEqual(released["quarantined"], 1)



	def test_multi_file_export_array_is_accepted(self):
		(self.fixture / "session-a.json").write_text('[{"session_id":"a","records":[]},{"session_id":"a","records":[]}]', encoding="utf-8")

		result = self.capture()

		self.assertEqual(result["failed"], 0)
		self.assertEqual(result["processed"], 2)
		self.assertFalse(export.valid_export([]))
		self.assertFalse(export.valid_export(["text"]))



	def test_non_session_ids_are_ignored(self):

		rows = self.rows()

		rows.append({"provider": "copilot-vscode", "session_id": "main", "date": "2025-01-01T00:00:00+00:00", "file_path": "/debug-logs/x/main.jsonl", "message_count": 0, "project": "C:\\p", "extras": None})

		self.save_rows(rows)

		result = self.capture()

		self.assertEqual(result["ignored"], 1)
		self.assertEqual(result["processed"], 2)

		default = config.load(self.root)["export"]["session_id_pattern"]

		self.assertIsNone(re.fullmatch(default, "main"))
		self.assertIsNotNone(re.fullmatch(default, "032ae200-67b1-4680-a45a-4e795714f96f"))



	def test_off_disk_sessions_are_skipped(self):

		rows = self.rows()

		for row in rows:
			row["present_on_disk"] = False

		self.save_rows(rows)

		result = self.capture()

		self.assertEqual(result["processed"], 0)
		self.assertEqual(result["retained_only"], 2)
		self.assertFalse((self.fixture / "calls.jsonl").exists())



	def test_normalized_project_labels(self):
		self.assertEqual(export.project_label("C:\\Secret\\Demo\\", self.config), export.project_label("c:/secret/demo", self.config))

		self.config["projects"]["allow"] = ["secret"]

		self.assertEqual(export.project_label("C:\\Secret\\Demo", self.config), "demo")



	def test_partial_ledger_tail_is_repaired(self):
		self.capture()

		with (self.directory / "ledger.jsonl").open("ab") as stream:
			stream.write(b'{"partial":')

		self.assertEqual(self.capture()["processed"], 0)

		self.assertEqual(len(self.ledger()), 2)



	def test_raw_atomic_write_failure_preserves_queue(self):

		original = runstate.atomic_bytes

		def fail_raw(path, data):
			if path.suffix == ".json" and self.local / "raw" in path.parents:
				raise OSError("injected disk failure")

			original(path, data)

		with patch.object(runstate, "atomic_bytes", side_effect=fail_raw), self.assertRaises(RuntimeError):
			self.capture()

		self.assertEqual(self.ledger(), [])

		self.assertEqual(self.capture()["processed"], 2)



	def test_capture_reports_unsuccessful_git_sync(self):
		self.config["persist"]["auto_commit"] = True
		with patch.object(gitsync, "sync", return_value=False):
			self.assertIs(self.capture()["synced"], False)



	def test_scheduler_reports_partial_jobs(self):
		for task in (schedule.definition(self.config, self.root), schedule.weekly_definition(self.config, self.root)):
			self.assertIn("-NonInteractive", task["arguments"])
			self.assertIn("-Scheduled", task["arguments"])
		with patch.object(paths, "data_root", return_value=self.root), patch.object(config, "load", return_value=self.config), contextlib.redirect_stdout(io.StringIO()):
			with patch.object(af.weekly, "run", return_value={"incomplete": ["triage"]}):
				self.assertEqual(af.main(["weekly", "--json"]), 1)
			with patch.object(export, "capture", return_value={"failed": 1}), patch.object(af.reconcile, "sync", return_value={}):
				self.assertEqual(af.main(["run", "--json"]), 1)



	def test_run_calls_capture_then_status(self):
		with patch.object(paths, "data_root", return_value=self.root), patch.object(config, "load", return_value=self.config), contextlib.redirect_stdout(io.StringIO()):
			self.assertEqual(af.main(["run", "--json", "--no-commit"]), 0)

		self.assertTrue((self.root / "STATUS.md").exists())

		self.assertEqual(len(self.ledger()), 2)

		self.assertEqual(self.git("status", "--porcelain", "--untracked-files=no"), "")



	def test_paused_schedule_skips_run_and_weekly(self):

		self.config["schedule"]["paused"] = True

		output = io.StringIO()

		with patch.object(paths, "data_root", return_value=self.root), patch.object(config, "load", return_value=self.config), patch.object(export, "capture") as capture, patch.object(af.weekly, "run") as weekly, contextlib.redirect_stdout(output):
			self.assertEqual(af.main(["run", "--json"]), 0)
			self.assertEqual(af.main(["weekly", "--json"]), 0)

		capture.assert_not_called()
		weekly.assert_not_called()
		self.assertTrue(json.loads(output.getvalue().splitlines()[0])["paused"])



	def factory_row(self, project):
		return {"provider": "codex", "session_id": "session-c", "date": "2026-01-03T10:00:00+00:00", "file_path": "/private/c.jsonl", "message_count": 3, "project": project, "extras": None}



	def test_factory_sessions_are_excluded(self):

		self.save_rows(self.rows() + [self.factory_row(str(self.local / "check-cwd"))])

		result = self.capture()

		self.assertEqual(result["processed"], 2)
		self.assertEqual(result["ignored"], 1)
		self.assertNotIn("session-c", {entry["session_id"] for entry in self.ledger()})



	def test_factory_sessions_already_captured_are_marked_excluded(self):

		rows = self.rows()

		shutil.copyfile(self.fixture / "session-b.json", self.fixture / "session-c.json")

		self.save_rows(rows + [self.factory_row("C:\\elsewhere")])

		self.capture()

		self.assertIn("session-c", {entry["session_id"] for entry in triage.latest_entries(self.directory)})

		self.save_rows(rows + [self.factory_row(str(self.local / "check-cwd"))])

		self.capture()

		self.capture()

		marked = [entry for entry in self.ledger() if entry["session_id"] == "session-c" and entry.get("excluded")]

		self.assertEqual(len(marked), 1)
		self.assertEqual(marked[0]["excluded"], "agent-factory")
		self.assertNotIn("session-c", {entry["session_id"] for entry in triage.latest_entries(self.directory)})



	def test_init_saves_choice_before_doctor(self):
		self.enterContext(patch.object(paths, "data_root", return_value=self.root))
		self.enterContext(patch.object(config, "load", return_value=self.config))
		check = self.enterContext(patch.object(doctor, "check", return_value=[]))
		with contextlib.redirect_stdout(io.StringIO()) as out:
			self.assertEqual(af.main(["init", "--json", "--primary", "codex", "--model", "first", "--fallback", "gemini", "--fallback-model", "second", "--trace-max-mib", "64"]), 0)
		expected = dict(primary="codex", model="first", fallback="gemini", fallback_model="second")
		self.assertEqual(json.loads(out.getvalue())["models"], expected)
		self.assertEqual(json.loads(out.getvalue())["raw_limit_bytes"], 64 * 2**20)
		self.assertEqual(check.call_args.args[0]["skill_traces"]["max_raw_mib"], 64)
		self.assertEqual(paths.read_toml(self.local / "config.toml")["skill_traces"]["max_raw_mib"], 64)
		self.assertEqual(check.call_args.args[0]["models"], expected)
		self.assertEqual(paths.read_toml(self.local / "config.toml")["models"], expected)


	def test_init_only_previews_schedule(self):
		with patch.object(paths, "data_root", return_value=self.root), patch.object(config, "load", return_value=self.config), patch.object(doctor, "check", return_value=[]), patch.object(schedule, "install") as installer, contextlib.redirect_stdout(io.StringIO()):
			self.assertEqual(af.main(["init", "--json"]), 0)

			installer.assert_not_called()



	def test_bundled_codex_skips_empty_folder(self):

		bundle = self.base / "localapp" / "OpenAI" / "Codex" / "bin"

		(bundle / "zzz-empty").mkdir(parents=True)

		(bundle / "aaa-valid").mkdir()

		(bundle / "aaa-valid" / "codex.exe").touch()

		with patch.dict(os.environ, {"LOCALAPPDATA": str(self.base / "localapp")}):
			self.assertEqual(codex.find_exe(self.config), str(bundle / "aaa-valid" / "codex.exe"))



	def test_bundled_codex_prefers_newest_exe(self):

		bundle = self.base / "localapp" / "OpenAI" / "Codex" / "bin"

		for name, mtime in (("zzz-old", 1_000_000), ("aaa-new", 2_000_000)):

			(bundle / name).mkdir(parents=True)

			(bundle / name / "codex.exe").touch()

			os.utime(bundle / name / "codex.exe", (mtime, mtime))

		with patch.dict(os.environ, {"LOCALAPPDATA": str(self.base / "localapp")}):
			self.assertEqual(codex.find_exe(self.config), str(bundle / "aaa-new" / "codex.exe"))



	def test_provider_health_uses_real_claudex_shape(self):

		ok = {"provider": "codex", "enabled": True, "discovered_files": 674, "parse_failures": None}
		broken = {"provider": "claude", "enabled": True, "discovered_files": 3, "parse_failures": 2}
		empty = {"provider": "pi", "enabled": True, "discovered_files": 0, "parse_failures": None}

		self.assertEqual(doctor.provider_health([ok, empty])[0], "pass")
		self.assertEqual(doctor.provider_health([ok, broken])[0], "warn")
		self.assertEqual(doctor.provider_health([empty])[0], "fail")
		self.assertEqual(doctor.provider_health({"provider": "codex"})[0], "fail")



	def test_claudex_windows_fallback_names_distro(self):

		self.config["claudex"]["command"] = []

		with patch.object(claudex.shutil, "which", return_value=None), patch.object(claudex, "os", SimpleNamespace(name="nt")):

			default = claudex.Claudex(self.config)

			self.config["claudex"]["wsl_distro"] = "Debian"

			named = claudex.Claudex(self.config)

		# Unset uses your default WSL distro; a configured one is passed with -d.
		self.assertEqual(default.command, ["wsl.exe", "-e", "bash", "-lc", 'exec claudex "$@"', "claudex"])
		self.assertEqual(named.command[:5], ["wsl.exe", "-d", "Debian", "-e", "bash"])
		self.assertEqual(named.command[5:], ["-lc", 'exec claudex "$@"', "claudex"])

		self.assertEqual(default.timeout, 900)



	def test_antigravity_upgrade_keeps_evidence_without_inventing_success(self):
		from agent_factory import antigravity, trace_events

		sid = "session-g"
		path = self.base / "antigravity-brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
		path.parent.mkdir(parents=True)
		rows = [
			{"type": "PLANNER_RESPONSE", "content": "Finished", "thinking": "PRIVATE_REASONING", "tool_calls": [{"name": "read_file", "args": {"path": "PRIVATE_PATH"}}]},
			{"type": "GENERIC", "status": "ERROR", "content": "PRIVATE_OUTPUT", "media": ["PRIVATE_MEDIA"]},
			{"type": "ERROR_MESSAGE", "error": "PRIVATE_ERROR"},
		]
		path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
		old = antigravity.scan_row(sid, path)
		old.pop("capture_version")
		with patch.object(antigravity, "scan_row", return_value=old):
			self.capture()
		self.assertEqual(self.capture()["processed"], 1)
		self.assertEqual(self.capture()["processed"], 0)
		entry = next(e for e in reversed(self.ledger()) if e["provider"] == "gemini")
		data = digest.load(digest.raw_path(entry))
		self.assertEqual(data["records"][1]["status"], "ERROR")
		self.assertEqual(data["records"][2]["error"], "PRIVATE_ERROR")
		self.assertNotIn("PRIVATE_REASONING", str(data))
		self.assertNotIn("PRIVATE_MEDIA", str(data))
		self.assertEqual(digest.size(entry, self.config)["status"], "empty")
		trace = trace_events.extract(data, "gemini")
		self.assertEqual(trace["coverage"], "partial")
		self.assertEqual([e["event"] for e in trace["events"]], ["invoked"])
		self.assertNotIn("PRIVATE_", str(trace) + str(self.ledger()))



	def test_antigravity_transcript_capture_and_idempotence(self):

		session_id = "session-g"
		transcript = self.base / "antigravity-brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl"

		transcript.parent.mkdir(parents=True)

		entries = [
			{"step_index": 0, "type": "USER_INPUT", "created_at": "2026-11-29T20:10:00Z", "content": "<USER_REQUEST>\nFix the failing build.\n</USER_REQUEST>"},
			{"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-11-29T20:10:05Z", "model": "gemini-4-hydrogen-high", "tool_calls": [{"name": "read_file"}]},
			{"step_index": 2, "type": "GENERIC", "created_at": "2026-11-29T20:10:06Z", "content": "tool output"},
			{"step_index": 3, "type": "PLANNER_RESPONSE", "created_at": "2026-11-29T20:10:15Z", "model": "gemini-4-neon-high", "content": "Fixed the import and verified tests pass."},
		]

		transcript.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n", encoding="utf-8")

		first = self.capture()
		second = self.capture()
		gemini_entries = [entry for entry in self.ledger() if entry["provider"] == "gemini"]

		self.assertEqual(first["processed"], 3)
		self.assertEqual(second["processed"], 0)
		self.assertEqual(len(gemini_entries), 1)
		self.assertEqual(gemini_entries[0]["session_id"], session_id)
		self.assertEqual(gemini_entries[0]["message_count"], 2)
		self.assertEqual(gemini_entries[0]["models"], ["gemini-4-hydrogen-high", "gemini-4-neon-high"])

		payload = digest.load(digest.raw_path(gemini_entries[0]))
		text, _ = digest.build(payload, self.config)

		self.assertIn("[user] Fix the failing build.", text)
		self.assertIn("[assistant] Fixed the import and verified tests pass.", text)
		self.assertNotIn("<USER_REQUEST>", text)



	def test_config_deep_merge_preserves_nested_tables(self):

		(self.local / "config.toml").write_text("[triage.quotas]\ngemini = 50\n", encoding="utf-8")

		loaded = config.load(self.root)

		self.assertEqual(loaded["triage"]["quotas"]["gemini"], 50)
		self.assertEqual(loaded["triage"]["quotas"]["claude"], 20)
		self.assertEqual(loaded["triage"]["quotas"]["codex"], 35)
		self.assertEqual(loaded["triage"]["model"], "haiku")



if __name__ == "__main__":
	unittest.main()
