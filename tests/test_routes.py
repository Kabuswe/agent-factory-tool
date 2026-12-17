"""Isolated route settings and adapter contract checks."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import af
from agent_factory import claude, config, models, providers


class RouteTests(unittest.TestCase):
	def setUp(self):
		self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
		self.enterContext(patch.dict(os.environ, {"AF_HOME": str(self.home)}))

	def cli(self, *args, code=0):
		with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
			self.assertEqual(af.main(["models", "set", "--json", *args]), code, out.getvalue())
		return out.getvalue()

	def test_order_replacement_memory_and_disable(self):
		self.cli("--route", "opencode=local/test", "--route", "hermes=openrouter/org/other", "--route", "grok=model-x")
		self.assertEqual(models.plan(config.load()), [("opencode", "local/test"), ("hermes", "openrouter/org/other"), ("grok", "model-x")])
		self.cli("--route", "codex=a", "--route", "codex=b", "--route", "gemini=c")
		self.assertEqual(models.plan(config.load())[-1], ("gemini", "c"))
		self.cli("--fallback", "none")
		self.assertEqual(models.plan(config.load()), [("codex", "a")])
		self.cli("--primary", "opencode")
		self.assertEqual(models.plan(config.load()), [("opencode", "local/test")])

	def test_discover_legacy_pair_and_prefer_installed_cli(self):
		with patch.object(models, "installed", return_value=["opencode"]):
			self.assertEqual(models.choose(config.load(), {"model": "local/model"})["primary"], "opencode")
		config.save_preferences(models={"primary": "codex", "model": "unit-test"})
		with patch.object(models, "installed", return_value=[]), contextlib.redirect_stdout(io.StringIO()) as out:
			self.assertEqual(af.main(["models", "discover"]), 0)
		self.assertIn("Fallback none", out.getvalue())

	def test_invalid_routes_do_not_write(self):
		for args in [("codex=x", "--route", "codex=x"), ("opencode=unqualified",), ("hermes=/bad",),
				("unknown=x",), ("codex=x", "--primary", "codex"), ("claude",), ("grok=--flag",)]:
			self.cli("--route", *args, code=1)
		self.assertFalse((self.home / "config.toml").exists())

	def test_three_attempts_then_resume_and_stop_on_invalid_payload(self):
		cfg = config.load()
		cfg["models"] = models.ordered(["opencode=local/test", "hermes=provider/model", "grok=final"])
		with patch.object(providers, "invoke", side_effect=[claude.CallFailed("Exit1"), claude.LimitReached(), {}, {}]) as call:
			for _ in range(2):
				providers.request(cfg, "", {}, "")
			self.assertEqual([c.args[1] for c in call.call_args_list], models.plan(cfg) + [("grok", "final")])
		cfg.pop("_route")
		with patch.object(providers, "invoke", side_effect=claude.CallFailed("InvalidOutput")) as call:
			with self.assertRaises(claude.CallFailed):
				providers.request(cfg, "", {}, "")
			self.assertEqual(call.call_count, 1)
