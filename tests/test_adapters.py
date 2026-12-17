"""Fixture CLIs for new route contracts and privacy boundaries."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_factory import adapters, claude, config, providers


class AdapterTests(unittest.TestCase):
	def setUp(self):
		self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
		self.enterContext(patch.dict(os.environ, {"AF_HOME": str(self.home)}))
		self.config = config.load()
		self.run = self.enterContext(patch.object(subprocess, "run"))

	def test_opencode_discovery_and_probe(self):
		self.run.return_value = subprocess.CompletedProcess([], 0, b"example/main\ninvalid\nexample/main\n", b"")
		self.assertEqual(adapters.catalog(self.config, ["opencode"])["opencode"], ["example/main"])
		records = [{"type": "step_start"}, {"type": "text", "part": {"text": '{"answer":41}'}},
			{"type": "step_finish", "part": {"reason": "stop"}}]
		self.run.return_value.stdout = "\n".join(map(json.dumps, records)).encode()
		providers.probe(self.config, ("opencode", "example/main"))
		self.assertIn("--standalone", self.run.call_args.args[0])
		self.assertIn(b"[17, 24]", self.run.call_args.kwargs["input"])
		self.assertNotIn("[17, 24]", str(self.run.call_args.args))

	def test_custom_executable_stays_unchanged_across_model_probes(self):
		self.config["extract"]["opencode_command"] = ["custom-opencode"]
		self.config["models"] = dict(primary="opencode", model="local/a", fallback="opencode", fallback_model="local/b")
		records = [{"type": "text", "part": {"text": '{"answer":41}'}}, {"type": "step_finish", "part": {"reason": "stop"}}]
		self.run.return_value = subprocess.CompletedProcess([], 0, "\n".join(map(json.dumps, records)).encode(), b"")
		versions = []
		results = providers.health(self.config, lambda cmd: (versions.append(cmd) is None, "installed"))
		self.assertEqual([r["status"] for r in results], ["pass", "pass"])
		self.assertEqual(versions, [["custom-opencode", "--version"]] * 2)
		self.assertEqual(self.config["extract"]["opencode_command"], ["custom-opencode"])
		self.assertEqual([c.args[0].count("--model") for c in self.run.call_args_list], [1, 1])
		self.assertEqual([c.args[0][-1] for c in self.run.call_args_list], ["local/a", "local/b"])

	def test_grok_file_is_short_lived_and_hermes_is_qualified(self):
		def grok(cmd, **kwargs):
			self.assertNotIn("private", str(cmd))
			self.assertIn("--tools=", cmd)
			self.file = Path(cmd[-1])
			self.assertIn("private", self.file.read_text(encoding="utf8"))
			return subprocess.CompletedProcess(cmd, 0, b'{"result":{"answer":41}}', b"")
		self.run.side_effect = grok
		providers.invoke(self.config, ("grok", "test"), "", providers.PROBE, "private", timeout=2)
		self.assertFalse(self.file.exists())
		self.run.side_effect = None
		self.run.return_value = subprocess.CompletedProcess([], 0, b'{"answer":41}\nsession_id: 123', b"")
		providers.probe(self.config, ("hermes", "openrouter/org/model"))
		self.assertEqual(self.run.call_args.args[0][-4:], ["--provider", "openrouter", "--model", "org/model"])
		self.assertIn("--safe-mode", self.run.call_args.args[0])

	def test_no_replay_on_bad_output_and_no_diagnostics_with_private_data(self):
		for body in (b'{"type":"text","part":{"text":"private"}}', b'{"type":"tool_use"}', b'invalid'):
			self.run.return_value = subprocess.CompletedProcess([], 0, body, b"")
			with self.assertRaisesRegex(claude.CallFailed, "^InvalidOutput$"):
				providers.probe(self.config, ("opencode", "local/test"))
		for code, exc in [(b"429", claude.LimitReached), (b"401", claude.CallFailed)]:
			self.run.return_value = subprocess.CompletedProcess([], 1, code, b"private")
			with self.assertRaises(exc) as caught:
				providers.probe(self.config, ("grok", "example"))
			self.assertNotIn("private", str(caught.exception))
