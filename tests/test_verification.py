import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import af
from agent_factory import trace_events, verification


def codex(output, name="exec", call="1"):
	return [{"type": "response_item", "payload": {"type": kind, "call_id": call, **fields}}
		for kind, fields in [("function_call", {"name": name, "arguments": "private"}),
			("function_call_output", {"output": output})]]


class EvidenceTests(unittest.TestCase):
	def test_headers_rejection_and_order(self):
		rejection = 'Script failed\nWall time 0.1 seconds\nOutput:\n\nScript error:\nexec_command failed: CreateProcess { message: "Rejected(private'
		rows = codex([{"type": "text", "text": rejection}]) + codex("Script failed\nprivate", "wait", "2")
		rows += codex("Script completed\nScript failed", call="3") + codex(rejection, "example", "4")
		saved = trace_events.extract({"records": rows}, "codex")
		self.assertNotIn("private", json.dumps(saved))
		self.assertEqual([x["event"] for x in saved["events"]], ["invoked", "rejected", "invoked", "failed",
			"invoked", "returned", "invoked", "returned"])
		self.assertEqual(saved["events"][1]["signal"], "launch_rejected")

	def test_completed_script_with_nonzero_child(self):
		header = "Script completed\nWall time 1.0 seconds\nOutput:\n\n"
		data = {"chunk_id": "private", "wall_time_seconds": 0.7, "exit_code": 2, "output": "private"}
		envelope = json.dumps(data)
		for name in ("exec", "wait"):
			status, meta = verification.evidence("codex", name, "returned", header + envelope)
			self.assertEqual((status, meta), ("failed", {"script_status": "completed", "exit_code": 2}))
			for fake in [header + envelope + "more", envelope, header + json.dumps({"exit_code": 1, "output": "private"})]:
				self.assertEqual(verification.evidence("codex", name, "returned", fake), ("returned", {}))

	def test_native_shell_envelope_strict_types(self):
		for value, expected in [(0, "succeeded"), (2, "failed"), (False, "returned"), ("2", "returned")]:
			output = json.dumps({"metadata": {"exit_code": value}, "output": "private"})
			record = trace_events.extract({"records": codex(output, "shell_command")}, "codex")["events"][-1]
			self.assertEqual(record["event"], expected)
			self.assertNotIn("private", str(record))

	def test_permission_and_inner_errors(self):
		self.assertEqual(verification.evidence("claude", "Bash", "failed", "user denied permission")[0], "rejected")
		for text, signal in [("1 failed\n43 passed", "failed_checks"), ("Tests 5 passed\nTests 2 failed", "mixed_checks"),
				("failed to run git: exit status 128", "subcommand_failed")]:
			self.assertEqual(verification.evidence("claude", "Bash", "succeeded", text), ("succeeded", {"signal": signal}))

	def run_phase(self, phase, code, *args):
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			rc = af.main(["verify", "--phase", phase, *args, "--", sys.executable, "-c", code])
		wrapper, meta = verification.evidence("claude", "Bash", "failed" if rc else "succeeded", out.getvalue())
		self.assertEqual(meta["phase"], phase)
		return rc, meta

	def test_negative_requires_specific_failure(self):
		for code, expected in [("print('FAIL old-state');exit(1)", 0), ("print('unrelated');exit(1)", 1), ("print('FAIL old-state')", 1)]:
			rc, meta = self.run_phase("negative", code, "--expect-failure", "FAIL old-state")
			self.assertEqual(rc, expected)
			self.assertEqual(meta["signal"], "unexpected_control" if expected else "expected_failure")

	def test_bad_cli_or_missing_command_and_invalid_marker(self):
		with contextlib.redirect_stderr(io.StringIO()):
			for args in ([], ["--", "missing"], ["--expect-failure", "x", "--", "missing"]):
				with self.assertRaises(SystemExit):
					af.main(["verify", "--phase", "negative" if len(args)==2 else "current", *args])
			self.assertEqual(af.main(["verify", "--phase", "current", "--", "af-absent-executable-uuid"]), 2)
		self.assertEqual(verification.evidence("claude", "Bash", "failed", "AF_VERIFY_V1 current 1 passed met"), ("failed", {}))
		self.assertEqual(verification.signal("x__preview_start", "returned", "broken"), "returned")

	def test_postcondition_and_exit(self):
		with tempfile.TemporaryDirectory() as d:
			path = str(Path(d) / "absent")
			rc, meta = self.run_phase("current", "print('done')", "--exists", path)
			self.assertEqual((rc, meta["signal"], meta["postcondition"]), (1, "unmet_postcondition", "unmet"))
			rc, meta = self.run_phase("baseline", "print('done')", "--absent", path)
			self.assertEqual((rc, meta["exit_code"], meta["postcondition"]), (0, 0, "met"))
		rc, meta = self.run_phase("current", "print('1 failed')")
		self.assertEqual((rc, meta["exit_code"], meta["signal"]), (1, 0, "failed_checks"))
