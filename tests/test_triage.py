"""Triage baseline tests; every write goes to a temporary AF_HOME and repository."""

import builtins
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import af
from agent_factory import baseline, claude, config, digest, paths, runstate, triage

SOURCE = Path(__file__).resolve().parent.parent



def message(role, text, ts="2026-01-01T00:00:00Z"):
	return {"role": role, "text": text, "timestamp": ts}



class DigestTests(unittest.TestCase):
	def setUp(self):

		self.temporary = tempfile.TemporaryDirectory(prefix="af-triage-")

		self.addCleanup(self.temporary.cleanup)

		self.local = Path(self.temporary.name) / "home"
		self.environment = patch.dict(os.environ, {"AF_HOME": str(self.local)})

		self.environment.start()

		self.addCleanup(self.environment.stop)

		self.config = config.load(SOURCE)



	def entry(self, payload=None, digest_hex="ab" * 32):

		entry = {"provider": "codex", "session_id": "s-1", "version": 1, "sha256": digest_hex}

		if payload is not None:

			path = digest.raw_path(entry)

			path.parent.mkdir(parents=True, exist_ok=True)

			path.write_text(json.dumps(payload), encoding="utf-8")

		return entry



	def test_keeps_only_user_and_assistant(self):

		payload = {"normalized_messages": [message("developer", "SECRET-DEV"), message("user", "fix it"), message("assistant", "done"), message("system", "SYS")]}
		text, truncated = digest.build(payload, self.config)

		self.assertIn("fix it", text)
		self.assertIn("done", text)
		self.assertNotIn("SECRET-DEV", text)
		self.assertNotIn("SYS", text)
		self.assertFalse(truncated)



	def test_long_message_keeps_head_and_tail(self):

		body = "H" * 1500 + "M" * 5000 + "T" * 500
		text, truncated = digest.build({"normalized_messages": [message("user", body)]}, self.config)

		self.assertIn("H" * 1500, text)
		self.assertIn("T" * 500, text)
		self.assertNotIn("M" * 100, text)
		self.assertTrue(truncated)



	def test_total_cap_keeps_start_and_end(self):

		messages = [message("user", f"m{i:04d} " + "x" * 1000) for i in range(200)]
		text, truncated = digest.build({"normalized_messages": messages}, self.config)

		self.assertLessEqual(len(text), 60000)
		self.assertIn("m0000", text)
		self.assertIn("m0199", text)
		self.assertTrue(truncated)



	def test_grouped_export_merges_in_time_order(self):

		first = {"normalized_messages": [message("user", "second", "2026-01-02T00:00:00Z")]}
		second = {"normalized_messages": [message("user", "first", "2026-01-01T00:00:00Z")]}
		text, _ = digest.build([first, second], self.config)

		self.assertLess(text.index("first"), text.index("second"))



	def test_no_usable_text_is_empty(self):

		self.assertEqual(digest.build({"normalized_messages": [message("developer", "x")]}, self.config)[0], "")
		self.assertEqual(digest.build({}, self.config)[0], "")



	def test_size_reports_oversize_without_reading(self):

		entry = self.entry({"normalized_messages": [message("user", "hello")]})
		target = str(digest.raw_path(entry))
		real_open = builtins.open

		def guarded(file, *args, **kwargs):
			if str(file) == target:
				raise AssertionError("oversize file was opened")

			return real_open(file, *args, **kwargs)

		self.config["triage"]["max_raw_bytes"] = 10

		with patch("builtins.open", guarded), patch("pathlib.Path.read_text", side_effect=AssertionError("read")), patch("pathlib.Path.read_bytes", side_effect=AssertionError("read")):
			result = digest.size(entry, self.config)

		self.assertEqual(result, {"chars": 60000, "truncated": True, "status": "oversize"})



	def test_size_missing_file(self):

		self.assertEqual(digest.size(self.entry(), self.config), {"chars": 0, "truncated": False, "status": "missing"})



	def test_size_counts_digest_chars(self):

		entry = self.entry({"normalized_messages": [message("user", "hello"), message("developer", "x" * 500)]})
		result = digest.size(entry, self.config)

		self.assertEqual(result["status"], "ok")
		self.assertEqual(result["chars"], len(digest.build(json.loads(digest.raw_path(entry).read_text(encoding="utf-8")), self.config)[0]))



	def test_size_unreadable_file_does_not_raise(self):

		entry = self.entry({"normalized_messages": []})

		digest.raw_path(entry).write_bytes(b"{not json")

		self.assertEqual(digest.size(entry, self.config), {"chars": 0, "truncated": False, "status": "unreadable"})



	def test_size_accepts_utf8_bom(self):

		entry = self.entry({"normalized_messages": []})

		digest.raw_path(entry).write_bytes(b"\xef\xbb\xbf" + json.dumps({"normalized_messages": [message("user", "hi")]}).encode("utf-8"))

		self.assertEqual(digest.size(entry, self.config)["status"], "ok")



	def test_size_empty_digest(self):

		self.assertEqual(digest.size(self.entry({"normalized_messages": []}), self.config)["status"], "empty")



