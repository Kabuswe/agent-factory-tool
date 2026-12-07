"""Is approved guidance being used? Measured only from captured sessions; agents are never asked to report.

The unit is a work day: one project on one day. Claude and Codex working on the same project on the same
day count once, so handing work between agents or splitting it across subagents does not inflate counts.
"""

import subprocess
from datetime import date, timedelta

from . import candidates, count, export, guidance, paths, render, runstate, skill_traces, tags, trace_events, trace_store, triage

USAGE = "usage.json"
VERSION = 1
KEEP_DAYS = 120
WINDOW_DAYS = 28
MIN_UNITS = 20
# Trace coverage that can see tool and skill calls.
MEASURED = ("structured", "partial")



def _unit(entry, config):

	project = entry.get("project_label") or "unknown"

	# Counts always use a project hash, never an allowlisted name.
	if project != "unknown" and not count.PROJECT_HASH.fullmatch(project):
		project = export.project_label(project, {"projects": {**config["projects"], "allow": []}})

	return f"{project}:{(entry.get('started') or '')[:10]}"



def _skill_ids(root):
	return {trace_events.opaque("skill", render.PREFIX + skill["name"]): skill["name"] for skill in guidance.skills(root / "guidance")}



def collect(config, root, *, today=None) -> dict:
	"""Write this machine's usage.json: work days per loaded skill and per tag, plus what could be measured."""

	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	cutoff = ((today or date.today()) - timedelta(days=KEEP_DAYS)).isoformat()
	skill_ids = _skill_ids(root)
	home, local = trace_store.local_path(root)
	cap = min(config["triage"]["max_raw_bytes"], trace_store.MAX_RAW_BYTES)
	traced, skills, providers = set(), {}, {}

	for row in skill_traces.inspect(directory, home, local, machine, cap):

		entry, trace = row["entry"], row["trace"]
		provider = entry["provider"]
		state = providers.setdefault(provider, {"sessions": 0, "measured": 0})

		if (entry.get("started") or "")[:10] < cutoff:
			continue

		state["sessions"] += 1

		if not trace or trace.get("coverage") not in MEASURED:
			continue

		state["measured"] += 1
		unit = _unit(entry, config)

		traced.add(unit)

		for event in trace["events"]:
			name = skill_ids.get(event["component_id"]) if event["component_kind"] == "skill" else None

			if name:
				skills.setdefault(name, set()).add(unit)

	vocabulary = tags.load(root)
	known = {tag["id"] for tag in vocabulary["tags"]}
	triaged, tagged = set(), {}

	for entry in triage.latest_entries(directory):

		if (entry.get("started") or "")[:10] < cutoff:
			continue

		saved = tags._current_tags({**entry, "ledger_version": entry["version"]}, vocabulary["version"])

		if saved is None:
			continue

		unit = _unit(entry, config)

		triaged.add(unit)

		for polarity in tags.POLARITIES:
			for _, tag_id in saved.get(polarity, ()):
				if tag_id in known:
					tagged.setdefault(tag_id, set()).add(unit)

	data = {
		"version": VERSION, "machine": machine, "updated": paths.now(),
		"providers": providers, "traced": sorted(traced), "triaged": sorted(triaged),
		"skills": {name: sorted(units) for name, units in sorted(skills.items())},
		"tags": {tag_id: sorted(units) for tag_id, units in sorted(tagged.items())},
	}

	runstate.atomic_json(directory / USAGE, data)

	return {"machine": machine, "traced": len(traced), "triaged": len(triaged), "skills_seen": len(skills)}



def _day(unit):
	return unit.rsplit(":", 1)[1]



def _first_seen(root, item_ids):
	"""The date the rule first appeared in guidance/core.md, from the data repo's history."""

	dates = []

	for item_id in item_ids:

		result = subprocess.run(["git", "log", "--reverse", "--format=%cs", "-S", item_id, "--", "guidance/core.md"], cwd=root, capture_output=True, text=True, timeout=60)
		lines = result.stdout.split()

		if result.returncode == 0 and lines:
			dates.append(lines[0])

	return min(dates) if dates else None



def _rate(units, triaged, start, end):

	pool = {unit for unit in triaged if start <= _day(unit) < end}

	return len(units & pool), len(pool)



