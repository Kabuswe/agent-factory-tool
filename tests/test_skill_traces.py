"""Synthetic native exports and isolated trace-cache regression tests."""

import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import af
from agent_factory import claudex, claude, codex, config, digest, gitsync, paths, runstate, skill_traces, spend, trace_events, trace_store, triage

ROOT = Path(__file__).resolve().parent.parent



def claude_message(role, *content, **metadata):
	return {"type": role, "message": {"role": role, "content": list(content)}, **metadata}



def call(name, call_id, arguments=None):
	return {"type": "tool_use", "name": name, "id": call_id, "input": arguments or {}}



def result(call_id, **values):
	return {"type": "tool_result", "tool_use_id": call_id, **values}



def response(kind, **payload):
	return {"type": "response_item", "payload": {"type": kind, **payload}}



def vscode_part(confirmed=True, **data):
	block = {"kind": "toolInvocationSerialized", "toolId": "example", "toolCallId": "call", "isConfirmed": confirmed, "isComplete": True, **data}
	return {"records": [{"requests": [{"requestId": "request", "response": [block]}]}]}



class NativeFormats(unittest.TestCase):
	def test_claude_links_distinct_skill_read_invocation_and_mcp(self):
		start = claude_message("assistant",
			call("Skill", "a", {"skill": "example"}),
			call("Read", "b", {"file_path": r"C:\FAKE-PATH\.claude\skills\example\SKILL.md"}),
			call("Read", "c", {"file_path": r"C:\FAKE-PATH\notes\SKILL.md"}),
			call("mcp__example__render", "d"),
		)
		end = claude_message("user", result("b", is_error=False), result("a"), result("c", is_error=True), result("d", is_error=False))
		payload = [{"records": [end]}, {"records": [start], "messages": [start]}]
		extracted = trace_events.extract(payload, "claude")
		observed = [(event["component_kind"], event["event"]) for event in extracted["events"]]
		self.assertCountEqual(observed, [
			("skill", "invoked"), ("skill", "read_requested"), ("tool", "invoked"), ("plugin_tool", "invoked"),
			("skill", "loaded"), ("skill", "returned"), ("tool", "failed"), ("plugin_tool", "succeeded"),
		])
		loaded = next(event for event in extracted["events"] if event["event"] == "loaded")
		self.assertEqual(loaded["ref"], {"part": 0, "stream": "records", "index": 0, "item": 0})
		self.assertEqual(loaded["call_ref"]["part"], 1)
		self.assertNotIn("FAKE-PATH", json.dumps(extracted))
		self.assertTrue(all(event["version"] is None for event in extracted["events"]))



	def test_codex_uses_native_envelope_and_never_interprets_output(self):
		start = response("function_call", call_id="call", name="mcp__example__render", arguments="SECRET-ARGS")
		end = response("function_call_output", call_id="call", output="SECRET-RESULT\nProcess exited with code 0")
		mention = response("message", text="mcp__example__render", role="user")
		saved = trace_events.extract([{"records": [start, end]}, {"records": [start, end, mention]}], "codex")
		self.assertEqual(saved["coverage"], "structured")
		self.assertEqual([event["event"] for event in saved["events"]], ["invoked", "returned"])
		self.assertNotIn("SECRET", json.dumps(saved))
		self.assertNotIn("mcp__example", json.dumps(saved))



	def test_copilot_numeric_and_boolean_status_are_distinct(self):
		start = {"type": "tool.execution_start", "data": {"toolCallId": "call", "toolName": "view"}}
		end = {"type": "tool.execution_complete", "data": {"toolCallId": "call", "success": False}}
		payload = {"records": [start, end]}
		self.assertEqual([row["event"] for row in trace_events.extract(payload, "copilot")["events"]], ["invoked", "failed"])
		end["data"]["success"] = 1
		self.assertEqual(trace_events.extract(payload, "copilot")["events"][-1]["event"], "returned")



	def test_vscode_grouped_selection_and_completion_are_one_call(self):
		pending = vscode_part(False, source={"type": "mcp", "label": "PRIVATE-SERVER"})
		complete = vscode_part({"type": 1}, source={"type": "mcp"})
		data = [pending, complete, complete, {"records": [{"kind": "operation"}]}]
		trace = trace_events.extract(data, "copilot-vscode")
		self.assertEqual(trace["coverage"], "partial")
		self.assertEqual(len(trace["events"]), 1)
		(event,) = trace["events"]
		self.assertEqual(event["component_kind"], "plugin_tool")
		self.assertEqual(event["event"], "invoked")
		self.assertEqual(event["ref"], {"part": 1, "stream": "records", "index": 0, "request": 0, "item": 0})
		self.assertNotIn("PRIVATE-SERVER", json.dumps(trace))
		skipped = trace_events.extract(vscode_part({"type": 5}), "copilot-vscode")
		self.assertEqual(skipped["events"][0]["event"], "selected")



	def test_feedback_requires_direct_text_only_reply_and_leaves_skill_credit_unknown(self):
		txt = lambda value: {"type": "text", "text": value}
		a = claude_message("assistant", txt("Product A is ready."), uuid="output-A")
		b = claude_message("assistant", txt("Product B is ready."), uuid="output-B")
		c = claude_message("assistant", call("Skill", "call", {"skill": "example"}), uuid="tools")
		positive = claude_message("user", txt("This works, thanks."), uuid="reply-A", parentUuid="output-A")
		negative = claude_message("user", txt("This doesn't work."), uuid="reply-B", parentUuid="output-B")
		correction = claude_message("user", txt("That's incorrect."), uuid="reply-C", parentUuid="output-B")
		unlinked = claude_message("user", txt("This works."), uuid="reply-loose")
		wrong_parent = claude_message("user", txt("This works."), uuid="reply-tools", parentUuid="tools")
		traces = trace_events.extract([{"records": [a, positive, b, c, correction, unlinked, wrong_parent]}, {"records": [negative, positive]}], "claude")
		episodes = traces["attribution"]["episodes"]
		self.assertEqual([row["feedback"] for row in episodes], ["accepted", "mixed"])
		self.assertEqual([row["output_ref"]["index"] for row in episodes], [0, 2])
		self.assertTrue(all(row["verification"] == "unknown" and "component_id" not in row for row in episodes))
		self.assertNotIn("Product A", json.dumps(traces))



	def test_partial_unsupported_and_text_only_are_explicit(self):
		payload = {"normalized_messages": [{"role": "user", "text": "fake tool_use"}]}
		self.assertEqual(trace_events.extract(payload, "codex")["coverage"], "text_only")
		self.assertEqual(trace_events.extract({}, "codex")["coverage"], "unknown")
		self.assertEqual(trace_events.extract(payload, "other")["coverage"], "unsupported")
		traces = trace_events.extract({"records": [None]}, "claude")
		self.assertEqual(traces["coverage"], "partial")
		self.assertEqual(traces["events"], [])



	def test_event_caps_and_conflicting_ids_are_safe(self):
		first = response("function_call", call_id="same", name="one")
		second = response("function_call", call_id="same", name="two")
		end = response("function_call_output", call_id="same")
		data = {"records": [first, second, end]}
		traces = trace_events.extract(data, "codex")
		self.assertEqual(traces["coverage"], "partial")
		self.assertEqual([event["event"] for event in traces["events"]], ["invoked"])

		with patch.object(trace_events, "MAX_RECORDS", 3), patch.object(trace_events, "MAX_EVENTS", 1):
			data["records"] = [first, response("function_call", call_id="unique", name="two"), end]
			traces = trace_events.extract(data, "codex")

		self.assertTrue(traces["truncated"])
		self.assertEqual(len(traces["events"]), 1)



