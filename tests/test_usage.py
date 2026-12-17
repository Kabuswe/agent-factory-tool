"""The usage report counts work days from captured sessions, never from agent self-reports."""

import json
import os
import subprocess
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from agent_factory import config, paths, runstate, trace_events, usage

TODAY = date(2026, 12, 7)
SKILL = "regression-guard"



def day(offset):
	return (TODAY + timedelta(days=offset)).isoformat()



class UsageTests(unittest.TestCase):
	def setUp(self):

		temporary = tempfile.TemporaryDirectory(prefix="af-usage-")

		self.addCleanup(temporary.cleanup)

		self.base = Path(temporary.name)
		self.root = self.base / "data"
		self.local = self.base / "home"

		identity = {"AF_HOME": str(self.local), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "AF Test", "GIT_AUTHOR_EMAIL": "af@example.invalid", "GIT_COMMITTER_NAME": "AF Test", "GIT_COMMITTER_EMAIL": "af@example.invalid"}

		self.enterContext(patch.dict(os.environ, identity))

		self.write("guidance/skills/regression-guard/SKILL.md", "---\nname: af-regression-guard\ndescription: Guard.\n---\n<!-- af: guard-item -->\nBody.\n")
		self.write("prompts/tags.json", json.dumps({"version": "tags-v1", "tags": [{"id": "claimed-done", "label": "Claimed done", "definition": "d", "polarity": "friction", "status": "active"}]}))
		self.write("registry/items/verify-item.md", '---\ntags: ["claimed-done"]\n---\nRun the tests.\n')

		subprocess.run(["git", "init", "--quiet", "--initial-branch=main"], cwd=self.root, check=True)



	def write(self, relative, text):

		path = self.root / relative

		path.parent.mkdir(parents=True, exist_ok=True)

		path.write_text(text, encoding="utf-8", newline="\n")



	def machine(self, name, **data):
		runstate.atomic_json(self.root / "machines" / name / usage.USAGE, {"version": usage.VERSION, "machine": name, "updated": day(0), "providers": {}, "traced": [], "triaged": [], "skills": {}, "tags": {}, **data})



	def add_rule(self, on):

		self.write("guidance/core.md", "# Core rules\n\n## Verification\n\n- Run the tests before saying done. <!-- af: verify-item | agents: claude, codex -->\n")

		subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

		subprocess.run(["git", "commit", "--quiet", "-m", "rule"], cwd=self.root, check=True, env={**os.environ, "GIT_COMMITTER_DATE": f"{on}T12:00:00", "GIT_AUTHOR_DATE": f"{on}T12:00:00"})



	def test_work_days_count_once_across_agents_and_machines(self):
		unit = f"p-0123456789:{day(-1)}"

		self.machine("a", traced=[unit], skills={SKILL: [unit]}, providers={"claude": {"sessions": 1, "measured": 1}})
		self.machine("b", traced=[unit], skills={SKILL: [unit]}, providers={"codex": {"sessions": 1, "measured": 1}})

		result = usage.report(self.root, today=TODAY)

		self.assertEqual(result["work_days"], 1)
		self.assertEqual(result["skills"], [{"skill": SKILL, "work_days": 1, "last": day(-1), "state": "in use"}])



	def test_unmeasured_agents_are_named_not_zeroed(self):
		self.machine("a", providers={"gemini": {"sessions": 4, "measured": 0}})

		result = usage.report(self.root, today=TODAY)

		self.assertEqual(result["not_measured"], ["gemini"])
		self.assertEqual(result["skills"][0]["state"], "not measured")
		self.assertIn("not measured: gemini", usage.markdown(result))



	def test_skill_not_loaded_in_window(self):
		old, recent = f"p-0123456789:{day(-60)}", f"p-0123456789:{day(-2)}"

		self.machine("a", traced=[old, recent], skills={SKILL: [old]})

		row, = usage.report(self.root, today=TODAY)["skills"]

		self.assertEqual((row["work_days"], row["last"], row["state"]), (0, day(-60), "not loaded"))



	def test_rule_working_when_target_tags_drop(self):
		self.add_rule(day(-20))

		before = [f"p-{index:010d}:{day(-30)}" for index in range(25)]
		after = [f"p-{index:010d}:{day(-5)}" for index in range(25)]

		self.machine("a", triaged=before + after, tags={"claimed-done": before[:10] + after[:2]})

		rule, = usage.report(self.root, today=TODAY)["rules"]

		self.assertEqual((rule["since"], rule["targets"], rule["before"], rule["after"], rule["state"]), (day(-20), ["claimed-done"], (10, 25), (2, 25), "working"))



	def test_rule_with_few_sessions_gets_no_verdict(self):
		self.add_rule(day(-20))

		self.machine("a", triaged=[f"p-0000000001:{day(-30)}", f"p-0000000001:{day(-5)}"], tags={"claimed-done": [f"p-0000000001:{day(-30)}"]})

		rule, = usage.report(self.root, today=TODAY)["rules"]

		self.assertEqual(rule["state"], "too few sessions")



	def test_collect_counts_one_work_day_for_a_handoff(self):
		settings = config.load()
		settings["skill_traces"]["max_raw_mib"] = 64
		skill = trace_events.opaque("skill", "af-" + SKILL)
		started = day(-1) + "T10:00:00Z"

		def row(provider, session, coverage, events):
			return {"entry": {"provider": provider, "session_id": session, "project_label": "p-0123456789", "started": started}, "trace": {"coverage": coverage, "events": events}}

		rows = [
			row("claude", "s1", "structured", [{"component_kind": "skill", "component_id": skill, "event": "invoked"}]),
			row("codex", "s2", "structured", [{"component_kind": "skill", "component_id": skill, "event": "read_requested"}]),
			row("gemini", "s3", "unsupported", []),
		]

		paths.initialize(self.root)

		with patch.object(usage.skill_traces, "inspect", return_value=rows) as inspect_rows, patch.object(usage.triage, "latest_entries", return_value=[]):
			result = usage.collect(settings, self.root, today=TODAY)
		self.assertEqual(inspect_rows.call_args.args[-1], 64 * 2**20)

		data = runstate.read_json(paths.machine_dir(self.root) / usage.USAGE)

		self.assertEqual(result["traced"], 1)
		self.assertEqual(data["skills"], {SKILL: [f"p-0123456789:{day(-1)}"]})
		self.assertEqual(data["providers"]["gemini"], {"sessions": 1, "measured": 0})