class TriageBase(unittest.TestCase):
	def setUp(self):

		self.temporary = tempfile.TemporaryDirectory(prefix="af-triage-")

		self.addCleanup(self.temporary.cleanup)

		self.base = Path(self.temporary.name)
		self.local = self.base / "home"
		self.fixture = self.base / "fixture"
		self.root = self.base / "repo"

		self.fixture.mkdir()

		self.root.mkdir()

		shutil.copytree(SOURCE / "config", self.root / "config")

		shutil.copytree(SOURCE / "prompts", self.root / "prompts", dirs_exist_ok=True) if (SOURCE / "prompts").exists() else None

		self.environment = patch.dict(os.environ, {"AF_HOME": str(self.local), "AF_TEST_FIXTURE": str(self.fixture), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})

		self.environment.start()

		self.addCleanup(self.environment.stop)

		self.config = config.load(self.root)
		self.config["triage"]["command"] = [sys.executable, str(SOURCE / "tests" / "fake_claude.py")]
		self.config["persist"]["auto_commit"] = False
		self.config["notify"]["on_failure"] = "none"



	def calls(self):

		path = self.fixture / "claude_calls.jsonl"

		return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []



class ClaudeCallTests(TriageBase):
	def test_call_parses_usage_cost_and_windows(self):

		result = claude.call(self.config, "prompt", {"type": "object"}, "hello" * 40)

		self.assertEqual(result["windows"]["five_hour"]["utilization"], 0.10)
		self.assertEqual(result["windows"]["five_hour"]["resets_at"], 1795569600)
		self.assertEqual(result["windows"]["seven_day"]["resets_at"], 1795569600 + 86400)
		self.assertEqual(result["cache_creation_input_tokens"], 1050)
		self.assertEqual(result["output_tokens"], 50)
		self.assertEqual(result["duration_ms"], 900)
		self.assertAlmostEqual(result["cost_usd"], 0.0002 + 200 * 1e-7)
		self.assertEqual(result["output"]["outcome"], "achieved")



	def test_call_passes_exact_flags_and_stdin(self):

		claude.call(self.config, "prompt", {"type": "object"}, "abc")

		argv = self.calls()[-1]["argv"]

		for flag in ("-p", "--model", "haiku", "--tools", "", "--setting-sources", "--strict-mcp-config", "--no-session-persistence", "--output-format", "stream-json", "--verbose", "--json-schema", "--system-prompt"):
			self.assertIn(flag, argv)

		self.assertEqual(argv[argv.index("--tools") + 1], "")
		self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
		self.assertEqual(self.calls()[-1]["stdin_len"], 3)



	def test_call_runs_from_empty_folder(self):

		with patch("agent_factory.claude.subprocess.run", wraps=subprocess.run) as run:
			claude.call(self.config, "prompt", None, "abc")

		self.assertEqual(Path(run.call_args.kwargs["cwd"]), self.local / "triage-cwd")



	def test_rejected_window_raises_limit(self):

		(self.fixture / "claude_mode").write_text("limited")

		with self.assertRaises(claude.LimitReached) as caught:
			claude.call(self.config, "p", None, "x")

		self.assertEqual(caught.exception.resets_at, 1795569600)



	def test_error_result_raises_call_failed_without_content(self):

		(self.fixture / "claude_mode").write_text("error")

		with self.assertRaises(claude.CallFailed) as caught:
			claude.call(self.config, "p", None, "TRANSCRIPT-SECRET")

		self.assertNotIn("TRANSCRIPT-SECRET", str(caught.exception))



	def test_unparseable_stream_is_call_failed(self):

		(self.fixture / "claude_mode").write_text("badjson")

		with self.assertRaises(claude.CallFailed):
			claude.call(self.config, "p", None, "x")



	def test_missing_executable_is_call_failed(self):

		self.config["triage"]["command"] = [str(self.base / "missing")]

		with self.assertRaises(claude.CallFailed):
			claude.probe(self.config)



	def test_warning_status_is_not_a_limit(self):

		(self.fixture / "claude_mode").write_text("warning")

		result = claude.call(self.config, "p", {"type": "object"}, "x")

		self.assertEqual(result["output"]["outcome"], "achieved")



	def test_probe_sends_no_schema(self):

		result = claude.probe(self.config)

		self.assertNotIn("--json-schema", self.calls()[-1]["argv"])
		self.assertEqual(result["windows"]["seven_day"]["utilization"], 0.36)



