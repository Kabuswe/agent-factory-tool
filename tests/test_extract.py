"""Extract tests with fake runners and a temporary AF_HOME and repository."""

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock, call, patch

import af
from agent_factory import approvals, candidates, claude, codex, config, count, digest, doctor, export, gitsync, ingest, inventory, paths, privacy, release, runstate, schedule, spend, stage, status, tags, triage, usage

SOURCE = Path(__file__).resolve().parent.parent



class ExtractCase(unittest.TestCase):
	def setUp(self):

		temporary = tempfile.TemporaryDirectory(prefix="af-extract-")

		self.addCleanup(temporary.cleanup)

		self.base = Path(temporary.name)
		self.local = self.base / "home"
		self.fixture = self.base / "fixture"
		self.root = self.base / "repo"

		self.fixture.mkdir()

		shutil.copytree(SOURCE / "config", self.root / "config")

		shutil.copytree(SOURCE / "prompts", self.root / "prompts")

		# The repository's real vocabulary must not leak into tests; each test starts without one.
		(self.root / "prompts" / "tags.json").write_text(json.dumps({"version": "tags-v1", "tags": []}), encoding="utf-8")

		(self.root / "prompts" / "tags-rejected.json").write_text("[]", encoding="utf-8")

		environment =patch.dict(os.environ, {"AF_HOME": str(self.local), "AF_TEST_FIXTURE": str(self.fixture), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})

		environment.start()

		self.addCleanup(environment.stop)

		subprocess.run(["git", "init", "--quiet", "--initial-branch=main"], cwd=self.root, check=True, capture_output=True)

		self.machine = paths.initialize(self.root)
		self.directory = paths.machine_dir(self.root, self.machine)
		self.config = config.load(self.root)
		self.config["triage"]["command"] = [sys.executable, str(SOURCE / "tests" / "fake_claude.py")]
		self.config["claudex"]["command"] = [sys.executable, str(SOURCE / "tests" / "fake_claudex.py")]
		self.config["antigravity"]["brain_dir"] = str(self.base / "antigravity-brain")
		self.config.setdefault("extract", {})["codex_command"] = [sys.executable, str(SOURCE / "tests" / "fake_codex.py")]
		self.config["persist"]["auto_commit"] = False
		self.config["persist"]["auto_push"] = False
		self.config["notify"]["on_failure"] = "none"



