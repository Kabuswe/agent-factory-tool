"""Verify the optional terminal bridge without requiring Node, a model or an actual TTY."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import af
from agent_factory import config, onboarding, paths, setup


class OnboardingTests(unittest.TestCase):
	def setUp(self):
		self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
		self.home = self.base / "home"
		self.local = self.home / "config.toml"
		self.args = Namespace(ink=True, data=str(self.base / "data"), install_schedule=False)
		self.enterContext(patch.dict(os.environ, {"AF_HOME": str(self.home), "AF_DATA": ""}))
		self.settings = config.load()
		self.settings["models"] = dict(primary="codex", model="model-a", fallback="none", fallback_model="")
		self.settings["private"] = {"salt": "should-not-be-forwarded"}
		self.manifest = self.base / "tool/onboarding/node_modules/ink/package.json"
		self.manifest.parent.mkdir(parents=True)
		self.manifest.touch()
		self.enterContext(patch.object(paths, "repo_root", return_value=self.base / "tool"))
		self.enterContext(patch.object(onboarding.sys.stdin, "isatty", return_value=True))
		self.enterContext(patch.object(onboarding.sys.stdout, "isatty", return_value=True))
		self.enterContext(patch.object(onboarding.shutil, "which", return_value="node"))
		self.enterContext(patch.object(onboarding.models, "installed", return_value=["codex"]))
		self.spawn = self.enterContext(patch.object(onboarding.subprocess, "run"))

	def fake_reply(self, payload, exit_code=0):
		def reply(cmd):
			self.assertNotIn("should-not-be-forwarded", str(cmd))
			source = Path(cmd[2]).read_text(encoding="utf8")
			self.assertNotIn("should-not-be-forwarded", source)
			self.assertEqual(json.loads(source)["choice"]["model"], "model-a")
			if payload is not None:
				Path(cmd[3]).write_text(json.dumps(payload), encoding="utf8")
			return Namespace(returncode=exit_code)
		self.spawn.side_effect = reply

	def test_validated_choices_only(self):
		choice = dict(primary="gemini", model="auto", fallback="codex", fallback_model="model-b")
		self.fake_reply({**choice, "limit": 64})
		self.assertEqual(setup.preferences(self.settings, self.args), (choice, 64))
		saved = paths.read_toml(self.local)
		self.assertEqual(saved["models"], choice)
		self.assertEqual(saved["skill_traces"]["max_raw_mib"], 64)
		self.assertNotIn("private", saved)
		self.assertFalse(Path(self.spawn.call_args.args[0][-1]).exists())

	def test_only_opencode_installed(self):
		del self.settings["models"]
		self.args.install_schedule = True
		def reply(cmd):
			initial = json.loads(Path(cmd[2]).read_text(encoding="utf8"))
			self.assertEqual(initial["choice"]["primary"], "opencode")
			self.assertEqual(initial["choice"]["model"], "")
			Path(cmd[3]).write_text(json.dumps({"routes": ["opencode=local/demo"], "limit": 64}))
			return Namespace(returncode=0)
		self.spawn.side_effect = reply
		with patch.object(onboarding.models, "installed", return_value=["opencode"]), patch.object(onboarding.adapters, "catalog", return_value={}):
			self.assertEqual(setup.preferences(self.settings, self.args)[0]["model"], "local/demo")

	def test_ordered_routes(self):
		self.fake_reply({"routes": ["opencode=local/abc", "hermes=cloud/example", "grok=test"], "limit": 48})
		choice, limit = setup.preferences(self.settings, self.args)
		self.assertEqual((choice["extra_routes"], limit), (["grok=test"], 48))

	def test_cancel_or_invalid_choice_cannot_change_settings(self):
		sample = dict(self.settings["models"], limit=64)
		for value, code in [(None, 130), (None, 1), (None, 0), (dict(sample, limit=0), 0),
				(dict(sample, model="bad model"), 0), (dict(sample, extra=True), 0), (dict(sample, model=12), 0)]:
			self.fake_reply(value, code)
			with self.assertRaises((RuntimeError, ValueError)):
				setup.preferences(self.settings, self.args)
			self.assertFalse(self.local.exists())

	def test_uninstalled_or_redirected_and_conflicting_data_path(self):
		with patch.dict(os.environ, {"AF_DATA": str(self.base / "other")}), self.assertRaisesRegex(RuntimeError, "AF_DATA"):
			setup.preferences(self.settings, self.args)
		with patch.object(onboarding.sys.stdin, "isatty", return_value=False), self.assertRaisesRegex(RuntimeError, "terminal"):
			setup.preferences(self.settings, self.args)
		self.manifest.unlink()
		with self.assertRaisesRegex(RuntimeError, "npm ci"):
			setup.preferences(self.settings, self.args)
		self.spawn.assert_not_called()
		self.assertFalse(self.local.exists())

	def test_noninteractive_flags_are_never_overridden(self):
		for args in (["doctor"], ["init", "--json"], ["init", "--primary", "codex"], ["init", "--trace-max-mib", "16"]):
			with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
				af.main([*args, "--ink"])
		self.spawn.assert_not_called()