class SampleTests(unittest.TestCase):
	QUOTAS = {"claude": 20, "codex": 35, "copilot": 3, "copilot-vscode": 42}



	def sized(self, provider, count, status="ok"):
		return [{"provider": provider, "session_id": f"{provider}-{status}-{i:04d}", "version": 1, "digest": {"chars": (i + 1) * 100, "truncated": False, "status": status}} for i in range(count)]



	def test_quotas_and_total(self):

		pool = self.sized("claude", 25) + self.sized("codex", 314) + self.sized("copilot", 3) + self.sized("copilot-vscode", 616)
		chosen = triage.select(pool, self.QUOTAS, 100, "machine-a-39a5")

		self.assertEqual(Counter(entry["provider"] for entry in chosen), self.QUOTAS)
		self.assertEqual(len({(entry["provider"], entry["session_id"]) for entry in chosen}), 100)



	def test_spread_covers_smallest_and_largest(self):

		sizes = [entry["digest"]["chars"] for entry in triage.select(self.sized("codex", 314), {"codex": 35}, 35, "s")]

		self.assertLessEqual(min(sizes), 100 * 10)
		self.assertGreaterEqual(max(sizes), 314 * 100 - 1000)



	def test_deterministic_for_seed(self):

		pool = self.sized("codex", 314)

		self.assertEqual(triage.select(pool, {"codex": 35}, 35, "a"), triage.select(list(reversed(pool)), {"codex": 35}, 35, "a"))



	def test_shortfall_goes_to_largest_provider(self):

		pool = self.sized("claude", 5) + self.sized("copilot-vscode", 616)
		counts = Counter(entry["provider"] for entry in triage.select(pool, {"claude": 20, "copilot-vscode": 42}, 62, "s"))

		self.assertEqual(counts, {"claude": 5, "copilot-vscode": 57})



	def test_empty_oversize_missing_never_sampled(self):

		pool = self.sized("codex", 10) + self.sized("codex", 5, "empty") + self.sized("codex", 5, "oversize") + self.sized("codex", 5, "missing")
		chosen = triage.select(pool, {"codex": 20}, 20, "s")

		self.assertTrue(all(entry["digest"]["status"] == "ok" for entry in chosen))
		self.assertEqual(len(chosen), 10)



	def test_provider_without_quota_is_not_sampled(self):

		pool = self.sized("codex", 10) + self.sized("gemini", 10)

		self.assertEqual({entry["provider"] for entry in triage.select(pool, {"codex": 5}, 5, "s")}, {"codex"})



	def test_sample_smaller_than_quotas_is_scaled_down(self):

		pool = self.sized("claude", 25) + self.sized("codex", 314) + self.sized("copilot", 3) + self.sized("copilot-vscode", 616)
		counts = Counter(entry["provider"] for entry in triage.select(pool, self.QUOTAS, 10, "s"))

		self.assertEqual(sum(counts.values()), 10)
		self.assertEqual(counts["copilot-vscode"], 4)
		self.assertEqual(counts["codex"], 4)