class ApprovalTests(ExtractCase):
	def setUp(self):
		super().setUp()

		self.remote = self.base / "remote.git"
		self.review = self.base / "review"
		self.branch_worktree = self.local / "worktrees" / "approvals-branch"
		self.config["extract"]["gh_command"] = [sys.executable, str(SOURCE / "tests" / "fake_gh.py")]
		self.environment = patch.dict(os.environ, {"GIT_AUTHOR_NAME": "AF Test", "GIT_AUTHOR_EMAIL": "af@example.invalid", "GIT_COMMITTER_NAME": "AF Test", "GIT_COMMITTER_EMAIL": "af@example.invalid", "GIT_TERMINAL_PROMPT": "0"})

		self.environment.start()

		self.addCleanup(self.environment.stop)

		gitsync.git(self.base, "init", "--bare", "--initial-branch=main", str(self.remote))

		gitsync.git(self.root, "remote", "add", "origin", str(self.remote))

		self.publish(self.root)

		gitsync.git(self.base, "clone", str(self.remote), str(self.review))



	def publish(self, repo):
		gitsync.git(repo, "add", "--all")

		gitsync.git(repo, "commit", "-m", "fixtures")

		gitsync.git(repo, "push", "origin", "HEAD:main")



	def item(self, item_id, *, parents=2, projects=2, **fields):

		item = {"id": item_id, "status": "candidate", "kind": "rule", "scope": "global", "renders_to": ["agents-md"], "capability": "Verify the results", "trigger": "After changing code", "supersedes": [], "tags": ["verification"], "check": {"test-machine": {"verdict": "supported"}}, "prompt_versions": {}, "held_reason": "", "body": "Run the tests.\n", **fields}
		sessions = ["private-session-one", "private-session-two"][:parents]
		evidence = {"parents": sessions, "sessions": sessions, "projects": ["p-0123456789", "p-9876543210"][:projects], "refs": [session + "#1" for session in sessions]}
		item = ingest.merge_evidence(item, "test-machine", evidence)

		candidates.write(self.review / "registry" / "items" / f"{item_id}.md", item, ingest.ITEM_FIELDS)

		return item



	def proposals(self):

		proposals = [{"id": tag_id, "label": tag_id.title(), "definition": "Check the results", "polarity": "friction", "sessions": 4, "machines": ["test-machine"]} for tag_id in ("keep-tag", "drop-tag")]

		runstate.atomic_json(self.review / "registry" / "tag-proposals.json", {"proposals": proposals, "inputs": "fixture"})

		return proposals



	def show(self, path, branch="main"):
		return gitsync.git(self.remote, "show", f"{branch}:{path}")



	def sync_review(self):
		gitsync.git(self.review, "fetch", "origin")

		gitsync.git(self.review, "merge", "--ff-only", "origin/main")



	def state(self, pr, state):
		runstate.atomic_json(self.fixture / f"gh_state_{pr}.json", {"state": state, "mergedAt": paths.now() if state == "MERGED" else None})



	def compose(self, *ids, practice=(), skill=(), defer=()):

		plan = {
			"core": [{"theme": "Checks", "text": f"Check the work for {item_id} first", "items": [item_id], "agents": ["codex"]} for item_id in ids],
			"skills": [{"name": "item-checks", "description": "Use when checking item work.", "items": list(skill)}] if skill else [],
			"hooks": [],
			"practices": [{"text": f"Plan the work for {item_id} first", "items": [item_id]} for item_id in practice],
			"deferred": [{"id": item_id, "reason": "Too narrow for now"} for item_id in defer],
		}

		runstate.append(self.fixture / "claude_outputs.jsonl", plan)

		if skill:
			runstate.append(self.fixture / "claude_outputs.jsonl", {"body": "## When to use\nItem work.\n\n## Steps\n1. Check it.\n\n## Checklist\n- Checked\n\n## Examples\nRun the check once.\n"})



	def without(self, needle):
		return lambda text: "".join(line for line in text.splitlines(keepends=True) if needle not in line)



	def merge(self, result, *, delete=(), edit=None):

		branch = result["branch"]

		self.sync_review()

		gitsync.git(self.review, "checkout", "--detach", f"origin/{branch}")

		if delete:
			gitsync.git(self.review, "rm", "-r", "--", *delete)

		if edit:

			relative, change = edit
			path = self.review / relative

			path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")

			gitsync.git(self.review, "add", "--", relative)

		if delete or edit:
			gitsync.git(self.review, "commit", "-m", "Review approvals")

			gitsync.git(self.review, "push", "origin", f"HEAD:refs/heads/{branch}")

		gitsync.git(self.review, "checkout", "-")

		gitsync.git(self.review, "merge", "--no-ff", "-m", "Merge approvals", f"origin/{branch}")

		gitsync.git(self.review, "push", "origin", "HEAD:main")

		self.state(result["pr"], "MERGED")



	def calls(self):
		return runstate.ledger(self.fixture / "gh_calls.jsonl")



	def open(self):
		return approvals.open_or_update(self.config, self.root)



	def settle(self):
		return approvals.settle(self.config, self.root)



	def test_merged_pr_with_deleted_line(self):
		self.item("keep-item")

		rejected = self.item("drop-item")

		self.publish(self.review)

		self.compose("keep-item", "drop-item")

		opened = self.open()

		self.merge(opened, edit=("guidance/core.md", self.without("drop-item")))

		result = self.settle()

		self.sync_review()

		kept = candidates.read(self.review / "registry" / "items" / "keep-item.md", ingest.ITEM_FIELDS)
		dropped = candidates.read(self.review / "registry" / "items" / "drop-item.md", ingest.ITEM_FIELDS)
		row, = runstate.ledger(self.review / "registry" / "rejected.jsonl")

		self.assertEqual(result, {"settled": opened["pr"], "approved": ["keep-item"], "rejected": ["drop-item"], "held": [], "approved_tags": [], "rejected_tags": []})
		self.assertEqual(kept["status"], "active")
		self.assertEqual((dropped["status"], dropped["held_reason"]), ("retired", "rejected"))
		self.assertEqual(row, {"id": rejected["id"], "tags": rejected["tags"], "capability": rejected["capability"], "ts": row["ts"]})
		self.assertNotIn("drop-item", self.show("guidance/README.md"))
		self.assertIn("keep-item", self.show("guidance/README.md"))
		self.assertFalse((self.review / "approvals").exists())
		self.assertFalse((self.review / "registry" / "pending-approval.json").exists())
		self.assertEqual(self.settle(), {"settled": None})



	def test_user_edited_line_wins(self):
		self.item("reviewed")

		self.publish(self.review)

		self.compose("reviewed")

		opened = self.open()

		self.merge(opened, edit=("guidance/core.md", lambda text: text.replace("Check the work for reviewed first", "Verify the test result before replying")))

		result = self.settle()

		self.assertEqual(result["approved"], ["reviewed"])
		self.assertIn("- Verify the test result before replying <!-- af: reviewed | agents: codex -->", self.show("guidance/core.md"))
		self.assertIn("Verify the test result before replying", self.show("guidance/README.md"))



	def release_on(self, branch):

		directory = self.base / f"release-{branch.replace('/', '-')}"

		for name in gitsync.git(self.remote, "ls-tree", "-r", "--name-only", branch, "--", "guidance").splitlines():

			path = directory / name

			path.parent.mkdir(parents=True, exist_ok=True)

			# Raw bytes: gitsync.git strips the trailing newline, which changes the digest.
			path.write_bytes(subprocess.run(["git", "show", f"{branch}:{name}"], cwd=self.remote, capture_output=True, check=True).stdout)

		return release.verify(directory / "guidance")



	def seed_release(self, version):

		directory = self.review / "guidance"

		directory.mkdir(exist_ok=True)

		(directory / "core.md").write_text("# Core\n", encoding="utf-8", newline="\n")

		runstate.atomic_json(directory / release.MANIFEST, release.build_manifest(directory, version))



	def test_approval_branch_carries_next_release(self):
		self.item("reviewed")
		self.seed_release("1.1.0")
		self.publish(self.review)
		self.compose("reviewed")

		opened = self.open()

		ok, reason, manifest = self.release_on(opened["branch"])

		self.assertTrue(ok, reason)
		self.assertEqual((manifest["version"], manifest["previous"]), ("1.2.0", "1.1.0"))



	def test_first_approval_branch_starts_at_one(self):
		self.item("reviewed")
		self.publish(self.review)
		self.compose("reviewed")

		opened = self.open()

		ok, reason, manifest = self.release_on(opened["branch"])

		self.assertTrue(ok, reason)
		self.assertEqual((manifest["version"], manifest["previous"]), ("1.0.0", None))



	def test_edited_approval_is_restamped_on_settle(self):
		self.item("reviewed")
		self.seed_release("1.1.0")
		self.publish(self.review)
		self.compose("reviewed")

		opened = self.open()

		self.merge(opened, edit=("guidance/core.md", lambda text: text.replace("Check the work for reviewed first", "Verify the test result before replying")))
		self.settle()

		ok, reason, manifest = self.release_on("main")

		self.assertTrue(ok, reason)
		self.assertEqual((manifest["version"], manifest["previous"]), ("1.2.0", "1.1.0"))



	def test_waiting_items_stay_candidates(self):
		self.item("placed")

		self.item("narrow")

		self.publish(self.review)

		self.compose("placed", defer=["narrow"])

		opened = self.open()
		pending = json.loads(self.show("registry/pending-approval.json"))

		self.assertEqual((opened["added"], opened["waiting"]), (1, 1))
		self.assertEqual((pending["ids"], pending["deferred"]), (["placed"], [{"id": "narrow", "reason": "Too narrow for now"}]))

		self.merge(opened)

		result = self.settle()

		self.assertEqual((result["approved"], result["rejected"]), (["placed"], []))
		self.assertIn('status: "candidate"', self.show("registry/items/narrow.md"))
		self.assertIn("## Waiting", self.show("guidance/README.md"))



	def test_tag_proposal_approved_and_rejected(self):
		self.proposals()

		self.publish(self.review)

		opened = self.open()

		self.assertEqual((opened["added"], opened["tags_added"]), (0, 2))
		self.assertEqual(json.loads(self.show("registry/pending-approval.json"))["tags"], ["keep-tag", "drop-tag"])
		self.assertEqual(json.loads(self.show("approvals/tags/keep-tag.json", opened["branch"]))["label"], "Keep-Tag")
		self.assertEqual(self.show("prompts/tags-rejected.json"), "[]")
		self.assertEqual(runstate.ledger(self.fixture / "claude_calls.jsonl"), [])

		self.merge(opened, delete=["approvals/tags/drop-tag.json"])

		result = self.settle()

		self.assertEqual(result["approved_tags"], ["keep-tag"])
		self.assertEqual(result["rejected_tags"], ["drop-tag"])



	def test_one_open_pr_gets_commits_and_keeps_review_edits(self):
		self.item("first-item")

		self.publish(self.review)

		self.compose("first-item")

		with patch.object(subprocess, "run", wraps=subprocess.run) as commands:

			first = self.open()

			self.sync_review()

			self.item("second-item")

			self.publish(self.review)

			self.compose("first-item", "second-item")

			self.compose("second-item")

			attempts = []
			push = gitsync.push_ref

			def race(worktree, remote, ref):
				if not attempts and worktree == self.branch_worktree:
					gitsync.git(self.review, "fetch", "origin")

					gitsync.git(self.review, "checkout", "--detach", f"origin/{first['branch']}")

					core = self.review / "guidance" / "core.md"

					core.write_text(self.without("first-item")(core.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")

					gitsync.git(self.review, "commit", "-am", "Reject first item")

					gitsync.git(self.review, "push", "origin", f"HEAD:refs/heads/{first['branch']}")

					gitsync.git(self.review, "checkout", "-")

				result = push(worktree, remote, ref)

				attempts.append(result)

				return result

			with patch.object(gitsync, "push_ref", side_effect=race):
				second = self.open()

		calls = self.calls()
		pending = json.loads(self.show("registry/pending-approval.json"))
		core = self.show("guidance/core.md", first["branch"])

		self.assertEqual((attempts[0], attempts[-1]), ("rejected", "ok"))
		self.assertEqual((second["pr"], second["branch"], second["added"]), (first["pr"], first["branch"], 1))
		self.assertEqual([row["argv"][1] for row in calls], ["create", "view", "edit"])
		self.assertTrue(all(Path(row["cwd"]) == self.branch_worktree for row in calls))
		self.assertFalse(any(arg.startswith(("--force", "+HEAD")) for entry in commands.call_args_list for arg in entry.args[0]))
		self.assertEqual(pending["ids"], ["first-item", "second-item"])
		self.assertNotIn("first-item", core)
		self.assertIn("second-item", core)
		self.assertIn("second-item", calls[-1]["body"])



	def test_gh_unavailable_records_error(self):
		self.item("waiting")

		self.publish(self.review)

		self.compose("waiting")

		self.compose("waiting")

		(self.fixture / "gh_fail").touch()

		result = self.open()

		self.assertIsNone(result["pr"])
		self.assertTrue(runstate.read_json(self.directory / "state.json")["approval_error"])
		self.assertIn('status: "candidate"', self.show("registry/items/waiting.md"))
		self.assertEqual(gitsync.git(self.remote, "ls-tree", "main", "registry/pending-approval.json"), "")

		(self.fixture / "gh_fail").unlink()

		self.assertIsNotNone(self.open()["pr"])
		self.assertIsNone(runstate.read_json(self.directory / "state.json").get("approval_error"))



	def test_user_checkout_untouched(self):
		self.item("waiting")

		self.publish(self.review)

		self.compose("waiting")

		(self.root / "scratch").write_text("untracked", encoding="utf-8")

		(self.root / "prompts" / "triage.md").write_text("staged", encoding="utf-8")

		gitsync.git(self.root, "add", "prompts/triage.md")

		(self.root / "prompts" / "triage.md").write_text("unstaged", encoding="utf-8")

		def snapshot():
			return [gitsync.git(self.root, *args) for args in (("symbolic-ref", "HEAD"), ("rev-parse", "HEAD"), ("status", "--porcelain"), ("diff",), ("diff", "--cached"))]

		before = snapshot()

		self.assertEqual(self.open()["added"], 1)
		self.assertEqual(snapshot(), before)



	def test_closed_unmerged_pr_returns_items_next_week(self):
		self.item("waiting")

		self.proposals()

		self.publish(self.review)

		self.compose("waiting")

		self.compose("waiting")

		with patch.object(paths, "now", return_value="2026-11-25T00:00:00Z"):
			first = self.open()

		self.state(first["pr"], "CLOSED")

		self.settle()

		with patch.object(paths, "now", return_value="2026-12-01T00:00:00Z"):
			second = self.open()

		self.assertNotEqual(first["pr"], second["pr"])
		self.assertEqual((second["added"], second["tags_added"]), (1, 2))
		self.assertEqual(second["branch"], "af/approvals-2026-W49")
		self.assertIn('status: "candidate"', self.show("registry/items/waiting.md"))
		self.assertEqual(gitsync.git(self.remote, "ls-tree", "main", "registry/rejected.jsonl"), "")



	def test_new_branch_per_pr_and_no_force_push(self):
		self.item("waiting")

		self.publish(self.review)

		self.compose("waiting")

		self.compose("waiting")

		with patch.object(paths, "now", return_value="2026-11-25T00:00:00Z"), patch.object(subprocess, "run", wraps=subprocess.run) as commands:

			first = self.open()
			tip = gitsync.git(self.remote, "rev-parse", first["branch"])

			self.state(first["pr"], "CLOSED")

			self.settle()

			second = self.open()

		self.assertEqual(first["branch"], "af/approvals-2026-W48")
		self.assertEqual(second["branch"], "af/approvals-2026-W48-2")
		self.assertEqual(gitsync.git(self.remote, "rev-parse", first["branch"]), tip)
		self.assertFalse(any(arg.startswith(("--force", "+HEAD", "--delete")) for entry in commands.call_args_list for arg in entry.args[0]))



	def test_settle_appends_tags_and_records_rejected_tags(self):

		existing = {"id": "existing", "label": "Existing", "definition": "Run checks", "polarity": "helped", "status": "retired"}
		previous = {"version": "tags-v1", "tags": [existing]}
		keep, drop = self.proposals()

		runstate.atomic_json(self.review / tags.VOCABULARY, previous)

		self.publish(self.review)

		opened = self.open()

		self.merge(opened, delete=["approvals/tags/drop-tag.json"])

		self.settle()

		vocabulary = json.loads(self.show(tags.VOCABULARY))
		accepted = {field: keep[field] for field in tags.TAG_FIELDS}

		self.assertEqual(vocabulary, {"version": "tags-v1", "tags": [existing, {**accepted, "status": "active"}]})
		self.assertEqual(json.loads(self.show("prompts/tags-rejected.json")), [{"id": drop["id"], "label": drop["label"]}])
		self.assertEqual(json.loads(self.show("registry/tag-proposals.json")), {"inputs": "fixture", "proposals": []})



	def test_open_pr_without_new_items_changes_nothing(self):
		self.item("waiting")

		self.publish(self.review)

		self.compose("waiting")

		first = self.open()
		refs = gitsync.git(self.remote, "show-ref")

		self.assertEqual(self.settle(), {"settled": None})
		self.assertEqual(self.open(), {"pr": first["pr"], "added": 0})
		self.assertEqual(gitsync.git(self.remote, "show-ref"), refs)
		self.assertEqual([row["argv"][1] for row in self.calls()], ["create", "view", "view"])
		self.assertEqual(len(runstate.ledger(self.fixture / "claude_calls.jsonl")), 1)



	def test_guidance_and_body_contain_no_session_ids(self):

		self.item("waiting")

		self.item("practice-item", kind="practice", renders_to=["status-md"])

		self.item("skill-item", kind="skill", renders_to=["skill"])

		self.item("held-item", status="held", held_reason="Conflicting guidance")

		self.item("private-held", status="held", held_reason="See https://private.example")

		self.publish(self.review)

		self.compose("waiting", practice=["practice-item"], skill=["skill-item"])

		opened = self.open()
		call, = self.calls()
		body = call["body"]
		branch = opened["branch"]
		shown = "".join(self.show(path, branch) for path in ("guidance/core.md", "guidance/practices.md", "guidance/skills/item-checks/SKILL.md", "guidance/README.md"))

		self.assertIn("- Check the work for waiting first <!-- af: waiting | agents: codex -->", self.show("guidance/core.md", branch))
		self.assertIn("name: item-checks", shown)
		self.assertNotIn("private-session-", shown + body)
		self.assertIn("always-on rule", body)
		self.assertIn("skills item-checks", body)
		self.assertIn("held-item", body)
		self.assertNotIn("private-held", body)
		self.assertEqual(privacy.findings(body), [])



	def test_ineligible_items_stay_out(self):
		self.item("one-parent", scope="harness:codex", parents=1)

		self.item("one-project", projects=1)

		self.item("weak-only", check={"test-machine": {"verdict": "weak"}})

		self.publish(self.review)

		self.assertEqual(self.open(), {"pr": None, "added": 0})
		self.assertEqual(self.calls(), [])



	def test_privacy_flagged_review_edit_holds_item(self):
		self.item("waiting")

		self.publish(self.review)

		self.compose("waiting")

		opened = self.open()

		self.merge(opened, edit=("guidance/core.md", lambda text: text.replace("Check the work for waiting first", "Visit https://private.example first")))

		result = self.settle()

		self.sync_review()

		item = candidates.read(self.review / "registry" / "items" / "waiting.md", ingest.ITEM_FIELDS)

		self.assertEqual((result["approved"], result["held"]), ([], ["waiting"]))
		self.assertEqual((item["status"], item["held_reason"]), ("held", "edited text flagged by privacy lint"))



	def test_settlement_retries_default_branch_race(self):
		self.item("waiting")

		self.publish(self.review)

		self.compose("waiting")

		opened = self.open()

		self.merge(opened, edit=("guidance/core.md", self.without("waiting")))

		attempts = []
		push = gitsync.push_head

		def race(*args):
			if not attempts:
				self.item("concurrent-item")

				self.publish(self.review)

			result = push(*args)

			attempts.append(result)

			return result

		with patch.object(gitsync, "push_head", side_effect=race):
			result = self.settle()

		self.assertEqual(attempts, ["rejected", "ok"])
		self.assertEqual(result["rejected"], ["waiting"])
		self.assertEqual(len(self.show("registry/rejected.jsonl").splitlines()), 1)
		self.assertIn('status: "candidate"', self.show("registry/items/concurrent-item.md"))



	def test_recovers_pr_after_pending_push_failures(self):
		self.item("waiting")

		self.publish(self.review)

		self.compose("waiting")

		with patch.object(gitsync, "push_head", return_value="rejected") as push:
			with self.assertRaisesRegex(RuntimeError, "Could not publish pending approval PR"):
				self.open()

		self.assertEqual(push.call_count, 3)
		self.assertEqual(gitsync.git(self.remote, "ls-tree", "main", "registry/pending-approval.json"), "")

		result = self.open()

		self.assertEqual(result["pr"], 1)
		self.assertEqual(json.loads(self.show("registry/pending-approval.json"))["pr"], 1)
		self.assertEqual([row["argv"][1] for row in self.calls()], ["create"])



	def test_custom_remote_default_branch(self):
		self.item("waiting")

		self.publish(self.review)

		self.compose("waiting")

		gitsync.git(self.review, "push", "origin", "HEAD:trunk")

		gitsync.git(self.remote, "symbolic-ref", "HEAD", "refs/heads/trunk")

		result = self.open()
		create, = self.calls()
		args = create["argv"]

		self.assertEqual(args[args.index("--base") + 1], "trunk")
		self.assertEqual(json.loads(self.show("registry/pending-approval.json", "trunk"))["pr"], result["pr"])
		self.assertEqual(gitsync.git(self.remote, "ls-tree", "main", "registry/pending-approval.json"), "")



class ExtractTests(ExtractCase):
	def test_call_passes_model_and_tools(self):
		claude.call(self.config, "Check a candidate", {"type": "object"}, "Candidate", model="opus", effort="medium", tools="Read,Grep,Glob")

		argv = runstate.ledger(self.fixture / "claude_calls.jsonl")[-1]["argv"]

		self.assertEqual(argv[argv.index("--model") + 1], "opus")
		self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")
		self.assertEqual(argv[argv.index("--effort") + 1], "medium")



	def test_extract_calls_use_extract_timeout(self):

		self.config["triage"]["timeout_s"] = 180
		self.config["extract"]["timeout_s"] = 900

		with patch.object(claude.subprocess, "run", side_effect=subprocess.TimeoutExpired("claude", 1)) as run:
			for model in (None, "sonnet"):
				with self.assertRaises(claude.CallFailed):
					claude.call(self.config, "Prompt", None, "Input", model=model)

		self.assertEqual([entry.kwargs["timeout"] for entry in run.call_args_list], [180, 900])



	def test_codex_run_parses_output(self):

		prompt = "Check this candidate."
		schema = {"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"], "additionalProperties": False}
		result = codex.run(self.config, prompt, schema, self.root)
		call = runstate.ledger(self.fixture / "codex_calls.jsonl")[-1]
		argv = call["argv"]

		self.assertEqual(result["output"], {"verdict": "supported"})
		self.assertEqual(result["tokens"], 1234)
		self.assertIsInstance(result["duration_ms"], int)
		self.assertGreaterEqual(result["duration_ms"], 0)
		self.assertEqual(call["prompt"], prompt)
		self.assertEqual(call["schema"], schema)
		self.assertEqual(argv[:11], ["exec", "--ephemeral", "--skip-git-repo-check", "-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium", "-s", "read-only", "-C", str(self.root)])
		self.assertEqual(argv[-1], "-")



	def test_codex_run_failure_raises(self):
		(self.fixture / "codex_fail").touch()

		with self.assertRaises(codex.CallFailed):
			codex.run(self.config, "Check this candidate.", {"type": "object"}, self.root)



	def test_codex_usage_limit_raises_limit_reached(self):
		(self.fixture / "codex_limit").touch()

		with self.assertRaises(claude.LimitReached) as caught:
			codex.run(self.config, "Check this candidate.", {"type": "object"}, self.root)

		self.assertIsInstance(caught.exception, codex.LimitReached)
		self.assertEqual(caught.exception.resets_at, "8:16 PM")



	def test_month_spend_sums_both_files(self):

		today = date.fromisoformat(paths.now()[:10])
		last_month = today.replace(day=1) - timedelta(days=1)

		runstate.append(self.directory / "triage-calls.jsonl", {"ts": today.isoformat() + "T00:00:00Z", "cost_usd": 0.5})

		runstate.append(self.directory / "extract-calls.jsonl", {"ts": today.isoformat() + "T00:00:00Z", "cost_usd": 0.25})

		runstate.append(self.directory / "extract-calls.jsonl", {"ts": last_month.isoformat() + "T00:00:00Z", "cost_usd": 9.0})

		with patch.object(paths, "now", return_value=today.isoformat() + "T00:00:00Z"):
			self.assertEqual(spend.month_usd(self.directory), 0.75)

		self.assertEqual(spend.month_usd(self.directory, last_month.isoformat()[:7]), 9.0)



	def test_cap_reached(self):

		stamp = paths.now()
		self.config["extract"]["monthly_cap_usd"] = 0.5

		runstate.append(self.directory / "triage-calls.jsonl", {"ts": stamp, "cost_usd": 0.75})

		with patch.object(paths, "now", return_value=stamp), self.assertRaises(spend.CapReached):
			spend.check_cap(self.config, self.directory)



	def test_no_cap_by_default(self):

		stamp = paths.now()

		self.assertEqual(config.load(SOURCE)["extract"]["monthly_cap_usd"], 0)

		self.config["extract"]["monthly_cap_usd"] = 0

		runstate.append(self.directory / "triage-calls.jsonl", {"ts": stamp, "cost_usd": 500.0})

		with patch.object(paths, "now", return_value=stamp):
			self.assertIsNone(spend.check_cap(self.config, self.directory))



class PrivacyTests(unittest.TestCase):
	def test_privacy_flags_paths_urls_code(self):

		self.assertEqual(privacy.findings(r"see C:\x\y.ts"), ["path"])
		self.assertEqual(privacy.findings(r"see x\y\z"), ["path"])
		self.assertEqual(privacy.findings("see /x/y"), ["path"])
		self.assertEqual(privacy.findings("see ~/.config"), ["path"])
		self.assertEqual(privacy.findings("see ./build"), ["path"])
		self.assertEqual(privacy.findings("see x/y.ts"), ["path"])
		self.assertEqual(privacy.findings("See sample.txt."), ["path"])
		self.assertEqual(privacy.findings("https://a.b"), ["url"])
		self.assertEqual(privacy.findings("https://a.b/sample.txt"), ["url"])
		self.assertEqual(privacy.findings("```\nprint(value)\n```"), ["code"])
		self.assertEqual(privacy.findings("x = 1;  \nMore text"), ["code"])
		self.assertEqual(privacy.findings("function f() {"), ["code"])
		self.assertEqual(privacy.findings("Contact test@example.invalid"), ["email"])
		self.assertEqual(privacy.findings("sample.txt https://a.b test@example.invalid\nx = 1;"), ["path", "url", "code", "email"])



	def test_privacy_allows_ordinary_prose(self):

		for prose in ("Run the tests before saying done", "Ask for a plan first, then edit", "e.g. use a read-only sandbox", "Report pass/fail and/or the read/write state", "Run /review before merging"):
			with self.subTest(prose=prose):
				self.assertEqual(privacy.findings(prose), [])



class StageTests(ExtractCase):
	def test_run_items_resumes(self):

		journal = self.directory / "extract-calls.jsonl"
		items = [("first", 1), ("second", 2)]
		metrics = {"model": "haiku", "input_tokens": 2, "output_tokens": 5, "cost_usd": 0.1, "duration_ms": 10}
		work = Mock(side_effect=[{**metrics, "output": "local only"}, claude.CallFailed("private error"), metrics])

		runstate.append(journal, {"stage": "check", "item": list(items[1]), "outcome": "ok"})

		first = stage.run_items(self.config, self.root, "tag", items, work, tuple)
		second = stage.run_items(self.config, self.root, "tag", items, work, tuple)
		rows = runstate.ledger(journal)[1:]

		self.assertEqual(first, {"done": 1, "failed": 1, "skipped": 0, "stopped": None})
		self.assertEqual(second, {"done": 1, "failed": 0, "skipped": 1, "stopped": None})
		self.assertEqual(work.call_args_list, [call(items[0]), call(items[1]), call(items[1])])
		self.assertEqual([row["outcome"] for row in rows], ["ok", "failed:CallFailed", "ok"])
		self.assertEqual(rows[0], {"ts": rows[0]["ts"], "run_id": rows[0]["run_id"], "stage": "tag", "item": list(items[0]), "outcome": "ok", **metrics})
		self.assertNotIn("private error", journal.read_text(encoding="utf-8"))



	def test_run_items_stops_on_cap(self):

		work = Mock(return_value={"cost_usd": 0.5})

		self.config["extract"]["monthly_cap_usd"] = 0.5

		with patch.object(spend, "check_cap", side_effect=spend.CapReached) as check:
			stopped = stage.run_items(self.config, self.root, "tag", ["first"], work, str)

		check.assert_called_once_with(self.config, self.directory)
		work.assert_not_called()
		self.assertEqual(stopped, {"done": 0, "failed": 0, "skipped": 0, "stopped": "cap"})

		result = stage.run_items(self.config, self.root, "tag", ["first", "second"], work, str)

		work.assert_called_once_with("first")
		self.assertEqual(result, {"done": 1, "failed": 0, "skipped": 0, "stopped": "cap"})



	def test_run_items_uses_callers_lock(self):

		state_path = self.directory / "state.json"
		lock_path = self.local / "lock"

		def work(item):

			state = runstate.read_json(state_path)

			self.assertEqual((state["stage"], state["current"]), ("tag", item))
			self.assertEqual(runstate.read_json(lock_path)["run_id"], "weekly")

			return {}

		with runstate.Lock(self.directory, "weekly"):
			with self.assertRaises(runstate.Locked):
				stage.run_items(self.config, self.root, "tag", ["first"], work, str)

			result = stage.run_items(self.config, self.root, "tag", ["first"], work, str, lock=False)

			self.assertTrue(lock_path.exists())

		self.assertEqual(result["done"], 1)
		self.assertIsNone(runstate.read_json(state_path)["current"])



	def test_run_items_stops_on_plan_limit(self):

		stamp = paths.now()
		work = Mock(side_effect=claude.LimitReached(1795569600))

		with patch.object(paths, "now", return_value=stamp):
			result = stage.run_items(self.config, self.root, "tag", ["first", "second"], work, str)

		rows = runstate.ledger(self.directory / f"log-{stamp[:7]}.jsonl")

		work.assert_called_once_with("first")
		self.assertEqual(result, {"done": 0, "failed": 0, "skipped": 0, "stopped": "limit"})
		self.assertTrue(any(row["item"] == "first" and "1795569600" in row["outcome"] for row in rows))
		self.assertFalse((self.local / "lock").exists())



	def test_run_items_aborts_after_three_consecutive_failures(self):

		work = Mock(side_effect=[claude.CallFailed, codex.CallFailed, {}, claude.CallFailed, codex.CallFailed, claude.CallFailed, {}])

		with self.assertRaisesRegex(RuntimeError, "3 consecutive failed calls"):
			stage.run_items(self.config, self.root, "tag", range(7), work, int)

		self.assertEqual(work.call_args_list, [call(item) for item in range(6)])
		self.assertFalse((self.local / "lock").exists())



class TagTests(ExtractCase):
	def setUp(self):
		super().setUp()

		self.vocabulary = self.root / "prompts" / "tags.json"
		self.friction_tag = self.tag("skips-tests", "friction")
		self.helped_tag = self.tag("plans-first", "helped")



	def tag(self, tag_id, polarity, **fields):
		return {"id": tag_id, "label": tag_id.replace("-", " "), "definition": "One recurring behavior", "polarity": polarity, "status": "active", **fields}



	def save_vocabulary(self, *entries, version="tags-v1"):
		runstate.atomic_json(self.vocabulary, {"version": version, "tags": list(entries)})



	def facet(self, session_id, friction=(), helped=(), provider="codex", version=1):

		entry = {"provider": provider, "session_id": session_id, "version": version}

		runstate.append(self.directory / "ledger.jsonl", entry)

		runstate.atomic_json(triage.facet_path(entry), {"provider": provider, "session_id": session_id, "ledger_version": version, "friction": list(friction), "helped": list(helped)})



	def queue(self, *outputs):
		for output in outputs:
			runstate.append(self.fixture / "claude_outputs.jsonl", output)



	def calls(self):
		return runstate.ledger(self.fixture / "claude_calls.jsonl")



	def tagged(self, session_id, provider="codex"):
		return runstate.read_json(self.local / "tags" / provider / f"{session_id}.json")



	def test_load_rejects_invalid_json(self):
		self.vocabulary.write_text("{", encoding="utf-8")

		with self.assertRaisesRegex(RuntimeError, r"^prompts/tags[.]json is invalid:") as caught:
			tags.load(self.root)

		with self.assertRaisesRegex(RuntimeError, r"^prompts/tags[.]json is invalid:"):
			tags.assign(self.config, self.root)

		with patch.object(doctor, "command", return_value=(False, "")):
			checks = doctor.check(self.config, self.root)

		self.assertIn(("fail", str(caught.exception)), [(row["status"], row["detail"]) for row in checks])
		self.assertEqual(self.calls(), [])



	def test_append_only_blocks_rename_and_removal(self):
		old = {"tags": [self.friction_tag]}

		for changed in ([], [{**self.friction_tag, "label": "Changed"}], [{**self.friction_tag, "definition": "Changed"}]):
			with self.subTest(changed=changed), self.assertRaisesRegex(RuntimeError, "prompts/tags.json"):
				tags.check_append_only(old, {"tags": changed})

		tags.check_append_only(old, {"tags": [{**self.friction_tag, "status": "retired"}, self.helped_tag]})

		self.save_vocabulary(self.helped_tag)

		with patch.object(gitsync, "git", return_value=json.dumps({"version": "tags-v1", **old})), self.assertRaisesRegex(RuntimeError, "prompts/tags.json"):
			tags.assign(self.config, self.root)

		self.assertEqual(self.calls(), [])



	def test_assign_batches_and_resumes(self):
		self.save_vocabulary(self.friction_tag)

		for index in reversed(range(85)):
			self.facet(f"test-{index:02}", [f"Synthetic phrase {index}"])

		outputs = [{"facets": [{"n": n, "friction": ["skips-tests"], "helped": []} for n in range(1, size + 1)]} for size in (40, 40, 5)]

		self.queue(*(outputs * 2))

		tags.assign(self.config, self.root)

		tags.assign(self.config, self.root)

		calls = self.calls()
		rows = runstate.ledger(self.directory / "extract-calls.jsonl")
		batch_members = "\n".join(f"codex/test-{index:02}@1" for index in range(40))

		self.assertEqual([len(json.loads(call["stdin"])["facets"]) for call in calls], [40, 40, 5])
		self.assertEqual(json.loads(calls[0]["stdin"])["facets"][0]["friction"], [[1, "Synthetic phrase 0"]])
		self.assertEqual(rows[0]["item"], "batch-" + hashlib.sha256(batch_members.encode()).hexdigest()[:16])
		self.assertEqual(rows[0]["model"], "haiku")
		self.assertEqual(rows[0]["input_tokens"], 1002 + calls[0]["stdin_len"] // 4)
		self.assertEqual((rows[0]["output_tokens"], rows[0]["duration_ms"]), (50, 900))
		self.assertGreater(rows[0]["cost_usd"], 0)

		self.save_vocabulary(self.friction_tag, version="tags-v2")

		tags.assign(self.config, self.root)

		self.assertEqual(len(self.calls()), 6)
		self.assertEqual(self.tagged("test-84"), {"ledger_version": 1, "tags_version": "tags-v2", "friction": [[0, "skips-tests"]], "helped": []})



	def test_assign_never_writes_phrases_to_repo(self):
		phrase = "SYNTHETIC PRIVATE SOURCE MARKER"

		self.save_vocabulary(self.friction_tag)

		self.facet("private-session", [phrase])

		self.queue({"facets": [{"n": 1, "friction": ["skips-tests"], "helped": []}]})

		tags.assign(self.config, self.root)

		self.assertIn(phrase, self.calls()[0]["stdin"])
		self.assertEqual(self.tagged("private-session")["friction"], [[0, "skips-tests"]])

		for path in self.root.rglob("*"):
			if path.is_file():
				self.assertNotIn(phrase.encode(), path.read_bytes(), str(path))



	def test_retag_other_only_sends_other_phrases(self):
		self.save_vocabulary(self.friction_tag, self.helped_tag)

		self.facet("retag", ["Already classified", "Needs a new label", "Still unmatched"], ["Helped and unmatched"])

		self.queue({"facets": [{"n": 1, "friction": ["skips-tests", "other", "other"], "helped": ["other"]}]}, {"facets": [{"n": 1, "friction": ["checks-status", "other"], "helped": []}]}, {"facets": [{"n": 1, "friction": ["checks-results"], "helped": []}]})

		tags.assign(self.config, self.root)

		new_tag = self.tag("checks-status", "friction")
		later_tag = self.tag("checks-results", "friction")

		self.save_vocabulary(self.friction_tag, self.helped_tag, new_tag)

		tags.assign(self.config, self.root)

		self.assertEqual(len(self.calls()), 1)

		tags.retag_other(self.config, self.root, ["checks-status"])

		payload = json.loads(self.calls()[1]["stdin"])

		self.assertEqual([tag["id"] for tag in payload["tags"]], ["checks-status"])
		self.assertEqual(payload["facets"], [{"n": 1, "friction": [[1, "Needs a new label"], [2, "Still unmatched"]], "helped": []}])
		self.assertEqual(self.tagged("retag")["friction"], [[0, "skips-tests"], [1, "checks-status"], [2, "other"]])
		self.assertEqual(self.tagged("retag")["helped"], [[0, "other"]])

		self.save_vocabulary(self.friction_tag, self.helped_tag, new_tag, later_tag)

		tags.retag_other(self.config, self.root, ["checks-results"])

		self.assertEqual(self.tagged("retag")["friction"][-1], [2, "checks-results"])



	def test_build_vocabulary_drops_private_and_invalid_tags(self):
		self.facet("z", ["Excluded by the sample limit"])

		self.facet("a", ["  FIRST  ", "first", "Second"], ["Helped"])

		self.queue({"tags": [{**self.friction_tag, "status": "retired"}, self.friction_tag, self.tag("other", "helped"), self.tag("bad_id", "helped"), self.tag("x" * 49, "helped"), self.tag("wrong", "unknown"), self.tag("hide-path", "friction", label="See example.txt"), self.tag("hide-url", "friction", definition="See https://example.invalid"), self.helped_tag]})

		tags.build_vocabulary(self.config, self.root, sample_size=1)

		call_row, = self.calls()
		argv = call_row["argv"]

		self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
		self.assertEqual(json.loads(call_row["stdin"])["phrases"], [{"n": 1, "polarity": "friction", "text": "first"}, {"n": 2, "polarity": "friction", "text": "second"}, {"n": 3, "polarity": "helped", "text": "helped"}])
		self.assertEqual(tags.load(self.root), {"version": "tags-v1", "tags": [self.friction_tag, self.helped_tag]})



	def test_build_vocabulary_sample_spans_providers(self):
		self.facet("a", ["c1", "c2", "c3", "c4"], provider="codex")

		self.facet("b", ["v1", "v2", "v3", "v4"], provider="copilot-vscode")

		self.queue({"tags": [self.friction_tag]})

		with patch.object(tags, "PHRASE_CAP", 4):
			tags.build_vocabulary(self.config, self.root)

		call_row, = self.calls()
		texts = [phrase["text"] for phrase in json.loads(call_row["stdin"])["phrases"]]

		self.assertEqual(len(texts), 4)
		self.assertTrue(any(text.startswith("c") for text in texts))
		self.assertTrue(any(text.startswith("v") for text in texts))



	def test_build_vocabulary_skips_when_tags_exist(self):
		self.save_vocabulary(self.friction_tag)

		self.assertEqual(tags.build_vocabulary(self.config, self.root), {"skipped": "exists"})
		self.assertEqual(self.calls(), [])



	def test_propose_requires_three_sessions_and_skips_rejected(self):
		self.save_vocabulary(self.friction_tag)

		runstate.atomic_json(self.root / "prompts" / "tags-rejected.json", [{"id": "rejected-tag", "label": "Rejected tag"}])

		for session_id in ("p-a", "p-b", "p-c"):

			phrases = [f"SYNTHETIC SOURCE PHRASE {n}" for n in range(4)]

			self.facet(session_id, phrases)

		self.queue({"facets": [{"n": n, "friction": ["other"] * 4, "helped": []} for n in range(1, 4)]}, {"proposals": [self.tag("good-tag", "friction", members=[1, 5, 9, 9, 100]), self.tag("too-few", "friction", members=[1, 2, 3, 4, 5]), self.tag("rejected-tag", "friction", members=[1, 5, 9]), self.tag("skips-tests", "friction", members=[1, 5, 9]), self.tag("unsafe", "friction", definition="See example.txt", members=[1, 5, 9])]})

		output_path = self.directory / "tag-proposals.json"

		self.assertEqual(tags.propose(self.config, self.root), {"proposed": 0})
		self.assertFalse(output_path.exists())

		tags.assign(self.config, self.root)

		with patch.object(paths, "now", return_value="2025-12-29T00:00:00+00:00"):
			tags.propose(self.config, self.root)

			tags.propose(self.config, self.root)

		self.assertEqual(len(self.calls()), 2)
		self.assertEqual(runstate.read_json(output_path), {"week": "2026-W01", "proposals": [{"id": "good-tag", "label": "good tag", "definition": "One recurring behavior", "polarity": "friction", "sessions": 3}]})
		self.assertNotIn("SYNTHETIC SOURCE PHRASE", output_path.read_text(encoding="utf-8"))



	def test_polarity_mismatch_becomes_other(self):
		self.save_vocabulary(self.friction_tag, self.helped_tag, self.tag("retired", "friction", status="retired"))

		self.facet("mismatch", ["Polarity mismatch", "Retired", "Unknown"], ["Another mismatch"])

		self.queue({"facets": [{"n": 1, "friction": ["plans-first", "retired", "unknown"], "helped": ["skips-tests"]}]})

		tags.assign(self.config, self.root)

		self.assertEqual(self.tagged("mismatch")["friction"], [[0, "other"], [1, "other"], [2, "other"]])
		self.assertEqual(self.tagged("mismatch")["helped"], [[0, "other"]])
		self.assertNotIn("retired", [tag["id"] for tag in json.loads(self.calls()[0]["stdin"])["tags"]])



	def test_empty_facet_needs_no_call(self):
		self.save_vocabulary()

		self.facet("empty")

		tags.assign(self.config, self.root)

		self.assertEqual(self.calls(), [])
		self.assertEqual(self.tagged("empty"), {"ledger_version": 1, "tags_version": "tags-v1", "friction": [], "helped": []})



	def test_assign_retries_missing_and_short_facets(self):
		self.save_vocabulary(self.friction_tag)

		self.facet("a", ["One"])

		self.facet("b", ["Two"])

		self.facet("c", ["Three"])

		self.queue({"facets": [{"n": 1, "friction": ["skips-tests"], "helped": []}, {"n": 2, "friction": [], "helped": []}]}, {"facets": [{"n": 1, "friction": ["other"], "helped": []}, {"n": 2, "friction": ["other"], "helped": []}]})

		tags.assign(self.config, self.root)

		self.assertEqual(self.tagged("a")["friction"], [[0, "skips-tests"]])
		self.assertEqual(self.tagged("b"), {})
		self.assertEqual(self.tagged("c"), {})

		tags.assign(self.config, self.root)

		self.assertEqual(self.tagged("b")["friction"], [[0, "other"]])
		self.assertEqual(self.tagged("c")["friction"], [[0, "other"]])
		self.assertEqual(len(json.loads(self.calls()[1]["stdin"])["facets"]), 2)



class CountTests(ExtractCase):
	def setUp(self):

		super().setUp()

		self.project = "p-0123456789"
		self.stamp = "2026-11-25T12:00:00Z"
		vocabulary = {"version": "tags-v2", "tags": [
			{"id": "skips-tests", "label": "Skips tests", "definition": "Synthetic definition", "polarity": "friction", "status": "active"},
			{"id": "plans-first", "label": "Plans first", "definition": "Synthetic definition", "polarity": "helped", "status": "active"},
			{"id": "old-tag", "label": "Old tag", "definition": "Synthetic definition", "polarity": "friction", "status": "retired"},
		]}

		runstate.atomic_json(self.root / tags.VOCABULARY, vocabulary)



	def session(self, session_id, friction=(), helped=(), *, corrections=0, **fields):

		entry = {"provider": "codex", "session_id": session_id, "version": 1, "project_label": self.project, "started": self.stamp, "is_helper": False, "parent_session_id": None, **fields}
		facet = {"provider": entry["provider"], "session_id": session_id, "ledger_version": entry["version"], "friction": ["PRIVATE FRICTION"] * len(friction), "helped": ["PRIVATE HELPED"] * len(helped), "summary": "PRIVATE SUMMARY", "user_corrections": corrections}
		saved = {"ledger_version": entry["version"], "tags_version": "tags-v2", "friction": list(enumerate(friction)), "helped": list(enumerate(helped))}

		runstate.append(self.directory / "ledger.jsonl", entry)

		runstate.atomic_json(triage.facet_path(entry), facet)

		runstate.atomic_json(self.tag_path(entry), saved)

		return entry



	def tag_path(self, entry):
		return self.local / "tags" / entry["provider"] / f"{entry['session_id']}.json"



	def test_helpers_same_project_day_count_once(self):
		for index in reversed(range(5)):
			self.session(f"s-{index}", ("skips-tests", "skips-tests"), is_helper=True, started=f"2026-11-25T0{index}:00:00Z")

		with runstate.Lock(self.directory, "weekly"):
			with self.assertRaises(runstate.Locked):
				count.tally(self.config, self.root)

			counts = count.tally(self.config, self.root, lock=False)

			self.assertEqual(runstate.read_json(self.local / "lock")["run_id"], "weekly")

		self.assertEqual(counts["tags"]["skips-tests"], {"polarity": "friction", "status": "active", "sessions": [f"s-{index}" for index in range(5)], "parents": [f"helper:{self.project}:2026-11-25"], "projects": [self.project], "corrected": [], "providers": {"codex": 5}})
		self.assertEqual(counts["phrases"], {"tagged": 10, "other": 0})
		self.assertEqual(count.parent_key({"session_id": "s", "is_helper": True}), "helper:unknown:unknown")
		self.assertEqual(count.parent_key({"session_id": "s", "is_helper": False, "parent_session_id": "explicit"}), "explicit")
		self.assertEqual(count.parent_key({"session_id": "s", "is_helper": True, "started": self.stamp}), "helper:unknown:2026-11-25")
		self.assertEqual(count.parent_key({"session_id": "s", "is_helper": True, "project_label": self.project}), f"helper:{self.project}:unknown")
		self.assertEqual(count.parent_key({"session_id": "s"}), "s")



	def test_draft_bar_friction(self):
		self.session("uncorrected", ("skips-tests",))

		self.assertEqual(count.drafting_due(count.tally(self.config, self.root), {}), [])

		self.session("uncorrected", ("skips-tests", "old-tag"), version=2, corrections=1)

		counts = count.tally(self.config, self.root)

		self.assertEqual(counts["tags"]["skips-tests"]["corrected"], ["uncorrected"])
		self.assertEqual(counts["tags"]["old-tag"]["status"], "retired")
		self.assertEqual(count.drafting_due(counts, {}), ["skips-tests"])



	def test_draft_bar_helped_ignores_corrections(self):
		self.session("s-1", helped=("plans-first",), corrections=1)

		self.assertEqual(count.drafting_due(count.tally(self.config, self.root), {}), [])

		self.session("s-2", helped=("plans-first",), provider="claude")

		counts = count.tally(self.config, self.root)

		self.assertEqual(counts["tags"]["plans-first"]["providers"], {"claude": 1, "codex": 1})
		self.assertEqual(count.drafting_due(counts, {}), ["plans-first"])



	def test_unchanged_parents_not_redrafted(self):
		self.session("s-1", ("skips-tests",), ("plans-first",), parent_session_id="p-1")

		self.session("s-2", ("skips-tests",), ("plans-first",), parent_session_id="p-2")

		counts = count.tally(self.config, self.root)
		previous = {"drafted": {"skips-tests": ["p-1", "p-2"]}}

		self.assertEqual(count.drafting_due(counts, {}), ["plans-first", "skips-tests"])
		self.assertEqual(count.drafting_due(counts, previous), ["plans-first"])

		previous["drafted"]["skips-tests"] = ["p-1", "former-parent"]

		self.assertEqual(count.drafting_due(counts, previous), ["plans-first", "skips-tests"])



	def evidence(self, parents=8, projects=8, corrected=8, **changes):

		value = {
			"parents": [f"p-{index}" for index in range(parents)],
			"projects": [f"r-{index}" for index in range(projects)],
			"corrected": [f"c-{index}" for index in range(corrected)],
		}

		value.update(changes)

		return value



	def test_small_change_keeps_last_draft(self):

		drafted = self.evidence()

		self.assertIsNone(count.redraft_reason(self.evidence(parents=9, corrected=7), drafted))
		self.assertEqual(count.redraft_reason(self.evidence(parents=9, corrected=7), drafted, 0), "parents")



	def test_material_change_redrafts(self):

		drafted = self.evidence()

		self.assertEqual(count.redraft_reason(self.evidence(), None), "new")
		self.assertEqual(count.redraft_reason(self.evidence(parents=10), drafted), "parents")
		self.assertEqual(count.redraft_reason(self.evidence(parents=6), drafted), "parents")
		self.assertEqual(count.redraft_reason(self.evidence(projects=10), drafted), "projects")
		self.assertEqual(count.redraft_reason(self.evidence(corrected=10), drafted), "corrected")



	def test_first_correction_always_redrafts(self):

		drafted = self.evidence(parents=20, corrected=0)

		self.assertIsNone(count.redraft_reason(self.evidence(parents=20, corrected=0), drafted))
		self.assertEqual(count.redraft_reason(self.evidence(parents=20, corrected=1), drafted), "first-correction")



	def test_legacy_state_compares_parents_with_threshold(self):

		legacy = [f"p-{index}" for index in range(8)]

		self.assertIsNone(count.redraft_reason(self.evidence(parents=9, corrected=20), legacy))
		self.assertEqual(count.redraft_reason(self.evidence(parents=10), legacy), "parents")

		state = {"drafted": {"same": list(legacy), "moved": list(legacy), "gone": list(legacy), "new": self.evidence()}}
		counts = {"tags": {"same": self.evidence(), "moved": self.evidence(parents=9), "new": self.evidence()}}

		self.assertEqual(count.upgrade_extract_state(state, counts), 1)
		self.assertEqual(state["drafted"]["same"], count.snapshot(self.evidence()))
		self.assertEqual(state["drafted"]["moved"], legacy)
		self.assertEqual(state["drafted"]["gone"], legacy)



	def test_extract_skips_tag_below_change_threshold(self):

		for index in range(8):
			self.session(f"s-{index}", ("skips-tests",), parent_session_id=f"p-{index}")

		counts = count.tally(self.config, self.root)
		state = {"drafted": {"skips-tests": count.snapshot(counts["tags"]["skips-tests"])}}

		self.session("s-8", ("skips-tests",), parent_session_id="p-8")

		counts = count.tally(self.config, self.root)

		self.assertEqual(count.drafting_due(counts, state), [])
		self.assertEqual(count.drafting_due(counts, state, 0), ["skips-tests"])



	def test_approval_bar_global_needs_two_projects(self):

		evidence = {"machine-a": {"parents": ["s-1", "s-2", "s-3"], "projects": [self.project]}}

		self.assertFalse(count.meets_approval(evidence, "global"))
		self.assertTrue(count.meets_approval(evidence, f"project:{self.project}"))



	def test_tag_counts_contain_no_text(self):
		self.session("s-1", ("skips-tests",), ("plans-first",), corrections=1)

		self.config["projects"]["allow"] = ["private-project"]
		self.config["extract"]["monthly_cap_usd"] = 0
		project_label = export.project_label("/example/private-project", self.config)

		self.session("s-2", ("old-tag",), is_helper=True, project_label=project_label)

		with patch.object(paths, "now", return_value=self.stamp):
			counts = count.tally(self.config, self.root)

		output = self.directory / "tag-counts.json"
		project_hash = "p-" + hashlib.sha256((self.config["projects"]["salt"] + "private-project").encode()).hexdigest()[:10]
		expected = {"updated": self.stamp, "machine": self.machine, "tags_version": "tags-v2", "phrases": {"tagged": 3, "other": 0}, "tags": {}}
		state = runstate.read_json(self.directory / "state.json")
		log = runstate.ledger(self.directory / f"log-{self.stamp[:7]}.jsonl")

		for tag_id, polarity in (("skips-tests", "friction"), ("plans-first", "helped")):
			expected["tags"][tag_id] = {"polarity": polarity, "status": "active", "sessions": ["s-1"], "parents": ["s-1"], "projects": [self.project], "corrected": ["s-1"], "providers": {"codex": 1}}

		expected["tags"]["old-tag"] = {"polarity": "friction", "status": "retired", "sessions": ["s-2"], "parents": [f"helper:{project_hash}:2026-11-25"], "projects": [project_hash], "corrected": [], "providers": {"codex": 1}}

		self.assertEqual(counts, expected)
		self.assertEqual(runstate.read_json(output), expected)
		self.assertEqual((state["stage"], state["current"], state["last_success"]["count"]), ("count", None, self.stamp))
		self.assertEqual((log[-1]["stage"], log[-1]["outcome"]), ("count", "complete: 3 tags"))
		self.assertNotIn("PRIVATE", output.read_text(encoding="utf-8"))
		self.assertNotIn("private-project", output.read_text(encoding="utf-8"))
		self.assertFalse((self.fixture / "claude_calls.jsonl").exists())
		self.assertFalse((self.fixture / "codex_calls.jsonl").exists())



	def test_tally_skips_stale_tag_files(self):

		old_tags = self.session("old-tags", ("skips-tests",))
		old_ledger = self.session("old-ledger", ("skips-tests",))
		old_facet = self.session("old-facet", ("skips-tests",))
		missing_facet = self.session("missing-facet", ("skips-tests",))
		missing_tags = self.session("missing-tags", ("skips-tests",))

		runstate.atomic_json(self.tag_path(old_tags), {**runstate.read_json(self.tag_path(old_tags)), "tags_version": "tags-v1"})

		runstate.append(self.directory / "ledger.jsonl", {**old_ledger, "version": 2})

		runstate.atomic_json(triage.facet_path(old_ledger), {**runstate.read_json(triage.facet_path(old_ledger)), "ledger_version": 2})

		runstate.append(self.directory / "ledger.jsonl", {**old_facet, "version": 2})

		runstate.atomic_json(self.tag_path(old_facet), {**runstate.read_json(self.tag_path(old_facet)), "ledger_version": 2})

		triage.facet_path(missing_facet).unlink()

		self.tag_path(missing_tags).unlink()

		self.session("current", ("skips-tests",), version=2)

		counts = count.tally(self.config, self.root)

		self.assertEqual(counts["tags"]["skips-tests"]["sessions"], ["current"])
		self.assertEqual(counts["phrases"], {"tagged": 1, "other": 0})



	def test_tally_counts_other_share(self):
		self.session("s-1", ("skips-tests", "other", "skips-tests"), ("other", "plans-first"))

		self.session("s-2", ("other",))

		counts = count.tally(self.config, self.root)

		self.assertEqual(counts["phrases"], {"tagged": 3, "other": 3})
		self.assertEqual(set(counts["tags"]), {"skips-tests", "plans-first"})
		self.assertEqual(counts["tags"]["skips-tests"]["sessions"], ["s-1"])



	def test_meets_approval_sums_machines_and_unions_projects(self):

		evidence = {"machine-a": {"parents": ["helper:p1:2026-11-25"] * 2, "projects": ["p1"] * 2}}

		self.assertFalse(count.meets_approval(evidence, "project:p1"))

		evidence["machine-b"] = {"parents": ["helper:p1:2026-11-25"], "projects": ["p1"]}

		self.assertTrue(count.meets_approval(evidence, "project:p1"))
		self.assertFalse(count.meets_approval(evidence, "global"))

		evidence["machine-b"]["projects"].append("p2")

		self.assertTrue(count.meets_approval(evidence, "global"))



	def test_extract_state_roundtrip(self):

		state = {"drafted": {"skips-tests": ["s-1", "s-2"]}}
		output = self.local / "extract-state.json"

		self.assertEqual(count.load_extract_state(), {})

		count.save_extract_state(state)

		self.assertEqual(runstate.read_json(output), state)
		self.assertEqual(count.load_extract_state(), state)

		count.save_extract_state({})

		self.assertEqual(count.load_extract_state(), {})



class InventoryTests(ExtractCase):
	def setUp(self):
		super().setUp()

		self.config["extract"]["inventory_roots"] = {"home": self.local, "projects": []}
		self.output = self.directory / "inventory.jsonl"



	def write(self, relative, text):

		path = self.local / relative

		path.parent.mkdir(parents=True, exist_ok=True)

		path.write_text(text, encoding="utf-8", newline="\n")

		return path



	def queue(self, *entries):
		runstate.append(self.fixture / "claude_outputs.jsonl", {"entries": [{"n": n, "capability": capability, "trigger": trigger} for n, capability, trigger in entries]})



	def calls(self):
		return runstate.ledger(self.fixture / "claude_calls.jsonl")



	def install_plugins(self):

		plugins = {"checked@market": True, "unchecked@market": False, "truthy@market": 1}
		installed = {name: [{"installPath": str(self.local / "plugins" / name)}] for name in plugins}

		runstate.atomic_json(self.local / ".claude/settings.json", {"enabledPlugins": plugins})

		runstate.atomic_json(self.local / ".claude/plugins/installed_plugins.json", {"plugins": installed})



	def test_splits_claude_md_by_heading(self):
		self.write(".claude/CLAUDE.md", "Preamble\n# Title\n## Run Tests! ##\nRule one\n### C:\\private\\folder\nRule two\n#### Detail\nRule detail\n")

		entries = inventory.sources(self.config)
		by_source = {row["source"]: row for row in entries}

		self.assertEqual(set(by_source), {"user:claude-md#1", "user:claude-md#run-tests", "user:claude-md#3"})
		self.assertEqual(by_source["user:claude-md#1"]["text"], "Preamble\n# Title\n")
		self.assertIn("#### Detail", by_source["user:claude-md#3"]["text"])
		self.assertEqual(by_source["user:claude-md#run-tests"]["harnesses"], ["claude"])



	def test_only_enabled_plugin_skills(self):
		self.install_plugins()

		for name in ("checked", "unchecked", "truthy", "unlisted"):
			self.write(f"plugins/{name}@market/skills/check/SKILL.md", "---\nname: verify\ndescription: Verify a result.\n---\n")

		self.assertEqual([row["source"] for row in inventory.sources(self.config)], ["plugin:checked@market/verify"])



	def test_unchanged_entry_not_resummarised(self):
		self.write(".claude/CLAUDE.md", "## Review\nCheck the finished work.\n")

		self.queue((1, "Review finished work", "After completing changes"))

		self.assertEqual(inventory.refresh(self.config, self.root), {"entries": 1, "summarised": 1, "reused": 0, "unsummarised": 0})
		self.assertEqual(inventory.refresh(self.config, self.root), {"entries": 1, "summarised": 0, "reused": 1, "unsummarised": 0})
		self.assertEqual(len(self.calls()), 1)

		argv = self.calls()[0]["argv"]

		self.assertEqual(argv[argv.index("--model") + 1], "haiku")
		self.assertEqual(argv[argv.index("--tools") + 1], "")



	def test_first_seen_preserved(self):
		self.write(".codex/AGENTS.md", "## Review\nOriginal advice\n")

		self.queue((1, "Review work", "After editing"))

		with patch.object(paths, "now", return_value="2026-11-24T12:00:00Z"):
			inventory.refresh(self.config, self.root)

		self.write(".codex/AGENTS.md", "## Review\nChanged advice\n## Added\nNew advice\n## Pending\nMore advice\n")

		self.queue((1, "Check changes", "Before finishing"))

		with patch.object(paths, "now", return_value="2026-11-25T12:00:00Z"):
			result = inventory.refresh(self.config, self.root)

		added, review = runstate.ledger(self.output)

		self.assertEqual(result, {"entries": 2, "summarised": 3, "reused": 0, "unsummarised": 2})
		self.assertEqual(added["first_seen"], "2026-11-25T12:00:00Z")
		self.assertEqual(review["first_seen"], "2026-11-24T12:00:00Z")
		self.assertEqual(review["capability"], "Review work")

		self.queue((1, "Check progress", "While editing"), (2, "Inspect results", "After editing"))

		with patch.object(paths, "now", return_value="2026-11-26T12:00:00Z"):
			result = inventory.refresh(self.config, self.root)

		added, pending, review = runstate.ledger(self.output)

		self.assertEqual(result, {"entries": 3, "summarised": 2, "reused": 1, "unsummarised": 0})
		self.assertEqual(added["first_seen"], "2026-11-25T12:00:00Z")
		self.assertEqual(pending["first_seen"], "2026-11-26T12:00:00Z")
		self.assertEqual(review["first_seen"], "2026-11-26T12:00:00Z")
		self.assertEqual(len(self.calls()), 3)



	def test_project_source_uses_hash(self):

		project = self.local / "PrivateProject"

		self.config["projects"]["allow"] = ["privateproject"]

		del self.config["extract"]["inventory_roots"]["projects"]

		self.write("PrivateProject/AGENTS.md", "## Private Name\nSynthetic advice\n")

		self.write("PrivateProject/.github/copilot-instructions.md", "Synthetic advice\n")

		runstate.atomic_json(self.fixture / "sessions.json", [{"project": str(project).upper()}, {"project": str(project)}, {"project": str(self.local / "missing")}])

		expected = export.project_label(str(project), {"projects": {**self.config["projects"], "allow": []}})
		entries = {row["source"]: row["harnesses"] for row in inventory.sources(self.config)}

		self.assertEqual(entries, {f"project:{expected}:agents-md#1": ["codex", "copilot"], f"project:{expected}:copilot#1": ["copilot"]})



	def test_inventory_commits_no_entry_text(self):
		self.write(".claude/CLAUDE.md", "\n".join(f"## Rule {n}\nPRIVATE-ENTRY-MARKER {'X' * 6000}" for n in range(11)))

		self.queue(*((n, "Check results", "After changes") for n in range(1, 11)))

		self.queue((1, "Check results", "After changes"))

		result = inventory.refresh(self.config, self.root)
		batches = [json.loads(row["stdin"])["entries"] for row in self.calls()]
		rows = runstate.ledger(self.output)
		audit = runstate.ledger(self.directory / "extract-calls.jsonl")
		digests = [hashlib.sha256(row["text"].encode()).hexdigest()[:16] for row in inventory.sources(self.config)]
		key = "inventory-" + hashlib.sha256("".join(sorted(digests[:10])).encode()).hexdigest()[:16]

		self.assertEqual(result["summarised"], 11)
		self.assertEqual([len(batch) for batch in batches], [10, 1])
		self.assertTrue(all(len(row["text"]) == 6000 for batch in batches for row in batch))
		self.assertEqual([row["hash"] for row in rows], digests)
		self.assertEqual([row["source"] for row in rows], sorted(row["source"] for row in rows))
		self.assertEqual(audit[0]["item"], key)
		self.assertFalse((self.fixture / "codex_calls.jsonl").exists())

		for path in self.root.rglob("*"):
			if path.is_file():
				self.assertNotIn(b"PRIVATE-ENTRY-MARKER", path.read_bytes())



	def test_symlinked_skill_deduped_with_union_harnesses(self):

		original = self.write(".claude/skills/synced/verify/SKILL.md", "---\nname: verify\ndescription: Check results.\n---\n")
		alias = self.local / ".agents/skills/verify"

		alias.parent.mkdir(parents=True)

		try:
			alias.symlink_to(original.parent, target_is_directory=True)
		except OSError as exc:
			if os.name != "nt" or exc.winerror != 1314:
				raise

			subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(alias), str(original.parent)], check=True, capture_output=True)

		entries = inventory.sources(self.config)

		self.assertEqual(len(entries), 1)
		self.assertEqual(entries[0]["source"], "skill:verify")
		self.assertEqual(entries[0]["harnesses"], ["claude", "codex", "gemini"])



	def test_plugin_agents_and_hooks_listed(self):
		self.install_plugins()

		self.write("plugins/checked@market/agents/reviewer.md", "---\nname: check\ndescription: Review work.\n---\n")

		hook = {"command": "PRIVATE-HOOK-MARKER", "enabled": True}

		runstate.atomic_json(self.local / "plugins/checked@market/hooks/hooks.json", {"hooks": {"PreToolUse": hook}})

		self.write(".claude/agents/reviewer.md", "---\ndescription: Review local work.\n---\n")

		settings = self.local / ".claude/settings.json"

		runstate.atomic_json(settings, {**runstate.read_json(settings), "hooks": {"Stop": []}})

		result = inventory.refresh(self.config, self.root)
		rows = {row["source"]: row for row in runstate.ledger(self.output)}

		self.assertEqual(result, {"entries": 4, "summarised": 0, "reused": 0, "unsummarised": 0})
		self.assertEqual(set(rows), {"agent:reviewer", "hook:Stop", "plugin:checked@market/check", "plugin:checked@market/hook:PreToolUse"})
		self.assertEqual(rows["plugin:checked@market/check"]["kind"], "agent")
		self.assertEqual(rows["hook:Stop"]["harnesses"], ["claude"])
		self.assertEqual(rows["hook:Stop"]["capability"], "hook on Stop")
		self.assertEqual(rows["plugin:checked@market/hook:PreToolUse"]["trigger"], "PreToolUse")
		self.assertEqual(rows["plugin:checked@market/hook:PreToolUse"]["hash"], hashlib.sha256(json.dumps(hook, sort_keys=True).encode()).hexdigest()[:16])
		self.assertNotIn("PRIVATE-HOOK-MARKER", self.output.read_text(encoding="utf-8"))



	def test_description_used_without_model_call(self):
		self.write(".codex/skills/verify/SKILL.md", "---\nname: 'check'\ndescription: \"Check results. Use after making changes.\"\n---\nPRIVATE-SKILL-BODY\n")

		self.write(".claude/skills/synced/catalog/folded/SKILL.md", "---\nname: folding\ndescription: >-\n  Check the output\n  after editing. Review failures.\n---\n")

		self.assertEqual(inventory.refresh(self.config, self.root)["summarised"], 0)

		row, folded = runstate.ledger(self.output)

		self.assertEqual(row["source"], "skill:check")
		self.assertEqual(row["capability"], "Check results.")
		self.assertEqual(row["trigger"], "Check results. Use after making changes.")
		self.assertEqual(folded["source"], "skill:folding")
		self.assertEqual(folded["capability"], "Check the output after editing.")
		self.assertEqual(folded["trigger"], "Check the output after editing. Review failures.")
		self.assertEqual(self.calls(), [])
		self.assertNotIn("PRIVATE-SKILL-BODY", self.output.read_text(encoding="utf-8"))



	def test_flagged_model_output_not_committed(self):
		self.write(".codex/skills/check/SKILL.md", "---\ndescription: Read hidden.txt before editing.\n---\n")

		self.queue((1, "Check results", "Open https://private.example"))

		result = inventory.refresh(self.config, self.root)
		row, = runstate.ledger(self.output)
		log = runstate.ledger(self.directory / f"log-{paths.now()[:7]}.jsonl")

		self.assertEqual(result, {"entries": 1, "summarised": 1, "reused": 0, "unsummarised": 1})
		self.assertEqual((row["capability"], row["trigger"]), ("unsummarised skill", ""))
		self.assertEqual(len(self.calls()), 1)
		self.assertTrue(any("privacy" in record["outcome"] for record in log))

		for path in self.directory.iterdir():
			self.assertNotIn(b"private.example", path.read_bytes())
			self.assertNotIn(b"hidden.txt", path.read_bytes())



	def test_nearest_ranks_by_word_overlap(self):

		lines = [{"source": "z", "capability": "results", "trigger": ""}, {"source": "b", "capability": "check results", "trigger": "before editing"}, {"source": "a", "capability": "editing", "trigger": "check results"}, {"source": "c", "capability": "run", "trigger": ""}]

		self.assertEqual([row["source"] for row in inventory.nearest(lines, "CHECK results before editing", k=3)], ["b", "a", "z"])
		self.assertEqual([row["source"] for row in inventory.nearest(lines, "run")], ["a", "b", "c", "z"])



