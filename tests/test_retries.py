import json
import unittest
from pathlib import Path

from agent_factory import raven_review as rr, trace_events, release, guidance
from tests.test_verification import codex


class RetryTests(unittest.TestCase):
	def test_codex_retries_group_and_close_once(self):
		rows = []
		for i, code in enumerate((1, 1, 0, 1)):
			records = codex(json.dumps({"exit_code": code, "output": "private"}), "shell_command", str(i))
			records[0]["payload"]["arguments"] = json.dumps({"command": "private"})
			rows.extend(records)
		raw = {"records": rows}
		trace = trace_events.extract(raw, "codex")
		first, last = rr.inspect_trace({**trace, "provider": "codex"}, raw)
		self.assertEqual(len(first["attempts"]), 2)
		self.assertEqual(rr.baseline(first), "recovered")
		self.assertEqual(rr.baseline(last), "unknown")
		self.assertNotIn("private", json.dumps(rr.packet([first, last])))

	def test_copilot_native_pair(self):
		rows = [{"type": "tool.execution_start", "data": {"toolName": "shell", "toolCallId": "a", "arguments": {"cmd": "private"}}},
			{"type": "tool.execution_complete", "data": {"toolCallId": "a", "success": False}}]
		raw = {"records": rows}
		trace = trace_events.extract(raw, "copilot")
		issue, = rr.inspect_trace({**trace, "provider": "copilot"}, raw)
		self.assertEqual(rr.baseline(issue), "unknown")

	def test_unmet_requires_matching_postcondition_and_phase(self):
		op = {"name": "Bash", "request": {"command": "verify"}, "end": (0, 2, 0), "phase": "current",
			"post": "unmet", "cwd": "a"}
		next_op = {**op, "post": "met", "start": (0, 3, 0)}
		self.assertIsNone(rr.link(op, {**next_op, "phase": "baseline"}))
		self.assertIsNone(rr.link(op, {**next_op, "cwd": "b"}))
		match = {"relation": rr.link(op, next_op), "signal": "checks_passed"}
		issue = {"signal": "unmet_postcondition", "wrapper": "failed", "matches": [match]}
		self.assertEqual(rr.baseline(issue), "unknown")
		match["postcondition"] = "met"
		self.assertEqual(rr.baseline(issue), "recovered")

	def test_boundary_and_duplicate_lock(self):
		self.assertEqual(rr.baseline({"signal": "launch_rejected", "wrapper": "rejected"}), "boundary")
		issue = {"signal": "resource_busy", "wrapper": "succeeded",
			"matches": [{"relation": "same_locked_target", "signal": "resource_busy"}]}
		self.assertEqual(rr.baseline(issue), "open")
		issue["matches"].append({"relation": "possible_cleanup_path_absent", "signal": "succeeded"})
		self.assertEqual(rr.baseline(issue), "unknown")

	def test_portable_bundle(self):
		root = Path(__file__).resolve().parents[1]
		directory = root / "templates" / "data-repo" / "guidance" if (root / "templates").exists() else root / "guidance"
		self.assertTrue(release.verify(directory)[0])
		self.assertTrue(any("postconditions" in r["text"] for r in guidance.core_rules(directory)))
		for name in ("build-environment-preflight", "windows-shell-and-encoding", "long-running-commands", "regression-guard"):
			self.assertIn("## ", (directory / "skills" / name / "SKILL.md").read_text(encoding="utf-8"))
