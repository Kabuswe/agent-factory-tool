"""Compose, lint and README tests with the fake claude runner."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import af
from agent_factory import candidates, guidance, ingest, inventory, render, runstate

try:
	from .test_extract import ExtractCase
except ImportError:
	from test_extract import ExtractCase

SKILL_BODY = "## When to use\nUI changes.\n\n## Steps\n1. Render the page.\n2. Compare widths.\n\n## Checklist\n- Phone width checked\n\n## Examples\n```\nnpm run preview\n```\n"



def item(item_id, *, status="candidate", parents=2, renders_to=("agents-md", "claude-md"), kind="rule"):

	value = {"id": item_id, "status": status, "kind": kind, "scope": "global", "renders_to": list(renders_to), "capability": f"Capability of {item_id}", "trigger": "Any task", "supersedes": [], "tags": [item_id], "check": {"m": {"verdict": "supported"}}, "prompt_versions": {}, "held_reason": "", "body": "Do the thing.\n"}
	sessions = [f"session-{item_id}-{n}" for n in range(parents)]

	return ingest.merge_evidence(value, "m", {"parents": sessions, "sessions": sessions, "projects": ["p-0123456789", "p-9876543210"], "refs": [session + "#1" for session in sessions]})



def plan(**changes):

	value = {
		"core": [{"theme": "Verification", "text": "Show fresh test or build output before saying work is done.", "items": ["verify"], "agents": ["claude", "codex"]}],
		"skills": [{"name": "ui-checks", "description": "Use when changing UI: check the rendered page at several widths.", "items": ["ui-a", "ui-b"]}],
		"hooks": [],
		"practices": [{"text": "Ask for a plan before large changes.", "items": ["plan-first"]}],
		"deferred": [{"id": "narrow", "reason": "Too narrow for the core"}],
	}

	return {**value, **changes}



class GuidanceTests(ExtractCase):
	def setUp(self):
		super().setUp()

		self.items = {item_id: item(item_id) for item_id in ("verify", "ui-a", "ui-b", "plan-first", "narrow")}
		self.current = self.base / "current"
		self.out = self.base / "out" / "guidance"



	def queue(self, *outputs):
		for output in outputs:
			runstate.append(self.fixture / "claude_outputs.jsonl", output)



	def calls(self):
		return runstate.ledger(self.fixture / "claude_calls.jsonl")



	def compose(self):
		return guidance.compose(self.config, self.root, self.items, self.current, self.out)



	def test_compose_writes_files_with_references(self):

		self.queue(plan(), {"body": SKILL_BODY})

		result = self.compose()

		self.assertEqual(guidance.references(self.out), {"verify": ["core.md"], "ui-a": ["skills/ui-checks"], "ui-b": ["skills/ui-checks"], "plan-first": ["practices.md"]})
		self.assertEqual(sorted(result["placed"]), ["plan-first", "ui-a", "ui-b", "verify"])
		self.assertEqual(result["deferred"], [{"id": "narrow", "reason": "Too narrow for the core"}])
		self.assertEqual(len(self.calls()), 2)
		self.assertEqual(guidance.core_rules(self.out), [{"theme": "Verification", "text": "Show fresh test or build output before saying work is done.", "items": ["verify"], "agents": ["claude", "codex"]}])
		self.assertTrue((self.out / "README.md").exists())
		self.assertIn("name: ui-checks", (self.out / "skills" / "ui-checks" / "SKILL.md").read_text(encoding="utf-8"))



	def test_plan_missing_item_is_rewritten_once(self):

		self.queue(plan(deferred=[]), plan(), {"body": SKILL_BODY})

		self.compose()

		retry = json.loads(self.calls()[1]["stdin"])

		self.assertTrue(any("narrow" in problem for problem in retry["problems"]))
		self.assertTrue((self.out / "core.md").exists())



	def test_plan_still_invalid_raises_without_writing(self):

		self.queue(plan(deferred=[]), plan(deferred=[]))

		with self.assertRaisesRegex(RuntimeError, "compose"):
			self.compose()

		self.assertFalse(self.out.exists())



	def test_active_item_cannot_be_deferred(self):

		self.items["narrow"] = item("narrow", status="active")
		problems = guidance.plan_problems(plan(), self.items, self.config["guidance"])

		self.assertTrue(any("narrow" in problem and "approved" in problem for problem in problems))



	def test_budgets_enforced(self):

		settings = self.config["guidance"]
		long_rule = {"theme": "Verification", "text": " ".join(["word"] * (settings["core_max_words"] + 1)), "items": ["verify"], "agents": ["codex"]}
		many = [{"theme": "T", "text": f"Rule number {n}.", "items": ["verify"] if n == 0 else [], "agents": ["codex"]} for n in range(settings["core_max_rules"] + 1)]

		self.assertTrue(any("words" in problem for problem in guidance.plan_problems(plan(core=[long_rule]), self.items, settings)))
		self.assertTrue(any("core rules" in problem for problem in guidance.plan_problems(plan(core=many), self.items, settings)))



	def test_skill_examples_may_hold_code_but_not_paths(self):

		self.queue(plan(), {"body": SKILL_BODY.replace("npm run preview", "open src/app/main.ts")}, {"body": SKILL_BODY})

		self.compose()

		retry = json.loads(self.calls()[2]["stdin"])

		self.assertTrue(any("path" in problem for problem in retry["problems"]))
		self.assertIn("```", (self.out / "skills" / "ui-checks" / "SKILL.md").read_text(encoding="utf-8"))



	def test_skill_examples_allow_bare_file_names_only(self):

		bare = SKILL_BODY.replace("npm run preview", "cat package.json")
		rooted = SKILL_BODY.replace("npm run preview", "cat ~/notes.txt")

		self.assertEqual(guidance.skill_problems({"name": "ui-checks", "description": "Use when changing UI.", "items": ["ui-a"]}, {"body": bare}, self.config["guidance"]), [])
		self.assertTrue(guidance.skill_problems({"name": "ui-checks", "description": "Use when changing UI.", "items": ["ui-a"]}, {"body": rooted}, self.config["guidance"]))
		self.assertTrue(guidance._private("Open package.json first."))



	def test_skill_prose_allows_dotted_names_but_not_located_paths(self):

		skill = {"name": "ui-checks", "description": "Use when changing UI.", "items": ["ui-a"]}
		settings = self.config["guidance"]

		for fine in ("Read files with `System.IO.File` and pin ranges such as 3.x.", "Check the lockfile and package.json."):
			self.assertEqual(guidance.skill_problems(skill, {"body": SKILL_BODY.replace("UI changes.", fine)}, settings), [], fine)

		for located in ("Open C:\\Users\\me\\notes.txt first.", "Edit src/app/main.ts first.", "See ~/notes.txt first."):
			self.assertTrue(guidance.skill_problems(skill, {"body": SKILL_BODY.replace("UI changes.", located)}, settings), located)

		self.assertTrue(guidance._private("Read files with System.IO.File."))



	def test_skill_that_fails_twice_waits_instead_of_failing_the_run(self):

		bad = {"body": SKILL_BODY.replace("npm run preview", "open src/app/main.ts")}

		self.queue(plan(), bad, bad)

		result = self.compose()

		self.assertEqual(sorted(entry["id"] for entry in result["deferred"]), ["narrow", "ui-a", "ui-b"])
		self.assertFalse((self.out / "skills").exists())
		self.assertIn("verify", guidance.references(self.out))
		self.assertIn("ui-a", (self.out / "README.md").read_text(encoding="utf-8"))



	def test_readme_shows_budget_and_evidence_without_session_ids(self):

		self.queue(plan(), {"body": SKILL_BODY})

		self.compose()

		text = (self.out / "README.md").read_text(encoding="utf-8")

		for expected in ("| Claude |", "/ 500", "Show fresh test or build output", "ui-checks", "## Waiting", "narrow", "Too narrow for the core"):
			self.assertIn(expected, text)

		self.assertNotIn("session-", text)



	def test_lint_reports_unknown_duplicate_and_private_text(self):

		self.queue(plan(), {"body": SKILL_BODY})

		self.compose()

		with (self.out / "practices.md").open("a", encoding="utf-8") as stream:
			stream.write("- Read the notes in docs/private/notes.md first. <!-- af: verify, ghost -->\n")

		problems = guidance.lint(self.out, self.items, self.config["guidance"])

		self.assertTrue(any("ghost" in problem for problem in problems))
		self.assertTrue(any("verify" in problem and "more than one" in problem for problem in problems))
		self.assertTrue(any("practices.md" in problem and "path" in problem for problem in problems))



CORE = """# Core rules