class LatestEntriesTests(TriageBase):
	def test_latest_version_per_session(self):

		directory = self.base / "machine"

		for version, provider, session in ((1, "codex", "a"), (2, "codex", "a"), (1, "claude", "b")):
			runstate.append(directory / "ledger.jsonl", {"provider": provider, "session_id": session, "version": version, "sha256": str(version) * 64})

		latest = {(entry["provider"], entry["session_id"]): entry["version"] for entry in triage.latest_entries(directory)}

		self.assertEqual(latest, {("codex", "a"): 2, ("claude", "b"): 1})



class BaselineBase(TriageBase):
	def setUp(self):

		super().setUp()

		self.machine = paths.initialize(self.root)
		self.directory = paths.machine_dir(self.root)
		self.config["triage"]["quotas"] = {"claude": 2, "codex": 2, "copilot-vscode": 2}

		for provider in ("claude", "codex", "copilot-vscode"):

			for index in range(2):

				payload = {"normalized_messages": [message("user", f"TRANSCRIPT-MARKER please fix {provider} {index}" + " y" * (50 * index)), message("assistant", "TRANSCRIPT-MARKER done")]}
				raw = json.dumps(payload).encode("utf-8")
				entry = {"provider": provider, "session_id": f"{provider}-{index}", "version": 1, "sha256": f"{provider[:2]}{index}".ljust(64, "0"), "project_label": "p-0123456789"}
				path = digest.raw_path(entry)

				path.parent.mkdir(parents=True, exist_ok=True)

				path.write_bytes(raw)

				runstate.append(self.directory / "ledger.jsonl", entry)



	def rows(self):
		return runstate.ledger(self.directory / "triage-calls.jsonl")



	def meta(self):
		return runstate.read_json(self.directory / "triage-baseline.json")



