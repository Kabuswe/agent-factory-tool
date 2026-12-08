"""Publish composed guidance for weekly review and settle it from the remote default branch."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from contextlib import nullcontext
from datetime import date
from pathlib import Path

from . import candidates, count, gitsync, guidance, paths, privacy, release, runstate, tags
from . import usage as guidance_usage
from .ingest import ITEM_FIELDS

GUIDANCE = "guidance"
PENDING = "registry/pending-approval.json"
PROPOSALS = "registry/tag-proposals.json"
REJECTED_TAGS = "prompts/tags-rejected.json"
TITLE = "Weekly approvals"
INSTRUCTIONS = "Merge to approve. Reword any line or skill freely; your wording is kept. To reject, delete the rule or practice line, the skill folder or the hook file before merging; its items are not proposed again. Waiting items stay candidates."
GH_ERROR = "GitHub CLI approval request failed"
ATTEMPTS = 3



class _GhFailed(RuntimeError):
	pass



def _gh(config, worktree, *args):

	command = config["extract"].get("gh_command") or ["gh"]
	flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0

	try:

		result = subprocess.run([*command, "pr", *args], cwd=worktree, stdin=subprocess.DEVNULL, capture_output=True, timeout=120, creationflags=flags)

	except (OSError, subprocess.TimeoutExpired):
		raise _GhFailed from None

	if result.returncode:
		raise _GhFailed

	return result.stdout.decode("utf-8", errors="replace").strip()



def _pr_state(config, worktree, pr):

	output = _gh(config, worktree, "view", str(pr), "--json", "state,mergedAt")

	try:

		status = json.loads(output)

	except ValueError:
		raise _GhFailed from None

	if not isinstance(status, dict) or status.get("state") not in ("OPEN", "CLOSED", "MERGED"):
		raise _GhFailed

	return "MERGED" if status.get("mergedAt") else status["state"]



def _run(config, root, operation, empty, *, lock):

	directory = gitsync.worktree_state("approvals")
	run_id = uuid.uuid4().hex
	stage = "approvals-" + operation.__name__.removeprefix("_")
	state_path = directory / "state.json"
	machine_path = paths.machine_dir(root) / "state.json"

	with runstate.Lock(directory, run_id, worktree=True) if lock else nullcontext():

		state = runstate.read_json(state_path)
		error = None
		outcome = "failed"

		state.update(run_id=run_id, stage=stage, current=None, updated=paths.now())

		runstate.atomic_json(state_path, state)

		try:

			result = operation(config, root)

			state.setdefault("last_success", {})[stage] = paths.now()

			outcome = "complete"
		except _GhFailed:
			error = GH_ERROR
			outcome = error
			result = empty
		finally:
			state.update(updated=paths.now())

			runstate.atomic_json(state_path, state)

			runstate.log(directory, run_id, stage, None, outcome)

		machine_state = runstate.read_json(machine_path)

		if machine_state.get("approval_error") != error:
			machine_state["approval_error"] = error

			runstate.atomic_json(machine_path, machine_state)

	return result



def _registry_items(worktree):
	return {path.stem: candidates.read(path, ITEM_FIELDS) for path in sorted((worktree / "registry" / "items").glob("*.md"))}



def _settle_items(worktree, ids, result):

	directory = worktree / GUIDANCE
	references = guidance.references(directory)
	# A line or skill reworded into private text holds its items instead of approving them.
	flagged = {location for location, path in guidance._documents(directory) if guidance._private(path.read_text(encoding="utf-8"), allow_code=location.startswith("skills/"))} if directory.exists() else set()

	for item_id in ids:

		item_id = paths.safe_part(item_id)
		path = worktree / "registry" / "items" / f"{item_id}.md"
		item = candidates.read(path, ITEM_FIELDS)
		locations = references.get(item_id, [])

		if not locations:

			row = {field: item[field] for field in ("id", "tags", "capability")}

			runstate.append(worktree / "registry" / "rejected.jsonl", {**row, "ts": paths.now()})

			item.update(status="retired", held_reason="rejected")

			result["rejected"].append(item_id)
		elif flagged.intersection(locations):
			item.update(status="held", held_reason="edited text flagged by privacy lint")

			result["held"].append(item_id)
		else:
			item.update(status="active", held_reason="")

			result["approved"].append(item_id)

		candidates.write(path, item, ITEM_FIELDS)



def _rejected_tag(branch_worktree, branch_ref, relative):

	commit = gitsync.git(branch_worktree, "log", "-1", "--diff-filter=A", "--format=%H", branch_ref, "--", relative)

	return json.loads(gitsync.git(branch_worktree, "show", f"{commit}:{relative}"))



def _settle_tags(worktree, branch_worktree, branch_ref, ids, result):
	if not ids:
		return []

	proposals_path = worktree / PROPOSALS
	proposals = runstate.read_json(proposals_path)
	by_id = {tag["id"]: tag for tag in proposals.get("proposals", ())}
	previous = tags.load(worktree)
	vocabulary = {**previous, "tags": list(previous["tags"])}
	rejected = runstate.read_json(worktree / REJECTED_TAGS, [])
	known = {tag["id"]: tag for tag in previous["tags"]}
	rejected_ids = {tag["id"] for tag in rejected}

	for tag_id in ids:

		relative = f"approvals/tags/{paths.safe_part(tag_id)}.json"
		path = worktree / relative

		if path.exists():

			tag = runstate.read_json(path)

			if not tags._new_tag(tag, set()) or tag["id"] != tag_id:
				raise RuntimeError("Invalid approved tag preview")

			if tag_id not in known:
				vocabulary["tags"].append({**{field: tag[field] for field in tags.TAG_FIELDS}, "status": "active"})
			elif any(known[tag_id][field] != tag[field] for field in tags.TAG_FIELDS):
				raise RuntimeError("Approved tag conflicts with the vocabulary")

			result["approved_tags"].append(tag_id)
		else:
			if tag_id not in rejected_ids:

				proposal = by_id.get(tag_id) or _rejected_tag(branch_worktree, branch_ref, relative)

				rejected.append({"id": tag_id, "label": proposal["label"]})

			result["rejected_tags"].append(tag_id)

	tags.check_append_only(previous, vocabulary)

	changed = []

	if vocabulary != previous:
		runstate.atomic_json(worktree / tags.VOCABULARY, vocabulary)

		changed.append(tags.VOCABULARY)

	if result["rejected_tags"]:
		runstate.atomic_json(worktree / REJECTED_TAGS, rejected)

		changed.append(REJECTED_TAGS)

	if proposals_path.exists():
		runstate.atomic_json(proposals_path, {**proposals, "proposals": [tag for tag in by_id.values() if tag["id"] not in ids]})

	return changed



def _refresh_readme(config, worktree, deferred):

	directory = worktree / GUIDANCE

	if not directory.exists():
		return []

	# Your edits changed the files the README summarises.
	text = guidance.readme(directory, _registry_items(worktree), deferred, config["guidance"])
	path = directory / "README.md"

	if path.exists() and path.read_text(encoding="utf-8") == text:
		return []

	path.write_text(text, encoding="utf-8", newline="\n")

	return [GUIDANCE]



def _settle(config, root):
	for attempt in range(ATTEMPTS):

		main = gitsync.private_worktree(root, config, "approvals-main")

		if not attempt:
			_finish_publication(config, root, main)

		pending = runstate.read_json(main / PENDING)

		if not pending:
			return {"settled": None}

		pr = pending["pr"]
		branch = gitsync.private_worktree(root, config, "approvals-branch")
		status = _pr_state(config, branch, pr)

		if status == "OPEN":
			return {"settled": None}

		result = {"settled": pr, "approved": [], "rejected": [], "held": [], "approved_tags": [], "rejected_tags": []}
		changed = ["registry"]

		if status == "MERGED":

			branch_ref = f"{config['persist']['remote']}/{pending['branch']}"

			_settle_items(main, pending["ids"], result)

			changed.extend(_settle_tags(main, branch, branch_ref, pending["tags"], result))
			changed.extend(_refresh_readme(config, main, pending.get("deferred", [])))

			# Your edits in the PR changed the digest; keep the version and record the new one.
			if release.restamp(main / GUIDANCE) and GUIDANCE not in changed:
				changed.append(GUIDANCE)

			if (main / "approvals").exists():
				shutil.rmtree(main / "approvals")

				changed.append("approvals")

		(main / PENDING).unlink()

		pushed = gitsync.push_head(main, config, f"af: settle approvals PR #{pr}", changed)

		if pushed == "ok":
			return result

		if pushed != "rejected":
			break

	raise RuntimeError("Could not publish approval settlement")



def settle(config, root, *, lock=True) -> dict:
	return _run(config, root, _settle, {"settled": None}, lock=lock)



def _eligible(item):
	return (
		item["status"] == "candidate"
		and any(check["verdict"] == "supported" for check in item["check"].values())
		and count.meets_approval(item["evidence"]["by_machine"], item["scope"])
	)



def _where(item_id, directory):

	locations = guidance.references(directory).get(item_id, [])

	if not locations:
		return "waiting"

	location = locations[0]

	return "always-on rule" if location == "core.md" else "practice" if location == "practices.md" else location.replace("/", " ")



def _body(items, proposals, directory, ids, deferred, tag_ids, settings):

	rules = guidance.core_rules(directory)
	budget = settings["agent_max_tokens"]
	usage = "; ".join(f"{guidance.AGENT_NAMES[agent]} {len([rule for rule in rules if agent in rule['agents']])} rules, about {sum(guidance.tokens(rule['text']) for rule in rules if agent in rule['agents'])} of {budget} tokens" for agent in guidance.AGENTS)
	lines = [
		f"# {TITLE}", "",
		"This PR changes the guidance folder: what your agents load. Start with its README, which lists per agent what is always on, which skills load on demand and what is waiting.", "",
		f"Always-on budget: {usage}. Skills: {len(guidance.skills(directory))}. Hook specs: {len(guidance.hooks(directory))}.", "",
		"## Items in this proposal", "",
	]
	held = [f"- {item['id']} | {item['held_reason']}" for item in items.values() if item["status"] == "held"]

	for item_id in ids:
		if item_id in items:

			item = items[item_id]
			totals = item["evidence"]["totals"]
			verdicts = ", ".join(f"{machine}={check['verdict']}" for machine, check in sorted(item["check"].items()))

			lines.append(f"- {item_id} | {_where(item_id, directory)} | {totals['parents']} parents | {totals['projects']} projects | {totals['machines']} machines | {verdicts}")

	if deferred:
		lines.extend(["", "## Waiting", *(f"- {entry['id']} | {entry['reason']}" for entry in deferred)])

	if tag_ids:
		lines.extend(["", "## Proposed tags", *(f"- {tag_id} | {proposals[tag_id]['polarity']} | {proposals[tag_id]['sessions']} sessions" for tag_id in tag_ids if tag_id in proposals)])

	if held:
		lines.extend(["", "## Held conflicts", *held])

	try:
		lines.extend(["", "## Guidance in use", *guidance_usage.markdown(guidance_usage.report(directory.parent)).splitlines()])
	except Exception:
		# The usage view is informative; a gap in it must not block the approval PR.
		pass

	lines.extend(["", INSTRUCTIONS])

	body = "\n".join(" ".join(line.split()) for line in lines if not privacy.findings(line)) + "\n"

	if privacy.findings(body):
		raise RuntimeError("Approval PR body failed privacy lint")

	return body



def _fresh_branch(worktree, remote, opened):

	iso = date.fromisoformat(opened[:10]).isocalendar()
	stem = f"af/approvals-{iso.year}-W{iso.week:02}"
	refs = gitsync.git(worktree, "ls-remote", "--heads", remote, f"refs/heads/{stem}", f"refs/heads/{stem}-*")
	used = {line.split()[1].removeprefix("refs/heads/") for line in refs.splitlines()}
	branch = stem
	suffix = 2

	while branch in used:
		branch = f"{stem}-{suffix}"
		suffix += 1

	return branch



def _tree(directory):
	return {path.relative_to(directory).as_posix(): path.read_bytes() for path in sorted(directory.rglob("*")) if path.is_file()} if directory.exists() else {}



def _compose_items(items, pending, current):

	referenced = guidance.references(current)
	# A pending item you removed from the open PR is not composed back in; settlement rejects it.
	removed = {item_id for item_id in pending.get("ids", ()) if item_id not in referenced}

	return {item_id: item for item_id, item in items.items() if (item["status"] == "active" or _eligible(item)) and item_id not in removed}



def _base_release(worktree, remote):

	default = gitsync._remote_branch(worktree, remote)

	try:
		return json.loads(gitsync.git(worktree, "show", f"{remote}/{default}:{GUIDANCE}/{release.MANIFEST}"))
	except (RuntimeError, ValueError):
		return None



def _push_guidance(config, root, worktree, pending, items, proposals, opened, compose):

	remote = config["persist"]["remote"]
	staging = gitsync.worktree_state("approvals") / "compose" / GUIDANCE

	for attempt in range(ATTEMPTS):
		if attempt:
			worktree = gitsync.private_worktree(root, config, "approvals-branch")

		if pending:

			branch = pending["branch"]

			gitsync.git(worktree, "checkout", "--detach", f"{remote}/{branch}")
		else:
			branch = _fresh_branch(worktree, remote, opened)

		target = worktree / GUIDANCE
		composed = None

		# Compose against the branch as it is now, so edits made in the open PR are kept.
		if compose:

			composed = guidance.compose(config, worktree, _compose_items(items, pending, target), target, staging)

			if target.exists():
				shutil.rmtree(target)

			shutil.copytree(staging, target)

			# Compose never writes the manifest; without it CI and sync reject the merged guidance.
			release.stamp(target, _base_release(worktree, remote))

		for tag in proposals:

			path = worktree / "approvals" / "tags" / f"{paths.safe_part(tag['id'])}.json"

			if not pending or not path.exists():
				runstate.atomic_json(path, {field: tag[field] for field in tags.TAG_FIELDS})

		changed = [name for name in (GUIDANCE, "approvals") if (worktree / name).exists() or gitsync.git(worktree, "ls-files", "--", name)]

		if changed:
			gitsync.git(worktree, "add", "--all", "--", *changed)

		if changed and gitsync.git(worktree, "diff", "--cached", "--name-only", "--", *changed):
			gitsync.git(worktree, "commit", "-m", "af: prepare weekly approvals", "--", *changed)

		# Composing may change nothing, for example when every new item waits and the README already says so.
		if not pending and gitsync.git(worktree, "rev-list", "--count", f"{remote}/{gitsync._remote_branch(worktree, remote)}..HEAD") == "0":
			return worktree, None, composed

		if gitsync.push_ref(worktree, remote, f"refs/heads/{branch}") == "ok":
			return worktree, branch, composed

	raise RuntimeError("Could not publish approval previews")



def _publish_pending(config, root, main, prior_pr, pending):
	for attempt in range(ATTEMPTS):
		if attempt:
			main = gitsync.private_worktree(root, config, "approvals-main")

		current = runstate.read_json(main / PENDING)

		if current.get("pr") not in (prior_pr, pending["pr"]):
			raise RuntimeError("Pending approval PR changed during publication")

		value = {
			**pending,
			"ids": list(dict.fromkeys([*current.get("ids", ()), *pending["ids"]])),
			"tags": list(dict.fromkeys([*current.get("tags", ()), *pending["tags"]])),
		}

		runstate.atomic_json(main / PENDING, value)

		pushed = gitsync.push_head(main, config, f"af: record approvals PR #{pending['pr']}", [PENDING])

		if pushed == "ok":
			return

		if pushed != "rejected":
			break

	raise RuntimeError("Could not publish pending approval PR")



def _finish_publication(config, root, main):

	journal = gitsync.worktree_state("approvals") / "publication.json"
	saved = runstate.read_json(journal)

	if not saved:
		return None

	pending = saved["pending"]
	prior_pr = saved["prior_pr"]
	result = saved["result"]

	if not (main / PENDING).exists():
		# A push may have succeeded before a crash, and another run may have settled it.
		if prior_pr is not None or gitsync.git(main, "log", "-1", "--format=%H", f"--grep=^af: record approvals PR #{pending['pr']}$", "--", PENDING):
			journal.unlink()

			return None

	_publish_pending(config, root, main, prior_pr, pending)

	journal.unlink()

	return result



def _save_pr(config, worktree, branch, prior_pr, body):

	remote = config["persist"]["remote"]
	default = gitsync._remote_branch(worktree, remote)

	with tempfile.TemporaryDirectory(prefix="af-pr-", dir=worktree) as directory:

		path = Path(directory) / "body.md"

		path.write_text(body, encoding="utf-8")

		if prior_pr is not None:
			_gh(config, worktree, "edit", str(prior_pr), "--body-file", str(path))

			return prior_pr

		output = _gh(config, worktree, "create", "--base", default, "--head", branch, "--title", TITLE, "--body-file", str(path))
		match = re.search(r"https?://[^\s]+/pull/([1-9]\d*)(?=\s|$)", output)

		if match is None:
			raise _GhFailed

		return int(match[1])



def _open_or_update(config, root):

	main = gitsync.private_worktree(root, config, "approvals-main")
	recovered = _finish_publication(config, root, main)

	if recovered is not None:
		return recovered

	pending = runstate.read_json(main / PENDING)
	prior_pr = pending.get("pr")
	branch_worktree = None
	items = _registry_items(main)
	proposals = {tag["id"]: tag for tag in runstate.read_json(main / PROPOSALS).get("proposals", ())}
	existing_ids = pending.get("ids", [])
	existing_tags = pending.get("tags", [])
	settled = guidance.references(main / GUIDANCE)
	waiting = {entry["id"] for entry in pending.get("deferred", ())}
	# New means eligible and not yet in the guidance, the open PR or its waiting list.
	added = [item_id for item_id, item in items.items() if _eligible(item) and item_id not in existing_ids and item_id not in waiting and item_id not in settled]
	tags_added = [tag for tag_id, tag in proposals.items() if tag_id not in existing_tags]

	if prior_pr is not None:
		branch_worktree = gitsync.private_worktree(root, config, "approvals-branch")

		if _pr_state(config, branch_worktree, prior_pr) != "OPEN":
			return {"pr": None, "added": 0}

	if not added and not tags_added:
		return {"pr": prior_pr, "added": 0}

	if branch_worktree is None:
		branch_worktree = gitsync.private_worktree(root, config, "approvals-branch")

	opened = pending.get("opened") or paths.now()
	branch_worktree, branch, composed = _push_guidance(config, root, branch_worktree, pending, items, tags_added, opened, bool(added))

	if branch is None:
		return {"pr": prior_pr, "added": 0}

	directory = branch_worktree / GUIDANCE
	placed = [item_id for item_id in (composed or {}).get("placed", ()) if items.get(item_id, {}).get("status") == "candidate"]
	deferred = (composed or {}).get("deferred", pending.get("deferred", []))
	ids = list(dict.fromkeys([*existing_ids, *placed]))
	tag_ids = [*existing_tags, *(tag["id"] for tag in tags_added)]
	body = _body(items, proposals, directory, ids, deferred, tag_ids, config["guidance"])
	pr = _save_pr(config, branch_worktree, branch, prior_pr, body)
	result = {"pr": pr, "branch": branch, "added": len([item_id for item_id in placed if item_id not in existing_ids]), "waiting": len(deferred), "tags_added": len(tags_added)}

	if composed:
		result.update(compose_calls=composed["calls"], compose_cost_usd=composed["cost_usd"])

	next_pending = {"pr": pr, "branch": branch, "ids": ids, "deferred": deferred, "tags": tag_ids, "opened": opened}
	journal = gitsync.worktree_state("approvals") / "publication.json"

	runstate.atomic_json(journal, {"pending": next_pending, "prior_pr": prior_pr, "result": result})

	return _finish_publication(config, root, main)



def open_or_update(config, root, *, lock=True) -> dict:
	return _run(config, root, _open_or_update, {"pr": None, "added": 0}, lock=lock)