class CandidateTests(ExtractCase):
	def setUp(self):
		super().setUp()

		self.project = "p-0123456789"
		self.tag = {"id": "skips-tests", "label": "Skips tests", "definition": "Reports work complete before running tests", "polarity": "friction"}
		self.vocabulary = {"version": "tags-v2", "tags": [{**self.tag, "status": "active"}]}
		self.rule = {"id": "verify-results", "kind": "rule", "capability": "Run tests before reporting completion", "trigger": "After changing code", "scope": "global", "renders_to": ["agents-md", "claude-md"], "supersedes": [], "body": "Run the tests and report the result.\n"}
		self.repo_file = self.directory / "candidates" / "skips-tests.md"
		self.local_file = self.local / "candidates" / "skips-tests.md"

		runstate.atomic_json(self.root / tags.VOCABULARY, self.vocabulary)



	def session(self, session_id, *, raw=None, corrections=1, provider="codex", started="2026-11-25T12:00:00Z", tag_id="skips-tests", phrases=None):

		entry = {"provider": provider, "session_id": session_id, "version": 1, "project_label": self.project, "started": started, "sha256": "a" * 64}
		friction = phrases if phrases is not None else [f"PRIVATE PHRASE {session_id}"]
		facet = {"ledger_version": 1, "friction": friction, "helped": [], "user_corrections": corrections}
		tag_file = self.local / "tags" / provider / f"{session_id}.json"

		runstate.append(self.directory / "ledger.jsonl", entry)

		runstate.atomic_json(triage.facet_path(entry), facet)

		runstate.atomic_json(tag_file, {"ledger_version": 1, "tags_version": "tags-v2", "friction": [[index, tag_id] for index in range(len(friction))]})

		if raw is not None:
			runstate.atomic_bytes(digest.raw_path(entry), raw)

		return digest.raw_path(entry)



	def queue_draft(self, **fields):
		runstate.append(self.fixture / "claude_outputs.jsonl", {"result": "candidate", "reason": "", "candidate": {**self.rule, **fields}})



	def queue_check(self, verdict="supported", refs=(), why="The guidance addresses the pattern"):
		runstate.append(self.fixture / "codex_outputs.jsonl", {"verdict": verdict, "refs": list(refs), "why": why})



	def test_check_uses_configured_model(self):
		self.config["models"] = dict(primary="codex", model="selected", fallback="none")
		self.session("s-1", raw=b"{}")
		count.tally(self.config, self.root)
		self.queue_check(refs=("s-1#0",))
		checked = candidates.check(self.config, self.root, self.rule, self.tag["id"])
		self.assertEqual(checked["model"], "selected")
		call, = runstate.ledger(self.fixture / "codex_calls.jsonl")
		self.assertIn("selected", call["argv"])


	def test_rule_body_is_full_text_skill_body_is_spec(self):
		self.session("s-1")

		count.tally(self.config, self.root)

		body = "## Purpose\nVerify results.\n## Trigger\nAfter code changes.\n## Behaviour\nRun the appropriate tests.\n## Acceptance checks\nThe report shows the result.\n"

		self.queue_draft()

		self.queue_draft(kind="skill", renders_to=["skill"], body="Verify results.")

		self.queue_draft(kind="skill", renders_to=["skill"], body=body)

		rule = candidates.draft(self.config, self.root, self.tag["id"])
		skill = candidates.draft(self.config, self.root, self.tag["id"])
		calls = runstate.ledger(self.fixture / "claude_calls.jsonl")
		argv = calls[0]["argv"]

		self.assertEqual(rule["body"], self.rule["body"])
		self.assertEqual(skill["body"], body)
		self.assertEqual(skill["prompt_versions"], {"tags": "tags-v2", "draft": "draft-v1", "check": "check-v1"})
		self.assertEqual(len(calls), 3)
		self.assertIn("body", json.loads(calls[2]["stdin"])["rewrite"])
		self.assertNotIn("Verify results.", calls[2]["stdin"])
		self.assertEqual(argv[argv.index("--model") + 1], "opus")
		self.assertEqual(argv[argv.index("--effort") + 1], "medium")
		self.assertEqual(argv[argv.index("--tools") + 1], "")



	def test_privacy_rewrite_then_drop(self):
		self.session("s-1")

		for _ in range(3):
			self.queue_draft(body="Run tests in C:\\private\\folder.")

		result = candidates.extract(self.config, self.root)
		calls = runstate.ledger(self.fixture / "claude_calls.jsonl")
		row, = runstate.ledger(self.directory / "extract-calls.jsonl")

		self.assertEqual(result, {"due": 1, "supported": 0, "weak": 0, "unsupported": 0, "none": 0, "dropped": 1, "stopped": None})
		self.assertEqual(row["outcome"], "dropped:privacy")
		self.assertEqual((len(calls), row["output_tokens"], row["duration_ms"]), (3, 150, 2700))
		self.assertTrue(all("privacy" in json.loads(call["stdin"])["rewrite"] for call in calls[1:]))
		self.assertTrue(all("private" not in call["stdin"] for call in calls))
		self.assertFalse(self.repo_file.exists())
		self.assertFalse((self.fixture / "codex_calls.jsonl").exists())



	def test_covered_returns_none(self):
		self.session("s-1")

		count.tally(self.config, self.root)

		reason = "covered by user:agents-md#verify"

		runstate.append(self.fixture / "claude_outputs.jsonl", {"result": "none", "reason": reason, "candidate": {}})

		self.assertEqual(candidates.draft(self.config, self.root, self.tag["id"]), {"none": reason})



	def test_escalation_when_failing_after_first_seen(self):
		self.config["extract"]["draft_phrases"] = 2

		self.session("s-1", started="2026-11-23T12:00:00Z", phrases=["First sample", "Second sample from first session"])

		self.session("s-2", provider="claude", started="2026-11-24T12:00:00Z")

		self.session("s-3", provider="claude", started="2026-11-25T12:00:00Z")

		self.session("s-4", started="2026-11-26T12:00:00Z")

		count.tally(self.config, self.root)

		source = "user:agents-md#verify"
		entry = {"source": source, "kind": "rule", "harnesses": ["claude", "codex"], "machine": self.machine, "capability": self.tag["definition"], "trigger": "After editing", "first_seen": "2026-11-24T12:00:00+00:00"}
		body = "## Purpose\nVerify work.\n## Trigger\nAfter editing.\n## Behaviour\nTest the changes.\n## Acceptance checks\nReport results.\n"

		runstate.append(self.directory / "inventory.jsonl", entry)

		runstate.append(self.root / "machines" / "other-machine" / "inventory.jsonl", {**entry, "machine": "other-machine"})

		self.queue_draft(kind="skill", renders_to=["skill"], body=body, supersedes=[source])

		result = candidates.draft(self.config, self.root, self.tag["id"])
		call, = runstate.ledger(self.fixture / "claude_calls.jsonl")
		payload = json.loads(call["stdin"])

		self.assertEqual(result["kind"], "skill")
		self.assertEqual(result["supersedes"], [source])
		self.assertEqual(payload["tag"], self.tag)
		self.assertEqual(payload["counts"], {"parents": 4, "sessions": 4, "projects": 1, "corrected": 4, "providers": {"claude": 2, "codex": 2}, "project_hashes": [self.project]})
		self.assertEqual(payload["phrases"], ["First sample", "PRIVATE PHRASE s-4"])
		self.assertCountEqual(payload["inventory"], [{**entry, "sessions_since": {"claude": 1, "codex": 1}}, {**entry, "machine": "other-machine", "sessions_since": {}}])



	def test_check_skips_missing_and_oversize_raw(self):
		self.config["triage"]["max_raw_bytes"] = 10

		missing = self.session("missing")
		oversize = self.session("oversize", raw=b"x" * 11)

		count.tally(self.config, self.root)

		self.assertEqual(candidates.check(self.config, self.root, self.rule, self.tag["id"]), {"verdict": "weak", "refs": [], "why": "no readable sessions", "model": None})
		self.assertFalse((self.fixture / "codex_calls.jsonl").exists())

		usable = self.session("usable", raw=b"{}")

		count.tally(self.config, self.root)

		self.queue_check(refs=("usable#1",))

		self.assertEqual(candidates.check(self.config, self.root, self.rule, self.tag["id"])["verdict"], "supported")

		call, = runstate.ledger(self.fixture / "codex_calls.jsonl")
		argv = call["argv"]
		payload = json.loads(call["prompt"].rsplit("\n\n", 1)[-1])

		self.assertEqual(payload["sessions"], [{"session_id": "usable", "path": str(usable)}])
		self.assertNotIn(json.dumps(str(missing)), call["prompt"])
		self.assertNotIn(json.dumps(str(oversize)), call["prompt"])
		self.assertEqual(argv[argv.index("-C") + 1], str(self.local / "check-cwd"))
		self.assertEqual(list((self.local / "check-cwd").iterdir()), [])



	def test_only_supported_reaches_repo(self):
		self.session("s-1", raw=b"{}")

		self.queue_draft()

		self.queue_check("unsupported")

		self.assertEqual(candidates.extract(self.config, self.root)["unsupported"], 1)
		self.assertFalse(self.repo_file.exists())
		self.assertEqual(candidates.read(self.local_file)["check"]["verdict"], "unsupported")

		self.session("s-2", raw=b"{}")

		count.tally(self.config, self.root)

		self.queue_draft()

		self.queue_check(refs=("s-2#3",))

		self.assertEqual(candidates.extract(self.config, self.root)["supported"], 1)
		self.assertFalse(self.local_file.exists())

		saved = candidates.read(self.repo_file)
		_, row = runstate.ledger(self.directory / "extract-calls.jsonl")

		self.assertEqual(saved["check"], {"verdict": "supported", "model": "gpt-6.2-sol", "run": row["run_id"], "date": row["ts"][:10], "why": "The guidance addresses the pattern"})
		self.assertEqual(saved["evidence"], {"machine": self.machine, "parents": 2, "sessions": 2, "projects": 1, "corrected": 2, "providers": {"codex": 2}, "refs": ["s-2#3"]})
		self.assertEqual((row["model"], row["codex_tokens"], row["outcome"]), ("opus", 1234, "ok"))
		self.assertNotIn(b"PRIVATE PHRASE", self.repo_file.read_bytes())



	def test_codex_usage_limit_falls_back_to_claude(self):
		self.session("s-1", raw=b"{}")

		self.queue_draft()

		runstate.append(self.fixture / "claude_outputs.jsonl", {"verdict": "supported", "refs": ["s-1#0"], "why": "The pattern recurs"})

		(self.fixture / "codex_limit").touch()

		result = candidates.extract(self.config, self.root)

		self.assertEqual((result["supported"], result["stopped"]), (1, None))
		self.assertEqual(candidates.read(self.repo_file)["check"]["model"], "sonnet")
		self.assertEqual(len(runstate.ledger(self.fixture / "codex_calls.jsonl")), 1)



	def test_codex_limit_remembered_for_the_run(self):
		self.session("s-1", raw=b"{}")

		count.tally(self.config, self.root)

		for _ in range(2):
			runstate.append(self.fixture / "claude_outputs.jsonl", {"verdict": "weak", "refs": [], "why": "Too few sessions"})

		(self.fixture / "codex_limit").touch()

		evidence = runstate.read_json(self.directory / "tag-counts.json")["tags"][self.tag["id"]]
		entries = candidates._entries(self.directory, evidence)
		state = {"limited": False}

		for _ in range(2):
			checked = candidates._check(self.config, self.root, self.rule, self.tag["id"], evidence, entries, candidates._metrics(None), state)

		self.assertEqual(checked["model"], "sonnet")
		self.assertTrue(state["limited"])
		self.assertEqual(len(runstate.ledger(self.fixture / "codex_calls.jsonl")), 1)



	def test_codex_missing_uses_fallback(self):
		raw = self.session("s-1", raw=b"{}")

		count.tally(self.config, self.root)

		runstate.append(self.fixture / "claude_outputs.jsonl", {"verdict": "supported", "refs": ["s-1#0"], "why": "The pattern recurs"})

		with patch.object(codex, "find_exe", return_value=None):
			result = candidates.check(self.config, self.root, self.rule, self.tag["id"])

		call, = runstate.ledger(self.fixture / "claude_calls.jsonl")
		argv = call["argv"]

		self.assertEqual(result, {"verdict": "supported", "refs": ["s-1#0"], "why": "The pattern recurs", "model": "sonnet"})
		self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")
		self.assertEqual(argv[argv.index("--add-dir") + 1], str(raw.parent))
		self.assertIn(json.dumps(str(raw)), call["stdin"])
		self.assertFalse((self.fixture / "codex_calls.jsonl").exists())



	def test_candidate_file_roundtrip(self):
		candidate = {**self.rule, "body": "\nLisez le rÃ©sultat.\n---\nTest again.", "tags": [self.tag["id"]], "evidence": {"machine": self.machine, "parents": 1, "sessions": 1, "projects": 1, "corrected": 0, "providers": {"codex": 1}, "refs": []}, "check": {"verdict": "weak", "model": None, "run": "run-1", "date": "2026-11-25", "why": "no readable sessions"}, "prompt_versions": {"tags": "tags-v2", "draft": "draft-v1", "check": "check-v1"}}

		candidates.write(self.local_file, candidate)

		data = self.local_file.read_bytes()
		keys = [line.split(": ", 1)[0] for line in data.decode("utf-8").split("\n---\n", 1)[0].splitlines()[1:]]

		self.assertEqual(candidates.read(self.local_file), candidate)
		self.assertEqual(keys, ["id", "kind", "capability", "trigger", "scope", "renders_to", "supersedes", "tags", "evidence", "check", "prompt_versions"])
		self.assertNotIn(b"\r", data)
		self.assertIn("rÃ©sultat".encode("utf-8"), data)



	def test_supported_then_weak_moves_file_out_of_repo(self):
		self.session("s-1", raw=b"{}")

		self.queue_draft()

		self.queue_check()

		self.assertEqual(candidates.extract(self.config, self.root)["supported"], 1)
		self.assertTrue(self.repo_file.exists())

		self.session("s-2", raw=b"{}")

		count.tally(self.config, self.root)

		self.queue_draft()

		self.queue_check("weak")

		self.assertEqual(candidates.extract(self.config, self.root)["weak"], 1)
		self.assertFalse(self.repo_file.exists())
		self.assertEqual(candidates.read(self.local_file)["check"]["verdict"], "weak")



	def test_extract_state_saved_per_tag_even_when_none(self):
		self.vocabulary["tags"].append({**self.tag, "id": "other-pattern", "status": "active"})

		runstate.atomic_json(self.root / tags.VOCABULARY, self.vocabulary)

		self.session("s-1", tag_id="other-pattern")

		self.session("s-2")

		runstate.append(self.fixture / "claude_outputs.jsonl", {"result": "none", "reason": "Already covered", "candidate": {}})

		(self.fixture / "claude_limit_after").write_text("1", encoding="utf-8")

		result = candidates.extract(self.config, self.root)
		row, = runstate.ledger(self.directory / "extract-calls.jsonl")

		self.assertEqual(result["none"], 1)
		self.assertEqual(result["stopped"], "limit")
		self.assertEqual(row["outcome"], "none:Already covered")
		self.assertEqual(count.load_extract_state(), {"drafted": {"other-pattern": {"parents": ["s-1"], "projects": [self.project], "corrected": ["s-1"]}}})



	def test_refs_filtered_to_given_sessions(self):
		self.config["extract"]["check_sessions"] = 2

		self.session("s-0", raw=b"{}", corrections=0)

		self.session("s-1", raw=b"{}", corrections=0)

		self.session("s-2", raw=b"{}", corrections=0)

		self.session("s-3", raw=b"{}")

		count.tally(self.config, self.root)

		self.queue_check(refs=("s-3#0", "s-1#1", "s-0#2", "foreign#1", "s-3#bad"), why="See https://private.example")

		result = candidates.check(self.config, self.root, self.rule, self.tag["id"])
		call, = runstate.ledger(self.fixture / "codex_calls.jsonl")
		payload = json.loads(call["prompt"].rsplit("\n\n", 1)[-1])

		self.assertEqual(result["refs"], ["s-3#0", "s-1#1"])
		self.assertEqual(result["why"], "")
		self.assertEqual([row["session_id"] for row in payload["sessions"]], ["s-3", "s-1"])



	def test_project_scope_must_be_known_hash(self):
		self.session("s-1")

		count.tally(self.config, self.root)

		for _ in range(3):
			self.queue_draft(scope="project:p-aaaaaaaaaa")

		self.queue_draft(scope=f"project:{self.project}")

		self.assertEqual(candidates.draft(self.config, self.root, self.tag["id"]), {"none": "dropped:invalid"})
		self.assertEqual(candidates.draft(self.config, self.root, self.tag["id"])["scope"], f"project:{self.project}")

		calls = runstate.ledger(self.fixture / "claude_calls.jsonl")

		self.assertIn("scope", json.loads(calls[1]["stdin"])["rewrite"])
		self.assertNotIn("p-aaaaaaaaaa", calls[1]["stdin"])



	def test_add_dirs_passed_to_claude(self):

		directories = (self.local / "first directory", self.local / "second directory")

		claude.call(self.config, "Check candidates", {"type": "object"}, "Candidate", add_dirs=directories)

		claude.call(self.config, "Check candidates", {"type": "object"}, "Candidate")

		first, second = runstate.ledger(self.fixture / "claude_calls.jsonl")
		argv = first["argv"]

		self.assertEqual([argv[index + 1] for index, flag in enumerate(argv) if flag == "--add-dir"], list(map(str, directories)))
		self.assertNotIn("--add-dir", second["argv"])



	def test_final_privacy_gate_keeps_candidate_local(self):
		self.session("s-1", raw=b"{}")

		source = "plugin:synthetic.dev/check"

		runstate.append(self.directory / "inventory.jsonl", {"source": source, "kind": "rule", "harnesses": ["codex"], "machine": self.machine, "capability": self.tag["definition"], "trigger": "After editing", "first_seen": None})

		self.queue_draft(supersedes=[source])

		self.queue_check()

		result = candidates.extract(self.config, self.root)
		row, = runstate.ledger(self.directory / "extract-calls.jsonl")

		self.assertEqual(result["dropped"], 1)
		self.assertEqual(row["outcome"], "dropped:privacy")
		self.assertFalse(self.repo_file.exists())
		self.assertEqual(candidates.read(self.local_file)["supersedes"], [source])



	def test_failed_check_journals_the_completed_draft(self):
		self.session("s-1", raw=b"{}")

		self.queue_draft()

		(self.fixture / "codex_fail").touch()

		candidates.extract(self.config, self.root)

		row, = runstate.ledger(self.directory / "extract-calls.jsonl")

		self.assertEqual((row["model"], row["output_tokens"], row["outcome"]), ("opus", 50, "failed:CallFailed"))
		self.assertGreater(row["cost_usd"], 0)
		self.assertEqual(count.load_extract_state(), {})
		self.assertFalse(self.repo_file.exists())



