"""Stable aggregate facts; raw exports are never read."""

import json
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import approvals, candidates, gitsync, guidance, ingest, paths, runstate, spend
from . import usage as guidance_usage



def weekly_stale(state):

	stamp = state.get("last_success", {}).get("weekly")

	try:
		return datetime.now(timezone.utc) - datetime.fromisoformat(stamp) > timedelta(days=8)
	except (ValueError, TypeError):
		return True



def _shared_items(root):
	# Ingest and approvals push from detached worktrees. Read newly published items
	# from the local tracking ref when it has advances affecting the registry.
	try:

		ahead = gitsync.git(root, "rev-list", "--ancestry-path", "HEAD..@{upstream}", "--", "registry")

		if ahead:

			ref = gitsync.git(root, "rev-parse", "@{upstream}")
			files = gitsync.git(root, "ls-tree", "-r", "--name-only", ref, "--", "registry").splitlines()
			items = [candidates.parse(gitsync.git(root, "show", f"{ref}:{file}") + "\n", ingest.ITEM_FIELDS) for file in files if file.startswith("registry/items/") and file.count("/") == 2 and file.endswith(".md")]
			pending = json.loads(gitsync.git(root, "show", f"{ref}:{approvals.PENDING}")) if approvals.PENDING in files else {}

			return items, pending
	except (OSError, RuntimeError, subprocess.TimeoutExpired):
		pass

	return [candidates.read(path, ingest.ITEM_FIELDS) for path in sorted((root / "registry" / "items").glob("*.md"))], runstate.read_json(root / approvals.PENDING)



def _next_step(state, failure):
	if weekly_stale(state):
		return "python af.py weekly"

	if failure != "none":
		return "af doctor"

	return "af run (pending capture)" if state.get("pending_count") else "af run (capture)"



def generate(root=None):

	root = root or paths.data_root()
	lines = ["# Agent factory status", ""]
	directories = sorted((root / "machines").glob("*/"))

	try:
		machine = paths.machine_id()
	except (OSError, ValueError, KeyError):
		machine = None

	for directory in directories:

		state = runstate.read_json(directory / "state.json")
		health = runstate.read_json(directory / "health.json", [])
		entries = runstate.ledger(directory / "ledger.jsonl")
		versions = {(row["provider"], row["session_id"], row["version"]) for row in entries}
		summary = ", ".join(f"{sum(check['status'] == level for check in health)} {level}" for level in ("pass", "warn", "fail"))
		failure = state.get("last_error") or state.get("git_error") or state.get("weekly_error") or "none"
		next_step = _next_step(state, failure)
		queue = f"{state.get('pending_count', 0)} pending, {len(state.get('failed', {}))} failing, {state.get('quarantined_count', 0)} quarantined, {state.get('retained_only_count', 0)} off-disk, {state.get('ignored_count', 0)} non-session"
		candidate_count = sum(1 for path in (directory / "candidates").glob("*.md") if path.is_file())
		phrases = runstate.read_json(directory / "tag-counts.json").get("phrases", {})
		other = phrases.get("other", 0)
		total = phrases.get("tagged", 0) + other
		share = f"{other / total:.0%} of tagged phrases" if total else "n/a"
		cost = spend.month_usd(directory, include_ingest=directory.name == machine)
		sync_info = runstate.read_json(directory / "sync.json")
		sync_line = f"{sync_info['status']} ({sync_info.get('version') or 'none'} @ {sync_info.get('digest') or 'none'})" if sync_info else "none"

		lines.extend([f"## {directory.name}", f"Last run: {state.get('updated', 'never')}", f"Stage: {state.get('stage', 'none')}", f"Items exported: {len(versions)}", f"Queue: {queue}", f"Failures: {failure}", f"Doctor: {summary}", f"Candidates: {candidate_count} in machines/{directory.name}/candidates", f"Other tags: {share}", f"Extract cost this month: ${cost:.2f}", f"Guidance sync: {sync_line}", f"Next: {next_step}", ""])

	items, pending = _shared_items(root)
	totals = Counter(item["status"] for item in items)
	pr = pending.get("pr")
	approval = f'#{pr} ({len(pending.get("ids", []))} items, {len(pending.get("tags", []))} tags)' if pr else "none open"

	rules = guidance.core_rules(root / "guidance")
	usage = ", ".join(f"{guidance.AGENT_NAMES[agent]} {len([rule for rule in rules if agent in rule['agents']])}" for agent in guidance.AGENTS)

	lines.extend(["## Shared items", f"Items: {totals['active']} active, {totals['candidate']} candidate, {totals['held']} held", f"Approval PR: {approval}", f"Guidance: always-on rules {usage}; {len(guidance.skills(root / 'guidance'))} skills; see guidance/README.md"])

	for item in items:
		if item["status"] == "held":
			lines.append(f"{item['id']}: {item['held_reason']}")

	try:
		lines.extend(["", "## Guidance in use", guidance_usage.markdown(guidance_usage.report(root))])
	except Exception as exc:
		lines.extend(["", "## Guidance in use", f"Unavailable ({type(exc).__name__})"])

	lines.append("")

	text = "\n".join(lines)

	(root / "STATUS.md").write_text(text, encoding="utf-8", newline="\n")

	return {"path": "STATUS.md", "machines": len(directories)}