class LocalCache(unittest.TestCase):
	def setUp(self):
		directory = self.enterContext(tempfile.TemporaryDirectory(prefix="af-trace-test-"))
		self.base = Path(directory)
		self.local = self.base / "home"
		self.root = self.base / "repo"
		self.enterContext(patch.dict(os.environ, {"AF_HOME": str(self.local)}))
		self.enterContext(patch.object(paths, "data_root", return_value=self.root))
		self.machine = paths.initialize(self.root)
		self.directory = paths.machine_dir(self.root)
		self.settings = config.load(ROOT)
		self.ledger = self.directory / "ledger.jsonl"

		for module, name in ((claude, "call"), (codex, "run"), (claudex.Claudex, "call"), (gitsync, "sync"), (spend, "check_cap")):
			self.enterContext(patch.object(module, name, side_effect=AssertionError(f"unexpected external call: {name}")))



	def entry(self, provider="codex", session_id="session", version=1, data=None, **metadata):
		if data is None:
			data = json.dumps({"records": [response("function_call", call_id="synthetic", name="example")]}).encode()

		entry = {"provider": provider, "session_id": session_id, "version": version, "sha256": hashlib.sha256(data).hexdigest(), **metadata}
		path = digest.raw_path(entry)
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(data)
		runstate.append(self.ledger, entry)
		return entry, path



	def cache(self, provider="codex", session_id="session"):
		return self.local / "skill-traces" / provider / (session_id + ".json")



	def harvest(self, **flags):
		return skill_traces.run(self.settings, self.root, **flags)



	def cli(self, *args):
		with patch.object(config, "load", return_value=self.settings), redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
			try:
				code = af.main(["skill-traces", *args, "--json"])
			except SystemExit as error:
				code = error.code

		return code, output.getvalue(), errors.getvalue()



	def test_report_and_zero_never_read_raw_or_repair_ledger(self):
		self.entry()
		with self.ledger.open("ab") as stream:
			stream.write(b'{"provider"')

		old = self.ledger.read_bytes()

		with patch.object(trace_store, "process", side_effect=AssertionError("raw opened")), patch.object(runstate.Lock, "__enter__", side_effect=AssertionError("lock acquired")):
			for flags in (("--report",), ("--scan-limit", "0"), ("--sample", "0")):
				code, output, errors = self.cli(*flags)
				self.assertEqual((code, errors), (0, ""))
				self.assertEqual(json.loads(output)["providers"]["codex"]["pending"], 1)

		self.assertEqual(self.ledger.read_bytes(), old)
		self.assertFalse((self.local / "skill-traces").exists())



	def test_resume_and_scoped_invalidation(self):
		entry, raw = self.entry()
		facet = triage.facet_path(entry)
		runstate.atomic_json(facet, {"ledger_version": 1, "helped": ["unchanged"]})
		assignment = self.local / "tags" / "snapshot.json"
		runstate.atomic_json(assignment, {"assignment": ["unchanged"]})
		inventory = self.directory / "inventory.jsonl"
		inventory.write_bytes(b'{"source":"unrelated"}\n')
		baseline = {path: path.read_bytes() for path in (raw, facet, assignment, self.ledger)}
		first = self.harvest(scan_limit=1)
		self.assertEqual(first["scan"]["completed"], 1)
		before = self.cache().read_bytes()

		inventory.write_bytes(b'{"source":"changed"}\n')
		with patch.object(trace_store, "process", side_effect=AssertionError("raw opened")), patch.object(trace_store, "save", side_effect=AssertionError("cache rewritten")):
			self.assertEqual(self.harvest()["scan"]["cache_hits"], 1)

			with patch.object(trace_events, "ATTRIBUTION_VERSION", 2):
				run = self.harvest()
				self.assertEqual(run["providers"]["codex"]["feedback"]["stale_attribution_sessions"], 1)
				self.assertEqual(run["scan"]["cache_hits"], 1)

		self.assertEqual(self.cache().read_bytes(), before)
		self.assertEqual({path: path.read_bytes() for path in baseline}, baseline)
		self.entry(version=2, data=b'\xef\xbb\xbf{"records":[]}')
		self.assertEqual(self.harvest(report_only=True)["providers"]["codex"]["stale"], 1)
		self.assertEqual(self.harvest()["scan"]["completed"], 1)
		self.assertEqual(json.loads(self.cache().read_bytes())["ledger_version"], 2)

		with patch.object(trace_store, "EXTRACTOR_VERSION", "next"):
			self.assertEqual(self.harvest()["scan"]["completed"], 1)

		self.assertEqual(facet.read_bytes(), baseline[facet])



	def test_integrity_retry_preserves_prior_and_recovers(self):
		self.entry()
		self.harvest()
		before = self.cache().read_bytes()
		data = b'{"normalized_messages":[]}'
		entry, raw = self.entry(version=2, data=data)
		raw.write_bytes(b"PRIVATE-CORRUPTION")
		for _ in range(2):
			run = self.harvest()
			self.assertEqual(run["scan"]["outcomes"], {"integrity_error": 1})
			self.assertNotIn("PRIVATE-CORRUPTION", json.dumps(run))

		self.assertEqual(self.cache().read_bytes(), before)
		self.assertEqual(self.harvest()["providers"]["codex"]["retry_exhausted"], 1)
		raw.write_bytes(data)
		self.assertEqual(self.harvest()["scan"]["completed"], 1)
		self.assertEqual(json.loads(self.cache().read_bytes())["raw_sha256"], entry["sha256"])



	def test_missing_oversize_bad_json_and_invalid_path_are_reported(self):
		_, missing = self.entry(session_id="missing")
		missing.unlink()
		self.entry(session_id="large", data=b"x" * 300)
		self.entry(session_id="malformed", data=b"{")
		self.entry(session_id="good")
		runstate.append(self.ledger, {"provider": "codex", "session_id": "../unsafe", "version": 1, "sha256": "0" * 64})
		self.settings["triage"]["max_raw_bytes"] = 200
		run = self.harvest()
		self.assertEqual(run["providers"]["codex"]["raw"], {"available": 2, "missing": 1, "oversize": 1})
		self.assertEqual(run["providers"]["invalid"]["raw"], {"unsafe": 1})
		self.assertEqual(run["scan"]["outcomes"], {"complete": 1, "failed": 1})
		self.assertNotIn("../unsafe", json.dumps(run))
		self.assertTrue(self.cache(session_id="good").exists())
		self.assertFalse(self.cache(session_id="large").exists())



	def test_unsafe_windows_components_and_symlink_escape(self):
		for name in ("NUL", "COM1", "alias.", "../other"):
			with self.subTest(name=name), self.assertRaises(ValueError):
				trace_store.safe_id(name)

		link = self.local / "skill-traces"
		lstat = Path.lstat

		def fake_link(path):
			if path == link:
				return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)

			return lstat(path)

		with patch.object(Path, "lstat", fake_link), self.assertRaisesRegex(ValueError, "Unsafe trace path"):
			self.harvest(report_only=True)



	def test_malformed_cached_json_recovers_and_interruption_keeps_old_trace(self):
		self.entry()
		self.harvest()
		before = self.cache().read_bytes()
		self.entry(version=2, data=b'{}')

		with patch.object(trace_store, "save", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
			self.harvest()

		self.assertFalse((self.local / "lock").exists())
		self.assertEqual(self.cache().read_bytes(), before)
		self.cache().write_bytes(b'{"version":')
		self.assertEqual(self.harvest()["scan"]["completed"], 1)



	def test_sample_is_stable_and_includes_each_provider(self):
		for provider in trace_events.PROVIDERS:
			for index in range(4):
				entry, _ = self.entry(provider, f"s-{index}")
				runstate.atomic_json(triage.facet_path(entry), {"ledger_version": 1, "user_corrections": index, "outcome": "achieved"})

		size = len(trace_events.PROVIDERS) + 2
		with self.assertRaisesRegex(RuntimeError, "to include every available provider"):
			self.harvest(sample_size=len(trace_events.PROVIDERS) - 1)

		run = self.harvest(sample_size=size)
		self.assertEqual(run["scan"]["selected"], size)
		self.assertTrue(all(group["current"] >= 1 for group in run["providers"].values()))

		with patch.object(trace_store, "process", side_effect=AssertionError("raw opened")), patch.object(trace_store, "save", side_effect=AssertionError("plan rewritten")):
			run = self.harvest(sample_size=size)

		self.assertEqual(run["scan"]["cache_hits"], size)
		self.assertEqual(run["scan"]["bytes_read"], 0)



	def test_scan_limit_skips_cached_rows_and_deduplicates_helper_parents(self):
		self.entry(session_id="parent")
		self.entry(session_id="helper", is_helper=True, parent_session_id="parent")
		self.entry(session_id="separate")
		first = self.harvest(scan_limit=1)
		second = self.harvest(scan_limit=1)
		self.assertEqual(first["scan"]["attempted"], 1)
		self.assertEqual(second["scan"]["attempted"], 1)
		self.assertEqual(second["scan"]["cache_hits"], 1)
		self.assertEqual(second["providers"]["codex"]["parents_with_events"], 1)
		self.assertEqual(second["providers"]["codex"]["pending"], 1)



	def test_trace_limit_preview_and_scan(self):
		self.entry(data=b"{}" + b" " * (16 * 2**20))
		report = self.harvest(report_only=True)
		self.assertEqual(report["providers"]["codex"]["raw"], {"oversize": 1})
		self.assertEqual(report["raw_files"], {"oversize": 1})
		self.assertEqual(report["pending"], 0)
		with patch.object(trace_store, "process", side_effect=AssertionError("raw opened")):
			code, output, errors = self.cli("--report", "--trace-max-mib", "32")
		self.assertEqual((code, errors), (0, ""))
		self.assertEqual(json.loads(output)["providers"]["codex"]["pending"], 1)
		self.assertEqual(json.loads(output)["raw_files"], {"available": 1})
		self.assertEqual(json.loads(output)["pending"], 1)
		self.assertEqual(self.settings["skill_traces"]["max_raw_mib"], 16)
		self.assertFalse(self.cache().exists())
		self.settings["skill_traces"]["max_raw_mib"] = 32
		self.assertEqual(self.harvest()["scan"]["completed"], 1)
		self.settings["triage"]["max_raw_bytes"] = 512
		self.assertEqual(self.harvest(report_only=True)["raw_limit_bytes"], 512)
		self.assertEqual(self.harvest()["scan"]["cache_hits"], 1)


	def test_trace_limit_bounds_and_run_boundary(self):
		for value in (True, 0, "16", 1.1, 257):
			self.settings["skill_traces"]["max_raw_mib"] = value
			with self.assertRaisesRegex(RuntimeError, "max_raw_mib"):
				self.harvest(report_only=True)
		self.settings["skill_traces"]["max_raw_mib"] = 256
		entry, path = self.entry()
		size = path.stat().st_size
		self.assertEqual(trace_store.process(path, entry["sha256"], size - 1), ("oversize", size - 1, None))
		with patch.object(skill_traces, "RUN_BYTES", size):
			result = self.harvest()
		self.assertEqual(result["scan"]["bytes_read"], size)
		self.assertEqual(result["scan"]["completed"], 1)
		self.settings["triage"]["max_raw_bytes"] = -1
		with self.assertRaisesRegex(RuntimeError, "triage.max_raw_bytes"):
			self.harvest(report_only=True)


	def test_run_byte_and_time_budgets(self):
		self.entry()
		with patch.object(skill_traces, "RUN_BYTES", 1):
			self.assertEqual(self.harvest()["scan"]["stopped"], "bytes")

		with patch.object(skill_traces, "RUN_SECONDS", 0):
			self.assertEqual(self.harvest()["scan"]["stopped"], "time")

		self.assertFalse(self.cache().exists())



	def test_cli_rejects_ambiguous_flags_and_respects_lock(self):
		for args in (("--report", "--sample", "1"), ("--sample", "-1"), ("--scan-limit", "-1"), ("--limit", "2"), ("--all",), ("--attribute-limit", "1")):
			with self.subTest(args=args):
				self.assertEqual(self.cli(*args)[0], 2)

		with runstate.Lock(self.directory, "active"):
			code, output, error = self.cli("--scan-limit", "1")
			self.assertEqual((code, output), (3, ""))
			self.assertIn("exit 3", error)
			self.assertEqual(self.cli("--report")[0], 0)