class IngestTests(ExtractCase):
	def setUp(self):

		super().setUp()

		environment = patch.dict(os.environ, {"GIT_AUTHOR_NAME": "AF Test", "GIT_AUTHOR_EMAIL": "af@example.invalid", "GIT_COMMITTER_NAME": "AF Test", "GIT_COMMITTER_EMAIL": "af@example.invalid", "GIT_TERMINAL_PROMPT": "0"})

		environment.start()

		self.addCleanup(environment.stop)

		self.remote = self.base / "remote.git"
		self.other = self.base / "other"
		self.wt = self.local / "worktrees" / "ingest"
		self.rule = {"id": "verify-results", "kind": "rule", "capability": "Verify tests before reporting completion", "trigger": "After changing code", "scope": "global", "renders_to": ["agents-md"], "supersedes": [], "body": "Run the tests.\n"}

		gitsync.git(self.base, "init", "--bare", "--initial-branch=main", str(self.remote))

		self.publish(self.root)

		gitsync.git(self.root, "remote", "add", "origin", str(self.remote))

		gitsync.git(self.root, "push", "origin", "HEAD:main")

		gitsync.git(self.base, "clone", str(self.remote), str(self.other))



	def publish(self, repo):
		gitsync.git(repo, "add", "--all")

		gitsync.git(repo, "commit", "-m", "fixtures")

		if repo == self.other:
			gitsync.git(repo, "push", "origin", "HEAD:main")



	def candidate(self, machine="a", tag="verify", session="s-1", repo=None, **fields):

		path = (repo or self.other) / "machines" / machine / "candidates" / f"{tag}.md"
		value = {**self.rule, "tags": [tag], "check": {"verdict": "supported"}, "evidence": {"refs": [f"{session}#1"]}, "prompt_versions": {}, **fields}

		candidates.write(path, value)

		self.counts(machine, [session], tag=tag, repo=repo)

		return path



	def counts(self, machine, sessions, *, tag="verify", repo=None):

		path = (repo or self.other) / "machines" / machine / "tag-counts.json"
		data = runstate.read_json(path, {"tags": {}})
		data["tags"][tag] = {"parents": sessions, "sessions": sessions, "projects": ["p-0123456789"], "corrected": sessions[:1]}

		runstate.atomic_json(path, data)



	def run_ingest(self):
		return ingest.run(self.config, self.root)



	def items(self):
		return [candidates.read(path, ingest.ITEM_FIELDS) for path in sorted((self.wt / "registry" / "items").glob("*.md"))]



	def queue(self, verdict):
		runstate.append(self.fixture / "claude_outputs.jsonl", {"pairs": [{"n": 1, "verdict": verdict, "why": "Same pattern"}]})



	def queue_families(self, *groups):
		runstate.append(self.fixture / "claude_outputs.jsonl", {"groups": [list(group) for group in groups]})



	def test_same_candidate_twice_one_item(self):

		path = self.candidate()
		fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()[:16]

		self.publish(self.other)

		self.assertEqual(self.run_ingest()["new"], 1)
		self.assertEqual(self.run_ingest()["skipped"], 1)

		item, = self.items()
		decision, = runstate.ledger(self.wt / "registry" / "decisions.jsonl")

		self.assertEqual(item["evidence"]["totals"], {"parents": 1, "sessions": 1, "projects": 1, "machines": 1})
		self.assertEqual(set(decision), {"ts", "machine", "tag", "candidate_id", "fingerprint", "outcome", "target"})
		self.assertEqual((decision["fingerprint"], decision["outcome"], decision["target"]), (fingerprint, "new", "verify-results"))



	def test_two_machines_same_tag_merge(self):
		self.candidate()

		self.candidate("b", session="s-2", id="check-results", body="Report test results.\n")

		self.publish(self.other)

		self.queue_families()

		self.queue("duplicate")

		self.assertEqual(self.run_ingest()["merged"], 1)

		item, = self.items()
		_, judge = runstate.ledger(self.fixture / "claude_calls.jsonl")
		journal = self.local / "worktree-state" / "ingest" / "extract-calls.jsonl"
		_, call_record = runstate.ledger(journal)
		argv = judge["argv"]

		self.assertEqual(item["body"], self.rule["body"])
		self.assertEqual(item["evidence"]["totals"], {"parents": 2, "sessions": 2, "projects": 1, "machines": 2})
		self.assertEqual(item["evidence"]["by_machine"]["b"]["refs"], ["s-2#1"])
		self.assertEqual(set(item["check"]), {"a", "b"})
		self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
		self.assertEqual(argv[argv.index("--tools") + 1], "")
		self.assertEqual((call_record["stage"], call_record["outcome"]), ("ingest-judge", "ok"))



	def test_machine_block_replaced_not_added(self):
		self.candidate()

		self.publish(self.other)

		self.run_ingest()

		gitsync.git(self.other, "pull", "--ff-only")

		self.counts("a", ["s-2", "s-2", "s-3"])

		self.publish(self.other)

		self.assertEqual(self.run_ingest()["skipped"], 1)

		item, = self.items()

		self.assertEqual(item["evidence"]["by_machine"]["a"]["parents"], ["s-2", "s-3"])
		self.assertEqual(item["evidence"]["by_machine"]["a"]["refs"], ["s-1#1"])
		self.assertFalse((self.fixture / "claude_calls.jsonl").exists())



	def test_rejected_match_not_proposed(self):
		self.candidate()

		runstate.append(self.other / "registry" / "rejected.jsonl", {"id": "old-result-check", "tags": ["verify"], "capability": "Verify results"})

		self.publish(self.other)

		self.assertEqual(self.run_ingest()["rejected_match"], 1)
		self.assertEqual(self.items(), [])
		self.assertFalse((self.fixture / "claude_calls.jsonl").exists())



	def test_frozen_text_creates_superseding_item(self):
		self.candidate()

		self.publish(self.other)

		self.run_ingest()

		gitsync.git(self.other, "pull", "--ff-only")

		item_path = self.other / "registry" / "items" / "verify-results.md"
		item = candidates.read(item_path, ingest.ITEM_FIELDS)
		item["status"] = "active"

		candidates.write(item_path, item, ingest.ITEM_FIELDS)

		self.candidate("b", body="Run tests and report failures.\n")

		self.publish(self.other)

		self.queue("subsumes")

		self.assertEqual(self.run_ingest()["superseding"], 1)

		by_id = {item["id"]: item for item in self.items()}

		self.assertEqual(by_id["verify-results"], item)
		self.assertEqual(by_id["verify-results-2"]["supersedes"], ["verify-results"])



	def test_push_rejected_pulls_and_reruns(self):
		self.candidate()

		self.publish(self.other)

		racer_home = self.base / "racer-home"
		push = gitsync.push_head
		attempts = []

		shutil.copytree(self.local, racer_home)

		def race(*args):
			if not attempts:
				with patch.dict(os.environ, {"AF_HOME": str(racer_home)}), patch.object(gitsync, "push_head", push):
					self.assertTrue(ingest.run(self.config, self.other)["pushed"])

			result = push(*args)

			attempts.append(result)

			return result

		with patch.object(gitsync, "push_head", side_effect=race):
			result = self.run_ingest()

		self.assertEqual(attempts, ["rejected", "ok"])
		self.assertEqual((result["attempts"], result["skipped"], result["pushed"]), (2, 1, True))
		self.assertEqual(len(self.items()), 1)
		self.assertEqual(len(runstate.ledger(self.wt / "registry" / "decisions.jsonl")), 1)
		self.assertEqual(gitsync.git(self.wt, "log", "--format=%s").splitlines().count("af: ingest 1 candidates"), 1)



	def test_conflict_held(self):
		self.candidate()

		self.candidate("b", body="Skip the test run.\n")

		self.publish(self.other)

		self.queue_families()

		self.queue("conflicts")

		self.assertEqual(self.run_ingest()["held"], 1)

		held, = [item for item in self.items() if item["status"] == "held"]

		self.assertEqual(held["held_reason"], "conflicts with verify-results")



	def test_rerun_without_changes_makes_no_calls(self):
		self.candidate()

		self.candidate("b", id="check-results")

		self.publish(self.other)

		self.queue_families()

		self.queue("duplicate")

		self.run_ingest()

		head = gitsync.git(self.wt, "rev-parse", "HEAD")

		self.assertEqual(self.run_ingest()["skipped"], 2)
		self.assertEqual(gitsync.git(self.wt, "rev-parse", "HEAD"), head)
		self.assertEqual(len(runstate.ledger(self.fixture / "claude_calls.jsonl")), 2)



	def test_covered_by_inventory_dropped(self):
		self.candidate()

		source = "user:agents-md#verify"
		entry = {"source": source, "kind": "rule", "capability": self.rule["capability"], "trigger": ""}

		runstate.append(self.other / "machines" / "b" / "inventory.jsonl", entry)

		self.publish(self.other)

		self.queue("subsumed")

		self.assertEqual(self.run_ingest()["covered"], 1)
		self.assertEqual(self.items(), [])

		decision, = runstate.ledger(self.wt / "registry" / "decisions.jsonl")

		self.assertEqual(decision["target"], source)



	def test_shortlist_finds_paraphrases_below_old_cutoff(self):

		candidate = {**self.rule, "tags": ["fresh-evidence"], "capability": "Require fresh build or test evidence before saying work is done", "trigger": "Before reporting completion"}
		runtime = {"id": "runtime-check", "status": "candidate", "tags": ["runtime"], "capability": "Exercise changed behaviour at runtime before reporting work complete", "trigger": "After a change"}
		unrelated = {"id": "shell-syntax", "status": "candidate", "tags": ["shell"], "capability": "Match shell quoting rules", "trigger": "Writing commands"}
		installed = {"source": "plugin:superpowers/verification-before-completion", "kind": "skill", "harnesses": ["claude"], "capability": "Use when about to claim work is complete; requires running verification commands", "trigger": ""}

		self.assertLess(inventory.word_overlap(candidate["capability"], runtime["capability"]), 0.5)
		self.assertEqual([entry.get("id") or entry["source"] for entry in ingest.shortlist(candidate, [runtime, unrelated], [installed])], ["runtime-check", installed["source"]])



	def test_shortlist_keeps_eight_nearest(self):

		candidate = {**self.rule, "tags": ["t"], "capability": "alpha bravo charlie delta", "trigger": ""}
		entries = [{"id": f"i{n}", "status": "candidate", "tags": [], "capability": " ".join(["alpha", "bravo", "charlie", "delta"][: 1 + n % 4]) + f" filler{n}", "trigger": ""} for n in range(12)]
		chosen = ingest.shortlist(candidate, entries, [])

		self.assertEqual(len(chosen), 8)
		self.assertTrue(all(entry["capability"].startswith("alpha bravo charlie delta") for entry in chosen[:3]))



	def family(self):

		self.candidate(tag="compile", session="s-1", id="check-compiles", capability="Compile cleanly", trigger="Code edits")
		self.candidate(tag="evidence", session="s-2", id="fresh-evidence", capability="Show fresh evidence before claiming done", trigger="Any change")
		self.candidate(tag="saved", session="s-3", id="edits-saved", capability="Confirm saved files", trigger="File writes")
		self.publish(self.other)



	def test_family_members_merge_into_lead(self):
		self.family()

		runstate.append(self.fixture / "claude_outputs.jsonl", {"groups": [[2, 1, 3]]})

		result = self.run_ingest()
		item, = self.items()
		families, = runstate.ledger(self.fixture / "claude_calls.jsonl")
		payload = json.loads(families["stdin"])

		self.assertEqual((result["new"], result["merged"]), (1, 2))
		self.assertEqual(item["id"], "fresh-evidence")
		self.assertEqual(item["tags"], ["compile", "evidence", "saved"])
		self.assertEqual(item["evidence"]["totals"]["sessions"], 3)
		self.assertEqual([entry["capability"] for entry in payload["candidates"]], ["Compile cleanly", "Show fresh evidence before claiming done", "Confirm saved files"])



	def test_family_grouping_failure_judges_each_candidate(self):
		self.family()

		runstate.append(self.fixture / "claude_outputs.jsonl", {"unexpected": True})

		self.assertEqual(self.run_ingest()["new"], 3)
		self.assertEqual(len(self.items()), 3)



	def test_installed_entry_for_other_agents_narrows_not_drops(self):
		self.candidate(renders_to=["agents-md", "claude-md"])

		runtime_entry = {"source": "plugin:superpowers/verify", "kind": "skill", "harnesses": ["claude"], "capability": self.rule["capability"], "trigger": ""}

		runstate.append(self.other / "machines" / "b" / "inventory.jsonl", runtime_entry)

		self.publish(self.other)

		self.queue("duplicate")

		result = self.run_ingest()
		item, = self.items()

		self.assertEqual((result["covered"], result["new"]), (0, 1))
		self.assertEqual(item["renders_to"], ["agents-md"])



	def test_installed_entry_for_every_target_agent_covers(self):
		self.candidate(renders_to=["agents-md", "claude-md"])

		runstate.append(self.other / "machines" / "b" / "inventory.jsonl", {"source": "user:shared#verify", "kind": "rule", "harnesses": ["claude", "codex"], "capability": self.rule["capability"], "trigger": ""})

		self.publish(self.other)

		self.queue("duplicate")

		self.assertEqual(self.run_ingest()["covered"], 1)
		self.assertEqual(self.items(), [])



	def test_user_checkout_untouched_by_ingest(self):
		self.candidate()

		self.candidate("b", id="check-results")

		self.publish(self.other)

		self.queue_families()

		self.queue("duplicate")

		(self.root / "prompts" / "triage.md").write_text("staged edit", encoding="utf-8")

		gitsync.git(self.root, "add", "--", "prompts/triage.md")

		(self.root / "prompts" / "tags.json").write_text("unstaged edit", encoding="utf-8")

		(self.root / "scratch").write_text("untracked file", encoding="utf-8")

		def snapshot():
			return (
				gitsync.git(self.root, "rev-parse", "HEAD"),
				gitsync.git(self.root, "symbolic-ref", "HEAD"),
				gitsync.git(self.root, "status", "--porcelain"),
				{path.relative_to(self.root): path.read_bytes() for path in self.root.rglob("*") if path.is_file() and ".git" not in path.relative_to(self.root).parts},
			)

		before = snapshot()

		self.assertEqual(self.run_ingest()["merged"], 1)
		self.assertEqual(snapshot(), before)



	def test_tag_proposals_merged_across_machines(self):

		proposal = {"id": "verify", "label": "Verify", "definition": "Verify tests", "polarity": "friction", "sessions": 3}
		second = {**proposal, "id": "test-check", "sessions": 4}
		approved = {**proposal, "id": "approved"}
		rejected = {**proposal, "id": "rejected"}

		runstate.atomic_json(self.other / "prompts" / "tags.json", {"tags": [approved]})

		runstate.atomic_json(self.other / "prompts" / "tags-rejected.json", [rejected])

		runstate.atomic_json(self.other / "machines" / "a" / "tag-proposals.json", {"proposals": [proposal, approved]})

		runstate.atomic_json(self.other / "machines" / "b" / "tag-proposals.json", {"proposals": [proposal, second, rejected]})

		self.publish(self.other)

		runstate.append(self.fixture / "claude_outputs.jsonl", {"groups": [[1, 2]]})

		self.run_ingest()

		output = runstate.read_json(self.wt / "registry" / "tag-proposals.json")

		self.assertEqual(output["proposals"], [{**proposal, "sessions": 10, "machines": ["a", "b"]}])
		self.assertTrue(output["inputs"])

		self.run_ingest()

		self.assertEqual(len(runstate.ledger(self.fixture / "claude_calls.jsonl")), 1)



	def test_evidence_counts_only_machines_with_supported_candidates(self):
		self.candidate()

		self.candidate("b", session="s-2", check={"verdict": "weak"})

		self.counts("c", ["s-3"])

		self.publish(self.other)

		self.queue("duplicate")

		self.run_ingest()

		item, = self.items()

		self.assertEqual(set(item["evidence"]["by_machine"]), {"a"})
		self.assertEqual(item["evidence"]["totals"]["parents"], 1)



	def test_privacy_flagged_item_not_written(self):
		self.candidate(check={"verdict": "supported", "why": "See https://private.example"})

		self.publish(self.other)

		self.assertEqual(self.run_ingest()["held"], 1)
		self.assertEqual(self.items(), [])

		decision, = runstate.ledger(self.wt / "registry" / "decisions.jsonl")

		self.assertEqual((decision["outcome"], decision["target"]), ("held", "privacy"))
		self.assertNotIn("private.example", json.dumps(decision))



	def test_no_remote_raises(self):
		gitsync.git(self.root, "remote", "remove", "origin")

		with self.assertRaisesRegex(RuntimeError, "^ingest needs a git remote$"):
			self.run_ingest()



	def test_ingest_judge_spend_counts_across_runs(self):
		self.candidate()

		self.candidate("b", id="check-results")

		self.candidate("c", id="review-results")

		self.publish(self.other)

		self.config["extract"]["monthly_cap_usd"] = 0.0002

		# The families call spends the cap, so the third candidate waits for the next run.
		self.queue_families([1, 2])

		result = self.run_ingest()
		self.assertEqual(result["merged"], 1)
		self.assertEqual(result["stopped"], "cap")
		self.assertEqual(self.run_ingest()["skipped"], 2)
		self.assertEqual(len(runstate.ledger(self.fixture / "claude_calls.jsonl")), 1)

		with self.assertRaises(spend.CapReached):
			spend.check_cap(self.config, self.directory)

		self.config["extract"]["monthly_cap_usd"] = 15

		self.queue("duplicate")

		self.assertEqual(self.run_ingest()["merged"], 1)
		self.assertEqual(len(runstate.ledger(self.wt / "registry" / "decisions.jsonl")), 3)



