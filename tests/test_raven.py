"""Offline checks for Raven routing, protected credentials and local trace privacy."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import af
from agent_factory import config, openrouter_key, paths, raven, runstate


class RavenTests(unittest.TestCase):
	def setUp(self):
		self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="raven-test-")))
		self.enterContext(patch.dict(os.environ, {"AF_HOME": str(self.home), "OPENROUTER_API_KEY": ""}))
		self.local = self.home / "config.toml"
		self.conn = self.enterContext(patch.object(raven.http.client, "HTTPSConnection")).return_value
		self.response = self.conn.getresponse.return_value
		self.response.status = 200
		self.reply = {"model": raven.MODELS[0], "answers": {"unresolved": {"type": "noul", "noul": 0.94}}}
		self.response.read.return_value = json.dumps(self.reply).encode()
		self.secret = "fixture-secret-only"

	def cli(self, *args, expected=0):
		output = io.StringIO()
		with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
			self.assertEqual(af.main(["raven", *args]), expected, output.getvalue())
		self.assertNotIn(self.secret, output.getvalue())
		return output.getvalue()

	def setup_cli(self, *answers, key="", expected=0):
		with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", side_effect=list(answers)), patch.object(raven.getpass, "getpass", return_value=key):
			return self.cli("configure", expected=expected)

	def test_setup_keeps_other_tables_and_blank_preserves_key(self):
		prefix = b'\xef\xbb\xbf[projects]\r\nsalt = "KEEP"\r\n[models]\r\nprimary = "codex"\r\nmodel = "existing"\r\n'
		self.local.write_bytes(prefix)
		self.setup_cli("", "60", key=self.secret)
		self.assertEqual(openrouter_key.current(), self.secret)
		key_file = openrouter_key._file()
		if os.name == "nt":
			self.assertNotIn(self.secret.encode(), key_file.read_bytes())
		else:
			self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
		before = self.local.read_bytes(), key_file.read_bytes()
		self.assertTrue(before[0].startswith(prefix))
		self.assertNotIn(self.secret.encode(), before[0])
		self.setup_cli("", "")
		self.assertEqual((self.local.read_bytes(), key_file.read_bytes()), before)
		self.assertEqual(config.load()["openrouter"], {"model": raven.MODELS[0], "timeout_s": 60})
		self.setup_cli("standard", "90")
		self.assertEqual(self.local.read_bytes().count(b"[openrouter]"), 1)
		self.assertEqual(config.load()["openrouter"], {"model": raven.MODELS[1], "timeout_s": 90})

	@unittest.skipUnless(os.name == "nt", "Windows masked setup")
	def test_masked_paste_and_return(self):
		from agent_factory import raven_ui
		root = raven_ui.tk.Tk()
		root.withdraw()
		self.addCleanup(root.destroy)
		verified = []
		dialog = raven_ui.Setup(root, config.load(), lambda *args: verified.append(args))
		with patch.object(root, "clipboard_get", return_value="  " + self.secret + "\n") as paste:
			dialog.entry.event_generate("<<Paste>>")
			paste.assert_called_once()
		self.assertEqual(dialog.entry.cget("show"), "*")
		self.assertEqual(dialog.message.get(), f"{len(self.secret)} characters received.")
		self.assertNotIn(self.secret, dialog.message.get())
		dialog.save()
		self.assertEqual(verified, [(raven.MODELS[0], 45, self.secret)])
		dialog.finish("Test error", False)
		self.assertEqual(dialog.key.get(), "")
		self.assertFalse(dialog.busy)

	def test_missing_key_no_write_no_request(self):
		self.setup_cli("", "", expected=1)
		self.assertFalse(self.local.exists())
		self.assertFalse(json.loads(self.cli("status", "--json"))["key_present"])
		self.assertIn("No OpenRouter key", self.cli("test", expected=1))
		self.conn.request.assert_not_called()

	def test_refused_key_does_not_replace_saved_credentials(self):
		self.setup_cli("", "", key=self.secret)
		original = self.local.read_bytes()
		self.response.status = 401
		self.assertIn("401", self.setup_cli("standard", "30", key="replacement", expected=1))
		self.assertEqual(openrouter_key.current(), self.secret)
		self.assertEqual(self.local.read_bytes(), original)
		self.assertEqual(raven.health(config.load())["status"], "warn")

	def test_config_write_error_restores_original_key(self):
		self.setup_cli("", "", key=self.secret)
		original = openrouter_key._file().read_bytes()
		with patch.object(config, "save_preferences", side_effect=OSError()):
			self.setup_cli("", "55", key="changed", expected=1)
		self.assertEqual(openrouter_key._file().read_bytes(), original)
		self.assertEqual(openrouter_key.current(), self.secret)

	def test_invalid_input_and_noninteractive_refuse_setup(self):
		for args in (("other", ""), ("", "-2"), ("", "301")):
			self.setup_cli(*args, key=self.secret, expected=1)
		with patch("sys.stdin.isatty", return_value=False):
			self.cli("configure", expected=1)
		self.conn.request.assert_not_called()
		self.assertFalse(self.local.exists())

	def test_synthetic_probe_and_environment(self):
		with patch.dict(os.environ, {"OPENROUTER_API_KEY": self.secret}):
			self.assertEqual(json.loads(self.cli("test", "--json"))["status"], "pass")
			self.assertEqual(raven.health(config.load())["status"], "pass")
		method, url, body, headers = self.conn.request.call_args.args
		self.assertEqual((method, url), ("POST", "/api/v1/decisions"))
		self.assertEqual(headers["Authorization"], "Bearer " + self.secret)
		data = json.loads(body)
		self.assertEqual(data["model"], "langchain/raven-1:free")
		self.assertIsInstance(data["state"], list)
		self.assertEqual([message["role"] for message in data["state"]], ["human", "ai"])
		self.assertEqual(data["state"][1]["content"], "tool_1 invoked\ntool_1 failed")
		self.assertEqual(data["questions"]["unresolved"]["type"], "noul")
		self.assertFalse(self.local.exists())

	def test_canonical_model_and_wrong_model(self):
		with patch.dict(os.environ, {"OPENROUTER_API_KEY": self.secret}):
			for model, expected in (("langchain/raven-1-20261208", 0), ("other/model", 1)):
				self.reply["model"] = model
				self.response.read.return_value = json.dumps(self.reply).encode()
				self.cli("test", expected=expected)

	def test_422_reports_trajectory_issue_without_echoing_body_or_storing_key(self):
		self.response.status = 422
		self.response.read.return_value = self.secret.encode()
		message = self.setup_cli("", "", key=self.secret, expected=1)
		self.assertIn("422", message)
		self.assertIn("trajectory", message)
		self.assertFalse(openrouter_key._file().exists())

	def test_bad_response_never_passes_or_leaks(self):
		with patch.dict(os.environ, {"OPENROUTER_API_KEY": self.secret}):
			for value in (True, -1, 2, None, "0.1", float("nan")):
				self.reply["answers"]["unresolved"]["noul"] = value
				self.response.read.return_value = json.dumps(self.reply).encode()
				self.cli("test", expected=1)
			self.response.read.return_value = self.secret.encode()
			self.cli("test", expected=1)
			for code in (302, 402, 403, 429, 500):
				self.response.status = code
				self.assertIn(str(code), self.cli("test", expected=1))
			self.conn.request.side_effect = TimeoutError(self.secret)
			self.assertIn("connection failed", self.cli("test", expected=1))

	def test_preview_opt_in_minimal_payload_and_cache(self):
		event = {"event": "failed", "component_kind": "tool", "component_id": "a" * 64, "ref": {"private": "path"}}
		trace = {"truncated": False, "coverage": "partial", "events": [event]}
		rows = [{"trace": trace, "key": {"session_id": "private-id"}}, {"trace": {**trace, "truncated": True}}, {"trace": None}]
		self.enterContext(patch.object(paths, "machine_id", return_value="fixture"))
		self.enterContext(patch.object(raven.skill_traces, "inspect", return_value=rows))
		self.enterContext(patch.dict(os.environ, {"OPENROUTER_API_KEY": self.secret}))
		self.assertEqual(json.loads(self.cli("evaluate", "--json"))["eligible"], 1)
		self.conn.request.assert_not_called()
		result = json.loads(self.cli("evaluate", "--json", "--send"))
		self.assertEqual(result["sent"], 1)
		data = json.loads(self.conn.request.call_args.args[2])
		self.assertEqual(data["state"][1], {"role": "ai", "content": "tool_1 failed"})
		self.assertNotIn("private", str(data))
		self.assertNotIn(event["component_id"], str(data))
		saved = runstate.read_json(self.home / "raven" / result["results"][0]["file"])
		self.assertEqual(saved["source"]["session_id"], "private-id")
		self.assertEqual(saved["unresolved_probability"], 0.94)
		self.assertEqual(json.loads(self.cli("evaluate", "--send", "--json"))["sent"], 0)
		self.conn.request.assert_called_once()
