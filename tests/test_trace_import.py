import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_factory import config, digest, paths, raven_review, skill_traces, trace_events, trace_import, triage


class TraceImportTests(unittest.TestCase):
	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name) / "data"
		self.source = self.root.parent / "export.json"
		self.enterContext(patch.dict(os.environ, AF_HOME=str(self.root.parent / "local")))
		paths.initialize(self.root)
		self.cfg = config.load()

	def test_cli_only_imports_into_an_initialized_destination(self):
		self.source.write_text('{"role":"user","content":"private text"}', encoding="utf-8")
		argv = ["opencode", str(self.source), "--json"]
		missing = self.root.parent / "uninitialized"
		with contextlib.redirect_stdout(io.StringIO()) as out:
			self.assertEqual(trace_import.main(argv, lambda: missing), 1)
		self.assertIn("error", json.loads(out.getvalue()))
		self.assertFalse(missing.exists())
		with contextlib.redirect_stdout(io.StringIO()) as out:
			self.assertEqual(trace_import.main(argv, lambda: self.root), 0)
		self.assertEqual(json.loads(out.getvalue())["status"], "imported")
		self.assertNotIn("private", out.getvalue())

	def test_opencode_roundtrip(self):
		data = {"info": {"id": "private-id"}, "messages": [
			{"type": "user", "text": "private prompt"},
			{"type": "assistant", "content": [{"type": "tool", "id": "private-call", "name": "bash",
				"state": {"status": "error", "input": {"command": "pytest private"}, "error": {"message": "private error"}}}]},
			{"type": "assistant", "content": [{"type": "text", "text": "private summary"}]}]}
		def ingest():
			self.source.write_text(json.dumps(data), encoding="utf-8-sig")
			return trace_import.ingest(self.cfg, self.root, "opencode", self.source)
		self.assertEqual(ingest()["status"], "imported")
		self.assertEqual(ingest()["status"], "unchanged")
		directory = paths.machine_dir(self.root)
		ledger = (directory / "ledger.jsonl").read_text()
		self.assertEqual(len(ledger.splitlines()), 1)
		self.assertNotIn("private", ledger)
		entry, = triage.latest_entries(directory)
		payload = json.loads(digest.raw_path(entry).read_bytes())
		self.assertEqual(len(digest.messages(payload)), 2)
		self.assertEqual(skill_traces.run(self.cfg, self.root)["scan"]["completed"], 1)
		sidecar, = (paths.home() / "skill-traces").rglob("*.json")
		trace = json.loads(sidecar.read_bytes())
		self.assertNotIn("private", json.dumps(trace))
		issues = raven_review.inspect_trace(trace, payload)
		self.assertEqual([i["wrapper"] for i in issues], ["failed"])
		self.assertNotIn("private", json.dumps(raven_review.packet(issues)))
		data["messages"][0]["text"] = "changed"
		self.assertEqual(ingest()["version"], 2)

	def test_function_and_block_formats(self):
		for provider, rows, expected in [
			("hermes", [{"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "terminal", "arguments": "{}"}}]},
				{"role": "tool", "tool_call_id": "a", "content": "ok"}], "returned"),
			("grok", [{"message": {"role": "assistant", "content": [{"type": "tool_use", "id": "a", "name": "bash"}]}},
				{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "is_error": True}]}], "failed"),
			("opencode", [{"info": {"role": "assistant"}, "parts": [{"type": "tool", "callID": "a", "tool": "read",
				"state": {"input": {"filePath": "/home/u/.config/opencode/skills/af-example/SKILL.md"}, "status": "completed"}}]}], "loaded"),
		]:
			raw = "\n".join(map(json.dumps, rows)).encode()
			trace = trace_events.extract(trace_import.normalize(trace_import.decode(raw)[1]), provider)
			self.assertEqual(trace["events"][-1]["event"], expected)

	def test_bad_input_has_no_ledger(self):
		self.cfg["triage"]["max_raw_bytes"] = 100
		for raw in (b"{}", b"[" + b" " * 110 + b"]", b'{"role":"tool"}', b"bad"):
			self.source.write_bytes(raw)
			with self.assertRaises(ValueError):
				trace_import.ingest(self.cfg, self.root, "opencode", self.source)
		self.assertFalse(triage.latest_entries(paths.machine_dir(self.root)))
