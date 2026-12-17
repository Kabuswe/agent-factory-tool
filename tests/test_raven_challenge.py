import contextlib
import io
import json
import unittest
from unittest.mock import Mock, patch

from agent_factory import raven, raven_challenge as challenge, raven_review as rr


class ChallengeTests(unittest.TestCase):
	def test_private_preview_and_strict_answers(self):
		with patch.object(raven.openrouter_key, "current") as key, patch.object(raven, "request") as send:
			with contextlib.redirect_stdout(io.StringIO()) as out:
				self.assertEqual(raven.main(["challenge", "--json"]), 0)
			self.assertEqual(json.loads(out.getvalue())["sent"], 0)
			key.assert_not_called()
			send.assert_not_called()
			send.return_value = {"answers": {"case_1": {"type": "choice", "choice": "recovered"}}}
			with self.assertRaises(RuntimeError):
				challenge.run({}, True, key, send)

	def test_two_orders_no_automatic_approval(self):
		def answer(opts, key, packet):
			self.assertNotIn("expected\":", json.dumps(packet))
			labels = {}
			for k, q in packet["questions"].items():
				case, = [c for c in challenge.CASES if c[1] in q["instructions"]]
				labels[k] = {"type": "choice", "choice": case[3] if k != "case_1" else "uncertain"}
			return {"answers": labels, "model": "fixture"}

		report = challenge.run({}, True, lambda: "unused", answer)
		self.assertEqual(report["sent"], 2)
		self.assertTrue(report["advisory"])
		self.assertEqual(report["matched_both"], len(challenge.CASES)-2)

	def test_phase_and_postcondition_are_closed_categories(self):
		item = {"wrapper": "failed", "signal": "unmet_postcondition", "phase": "current", "postcondition": "unmet",
			"matches": [{"relation": "same_request", "signal": "checks_passed", "postcondition": "met"}]}
		self.assertIn("postcondition=met", json.dumps(rr.packet([item])))
		with self.assertRaises(ValueError):
			rr.packet([{**item, "phase": "private"}])

	def test_ambiguous_excludes_boundaries_and_includes_hidden_only(self):
		trace = {"provider": "claude", "truncated": False, "coverage": "partial", "events": [{"event": "succeeded", "signal": "mixed_checks"}]}
		row = {"entry": {"provider": "claude"}, "trace": trace, "raw": "available", "path": "test", "key": {"raw_sha256": "x"}}
		issues = [{"wrapper": "rejected", "signal": "user_declined", "matches": []},
			{"wrapper": "succeeded", "signal": "mixed_checks", "matches": []}]
		request = Mock()
		with patch.object(rr.trace_store, "process", return_value=("complete", 0, {})), patch.object(rr, "inspect_trace", return_value=issues):
			result = rr.review(raven.config.load(), [row], 1, False, {"model": "test"}, Mock(), request, ambiguous=True)
		self.assertEqual(result["other"]["decisive_incidents"], 1)
		self.assertEqual([i["local"] for i in result["results"][0]["issues"]], ["mixed"])
		request.assert_not_called()