## Verification

- Show fresh test or build output before saying work is done. <!-- af: verify | agents: claude, codex -->
- Run the formatter the project already uses. <!-- af: format | agents: codex -->
"""
SKILL = "---\nname: ui-checks\ndescription: \"Use when changing UI.\"\n---\n<!-- af: ui-a -->\n\n" + SKILL_BODY



class RenderTests(ExtractCase):
	def setUp(self):
		super().setUp()

		self.user = self.base / "user"
		self.claude_md = self.user / ".claude" / "CLAUDE.md"
		self.codex_md = self.user / ".codex" / "AGENTS.md"
		self.gemini_md = self.user / ".gemini" / "GEMINI.md"
		self.claude_skills = self.user / ".claude" / "skills"
		self.gemini_skills = self.user / ".gemini" / "config" / "skills"
		self.config["render"] = {"claude_md": str(self.claude_md), "codex_md": str(self.codex_md), "gemini_md": str(self.gemini_md), "claude_skills": str(self.claude_skills), "codex_skills": str(self.user / ".codex" / "skills"), "gemini_skills": str(self.gemini_skills)}
		directory = self.root / "guidance"

		(directory / "skills" / "ui-checks").mkdir(parents=True)

		(directory / "core.md").write_text(CORE, encoding="utf-8")

		(directory / "skills" / "ui-checks" / "SKILL.md").write_text(SKILL, encoding="utf-8")

		for item_id in ("verify", "format", "ui-a"):
			candidates.write(self.root / "registry" / "items" / f"{item_id}.md", {**item(item_id, status="active")}, ingest.ITEM_FIELDS)



	def write(self, path, text):

		path.parent.mkdir(parents=True, exist_ok=True)

		path.write_bytes(text.encode("utf-8"))



	def test_dry_run_writes_only_the_preview(self):
		self.write(self.claude_md, "# Mine\nKeep this.\n")

		result = render.render(self.config, self.root)
		preview = Path(result["preview"])

		self.assertFalse(result["applied"])
		self.assertEqual(self.claude_md.read_text(encoding="utf-8"), "# Mine\nKeep this.\n")
		self.assertFalse(self.codex_md.exists())
		self.assertTrue(any(change["path"] == str(self.claude_md) and change["action"] == "update" for change in result["changes"]))

		shown = "".join(path.read_text(encoding="utf-8") for path in preview.rglob("CLAUDE.md"))

		self.assertIn("Keep this.", shown)
		self.assertIn("Show fresh test or build output", shown)



	def test_apply_replaces_only_its_block_and_is_idempotent(self):
		self.write(self.claude_md, f"# Mine\n{render.BEGIN}\nold rule\n{render.END}\nAfter.\n")

		first = render.render(self.config, self.root, apply=True)
		text = self.claude_md.read_text(encoding="utf-8")
		backup = Path(first["backup"])

		self.assertTrue(text.startswith("# Mine\n"))
		self.assertTrue(text.endswith("After.\n"))
		self.assertNotIn("old rule", text)
		self.assertIn("- Show fresh test or build output before saying work is done.", text)
		self.assertNotIn("<!-- af:", text)
		self.assertTrue(any("old rule" in path.read_text(encoding="utf-8") for path in backup.rglob("CLAUDE.md")))
		self.assertEqual(render.render(self.config, self.root, apply=True)["changes"], [])



	def test_each_agent_gets_only_its_rules(self):

		render.render(self.config, self.root, apply=True)

		self.assertIn("Run the formatter", self.codex_md.read_text(encoding="utf-8"))
		self.assertNotIn("Run the formatter", self.claude_md.read_text(encoding="utf-8"))



	def test_only_af_skill_folders_are_managed(self):
		self.write(self.claude_skills / "mine" / "SKILL.md", "---\nname: mine\n---\nMine.\n")

		self.write(self.claude_skills / "af-old" / "SKILL.md", "---\nname: af-old\n---\nOld.\n")

		render.render(self.config, self.root, apply=True)

		self.assertTrue((self.claude_skills / "mine" / "SKILL.md").exists())
		self.assertFalse((self.claude_skills / "af-old").exists())
		self.assertIn("name: af-ui-checks", (self.claude_skills / "af-ui-checks" / "SKILL.md").read_text(encoding="utf-8"))



	def test_windows_line_endings_are_kept(self):
		self.write(self.claude_md, "# Mine\r\nKeep this.\r\n")

		render.render(self.config, self.root, apply=True)

		data = self.claude_md.read_bytes()

		self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))



	def cli(self, *args):

		out = io.StringIO()

		with patch.object(af.config, "load", return_value=self.config), patch.object(af.paths, "data_root", return_value=self.root), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
			code = af.main([*args, "--json"])

		return code, json.loads(out.getvalue())



	def test_cli_lint_and_render(self):

		self.assertEqual(self.cli("lint"), (0, {"problems": []}))

		code, result = self.cli("render")

		self.assertEqual((code, result["applied"]), (0, False))
		self.assertFalse(self.claude_md.exists())

		code, result = self.cli("render", "--apply")

		self.assertEqual((code, result["applied"]), (0, True))
		self.assertTrue(self.claude_md.exists())

		with (self.root / "guidance" / "core.md").open("a", encoding="utf-8") as stream:
			stream.write("- Unknown rule. <!-- af: ghost | agents: codex -->\n")

		code, result = self.cli("lint")

		self.assertEqual(code, 1)
		self.assertTrue(any("ghost" in problem for problem in result["problems"]))



	def test_lint_failure_blocks_render(self):

		with (self.root / "guidance" / "core.md").open("a", encoding="utf-8") as stream:
			stream.write("- Unknown rule. <!-- af: ghost | agents: codex -->\n")

		with self.assertRaisesRegex(RuntimeError, "lint"):
			render.render(self.config, self.root)

		self.assertFalse(self.claude_md.exists())



	def test_gemini_render_writes_rules_and_skills_and_skips_empty_md(self):

		render.render(self.config, self.root, apply=True)

		# CORE has no gemini rules yet, so GEMINI.md is not created empty, while skills still render.
		self.assertFalse(self.gemini_md.exists())
		self.assertIn("name: af-ui-checks", (self.gemini_skills / "af-ui-checks" / "SKILL.md").read_text(encoding="utf-8"))

		candidates.write(self.root / "registry" / "items" / "verify.md", {**item("verify", status="active", renders_to=("agents-md", "claude-md", "gemini-md"))}, ingest.ITEM_FIELDS)
		(self.root / "guidance" / "core.md").write_text(CORE.replace("agents: claude, codex", "agents: claude, codex, gemini"), encoding="utf-8")

		render.render(self.config, self.root, apply=True)

		self.assertIn("Show fresh test or build output", self.gemini_md.read_text(encoding="utf-8"))



	def test_gemini_inventory_discovers_rules_skills_and_plugins(self):

		self.write(self.user / ".gemini" / "GEMINI.md", "## Global\nCheck outputs.\n")
		self.write(self.user / ".gemini" / "config" / "skills" / "local-skill" / "SKILL.md", "---\nname: local-skill\ndescription: Local gemini skill.\n---\nBody.\n")
		self.write(self.user / ".gemini" / "config" / "plugins" / "migrated" / "skills" / "plug-skill" / "SKILL.md", "---\nname: plug-skill\ndescription: Plugin skill.\n---\nBody.\n")
		self.write(self.user / ".gemini" / "config" / "plugins" / "migrated" / "rules" / "AGENTS.md", "## Plugin\nUse CLI.\n")
		self.write(self.user / ".agents" / "skills" / "shared-skill" / "SKILL.md", "---\nname: shared-skill\ndescription: Shared skill.\n---\nBody.\n")

		self.config["extract"]["inventory_roots"] = {"home": str(self.user), "projects": []}
		found = {entry["source"]: entry for entry in inventory.sources(self.config)}

		self.assertIn("user:gemini-md#global", found)
		self.assertEqual(found["user:gemini-md#global"]["harnesses"], ["gemini"])
		self.assertIn("skill:local-skill", found)
		self.assertEqual(found["skill:local-skill"]["harnesses"], ["gemini"])
		self.assertIn("antigravity-plugin:migrated/plug-skill", found)
		self.assertIn("antigravity-plugin:migrated/rule:AGENTS#plugin", found)
		self.assertEqual(found["skill:shared-skill"]["harnesses"], ["codex", "gemini"])



if __name__ == "__main__":
	unittest.main()