class BaselineTests(BaselineBase):
	def enable_fallback(self):
		self.config["extract"].update(codex_fallback=True, codex_command=[sys.executable, str(SOURCE / "tests" / "fake_codex.py")])
		response = {"goal": "fix", "outcome": "achieved", "session_type": "bugfix", "summary": "fixed", "user_corrections": 0, "helped": [], "friction": []}
		(self.fixture / "codex_outputs.jsonl").write_text((json.dumps(response) + "\n") * 6, encoding="utf-8")



	def test_selected_model_handles_sample_and_full_without_claude(self):
		self.enable_fallback()
		self.config["models"] = dict(primary="codex", model="selected", fallback="none")
		self.assertEqual(triage.baseline(self.config, self.root, 2)["done"], 2)
		self.assertEqual(triage.baseline(self.config, self.root, everything=True)["done"], 4)
		self.assertEqual(self.calls(), [])
		self.assertEqual({(r["evaluator"], r["model"]) for r in self.rows()}, {("codex", "selected")})
		report = baseline.report(self.config, self.root)
		self.assertEqual(report["sessions"], 6)
		self.assertIsNone(report["cost_usd"])
		self.assertIsNone(baseline.estimate(self.config, self.root)["cost_usd"])


	def test_full_failover_once_and_resume_without_duplicate_work(self):
		self.enable_fallback()
		(self.fixture / "claude_limit_after").write_text("1")
		result = triage.baseline(self.config, self.root, everything=True)
		self.assertEqual((result["done"], result["failed"]), (6, 0))
		calls = runstate.ledger(self.fixture / "codex_calls.jsonl")
		self.assertEqual(len(calls), 5)
		self.assertEqual(sum(c["session"] for c in self.calls()), 2)
		for flag in ("--ephemeral", "read-only", "--ignore-user-config", "shell_tool", "apps"):
			self.assertIn(flag, calls[0]["argv"])
		selected = self.config["extract"]["codex_model"]
		self.assertEqual([r.get("model") for r in self.rows()], [None] + [selected] * 5)
		self.assertEqual(self.rows()[-1]["codex_tokens"], 1234)
		self.assertEqual(runstate.read_json(triage.facet_path(self.rows()[-1]))["model"], selected)
		self.assertNotIn("TRANSCRIPT-MARKER", (self.local / "model-routing.jsonl").read_text(encoding="utf-8"))
		self.assertNotIn("_route", self.config)
		self.assertEqual(len(baseline.ok_rows(self.rows())), 1)
		self.assertEqual(runstate.read_json(self.directory / "triage-full.json")["model"], "mixed")
		with patch.object(claude, "probe", side_effect=AssertionError("unexpected probe")):
			self.assertEqual(triage.baseline(self.config, self.root, everything=True)["skipped_resume"], 6)
		self.assertEqual(len(runstate.ledger(self.fixture / "codex_calls.jsonl")), 5)



	def test_full_missing_claude_and_codex_limit_stop_cleanly(self):
		self.enable_fallback()
		self.config["triage"]["command"] = [str(self.base / "missing")]
		(self.fixture / "codex_limit").touch()
		result = triage.baseline(self.config, self.root, everything=True)
		self.assertEqual((result["done"], result["stopped"]), (0, "limit"))
		self.assertFalse(list((self.local / "facets").rglob("*.json")))



	def test_fallback_does_not_bypass_cap_or_replay_malformed_results(self):
		self.enable_fallback()
		self.config["extract"]["monthly_cap_usd"] = 1
		with patch("agent_factory.triage.spend.month_usd", return_value=2):
			self.assertEqual(triage.baseline(self.config, self.root, everything=True)["stopped"], "cap")
		with patch.object(claude, "_call", side_effect=claude.CallFailed("UnparseableStream")):
			with self.assertRaises(claude.CallFailed):
				claude.call(claude.routed(self.config), "p", {}, "data", model="opus")
		self.assertFalse((self.fixture / "codex_calls.jsonl").exists())



	def test_weekly_route_shares_limit_and_does_not_loop_on_verification(self):
		self.enable_fallback()
		cfg = claude.routed(self.config)
		with patch.object(claude, "_call", side_effect=claude.LimitReached()) as primary:
			for alias in ("haiku", "opus"):
				self.assertEqual(claude.call(cfg, "p", {}, "data", model=alias)["model"], cfg["extract"]["codex_model"])
			self.assertEqual(primary.call_count, 1)
			with self.assertRaises(claude.LimitReached):
				claude.call(cfg, "verify", {}, "data", tools="Read")
		self.assertEqual(len(runstate.ledger(self.fixture / "codex_calls.jsonl")), 2)



	def test_run_writes_rows_facets_and_meters(self):

		result = triage.baseline(self.config, self.root, 6)

		self.assertEqual((result["done"], result["failed"], result["stopped"]), (6, 0, None))
		self.assertEqual(len(self.rows()), 6)
		self.assertEqual(self.meta()["usage_before"]["five_hour"]["utilization"], 0.10)
		self.assertEqual(self.meta()["usage_after"]["seven_day"]["utilization"], 0.36)
		self.assertIsNotNone(self.meta()["finished"])
		self.assertEqual((self.meta()["model"], self.meta()["prompt_version"]), ("haiku", "triage-v1"))

		facets = list((self.local / "facets").rglob("*.json"))

		self.assertEqual(len(facets), 6)

		facet = json.loads(facets[0].read_text(encoding="utf-8"))

		for key in ("goal", "outcome", "provider", "session_id", "project_label", "machine", "ledger_version", "model", "prompt_version"):
			self.assertIn(key, facet)



	def test_rows_hold_numbers_only(self):

		triage.baseline(self.config, self.root, 6)

		row = self.rows()[0]

		self.assertEqual(set(row), {"ts", "run_id", "provider", "session_id", "ledger_version", "digest_chars", "truncated", "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens", "cost_usd", "duration_ms", "outcome"})
		self.assertEqual(row["outcome"], "ok")



	def test_no_transcript_or_facet_text_in_machine_dir(self):

		triage.baseline(self.config, self.root, 6)

		committed = "".join(path.read_text(encoding="utf-8") for path in self.directory.rglob("*") if path.is_file() and path.name != "ledger.jsonl")

		self.assertNotIn("TRANSCRIPT-MARKER", committed)
		self.assertNotIn("FACET-MARKER", committed)



	def test_system_prompt_and_schema_come_from_prompts(self):

		triage.baseline(self.config, self.root, 6)

		argv = [call for call in self.calls() if call["session"]][0]["argv"]
		schema = json.loads(argv[argv.index("--json-schema") + 1])

		self.assertIn("triage-v1", argv[argv.index("--system-prompt") + 1])
		self.assertEqual(set(schema["required"]), {"goal", "session_type", "outcome", "friction", "helped", "user_corrections", "summary"})
		self.assertFalse(schema["additionalProperties"])



	def test_rerun_resumes_without_duplicate_calls(self):

		(self.fixture / "claude_fail_after").write_text("3")

		with self.assertRaises(RuntimeError):
			triage.baseline(self.config, self.root, 6)

		(self.fixture / "claude_fail_after").unlink()

		result = triage.baseline(self.config, self.root, 6)
		ok = [(row["provider"], row["session_id"]) for row in self.rows() if row["outcome"] == "ok"]

		self.assertEqual(len(ok), len(set(ok)))
		self.assertEqual(len(set(ok)), 6)
		self.assertEqual(result["skipped_resume"], 3)
		self.assertEqual(sum(call["session"] for call in self.calls()), 9)



	def test_completed_rerun_makes_no_session_calls(self):

		triage.baseline(self.config, self.root, 6)

		before = sum(call["session"] for call in self.calls())

		triage.baseline(self.config, self.root, 6)

		self.assertEqual(sum(call["session"] for call in self.calls()), before)



	def test_limit_stops_cleanly_and_records_reset(self):

		(self.fixture / "claude_limit_after").write_text("2")

		result = triage.baseline(self.config, self.root, 6)

		self.assertEqual((result["stopped"], result["done"]), ("limit", 2))
		self.assertEqual(self.meta()["stopped"], {"reason": "limit", "resets_at": 1795569600})



	def test_one_failed_session_does_not_stop_batch(self):

		(self.fixture / "claude_fail_session").write_text("1")

		result = triage.baseline(self.config, self.root, 6)

		self.assertEqual((result["done"], result["failed"]), (5, 1))
		self.assertEqual(sum(row["outcome"] == "failed:CallFailed" for row in self.rows()), 1)



	def test_signed_out_stops_before_any_session(self):

		self.config["triage"]["command"] = [str(self.base / "missing")]

		with self.assertRaises(RuntimeError) as caught:
			triage.baseline(self.config, self.root, 6)

		self.assertIn("claude login", str(caught.exception))
		self.assertFalse((self.directory / "triage-calls.jsonl").exists())



	def test_no_plan_meters_stops_before_any_session(self):

		(self.fixture / "claude_mode").write_text("nometers")

		with self.assertRaises(RuntimeError) as caught:
			triage.baseline(self.config, self.root, 6)

		self.assertIn("plan meters", str(caught.exception))
		self.assertFalse((self.directory / "triage-baseline.json").exists())
		self.assertEqual(sum(call["session"] for call in self.calls()), 0)



	def test_all_triages_remaining_sessions_with_own_meters(self):

		self.config["triage"]["quotas"] = {"codex": 2}

		triage.baseline(self.config, self.root, 2)

		baseline_meta = self.meta()
		result = triage.baseline(self.config, self.root, everything=True)
		full = runstate.read_json(self.directory / "triage-full.json")

		self.assertEqual((result["done"], result["skipped_resume"]), (4, 2))
		self.assertEqual(len(list((self.local / "facets").rglob("*.json"))), 6)
		self.assertEqual(sum(call["session"] for call in self.calls()), 6)
		self.assertIsNotNone(full["usage_before"])
		self.assertIsNotNone(full["usage_after"])
		self.assertEqual(full["sessions"], 6)
		self.assertEqual(self.meta(), baseline_meta)



	def test_report_shows_full_run_meters(self):

		triage.baseline(self.config, self.root, everything=True)

		baseline.report(self.config, self.root)

		self.assertIn("full run", (self.directory / "triage-report.md").read_text(encoding="utf-8"))



	def test_report_header_and_wall_time_cover_full_run(self):

		self.config["triage"]["quotas"] = {"codex": 2}

		triage.baseline(self.config, self.root, 2)
		triage.baseline(self.config, self.root, everything=True)

		full = runstate.read_json(self.directory / "triage-full.json")
		text = (lambda: (baseline.report(self.config, self.root), (self.directory / "triage-report.md").read_text(encoding="utf-8"))[1])()

		self.assertIn(f"Full run: {full['sessions']} sessions, started {full['started']}, finished {full['finished']}", text)
		self.assertIn("Baseline: 2 sessions, started", text)



	def test_window_scaling_uses_baseline_sample_cost_only(self):

		rows = [{"provider": "codex", "session_id": "a", "outcome": "ok", "cost_usd": 0.01}, {"provider": "codex", "session_id": "b", "outcome": "ok", "cost_usd": 0.03}]

		self.assertEqual(baseline.sample_cost(rows, {"sample": [["codex", "a"]]}), 0.01)
		self.assertEqual(baseline.sample_cost(rows, {}), 0.04)



	def test_cli_all(self):

		out = io.StringIO()

		with patch.object(af.config, "load", return_value=self.config), patch.object(af.paths, "data_root", return_value=self.root), contextlib.redirect_stdout(out):
			code = af.main(["triage", "--all", "--no-commit", "--json"])

		self.assertEqual((code, json.loads(out.getvalue())["done"]), (0, 6))



	def test_cli_json(self):

		out = io.StringIO()

		with patch.object(af.config, "load", return_value=self.config), patch.object(af.paths, "data_root", return_value=self.root), contextlib.redirect_stdout(out):
			code = af.main(["triage", "--sample", "6", "--no-commit", "--json"])

		self.assertEqual(code, 0)
		self.assertEqual(json.loads(out.getvalue())["done"], 6)



	def test_cli_triage_without_mode_is_usage_error(self):

		with patch.object(af.config, "load", return_value=self.config), patch.object(af.paths, "data_root", return_value=self.root), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			self.assertEqual(af.main(["triage"]), 2)



