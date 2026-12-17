"""Versioned release digests, evaluation gating, reconciliation and rollback tests."""

import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import af
from agent_factory import candidates, export, gitsync, guidance, ingest, paths, reconcile, release, render, runstate

try:
	from .test_guidance import CORE, SKILL, SKILL_BODY, item
	from .test_extract import ExtractCase
except ImportError:
	from test_guidance import CORE, SKILL, SKILL_BODY, item
	from test_extract import ExtractCase



class SyncTests(ExtractCase):
	def setUp(self):
		super().setUp()

		self.remote = self.base / "remote.git"
		self.publish_repo = self.base / "publish"
		self.user = self.base / "user"
		self.claude_md = self.user / ".claude" / "CLAUDE.md"
		self.codex_md = self.user / ".codex" / "AGENTS.md"
		self.gemini_md = self.user / ".gemini" / "GEMINI.md"
		self.claude_skills = self.user / ".claude" / "skills"
		self.codex_skills = self.user / ".codex" / "skills"
		self.gemini_skills = self.user / ".gemini" / "config" / "skills"
		self.config["render"] = {
			"claude_md": str(self.claude_md),
			"codex_md": str(self.codex_md),
			"gemini_md": str(self.gemini_md),
			"claude_skills": str(self.claude_skills),
			"codex_skills": str(self.codex_skills),
			"gemini_skills": str(self.gemini_skills),
		}
		self.config["sync"]["targets"] = ["claude", "codex", "gemini", "copilot"]
		self.git_env = patch.dict(os.environ, {"GIT_AUTHOR_NAME": "AF Test", "GIT_AUTHOR_EMAIL": "af@example.invalid", "GIT_COMMITTER_NAME": "AF Test", "GIT_COMMITTER_EMAIL": "af@example.invalid", "GIT_TERMINAL_PROMPT": "0"})

		self.git_env.start()

		self.addCleanup(self.git_env.stop)

		gitsync.git(self.base, "init", "--bare", "--initial-branch=main", str(self.remote))

		gitsync.git(self.root, "remote", "add", "origin", str(self.remote))

		self._seed_guidance(self.root, version="1.0.0", status="baseline")

		gitsync.git(self.root, "add", "--all")

		gitsync.git(self.root, "commit", "-m", "initial baseline")

		gitsync.git(self.root, "push", "origin", "HEAD:main")

		gitsync.git(self.base, "clone", str(self.remote), str(self.publish_repo))



	def _seed_guidance(self, repo, *, version, status, rule_text=None, eval_status=None, tamper_after=False):

		directory = repo / "guidance"

		(directory / "skills" / "ui-checks").mkdir(parents=True, exist_ok=True)

		core_text = CORE.replace("agents: claude, codex", "agents: claude, codex, gemini")

		if rule_text:
			core_text = core_text.replace("Show fresh test or build output before saying work is done.", rule_text)

		(directory / "core.md").write_text(core_text, encoding="utf-8", newline="\n")

		(directory / "skills" / "ui-checks" / "SKILL.md").write_text(SKILL, encoding="utf-8", newline="\n")

		(directory / "README.md").write_text("# Generated summary\n", encoding="utf-8", newline="\n")

		for item_id in ("verify", "format", "ui-a"):
			candidates.write(repo / "registry" / "items" / f"{item_id}.md", {**item(item_id, status="active", renders_to=("agents-md", "claude-md", "gemini-md"))}, ingest.ITEM_FIELDS)

		manifest = release.build_manifest(directory, version, status=status, evaluation_status=eval_status)

		runstate.atomic_json(directory / release.MANIFEST, manifest)

		if tamper_after:
			(directory / "core.md").write_text(core_text + "\n", encoding="utf-8", newline="\n")

		return manifest



	def _push_release(self, *, version, status="promoted", rule_text=None, eval_status=None, tamper_after=False):

		manifest = self._seed_guidance(self.publish_repo, version=version, status=status, rule_text=rule_text, eval_status=eval_status, tamper_after=tamper_after)

		gitsync.git(self.publish_repo, "add", "--all")

		gitsync.git(self.publish_repo, "commit", "-m", f"release {version}")

		gitsync.git(self.publish_repo, "push", "origin", "HEAD:main")

		return manifest



	def test_canonical_digest_ignores_readme_and_catches_tampering(self):

		before = release.canonical_digest(self.root / "guidance")

		(self.root / "guidance" / "README.md").write_text("# Rebuilt metrics 999\n", encoding="utf-8")

		self.assertEqual(release.canonical_digest(self.root / "guidance"), before)

		ok, reason, _ = release.verify(self.root / "guidance")

		self.assertTrue(ok, reason)

		(self.root / "guidance" / "core.md").write_text(CORE + "\n# tampered\n", encoding="utf-8")

		ok, reason, _ = release.verify(self.root / "guidance")

		self.assertFalse(ok)
		self.assertIn("digest", reason)



	def test_evaluation_gate_blocks_unpromoted_failed_or_tampered_releases(self):

		gdir = self.root / "guidance"

		for status, eval_status, expected in (
			("candidate", "passed", "not eligible"),
			("promoted", "failed", "passing evaluation"),
			("promoted", "baseline", "passing evaluation"),
			("baseline", "passed", "baseline evaluation"),
		):
			manifest = release.build_manifest(gdir, "2.0.0", status=status, evaluation_status=eval_status)
			ok, reason, _ = release.verify(gdir, manifest)

			self.assertFalse(ok)
			self.assertIn(expected, reason)

		# Unexpected executable inside skills/ is rejected.
		(gdir / "skills" / "ui-checks" / "evil.sh").write_text("echo hi\n", encoding="utf-8")

		ok, reason, _ = release.verify(gdir)

		self.assertFalse(ok)
		self.assertIn("executable", reason)



	def test_portable_targets_require_explicit_paths_and_share_common_guidance(self):
		self.config["sync"]["targets"] = list(render.PORTABLE_TARGETS)
		self.config["sync"]["auto_apply"] = True
		for agent in render.PORTABLE_TARGETS:
			folder = self.user / agent
			folder.mkdir(parents=True)
			md = folder / "AGENTS.md"
			md.write_text("Personal instructions\n", encoding="utf-8")
			self.config["render"].update({agent + "_md": str(md), agent + "_skills": str(folder / "skills")})
			self.assertFalse(render.block([{"agents": ["codex"]}], agent))
		applied = reconcile.sync(self.config, self.root)
		for agent in render.PORTABLE_TARGETS:
			self.assertEqual(applied["targets"][agent]["status"], "synced")
			folder = self.user / agent
			text = (folder / "AGENTS.md").read_text(encoding="utf-8")
			self.assertIn("Personal instructions", text)
			self.assertIn("Show fresh test or build output", text)
			self.assertTrue((folder / "skills" / "af-ui-checks" / "SKILL.md").is_file())
		self.assertFalse(self.claude_md.exists())


	def test_preview_default_then_opt_in_auto_apply_without_touching_user_checkout(self):

		# Dirty local checkout must never be touched by remote reconciliation.
		(self.root / "guidance" / "core.md").write_text("# local dirty edit\n", encoding="utf-8")

		preview = reconcile.sync(self.config, self.root)

		self.assertEqual(preview["status"], "pending")
		self.assertEqual(preview["targets"]["claude"]["status"], "pending")
		self.assertEqual(preview["targets"]["gemini"]["status"], "pending")
		self.assertEqual(preview["targets"]["copilot"]["status"], "manual")
		self.assertFalse(self.claude_md.exists())
		self.assertFalse(self.gemini_md.exists())

		self.config["sync"]["auto_apply"] = True

		applied = reconcile.sync(self.config, self.root)

		self.assertEqual(applied["status"], "synced")
		self.assertEqual(applied["targets"]["claude"]["status"], "synced")
		self.assertEqual(applied["targets"]["gemini"]["status"], "synced")
		self.assertEqual(applied["targets"]["copilot"]["status"], "manual")
		self.assertIn("Show fresh test or build output", self.gemini_md.read_text(encoding="utf-8"))
		self.assertIn("name: af-ui-checks", (self.gemini_skills / "af-ui-checks" / "SKILL.md").read_text(encoding="utf-8"))
		self.assertEqual((self.root / "guidance" / "core.md").read_text(encoding="utf-8"), "# local dirty edit\n")

		# No-op reconciliation does not rewrite files.
		mtime_before = self.gemini_md.stat().st_mtime_ns
		sync_file = self.directory / "sync.json"
		sync_before = sync_file.read_bytes()
		second = reconcile.sync(self.config, self.root)

		self.assertEqual(second["status"], "synced")
		self.assertEqual(self.gemini_md.stat().st_mtime_ns, mtime_before)
		self.assertEqual(sync_file.read_bytes(), sync_before)



	def test_managed_drift_ignores_user_text_and_respects_repair_drift(self):

		self.claude_md.parent.mkdir(parents=True, exist_ok=True)
		self.claude_md.write_text("# Personal rules\nKeep me.\n", encoding="utf-8")

		self.config["sync"]["auto_apply"] = True

		reconcile.sync(self.config, self.root)

		# Editing outside markers is NOT drift.
		text = self.claude_md.read_text(encoding="utf-8").replace("Keep me.", "Keep me updated.")
		self.claude_md.write_text(text, encoding="utf-8")

		self.assertEqual(reconcile.sync(self.config, self.root)["status"], "synced")
		self.assertIn("Keep me updated.", self.claude_md.read_text(encoding="utf-8"))

		# Editing inside managed block IS drift; blocked unless repair_drift=True.
		drifted_text = text.replace("Show fresh test or build output", "DRIFTED RULE")
		self.claude_md.write_text(drifted_text, encoding="utf-8")

		detected = reconcile.sync(self.config, self.root)

		self.assertEqual(detected["status"], "drifted")
		self.assertEqual(detected["targets"]["claude"]["status"], "drifted")
		self.assertIn("DRIFTED RULE", self.claude_md.read_text(encoding="utf-8"))

		repaired = reconcile.sync(self.config, self.root, repair_drift=True)

		self.assertEqual(repaired["status"], "synced")
		self.assertIn("Show fresh test or build output", self.claude_md.read_text(encoding="utf-8"))
		self.assertIn("Keep me updated.", self.claude_md.read_text(encoding="utf-8"))



	def test_malformed_markers_fail_target_safely_without_undoing_other_targets(self):

		self.claude_md.parent.mkdir(parents=True, exist_ok=True)
		self.claude_md.write_text(f"# Broken\n{render.BEGIN}\nunclosed\n", encoding="utf-8")

		self.config["sync"]["auto_apply"] = True

		result = reconcile.sync(self.config, self.root)

		self.assertEqual(result["status"], "partial_failure")
		self.assertEqual(result["targets"]["claude"]["status"], "failed")
		self.assertEqual(result["targets"]["gemini"]["status"], "synced")
		self.assertIn("unclosed", self.claude_md.read_text(encoding="utf-8"))
		self.assertIn("Show fresh test or build output", self.gemini_md.read_text(encoding="utf-8"))



	def test_rollback_persists_pin_across_scheduled_sync_until_resume(self):

		self.config["sync"]["auto_apply"] = True

		v1 = reconcile.sync(self.config, self.root)

		self.assertEqual(v1["version"], "1.0.0")

		self._push_release(version="1.1.0", status="promoted", rule_text="Run verified tests and lint before finishing.", eval_status="passed")

		v2 = reconcile.sync(self.config, self.root)

		self.assertEqual(v2["version"], "1.1.0")
		self.assertIn("Run verified tests and lint before finishing.", self.gemini_md.read_text(encoding="utf-8"))

		rolled = reconcile.rollback(self.config, self.root)

		self.assertEqual(rolled["status"], "pinned")
		self.assertEqual(rolled["version"], "1.0.0")
		self.assertIn("Show fresh test or build output", self.gemini_md.read_text(encoding="utf-8"))

		# Subsequent scheduled sync respects pin and does not jump back to 1.1.0.
		still_pinned = reconcile.sync(self.config, self.root)

		self.assertEqual(still_pinned["status"], "pinned")
		self.assertEqual(still_pinned["version"], "1.0.0")

		# Explicit resume clears pin and re-adopts 1.1.0.
		resumed = reconcile.resume(self.config, self.root)

		self.assertTrue(resumed["cleared_pin"])

		after = reconcile.sync(self.config, self.root)

		self.assertEqual(after["status"], "synced")
		self.assertEqual(after["version"], "1.1.0")
		self.assertIn("Run verified tests and lint before finishing.", self.gemini_md.read_text(encoding="utf-8"))



	def test_offline_retains_last_known_good_and_run_syncs_even_when_export_fails(self):

		self.config["sync"]["auto_apply"] = True

		reconcile.sync(self.config, self.root)

		# Offline remote fetch retains last known good without modifying files.
		with patch.object(gitsync, "private_worktree", side_effect=RuntimeError("offline")):
			offline = reconcile.sync(self.config, self.root)

		self.assertEqual(offline["status"], "offline")
		self.assertIn("Show fresh test or build output", self.gemini_md.read_text(encoding="utf-8"))

		# Push v1.1.0, simulate export failure during `af run` -> sync must STILL converge!
		self._push_release(version="1.1.0", status="promoted", rule_text="Verify live output before handoff.", eval_status="passed")

		with patch.object(af.paths, "data_root", return_value=self.root), patch.object(af.config, "load", return_value=self.config), patch.object(export, "capture", side_effect=RuntimeError("capture down")), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			code = af.main(["run", "--json", "--no-commit"])

		self.assertEqual(code, 1)
		self.assertIn("Verify live output before handoff.", self.gemini_md.read_text(encoding="utf-8"))



if __name__ == "__main__":
	unittest.main()
