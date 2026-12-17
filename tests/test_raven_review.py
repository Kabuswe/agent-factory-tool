"""Offline regression checks for the opt-in incident reviewer."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent_factory import raven, raven_review as rr
from tests.raven_controls import CASES, controls


class ReviewTests(unittest.TestCase):
	def setUp(self):
		self.trace = {"events": [], "coverage": "partial", "truncated": False}
		self.raw = [{"records": []}, {"records": []}]

	def add(self, command="private", status="failed", output="private", part=0, name="Bash"):
		records = self.raw[part]["records"]
		i = len(records)
		uid = f"private-{i}"
		call = {"type": "tool_use", "name": name, "id": uid, "input": {"command": command}}
		result = {"type": "tool_result", "tool_use_id": uid, "content": output}
		records.extend({"message": {"content": [v]}} for v in (call, result))
		self.trace["events"].append({"event": status, "ref": {"index": i+1, "part": part},
			"call_ref": {"index": i, "part": part}})

	def inspect(self):
		return rr.inspect_trace(self.trace, self.raw)

	def test_source_order_isolated_streams_and_same_tool_different_command(self):
		self.add()
		self.add(status="succeeded", part=1)
		self.add("unrelated", "succeeded")
		self.add(status="succeeded")
		self.trace["events"].reverse()
		issue, = self.inspect()
		self.assertEqual(issue["matches"], [{"ref": (0, 5, 0), "relation": "same_request", "signal": "succeeded"}])
		self.assertEqual(rr.baseline(issue), "recovered")

	def test_overlapping_retry_and_bad_pointers_do_not_prove_recovery(self):
		self.add()
		self.add(status="succeeded")
		records = self.raw[0]["records"]
		records[1], records[2] = records[2], records[1]
		a, b = self.trace["events"]
		a["ref"]["index"], b["call_ref"]["index"] = 2, 1
		self.assertEqual(self.inspect()[0]["matches"], [])
		for index in (-1, 0, 40, None):
			b["call_ref"]["index"] = index
			self.assertEqual(self.inspect()[0]["matches"], [])

	def test_wrapper_conflicts_and_comparison(self):
		self.add("npm test", "succeeded", "1 failed | 43 passed")
		self.add("npm test", "succeeded", "44 passed")
		self.add("vitest run", "succeeded", "Tests 90 passed\nTests 7 failed | 83 passed")
		self.add("gh repo clone org/repo", "succeeded", "failed to run git: exit status 128")
		self.add("gh repo clone org/repo tmp", "succeeded", "Switched to a new branch 'main'")
		self.add("rm private", "succeeded", "rm: cannot remove 'private': Device or resource busy")
		self.assertEqual([(i["signal"], rr.baseline(i)) for i in self.inspect()],
			[("failed_checks", "recovered"), ("mixed_checks", "mixed"),
			 ("subcommand_failed", "recovered"), ("resource_busy", "unknown")])

	def test_later_green_suite_does_not_erase_an_earlier_comparison(self):
		self.add("vitest run", "succeeded", "Tests 52 passed (52)\nTests 3 failed | 75 passed (78)")
		self.add("vitest run", "succeeded", "Tests 78 passed (78)")
		self.add("node next.mjs", "succeeded", "FAIL R1 example\n=== staging copy")
		mixed, failed = self.inspect()
		self.assertEqual(mixed["matches"][0]["signal"], "checks_passed")
		self.assertEqual(rr.baseline(mixed), "mixed")
		self.assertEqual(failed["signal"], "failed_checks")

	def test_unrelated_runner_arguments_checkout_or_repository_do_not_close(self):
		self.add("pytest tests/first", "succeeded", "1 failed")
		self.add("pytest tests/second", "succeeded", "1 passed")
		self.add("cd other && pytest tests/first", "succeeded", "1 passed")
		self.add("git clone https://host/private", "succeeded", "failed to run git: exit status 128")
		self.add("git clone https://host/different", "succeeded", "Switched to branch 'main'")
		self.assertEqual([rr.baseline(i) for i in self.inspect()], ["unknown", "unknown"])

	def test_locked_cleanup_is_one_incident_with_weak_absence_evidence(self):
		self.add("rm test", "succeeded", "rm: cannot remove 'test': Device or resource busy")
		self.add("rm -d test", "failed", "rm: cannot remove 'test': Device or resource busy")
		self.add("Test-Path test", "succeeded", "False", name="PowerShell")
		issue, = self.inspect()
		self.assertEqual(len(issue["attempts"]), 2)
		self.assertEqual(rr.baseline(issue), "unknown")

	def test_specific_result_markers(self):
		self.assertEqual(rr.signal("Bash", "failed", "user declined to trust"), "user_declined")
		self.assertEqual(rr.signal("Bash", "failed", "too long to hand to the shell"), "command_not_started")
		self.assertEqual(rr.signal("Write", "failed", "File has not been read yet"), "read_required")
		self.assertEqual(rr.signal("Write", "returned", "file has been updated successfully"), "write_confirmed")
		self.assertEqual(rr.signal("x__preview_start", "returned", '{"serverId":"x","port":80}\nmetadata'), "server_started")
		self.assertEqual(rr.signal("Read", "succeeded", "Tests 1 failed"), "succeeded")

	def test_controls_and_closed_vocabulary(self):
		self.assertEqual([rr.baseline(i) for i in controls()], [c[-1] for c in CASES])
		self.add()
		self.add(status="succeeded")
		issue, = self.inspect()
		self.assertNotIn("private", json.dumps(rr.packet([issue])))
		for target, field in [(issue, "wrapper"), (issue, "signal"), (issue["matches"][0], "relation"),
				(issue["matches"][0], "signal")]:
			with patch.dict(target, {field: "private"}), self.assertRaises(ValueError):
				rr.packet([issue])

	def test_invalid_or_partial_decisions_fail_closed(self):
		body = rr.packet(controls()[:2])
		for answer in [None, {"type": "noul"}, {"type": "choice", "choice": "typo"}]:
			request = Mock(return_value={"answers": {"case_1": {"type": "choice", "choice": "open"}, "case_2": answer}})
			with self.assertRaises(RuntimeError):
				rr.classify({}, "", body, request)

	def test_preview_batches_cache_and_disagreement(self):
		for n in range(11):
			self.add(str(n))
		home = Path(self.enterContext(tempfile.TemporaryDirectory()))
		self.enterContext(patch.dict(os.environ, {"AF_HOME": str(home)}))
		row = {"trace": self.trace, "entry": {"provider": "claude"}, "key": {"raw_sha256": "private"},
			"raw": "available", "path": "fixture"}
		self.enterContext(patch.object(raven.paths, "machine_id", return_value="fixture"))
		self.enterContext(patch.object(raven.skill_traces, "inspect", return_value=[row]))
		process = self.enterContext(patch.object(rr.trace_store, "process", return_value=("complete", None, self.raw)))
		key = self.enterContext(patch.object(raven.openrouter_key, "current", return_value="fixture"))
		request = self.enterContext(patch.object(raven, "request"))
		request.side_effect = lambda opts, key, body: {"model": "fixture",
			"answers": {k: {"type": "choice", "choice": "recovered"} for k in body["questions"]}}

		def cli(*args):
			with contextlib.redirect_stdout(io.StringIO()) as output:
				self.assertEqual(raven.main(["review", "--json", *args]), 0)
			return json.loads(output.getvalue())

		self.assertEqual(cli()["eligible"], 2)
		key.assert_not_called()
		request.assert_not_called()
		self.assertFalse((home / "raven" / rr.VERSION).exists())
		result = cli("--send")
		self.assertEqual(result["sent"], 1)
		self.assertEqual(len(request.call_args.args[2]["questions"]), 10)
		self.assertNotIn("private", json.dumps(request.call_args.args[2]))
		record = json.loads((home / "raven" / rr.VERSION / result["results"][0]["file"]).read_bytes())
		self.assertEqual(record["issues"][0]["decision"], "recovered")
		self.assertEqual(record["issues"][0]["triage"], "unknown")
		self.assertEqual(cli("--send")["sent"], 1)
		self.assertEqual(cli("--send")["sent"], 0)
		self.assertEqual(request.call_count, 2)
		process.return_value = ("mismatch", None, None)
		self.assertEqual(cli("--send")["other"], {"mismatch": 1})
		self.assertEqual(request.call_count, 2)