class ReportTests(BaselineBase):
	def test_fit_recovers_linear_cost(self):

		rows = [{"outcome": "ok", "digest_chars": chars, "cost_usd": 0.001 + chars * 2e-6} for chars in (1000, 5000, 20000, 60000)]
		result = baseline.fit(rows)

		self.assertAlmostEqual(result["intercept"], 0.001, places=6)
		self.assertAlmostEqual(result["per_char"], 2e-6, places=9)
		self.assertGreater(result["r2"], 0.999)
		self.assertEqual(result["n"], 4)



	def test_fit_ignores_failed_rows(self):

		rows = [{"outcome": "ok", "digest_chars": chars, "cost_usd": chars * 1e-6} for chars in (100, 200)] + [{"outcome": "failed:CallFailed", "digest_chars": 99999, "cost_usd": 0}]

		self.assertEqual(baseline.fit(rows)["n"], 2)



	def test_fit_with_one_size_uses_mean(self):

		result = baseline.fit([{"outcome": "ok", "digest_chars": 500, "cost_usd": 0.004}] * 3)

		self.assertEqual((result["intercept"], result["per_char"]), (0.004, 0.0))



	def test_window_reset_is_invalid_not_negative(self):

		before = {"five_hour": {"utilization": 0.40, "resets_at": 100}, "seven_day": {"utilization": 0.36, "resets_at": 900}}
		after = {"five_hour": {"utilization": 0.05, "resets_at": 200}, "seven_day": {"utilization": 0.38, "resets_at": 900}}
		result = baseline.window_delta(before, after)

		self.assertEqual(result["five_hour"], {"invalid": "reset"})
		self.assertAlmostEqual(result["seven_day"]["delta"], 0.02)



	def test_missing_after_is_invalid(self):

		self.assertEqual(baseline.window_delta({"five_hour": {"utilization": 0.1, "resets_at": 1}}, None)["five_hour"], {"invalid": "missing"})



	def test_report_after_baseline(self):

		triage.baseline(self.config, self.root, 6)

		summary = baseline.report(self.config, self.root)
		text = (self.directory / "triage-report.md").read_text(encoding="utf-8")

		for heading in ("## Totals", "## Plan usage", "## Per provider", "## Cost model", "## Extrapolation"):
			self.assertIn(heading, text)

		self.assertIn("account-wide", text)
		self.assertNotIn("FACET-MARKER", text)
		self.assertEqual(summary["sessions"], 6)



	def test_report_without_baseline_is_clear_error(self):

		with self.assertRaises(RuntimeError) as caught:
			baseline.report(self.config, self.root)

		self.assertIn("--sample", str(caught.exception))



	def test_estimate_applies_fit_to_all_sessions(self):

		triage.baseline(self.config, self.root, 6)

		result = baseline.estimate(self.config, self.root)
		saved = runstate.read_json(self.directory / "triage-estimate.json")

		self.assertEqual(result["sessions"], 6)
		self.assertEqual(result["by_status"], {"ok": 6})
		self.assertEqual(result["fit_from"], self.machine)
		self.assertGreater(result["cost_usd"], 0)
		self.assertEqual(saved["cost_usd"], result["cost_usd"])



	def test_estimate_counts_oversize_at_cap_without_model_calls(self):

		triage.baseline(self.config, self.root, 6)

		calls_before = len(self.calls())
		self.config["triage"]["max_raw_bytes"] = 10
		result = baseline.estimate(self.config, self.root)

		self.assertEqual(result["by_status"].get("oversize"), 6)
		self.assertEqual(result["chars_total"], 6 * 60000)
		self.assertEqual(len(self.calls()), calls_before)



	def test_estimate_uses_another_machines_fit(self):

		other = self.root / "machines" / "machine-b-4a9f"

		for chars in (1000, 3000):
			runstate.append(other / "triage-calls.jsonl", {"outcome": "ok", "digest_chars": chars, "cost_usd": chars * 1e-6, "duration_ms": 1000})

		runstate.atomic_json(other / "triage-baseline.json", {"usage_before": None, "usage_after": None})

		result = baseline.estimate(self.config, self.root)

		self.assertEqual(result["fit_from"], "machine-b-4a9f")
		self.assertIsNone(result["five_hour_windows"])



if __name__ == "__main__":
	unittest.main()