class WeeklyTests(ExtractCase):
	def setUp(self):
		super().setUp()

		self.weekly = af.weekly
		self.steps = []
		self.tag = {"id": "verify", "label": "Verification", "definition": "Reports completion early", "polarity": "friction", "status": "active"}

		self.config["extract"]["gh_command"] = [sys.executable, str(SOURCE / "tests" / "fake_gh.py")]
		self.config["extract"]["inventory_roots"] = {"home": str(self.base / "agent-home"), "projects": []}

		runstate.atomic_json(self.root / tags.VOCABULARY, {"version": "tags-v1", "tags": [self.tag]})



	def record_steps(self, **results):

		stack = ExitStack()
		operations = {approvals: ("settle", "open_or_update"), inventory: ("refresh",), triage: ("baseline",), tags: ("retag_other", "build_vocabulary", "assign", "propose"), count: ("tally",), usage: ("weekly",), candidates: ("extract",), ingest: ("run",), status: ("generate",)}

		def record(name):
			def work(*args, **kwargs):
				self.assertTrue((self.local / "lock").exists())
				self.assertEqual(runstate.read_json(self.directory / "state.json")["stage"], name)

				self.steps.append(name)

				return results.get(name, {})

			return work

		def sync(*args):
			self.assertEqual(args[:5], (self.root, self.machine, "weekly", 0, self.config))

			name = runstate.read_json(self.directory / "state.json")["stage"]

			return record(name)()

		names = {"open_or_update": "approvals", "refresh": "inventory", "baseline": "triage", "retag_other": "retag", "build_vocabulary": "vocabulary", "tally": "count", "weekly": "usage", "run": "ingest", "generate": "status"}

		for module, attributes in operations.items():
			for attribute in attributes:
				stack.enter_context(patch.object(module, attribute, side_effect=record(names.get(attribute, attribute))))

		stack.enter_context(patch.object(gitsync, "sync", side_effect=sync))

		return stack



	def test_weekly_partial_failure_is_visible_and_clears_on_success(self):
		state = self.directory / "state.json"
		runstate.atomic_json(state, {"last_success": {"weekly": "previous"}})
		with self.record_steps(triage={"failed": 1}):
			result = self.weekly.run(self.config, self.root)
		self.assertEqual(result["incomplete"], ["triage"])
		self.assertEqual(runstate.read_json(state)["last_success"]["weekly"], "previous")
		self.assertIn("weekly_error", runstate.read_json(state))
		with self.record_steps():
			self.weekly.run(self.config, self.root)
		self.assertNotIn("weekly_error", runstate.read_json(state))



	def test_weekly_runs_stages_in_order(self):
		count.save_extract_state({"known_tags": []})

		with self.record_steps():

			result = self.weekly.run(self.config, self.root)

		self.assertEqual(self.steps, ["settle", "pull", "retag", "inventory", "triage", "vocabulary", "assign", "propose", "count", "usage", "extract", "publish", "ingest", "approvals", "status"])
		self.assertEqual(list(result), self.steps)
		self.assertTrue(runstate.read_json(self.directory / "state.json")["last_success"]["weekly"])

		self.steps.clear()

		with self.record_steps(), patch.object(tags, "assign", side_effect=ValueError("PRIVATE_FAILURE_SENTINEL")):
			with self.assertRaisesRegex(ValueError, "PRIVATE_FAILURE_SENTINEL"):
				self.weekly.run(self.config, self.root, no_commit=True)

		self.assertEqual(self.steps[-1], "status")

		log = runstate.ledger(self.directory / f"log-{paths.now()[:7]}.jsonl")

		self.assertTrue(any(row["stage"] == "assign" and row["outcome"] == "ValueError" for row in log))
		self.assertNotIn("PRIVATE_FAILURE_SENTINEL", json.dumps(log))



	def test_weekly_no_commit_skips_git_steps(self):
		with self.record_steps():

			result = self.weekly.run(self.config, self.root, no_commit=True)

		for name in ("settle", "pull", "publish", "ingest", "approvals"):
			self.assertNotIn(name, self.steps)
			self.assertEqual(result[name], {"skipped": "no_commit"})



	def test_weekly_stops_model_steps_on_cap_but_still_publishes(self):
		with self.record_steps(assign={"stopped": "cap"}):

			result = self.weekly.run(self.config, self.root)

		self.assertEqual(result["assign"]["stopped"], "cap")
		self.assertNotIn("propose", self.steps)
		self.assertNotIn("extract", self.steps)
		self.assertEqual(self.steps[-6:], ["count", "usage", "publish", "ingest", "approvals", "status"])



	def test_weekly_first_run_records_known_tags_without_retag(self):
		with self.record_steps():
			self.weekly.run(self.config, self.root, no_commit=True)

		self.assertNotIn("retag", self.steps)
		self.assertEqual(count.load_extract_state()["known_tags"], ["verify"])



	def test_weekly_before_any_vocabulary_leaves_known_tags_unset(self):
		runstate.atomic_json(self.root / tags.VOCABULARY, {"version": "tags-v1", "tags": []})

		with self.record_steps():
			self.weekly.run(self.config, self.root, no_commit=True)

		# The vocabulary built later in this run must count as already known, not as newly approved.
		self.assertNotIn("known_tags", count.load_extract_state())



	def test_weekly_retags_new_tags_once(self):
		count.save_extract_state({"known_tags": ["previous"]})

		with self.record_steps():
			self.weekly.run(self.config, self.root, no_commit=True)

			tags.retag_other.assert_called_once_with(self.config, self.root, ["verify"], lock=False)

			self.weekly.run(self.config, self.root, no_commit=True)

			tags.retag_other.assert_called_once()

		self.assertEqual(count.load_extract_state()["known_tags"], ["previous", "verify"])



	def test_weekly_limit_caps_assign_and_skips_triage(self):
		for session in ("z", "a", "m"):

			entry = {"provider": "codex", "session_id": session, "version": 1}

			runstate.append(self.directory / "ledger.jsonl", entry)

			runstate.atomic_json(triage.facet_path(entry), {**entry, "ledger_version": 1, "friction": [session], "helped": []})

		runstate.append(self.fixture / "claude_outputs.jsonl", {"facets": [{"n": 1, "friction": ["verify"], "helped": []}]})

		with patch.object(triage, "baseline") as baseline, patch.object(config, "load", return_value=self.config), patch.object(paths, "data_root", return_value=self.root), contextlib.redirect_stdout(io.StringIO()) as output:

			self.assertEqual(af.main(["weekly", "--no-commit", "--limit", "1", "--json"]), 0)

			baseline.assert_not_called()

		result = json.loads(output.getvalue())
		calls = runstate.ledger(self.fixture / "claude_calls.jsonl")

		self.assertEqual(result["assign"]["done"], 1)
		self.assertEqual(result["pull"], {"skipped": "no_commit"})
		self.assertEqual(len(calls), 1)
		self.assertEqual(json.loads(calls[0]["stdin"])["facets"], [{"n": 1, "friction": [[1, "a"]], "helped": []}])
		self.assertEqual([path.stem for path in (self.local / "tags" / "codex").glob("*.json")], ["a"])



	def prepare_real_weekly(self):

		remote = self.base / "remote.git"
		identity = {"GIT_AUTHOR_NAME": "AF Test", "GIT_AUTHOR_EMAIL": "af@example.invalid", "GIT_COMMITTER_NAME": "AF Test", "GIT_COMMITTER_EMAIL": "af@example.invalid", "GIT_TERMINAL_PROMPT": "0"}

		self.enterContext(patch.dict(os.environ, identity))

		gitsync.git(self.base, "init", "--bare", "--initial-branch=main", str(remote))

		gitsync.git(self.root, "remote", "add", "origin", str(remote))

		gitsync.git(self.root, "add", "config", "prompts")

		gitsync.git(self.root, "commit", "-m", "fixtures")

		gitsync.git(self.root, "push", "--set-upstream", "origin", "HEAD:main")

		self.config["persist"]["auto_push"] = True
		self.config["export"]["session_id_pattern"] = "session-[ab]"

		note = self.base / "agent-home" / ".claude" / "CLAUDE.md"

		note.parent.mkdir(parents=True)

		note.write_text("# Installation\nINVENTORY_PRIVATE_SENTINEL", encoding="utf-8")

		sessions = [{"provider": "claude", "session_id": f"session-{letter}", "date": "2026-01-01T10:00:00+00:00", "duration_ms": 1000, "file_path": f"/private-fixture/{letter}.jsonl", "message_count": 1, "model": "fake", "project": str(self.base / f"private-project-{letter}"), "extras": None} for letter in "ab"]

		runstate.atomic_json(self.fixture / "sessions.json", sessions)

		for session in sessions:
			runstate.atomic_json(self.fixture / (session["session_id"] + ".json"), {"records": [], "normalized_messages": [{"role": "user", "text": "TRANSCRIPT_PRIVATE_SENTINEL https://private-fixture.invalid"}]})

		export.capture(self.config, self.root, no_commit=True)

		facet = {"goal": "Check the result", "outcome": "unclear", "friction": ["FACET_PRIVATE_SENTINEL"], "helped": [], "user_corrections": 1}
		rule = {"id": "verify-results", "kind": "rule", "capability": "Run tests before reporting completion", "trigger": "After changing code", "scope": "global", "renders_to": ["agents-md"], "supersedes": [], "body": "Run the tests and report the result."}

		for reply in ({"entries": [{"n": 1, "capability": "Record installed packages", "trigger": "After installation"}]}, facet, facet, {"facets": [{"n": n, "friction": ["verify"], "helped": []} for n in (1, 2)]}, {"result": "candidate", "reason": "", "candidate": rule}, {"pairs": [{"n": 1, "verdict": "distinct", "why": "Different practice"}]}, {"core": [{"theme": "Checks", "text": "Run tests before reporting completion", "items": ["verify-results"], "agents": ["codex"]}], "skills": [], "hooks": [], "practices": [], "deferred": []}):
			runstate.append(self.fixture / "claude_outputs.jsonl", reply)

		runstate.append(self.fixture / "codex_outputs.jsonl", {"verdict": "supported", "refs": ["session-a#1"], "why": "The guidance addresses the pattern"})



	def test_weekly_resumes_after_kill(self):
		self.prepare_real_weekly()

		marker = self.fixture / "ready"
		script = """
import json
import sys
from pathlib import Path
from threading import Event

from agent_factory import runstate, weekly

def append(path, row):
	original(path, row)

	if path.name == "triage-calls.jsonl":
		Path(sys.argv[3]).touch()

		Event().wait()

original = runstate.append
runstate.append = append
weekly.run(json.loads(sys.argv[1]), Path(sys.argv[2]))
"""

		with subprocess.Popen([sys.executable, "-c", script, json.dumps(self.config), str(self.root), str(marker)], cwd=SOURCE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:

			deadline = time.monotonic() + 30

			while not marker.exists() and child.poll() is None and time.monotonic() < deadline:
				time.sleep(0.025)

			if child.poll() is None:
				child.kill()

			_, errors = child.communicate(timeout=10)

			self.assertTrue(marker.exists(), errors.decode("utf-8", errors="replace"))

		result = self.weekly.run(self.config, self.root)

		self.assertEqual(result["triage"]["done"], 1)
		self.assertEqual(result["extract"]["supported"], 1)
		self.assertEqual(result["approvals"]["pr"], 1)

		rows = runstate.ledger(self.directory / "triage-calls.jsonl")

		self.assertEqual([row["session_id"] for row in rows], ["session-a", "session-b"])

		for directory in (self.directory, self.local / "worktrees", self.local / "worktree-state"):
			for journal in directory.rglob("*.jsonl"):

				lines = journal.read_bytes().splitlines()

				self.assertEqual(len(lines), len(set(lines)), journal.name)



	def test_weekly_with_only_codex(self):
		self.prepare_real_weekly()
		self.config["models"] = dict(primary="codex", model="chosen", fallback="none")
		self.config["triage"]["command"] = [str(self.base / "missing-claude")]
		replies = runstate.ledger(self.fixture / "claude_outputs.jsonl")
		for facet in replies[1:3]:
			facet.update(summary="Checked", session_type="review")
		queue = self.fixture / "codex_outputs.jsonl"
		replies[5:5] = runstate.ledger(queue)
		queue.write_text("", encoding="utf-8")
		for reply in replies:
			runstate.append(queue, reply)
		result = self.weekly.run(self.config, self.root)
		self.assertEqual(result["triage"]["done"], 2)
		self.assertEqual(result["extract"]["supported"], 1)
		self.assertEqual(result["approvals"]["pr"], 1)
		calls = runstate.ledger(self.fixture / "codex_calls.jsonl")
		self.assertEqual(len(calls), len(replies))
		self.assertTrue(all("chosen" in call["argv"] for call in calls))
		self.assertFalse((self.fixture / "claude_calls.jsonl").exists())


	def test_no_private_text_in_repo_after_weekly(self):
		self.prepare_real_weekly()

		result = self.weekly.run(self.config, self.root)

		self.assertEqual(result["inventory"]["summarised"], 1)
		self.assertEqual(result["triage"]["done"], 2)
		self.assertEqual(result["extract"]["supported"], 1)
		self.assertEqual(result["approvals"]["pr"], 1)
		self.assertEqual(len(runstate.ledger(self.fixture / "codex_calls.jsonl")), 1)
		self.assertIn("Approval PR: #1 (1 items, 0 tags)", (self.root / "STATUS.md").read_text(encoding="utf-8"))

		for ref in gitsync.git(self.root, "ls-remote", "--heads", "origin").splitlines():

			commit = ref.split()[0]

			for path in gitsync.git(self.root, "ls-tree", "-r", "--name-only", commit).splitlines():

				text = gitsync.git(self.root, "show", f"{commit}:{path}")

				for private in ("FACET_PRIVATE_SENTINEL", "TRANSCRIPT_PRIVATE_SENTINEL", "INVENTORY_PRIVATE_SENTINEL", "/private-fixture/", "https://private-fixture.invalid", "private-project-", str(self.base)):
					self.assertNotIn(private, text, path)



class WeeklyCommandTests(ExtractCase):
	def test_limit_flag_rejected_outside_weekly(self):
		for command in ("init", "doctor", "export", "status", "run", "triage", "inventory", "extract", "ingest"):

			errors = io.StringIO()

			with self.subTest(command=command), patch.object(config, "load", side_effect=AssertionError("config loaded")), contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as exit_code:
				af.main([command, "--limit", "1"])

			self.assertEqual(exit_code.exception.code, 2)
			self.assertIn("usage:", errors.getvalue())



	def test_weekly_xml_monday_0700_user_scoped(self):
		with patch.dict(os.environ, {"USERDOMAIN": "HOST", "USERNAME": "alice"}):

			task = schedule.weekly_definition(self.config, self.root)
			xml = schedule.xml(task)
			preview = schedule.preview(self.config, self.root)

		self.assertEqual(task["name"], "agent-factory-weekly")
		self.assertTrue(task["arguments"].endswith(" weekly"))
		self.assertIn("T07:00:00", xml)
		self.assertIn("<ScheduleByWeek><WeeksInterval>1</WeeksInterval><DaysOfWeek><Monday /></DaysOfWeek></ScheduleByWeek>", xml)
		self.assertIn("<UserId>HOST\\alice</UserId>", xml)
		self.assertNotIn("LogonTrigger", xml)
		self.assertEqual(len(preview.splitlines()), 2)
		self.assertIn("agent-factory-weekly" if os.name == "nt" else "0 7 * * 1", preview)

		if os.name == "nt":
			with patch.object(schedule.subprocess, "run", return_value=Mock(returncode=0)) as runner:
				schedule.install(self.config, self.root)

			self.assertEqual([entry.args[0][3] for entry in runner.call_args_list], ["agent-factory-run", "agent-factory-weekly"])



	def test_doctor_flags_invalid_tags_and_approval_error(self):
		runstate.atomic_json(self.root / tags.VOCABULARY, {"tags": []})

		runstate.atomic_json(self.directory / "state.json", {"approval_error": "private diagnostic", "last_success": {"weekly": "2026-01-01T00:00:00+00:00"}})

		self.config["extract"]["gh_command"] = [sys.executable, str(SOURCE / "tests" / "fake_gh.py")]

		with patch.object(doctor, "command", return_value=(False, "")) as command:

			checks = {row["check"]: row for row in doctor.check(self.config, self.root)}

		self.assertEqual(checks["tags"]["status"], "fail")
		self.assertEqual(checks["gh"]["status"], "fail")
		# Codex is optional (checks fall back to Claude); Claude is not.
		self.assertEqual(checks["codex"]["status"], "warn")
		self.assertEqual(checks["claude"]["status"], "fail")
		self.assertEqual(checks["weekly stale"]["status"], "warn")
		self.assertEqual(checks["approval error"]["status"], "warn")
		self.assertIn("gh auth login", checks["approval error"]["fix"])
		self.assertIn(paths.af("weekly"), checks["approval error"]["fix"])
		self.assertNotIn("private diagnostic", checks["approval error"]["detail"])
		self.assertTrue(any(entry.args[0] == [*self.config["extract"]["gh_command"], "auth", "status"] for entry in command.call_args_list))



	def test_status_shows_extract_lines(self):
		runstate.atomic_bytes(self.directory / "candidates" / "verify.md", b"candidate")

		runstate.atomic_json(self.directory / "tag-counts.json", {"phrases": {"tagged": 3, "other": 1}})

		runstate.append(self.directory / "extract-calls.jsonl", {"ts": paths.now(), "cost_usd": 1.25})

		for item_id, item_status in (("active-rule", "active"), ("pending-rule", "candidate"), ("held-rule", "held")):
			item = dict.fromkeys(ingest.ITEM_FIELDS)

			item.update(id=item_id, status=item_status, held_reason="conflicts with active-rule", body="")

			candidates.write(self.root / "registry" / "items" / f"{item_id}.md", item, ingest.ITEM_FIELDS)

		runstate.atomic_json(self.root / approvals.PENDING, {"pr": 13, "ids": ["pending-rule"], "tags": ["verify"]})

		status.generate(self.root)

		report = (self.root / "STATUS.md").read_text(encoding="utf-8")

		for line in (f"Candidates: 1 in machines/{self.machine}/candidates", "Other tags: 25% of tagged phrases", "Extract cost this month: $1.25", "Items: 1 active, 1 candidate, 1 held", "Approval PR: #13 (1 items, 1 tags)", "held-rule: conflicts with active-rule", "Next: python af.py weekly"):
			self.assertIn(line, report)
