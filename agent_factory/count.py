"""Count local tag evidence and apply the drafting and approval bars."""

import math
import re
import uuid
from contextlib import nullcontext

from . import export, paths, runstate, tags, triage

PROJECT_HASH = re.compile(r"p-[0-9a-f]{10}")
EVIDENCE_LISTS = ("sessions", "parents", "projects", "corrected")
# The evidence recorded per drafted tag; a change in any of these can justify a redraft.
SNAPSHOT_LISTS = ("parents", "projects", "corrected")
REDRAFT_CHANGE = 0.25



def parent_key(entry) -> str:

	parent = entry.get("parent_session_id")

	if parent:
		return parent

	if entry.get("is_helper"):

		project = entry.get("project_label") or "unknown"
		day = (entry.get("started") or "unknown")[:10]

		return f"helper:{project}:{day}"

	return entry["session_id"]



def _count_tags(config, directory, vocabulary):

	by_id = {tag["id"]: tag for tag in vocabulary["tags"]}
	phrases = {"tagged": 0, "other": 0}
	evidence = {}

	for entry in triage.latest_entries(directory):

		try:
			facet = runstate.read_json(triage.facet_path(entry))
		except ValueError:
			continue

		if not isinstance(facet, dict) or facet.get("ledger_version") != entry["version"]:
			continue

		saved = tags._current_tags({**entry, "ledger_version": entry["version"]}, vocabulary["version"])

		if saved is None:
			continue

		assigned = set()

		for polarity in tags.POLARITIES:
			for _, tag_id in saved.get(polarity, ()):
				if tag_id == "other":
					phrases["other"] += 1
				elif tag_id in by_id:
					phrases["tagged"] += 1

					assigned.add(tag_id)

		session = entry["session_id"]
		provider = entry["provider"]
		project = entry.get("project_label")

		# Export can publish an allowlisted name. Counts always use a project hash.
		if project and not PROJECT_HASH.fullmatch(project):
			project = export.project_label(project, {"projects": {**config["projects"], "allow": []}})

		parent = parent_key({**entry, "project_label": project})

		for tag_id in assigned:

			tag = by_id[tag_id]
			row = evidence.setdefault(tag_id, {
				"polarity": tag["polarity"],
				"status": tag["status"],
				**{field: set() for field in EVIDENCE_LISTS},
				"providers": {},
			})
			providers = row["providers"]

			row["sessions"].add(session)

			row["parents"].add(parent)

			if project:
				row["projects"].add(project)

			if facet.get("user_corrections", 0) > 0:
				row["corrected"].add(session)

			providers[provider] = providers.get(provider, 0) + 1

	for row in evidence.values():
		for field in EVIDENCE_LISTS:
			row[field] = sorted(row[field])

	return phrases, evidence



def tally(config, root, *, lock=True) -> dict:
	"""Rebuild the machine's evidence snapshot from current facets and tags."""

	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	run_id = uuid.uuid4().hex
	state_path = directory / "state.json"

	with runstate.Lock(directory, run_id) if lock else nullcontext():

		state = runstate.read_json(state_path)

		state.update(run_id=run_id, stage="count", current=None, updated=paths.now())

		runstate.atomic_json(state_path, state)

		try:

			vocabulary = tags.load(root)
			phrases, evidence = _count_tags(config, directory, vocabulary)
			counts = {"updated": paths.now(), "machine": machine, "tags_version": vocabulary["version"], "phrases": phrases, "tags": evidence}

			runstate.atomic_json(directory / "tag-counts.json", counts)

			state.setdefault("last_success", {})["count"] = counts["updated"]

			runstate.log(directory, run_id, "count", None, f"complete: {len(evidence)} tags")
		finally:
			state.update(updated=paths.now())

			runstate.atomic_json(state_path, state)

	return counts



def snapshot(evidence) -> dict:
	return {field: sorted(evidence[field]) for field in SNAPSHOT_LISTS}



def _moved(current, previous, change) -> bool:

	current = set(current)
	previous = set(previous)
	needed = max(1, math.ceil(change * len(previous)))

	return len(current - previous) >= needed or len(previous - current) >= needed



def redraft_reason(evidence, drafted, change=REDRAFT_CHANGE) -> str | None:
	"""Why a tag that clears the draft bar needs a new draft, or None when its last draft still stands."""

	if drafted is None:
		return "new"

	# Legacy state recorded parents only.
	if isinstance(drafted, list):
		return "parents" if _moved(evidence["parents"], drafted, change) else None

	if evidence["corrected"] and not drafted.get("corrected"):
		return "first-correction"

	for field in SNAPSHOT_LISTS:
		if _moved(evidence[field], drafted.get(field, ()), change):
			return field

	return None



def drafting_due(counts, previous, change=REDRAFT_CHANGE) -> list[str]:

	drafted = previous.get("drafted", {})
	due = []

	for tag_id, evidence in counts["tags"].items():

		parents = evidence["parents"]
		clears_bar = len(parents) >= 2 or (evidence["polarity"] == "friction" and bool(evidence["corrected"]))

		if evidence["status"] == "active" and clears_bar and redraft_reason(evidence, drafted.get(tag_id), change):
			due.append(tag_id)

	return sorted(due)



def upgrade_extract_state(state, counts) -> int:
	"""Replace legacy parent lists with full snapshots where they still match the counts exactly."""

	drafted = state.get("drafted", {})
	upgraded = 0

	for tag_id, value in drafted.items():

		evidence = counts["tags"].get(tag_id)

		if isinstance(value, list) and evidence is not None and sorted(value) == sorted(evidence["parents"]):
			drafted[tag_id] = snapshot(evidence)

			upgraded += 1

	return upgraded



def load_extract_state() -> dict:
	return runstate.read_json(paths.home() / "extract-state.json")



def save_extract_state(state) -> None:
	runstate.atomic_json(paths.home() / "extract-state.json", state)



def meets_approval(evidence_by_machine, scope) -> bool:

	parents = sum(len(set(evidence["parents"])) for evidence in evidence_by_machine.values())
	projects = {project for evidence in evidence_by_machine.values() for project in evidence["projects"]}

	return parents >= 2 and (scope != "global" or len(projects) >= 2)