def report(root, *, today=None) -> dict:
	"""Merge every machine's usage.json into one view of skills loaded and rules working."""

	today = today or date.today()
	since = (today - timedelta(days=WINDOW_DAYS)).isoformat()
	end = (today + timedelta(days=1)).isoformat()
	traced, triaged, skill_units, tag_units, providers = set(), set(), {}, {}, {}

	for path in sorted((root / "machines").glob(f"*/{USAGE}")):

		data = runstate.read_json(path, {})

		if data.get("version") != VERSION:
			continue

		traced.update(data["traced"])
		triaged.update(data["triaged"])

		for name, units in data["skills"].items():
			skill_units.setdefault(name, set()).update(units)

		for tag_id, units in data["tags"].items():
			tag_units.setdefault(tag_id, set()).update(units)

		for provider, state in data["providers"].items():
			total = providers.setdefault(provider, {"sessions": 0, "measured": 0})
			total["sessions"] += state["sessions"]
			total["measured"] += state["measured"]

	window = {unit for unit in traced if _day(unit) >= since}
	skills = []

	for skill in guidance.skills(root / "guidance"):

		units = skill_units.get(skill["name"], set())
		recent = {unit for unit in units if _day(unit) >= since}
		last = max((_day(unit) for unit in units), default=None)
		state = "not measured" if not window else "in use" if recent else "not loaded"

		skills.append({"skill": skill["name"], "work_days": len(recent), "last": last, "state": state})

	items = {path.stem: candidates.read(path, ("tags",)) for path in sorted((root / "registry" / "items").glob("*.md"))} if (root / "registry" / "items").exists() else {}
	friction = {tag["id"] for tag in tags.load(root)["tags"] if tag["polarity"] == "friction"}
	rules = []

	for rule in guidance.core_rules(root / "guidance"):

		targets = sorted({tag for item_id in rule["items"] for tag in items.get(item_id, {}).get("tags", []) if tag in friction})
		started = _first_seen(root, rule["items"])
		units = set().union(*(tag_units.get(tag, set()) for tag in targets)) if targets else set()
		row = {"theme": rule["theme"], "rule": rule["text"], "targets": targets, "since": started, "before": None, "after": None, "state": "no target tags"}

		if targets and started:

			before_start = (date.fromisoformat(started) - timedelta(days=WINDOW_DAYS)).isoformat()
			before = _rate(units, triaged, before_start, started)
			after = _rate(units, triaged, started, end)
			row.update(before=before, after=after)

			if min(before[1], after[1]) < MIN_UNITS:
				row["state"] = "too few sessions"
			else:
				old, new = before[0] / before[1], after[0] / after[1]
				row["state"] = "working" if new <= old * 0.8 else "not working yet" if new >= old else "no clear change"
		elif targets:
			row["state"] = "no history"

		rules.append(row)

	blind = sorted(provider for provider, state in providers.items() if state["sessions"] and not state["measured"])

	return {"window_days": WINDOW_DAYS, "work_days": len(window), "not_measured": blind, "skills": skills, "rules": rules}



def markdown(result) -> str:
	"""A short section for STATUS.md and the approval PR."""

	blind = f"; not measured: {', '.join(result['not_measured'])}" if result["not_measured"] else ""
	lines = [f"Last {result['window_days']} days: {result['work_days']} work days traced{blind}. A work day is one project on one day, whichever agents worked on it.", ""]

	if result["skills"]:
		lines += ["| Skill | Work days loaded | Last loaded | State |", "|---|---|---|---|"]
		lines += [f"| {row['skill']} | {row['work_days']} | {row['last'] or 'never'} | {row['state']} |" for row in result["skills"]]
		lines.append("")

	if result["rules"]:

		def rate(pair):
			return f"{pair[0]} / {pair[1]}" if pair else "-"

		lines += ["| Rule (section) | Since | Before | After | State |", "|---|---|---|---|---|"]
		lines += [f"| {row['theme']} | {row['since'] or '-'} | {rate(row['before'])} | {rate(row['after'])} | {row['state']} |" for row in result["rules"]]
		lines += ["", "Before and After count work days with the rule's target friction tags, out of work days triaged. A drop is a signal, not proof."]

	return "\n".join(lines)



def weekly(config, root) -> dict:
	"""Weekly step: scan new traces locally (no model calls), then write usage.json. Never fails the week."""

	try:
		scan = skill_traces.run(config, root).get("scan", {})

		return {**collect(config, root), "scanned": scan.get("completed", 0)}
	except Exception as exc:
		return {"error": type(exc).__name__}
