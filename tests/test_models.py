"""Provider selection tests use only temporary homes and fake executables."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import af
from agent_factory import claude, codex, config, doctor, models, paths, providers, runstate, setup

SOURCE = Path(__file__).resolve().parent.parent


class ModelTests(unittest.TestCase):
	def setUp(self):
		self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
		self.enterContext(patch.dict(os.environ, {"AF_HOME": str(self.home), "AF_TEST_FIXTURE": str(self.home)}))
		self.local = self.home / "config.toml"
		self.cfg = config.load()
		self.cfg["extract"]["codex_command"] = [sys.executable, str(SOURCE / "tests" / "fake_codex.py")]
		self.cfg["triage"]["command"] = [sys.executable, str(SOURCE / "tests" / "fake_claude.py")]
		self.cfg["models"] = dict(primary="codex", model="test-main", fallback="claude", fallback_model="test-backup")

	def cli(self, *args, expected=0):
		out = io.StringIO()
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
			self.assertEqual(af.main(list(args)), expected, out.getvalue())
		return out.getvalue()

	def test_set_change_disable_and_list_before_init(self):
		prefix = b'\xef\xbb\xbf[projects]\r\nsalt = "KEEP"\r\n# untouched\r\n'
		self.local.write_bytes(prefix)
		self.cli("models", "set", "--primary", "codex", "--model", "example", "--fallback", "claude", "--fallback-model", "haiku")
		self.cli("models", "set", "--model", "changed")
		self.assertEqual(models.plan(config.load()), [("codex", "changed"), ("claude", "haiku")])
		self.cli("models", "set", "--fallback", "none")
		self.assertEqual(models.plan(config.load()), [("codex", "changed")])
		listed = json.loads(self.cli("models", "list", "--json"))
		self.assertEqual(listed["models"]["fallback"], "none")
		self.assertNotIn("KEEP", str(listed))
		self.assertTrue(self.local.read_bytes().startswith(prefix))
		self.assertEqual(self.local.read_bytes().count(b"[models]"), 1)
		self.assertFalse((self.home / "machine.toml").exists())

	def test_first_interactive_init_prompts_once(self):
		args = Namespace(trace_max_mib=None, json=False, primary=None, model=None, fallback=None, fallback_model=None)
		with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), patch("builtins.input", side_effect=["gemini", "test-flash", "none", "64"]) as answers:
			choice, limit = setup.preferences(config.load(), args)
			self.assertEqual(choice["primary"], "gemini")
			self.assertEqual(limit, 64)
			self.assertEqual(config.load()["skill_traces"]["max_raw_mib"], 64)
			self.assertEqual(setup.preferences(config.load(), args), (choice, 64))
			self.assertEqual(answers.call_count, 4)

	def test_trace_limit_is_validated_before_saving_and_preserves_other_preferences(self):
		self.cli("models", "set", "--primary", "codex", "--model", "saved")
		with self.local.open("ab") as stream:
			stream.write(b"\n[skill_traces]\nmax_raw_mib = 32 # local\n")
		original = self.local.read_bytes()
		for value in ("0", "-1", "257"):
			output = self.cli("init", "--json", "--primary", "gemini", "--trace-max-mib", value, expected=1)
			self.assertIn("max_raw_mib", output)
			self.assertEqual(self.local.read_bytes(), original)
		args = Namespace(trace_max_mib=128, json=True, primary=None, model=None, fallback=None, fallback_model=None)
		setup.preferences(config.load(), args)
		self.assertEqual(self.local.read_bytes(), original.replace(b"32 # local", b"128 # local"))
		self.assertEqual(models.plan(config.load()), [("codex", "saved")])

	def test_interactive_limit_blank_or_invalid(self):
		args = Namespace(trace_max_mib=None, json=False, primary=None, model=None, fallback=None, fallback_model=None)
		with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True):
			with patch("builtins.input", side_effect=["codex", "test", "none", "3.5"]):
				with self.assertRaisesRegex(RuntimeError, "whole number"):
					setup.preferences(config.load(), args)
			self.assertFalse(self.local.exists())
			with patch("builtins.input", side_effect=["codex", "test", "none", ""]):
				setup.preferences(config.load(), args)
			self.assertEqual(config.load()["skill_traces"]["max_raw_mib"], 16)

	def test_wizard_and_reconfigure(self):
		with patch("builtins.input", side_effect=["gemini", "test-flash", "codex", "test-code"]):
			self.cli("models", "configure")
		self.assertEqual(models.plan(config.load()), [("gemini", "test-flash"), ("codex", "test-code")])
		with patch("builtins.input", side_effect=["", "new-model", "none"]):
			self.cli("models", "configure")
		self.assertEqual(models.plan(config.load()), [("gemini", "new-model")])

	def test_auto_resolves_once_and_invalid_choice_is_atomic(self):
		with patch.object(models, "installed", return_value=["gemini", "codex"]):
			self.cli("models", "set", "--primary", "auto", "--fallback", "auto")
		original = self.local.read_bytes()
		self.assertEqual(models.plan(config.load())[0], ("gemini", "auto"))
		self.cli("models", "set", "--model", "bad\nvalue", expected=1)
		self.cli("models", "set", "--fallback", "gemini", "--fallback-model", "auto", expected=1)
		self.assertEqual(self.local.read_bytes(), original)

	def test_doctor_uses_live_result_not_version_or_executable_alone(self):
		(self.home / "codex_outputs.jsonl").write_text('{"answer":41}\n', encoding="utf-8")
		with patch.object(claude, "_call", side_effect=claude.CallFailed("HTTP403")):
			rows = providers.health(self.cfg, lambda args: (True, "installed"))
		self.assertEqual([row["status"] for row in rows], ["pass", "warn"])
		self.assertIn("HTTP403", rows[1]["detail"])
		call, = runstate.ledger(self.home / "codex_calls.jsonl")
		self.assertIn("test-main", call["argv"])
		self.assertIn("--ephemeral", call["argv"])
		self.assertIn("[17, 24]", call["prompt"])
		self.assertNotIn("prompt", str(rows))

	def test_primary_failure_is_reported_and_fallback_tested_separately(self):
		with patch.object(providers, "probe", side_effect=[claude.LimitReached(), None]) as probe:
			rows = providers.health(self.cfg, lambda args: (True, ""))
		self.assertEqual([row["status"] for row in rows], ["warn", "pass"])
		self.assertEqual([call.args[1] for call in probe.call_args_list], models.plan(self.cfg))
		with patch.object(providers, "probe", side_effect=claude.CallFailed("InvalidOutput")):
			rows = providers.health(self.cfg, lambda args: (True, ""))
		self.assertEqual([row["status"] for row in rows], ["fail", "fail"])

	def test_only_configured_models_are_probed(self):
		self.cfg["models"] = dict(primary="codex", model="first")
		with patch.object(providers, "probe") as probe:
			rows = providers.health(self.cfg, lambda args: (True, ""))
			probe.assert_called_once_with(self.cfg, ("codex", "first"))
			self.assertEqual([row["check"] for row in rows], ["codex"])
			self.cfg["models"].update(fallback="codex", fallback_model="second")
			rows = providers.health(self.cfg, lambda args: (True, ""))
			self.assertEqual([row["check"] for row in rows], ["codex", "codex fallback"])
			probe.assert_called_with(self.cfg, ("codex", "second"))

	def test_legacy_health_does_not_claim_unconfigured_failover(self):
		del self.cfg["models"]
		with patch.object(providers, "probe", side_effect=[claude.LimitReached(), None]):
			rows = providers.health(self.cfg, lambda args: (True, ""))
		self.assertEqual([r["status"] for r in rows], ["fail", "pass"])
		with patch.object(models, "installed", return_value=["gemini"]):
			self.assertEqual(models.plan(models.for_run(self.cfg)), [("gemini", "auto")])

	def test_selected_claude_requires_plan_before_sending_digest(self):
		self.cfg["models"] = dict(primary="claude", model="selected", fallback="none")
		(self.home / "claude_mode").write_text("nometers")
		with self.assertRaisesRegex(claude.CallFailed, "NoPlanMeters"):
			providers.request(self.cfg, "classify", providers.PROBE, "PRIVATE", triage=True)
		call, = runstate.ledger(self.home / "claude_calls.jsonl")
		self.assertIn("selected", call["argv"])
		self.assertNotIn("PRIVATE", call["stdin"])

	def test_missing_codex_reply_never_replays_to_another_provider(self):
		with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", b"")), patch.object(claude, "_call", side_effect=AssertionError):
			with self.assertRaisesRegex(claude.CallFailed, "invalid response"):
				providers.request(self.cfg, "classify", providers.PROBE, "PRIVATE")

	def test_no_fallback_does_not_call_another_provider(self):
		self.cfg["models"].update(fallback="none", fallback_model="")
		with patch.object(codex, "run", side_effect=codex.LimitReached()), patch.object(claude, "_call", side_effect=AssertionError):
			with self.assertRaises(claude.LimitReached):
				providers.request(self.cfg, "classify", providers.PROBE, "private transcript")
		self.assertNotIn("private transcript", (self.home / "model-routing.jsonl").read_text(encoding="utf-8"))

	def test_failover_survives_stages_without_retrying_primary(self):
		with patch.object(codex, "run", side_effect=codex.CallFailed("Exit1")) as primary, patch.object(claude, "_call", return_value={"output": {"answer": 41}}) as fallback:
			for stage in ("sonnet", "opus"):
				call = claude.call(self.cfg, "classify", providers.PROBE, "data", model=stage)
				self.assertEqual((call["provider"], call["model"]), ("claude", "test-backup"))
			self.assertEqual(primary.call_count, 1)
			self.assertEqual(fallback.call_count, 2)
			self.assertEqual(fallback.call_args.args[4], "test-backup")

	def test_bad_reply_does_not_trigger_cross_provider_replay(self):
		with patch.object(codex, "run", return_value={"output": {"answer": "41"}, "duration_ms": 1, "tokens": 4}), patch.object(claude, "_call", side_effect=AssertionError):
			with self.assertRaisesRegex(claude.CallFailed, "InvalidOutput"):
				providers.request(self.cfg, "classify", providers.PROBE, "data")

	def test_gemini_cli_reads_stdin_with_tools_denied(self):
		self.cfg["models"] = dict(primary="gemini", model="test-flash", fallback="none")
		self.cfg["extract"]["gemini_command"] = ["gemini"]
		def run(args, **kwargs):
			self.assertIn("test-flash", args)
			self.assertNotIn("PRIVATE", str(args))
			self.assertIn(b"PRIVATE", kwargs["input"])
			self.assertIn('decision = "deny"', Path(args[args.index("--admin-policy")+1]).read_text(encoding="utf-8"))
			return subprocess.CompletedProcess(args, 0, json.dumps({"response": '{"answer":41}'}).encode(), b"")
		with patch.object(subprocess, "run", side_effect=run):
			response = providers.request(self.cfg, "classify", providers.PROBE, "PRIVATE")
		self.assertEqual(response["output"]["answer"], 41)
		self.assertEqual(response["provider"], "gemini")
		self.assertNotIn("PRIVATE", (self.home / "model-routing.jsonl").read_text(encoding="utf-8"))
