"""Merge published candidates and counts in a private Git worktree."""

import hashlib
import json
import uuid
from contextlib import nullcontext
from functools import partial
from itertools import chain

from . import candidates, count, gitsync, paths, runstate, stage, tags
from .inventory import word_overlap

ITEM_FIELDS = ("id", "status", "kind", "capability", "trigger", "scope", "renders_to", "supersedes", "tags", "evidence", "check", "prompt_versions", "held_reason")
GUIDANCE_FIELDS = ("kind", "capability", "trigger", "scope")
REPLACEMENT_FIELDS = (*GUIDANCE_FIELDS, "renders_to", "body")
COVERING = {"duplicate", "subsumed"}
OUTCOMES = ("new", "merged", "replaced", "superseding", "held", "covered", "rejected_match", "skipped")
REGISTRY = "registry"



SHORTLIST = 8
# Agents that load each render target; status-md is read by people, not agents.
TARGET_HARNESSES = {"claude-md": {"claude"}, "agents-md": {"codex"}, "copilot-instructions": {"copilot"}, "gemini-md": {"gemini"}, "skill": {"claude", "codex", "gemini"}, "hook": {"claude"}, "agent": {"claude"}, "status-md": set()}



def shortlist(candidate, items, inventory) -> list[dict]:

	trigger = " ".join(candidate["trigger"].casefold().split())
	candidate_tags = set(candidate["tags"])
	text = f'{candidate["capability"]} {candidate["trigger"]}'
	matches = []

	# Paraphrases share few words, so the judge sees the nearest entries rather than those above a cutoff.
	for entry in chain(items, inventory):
		if entry.get("status") == "retired":
			continue

		score = word_overlap(text, f'{entry["capability"]} {entry.get("trigger", "")}')
		same_tag = "source" not in entry and candidate_tags.intersection(entry.get("tags", ()))
		same_trigger = trigger and trigger == " ".join(entry.get("trigger", "").casefold().split())
		forced = bool(same_tag or entry.get("id") == candidate["id"] or same_trigger)

		if forced or score > 0:
			matches.append((forced, score, entry))

	return [entry for _, _, entry in sorted(matches, key=lambda match: (not match[0], -match[1]))[:SHORTLIST]]



def uncovered_targets(candidate, entry) -> list[str]:

	# An installed entry covers a target only when it loads in every agent that target reaches.
	harnesses = set(entry.get("harnesses") or set().union(*TARGET_HARNESSES.values()))

	return [target for target in candidate["renders_to"] if not TARGET_HARNESSES.get(target, set()) <= harnesses]



def _with_evidence(item, by_machine):

	totals = {
		"parents": sum(len(set(block["parents"])) for block in by_machine.values()),
		"sessions": sum(len(set(block["sessions"])) for block in by_machine.values()),
		"projects": len({project for block in by_machine.values() for project in block["projects"]}),
		"machines": len(by_machine),
	}

	return {**item, "evidence": {"by_machine": by_machine, "totals": totals}}



def merge_evidence(item, machine, evidence) -> dict:

	block = {field: sorted(set(evidence.get(field, ()))) for field in count.EVIDENCE_LISTS}
	by_machine = {**item.get("evidence", {}).get("by_machine", {}), machine: block}

	block["refs"] = list(evidence.get("refs", ()))

	return _with_evidence(item, by_machine)



def _recount(item, counts):

	by_machine = {}

	for machine, block in item["evidence"]["by_machine"].items():

		machine_counts = counts.get(machine, {})
		rows = [machine_counts.get(tag, {}) for tag in item["tags"]]

		by_machine[machine] = {field: sorted({value for row in rows for value in row.get(field, ())}) for field in count.EVIDENCE_LISTS}
		by_machine[machine]["refs"] = block["refs"]

	return _with_evidence(item, by_machine)



def _guidance(entry):

	fields = (*GUIDANCE_FIELDS, "body") if "source" not in entry else GUIDANCE_FIELDS

	return {field: entry.get(field, "") for field in fields}



def _target(entry):
	return entry["source"] if "source" in entry else entry["id"]



def _read_rows(path):
	if not path.exists():
		return []

	return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]



def _outcome(pairs, frozen):
	for entry, verdict in pairs:
		if "source" in entry and verdict in COVERING:
			return "covered", entry

	for entry, verdict in pairs:
		if verdict == "conflicts":
			return "held", entry

	for entry, verdict in pairs:
		if "source" not in entry and verdict in COVERING:
			return "merged", entry

	for entry, verdict in pairs:
		if verdict == "subsumes" and "source" not in entry and entry["status"] != "active" and entry["id"] not in frozen:
			return "replaced", entry

	for entry, verdict in pairs:
		if verdict == "subsumes":
			return "superseding", entry

	return "new", None



def _combine_proposals(first, second):
	first["sessions"] += second["sessions"]

	first["machines"] = sorted(set(first["machines"]) | set(second["machines"]))



def _group_proposals(proposals, groups):

	used = set()
	dropped = set()

	for group in groups:
		if not isinstance(group, list):
			continue

		indices = [n - 1 for n in dict.fromkeys(n for n in group if type(n) is int) if 1 <= n <= len(proposals) and n - 1 not in used]

		if not indices:
			continue

		first, *rest = indices

		used.update(indices)

		for index in rest:
			_combine_proposals(proposals[first], proposals[index])

			dropped.add(index)

	return [proposal for index, proposal in enumerate(proposals) if index not in dropped]



class _Ingest:
	def __init__(self, config, worktree):

		self.config = config
		self.worktree = worktree
		self.directory = worktree / REGISTRY
		self.machines = sorted(path for path in (worktree / "machines").glob("*") if path.is_dir())
		self.candidate_paths = [(machine.name, path) for machine in self.machines for path in sorted((machine / "candidates").glob("*.md"))]
		self.items = {path.stem: candidates.read(path, ITEM_FIELDS) for path in sorted((self.directory / "items").glob("*.md"))}
		self.inventory = [row for machine in self.machines for row in _read_rows(machine / "inventory.jsonl")]
		self.counts = {machine.name: runstate.read_json(machine / "tag-counts.json").get("tags", {}) for machine in self.machines}
		self.rejected = _read_rows(self.directory / "rejected.jsonl")
		self.frozen = set(runstate.read_json(self.directory / "pending-approval.json").get("ids", ()))
		self.decisions = self.directory / "decisions.jsonl"
		self.seen = {(row["machine"], row["tag"], row["fingerprint"]) for row in _read_rows(self.decisions)}
		self.placed = {}
		self.families = {}
		self.result = {"candidates": len(self.candidate_paths), **dict.fromkeys(OUTCOMES, 0)}



	def _judge(self, name, payload):
		return tags._model_call(self.config, self.worktree, name, self.config["extract"]["judge_model"], payload)



	def _decide(self, key, candidate, outcome, target):

		machine, tag, fingerprint = key
		candidate_id = candidate["id"]

		if candidates._flagged(candidate_id):
			candidate_id = tag

		runstate.append(self.decisions, {"ts": paths.now(), "machine": machine, "tag": tag, "candidate_id": candidate_id, "fingerprint": fingerprint, "outcome": outcome, "target": target})

		self.placed[key] = (outcome, target)
		self.result[outcome.replace("-", "_")] += 1



	def _apply(self, key, candidate, pairs):

		narrowed = []

		# An installed entry that reaches only some of the candidate's agents narrows it to the rest.
		for entry, verdict in pairs:
			if "source" in entry and verdict in COVERING:

				remaining = [target for target in candidate["renders_to"] if target in uncovered_targets(candidate, entry)]

				if remaining:
					candidate = {**candidate, "renders_to": remaining}
					verdict = "distinct"

			narrowed.append((entry, verdict))

		outcome, entry = _outcome(narrowed, self.frozen)
		machine = key[0]

		if outcome == "covered":
			self._decide(key, candidate, outcome, _target(entry))

			return

		if outcome in {"merged", "replaced"}:

			item = {**entry, "tags": sorted(set(entry["tags"]) | set(candidate["tags"]))}

			if outcome == "replaced":
				item.update({field: candidate[field] for field in REPLACEMENT_FIELDS})
		else:

			item = {**candidate, "status": "candidate", "held_reason": "", "check": {}, "evidence": {"by_machine": {}}}

			if outcome == "held":
				item.update(status="held", held_reason=f"conflicts with {_target(entry)}")
			elif outcome == "superseding":
				item["supersedes"] = list(dict.fromkeys([*item["supersedes"], _target(entry)]))

			for suffix in range(2, len(self.items) + 3):
				if item["id"] not in self.items:
					break

				item["id"] = f"{candidate['id']}-{suffix}"

		item["check"] = {**item["check"], machine: candidate["check"]}

		if candidate["check"].get("verdict") == "supported":
			item = merge_evidence(item, machine, {"refs": candidate["evidence"].get("refs", ())})

		item = _recount(item, self.counts)

		if candidates._flagged(item):
			self._decide(key, candidate, "held", "privacy")

			return

		item_id = paths.safe_part(item["id"])

		self.items[item_id] = item

		self._decide(key, candidate, outcome, item_id)



	def _judge_candidate(self, key, candidate, matches):

		payload = {"candidate": _guidance(candidate), "entries": [{"n": n, **_guidance(entry)} for n, entry in enumerate(matches, 1)]}
		output, metrics = self._judge("judge", payload)
		pairs = tags._records(output, "pairs")

		if pairs is None:
			return {**metrics, "outcome": "partial"}

		verdicts = {pair["n"]: pair.get("verdict") for pair in pairs if isinstance(pair, dict) and type(pair.get("n")) is int}

		self._apply(key, candidate, [(entry, verdicts.get(n, "distinct")) for n, entry in enumerate(matches, 1)])

		return metrics



	def _proposal_job(self):

		path = self.directory / "tag-proposals.json"
		prompts = self.worktree / "prompts"
		approved = runstate.read_json(prompts / "tags.json").get("tags", [])
		rejected = runstate.read_json(prompts / "tags-rejected.json", [])
		blocked = {tag["id"] for tag in approved + rejected}
		proposals = {}
		inputs = set()

		for machine in self.machines:
			for row in runstate.read_json(machine / "tag-proposals.json").get("proposals", ()):

				tag_id = row["id"]
				key = (machine.name, tag_id, row["sessions"])
				proposal = {field: row[field] for field in tags.TAG_FIELDS}

				if tag_id in blocked or key in inputs or candidates._flagged(proposal):
					continue

				inputs.add(key)

				totals = proposals.setdefault(tag_id, {**proposal, "sessions": 0, "machines": []})

				_combine_proposals(totals, {"sessions": row["sessions"], "machines": [machine.name]})

		if not inputs and not path.exists():
			return

		fingerprint = hashlib.sha256(json.dumps(sorted(inputs)).encode("utf-8")).hexdigest()

		if runstate.read_json(path).get("inputs") == fingerprint:
			return

		rows = list(proposals.values())

		if len(rows) < 2:
			runstate.atomic_json(path, {"inputs": fingerprint, "proposals": rows})

			return

		def work():

			payload = {"proposals": [{"n": n, **{field: row[field] for field in tags.TAG_FIELDS}} for n, row in enumerate(rows, 1)]}
			output, metrics = self._judge("judge-tags", payload)
			groups = tags._records(output, "groups")

			if groups is None:
				return {**metrics, "outcome": "partial"}

			runstate.atomic_json(path, {"inputs": fingerprint, "proposals": _group_proposals(rows, groups)})

			return metrics

		return ["tag-proposals", fingerprint], work



	def _group_families(self, pending):

		payload = {"candidates": [{"n": n, **{field: candidate[field] for field in GUIDANCE_FIELDS}} for n, (_, candidate) in enumerate(pending, 1)]}
		output, metrics = self._judge("judge-families", payload)
		groups = tags._records(output, "groups")

		if groups is None:
			return {**metrics, "outcome": "partial"}

		used = set()

		for group in groups:

			members = [n - 1 for n in dict.fromkeys(group if isinstance(group, list) else ()) if type(n) is int and 1 <= n <= len(pending) and n - 1 not in used]

			used.update(members)

			# The first member states the family's general form and becomes the item.
			for index in members[1:]:
				self.families[pending[index][0]] = pending[members[0]][0]

		return metrics



	def _judged(self, key, candidate):

		matches = shortlist(candidate, self.items.values(), self.inventory)

		if matches:
			yield key, partial(self._judge_candidate, key, candidate, matches)
		else:
			self._apply(key, candidate, [])



	def jobs(self):

		pending = []

		for machine, path in self.candidate_paths:

			fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
			key = (machine, path.stem, fingerprint)

			if key in self.seen:
				self.result["skipped"] += 1

				continue

			candidate = candidates.read(path)
			rejected = next((row for row in self.rejected if row["id"] == candidate["id"] or set(candidate["tags"]).intersection(row["tags"])), None)

			if rejected is not None:
				self._decide(key, candidate, "rejected-match", rejected["id"])

				continue

			pending.append((key, candidate))

		# Word overlap misses paraphrases, so one call groups new candidates into families first.
		if len(pending) > 1:
			yield ["families", hashlib.sha256(json.dumps(sorted(key for key, _ in pending)).encode("utf-8")).hexdigest()[:16]], partial(self._group_families, pending)

		leads = set(self.families.values())

		# Leads first, then their members while the lead's outcome is known, then unrelated candidates.
		for key, candidate in sorted(pending, key=lambda pair: 0 if pair[0] in leads else 1 if pair[0] in self.families else 2):

			lead = self.families.get(key)
			outcome, target = self.placed.get(lead, (None, None))

			if target in self.items:
				self._apply(key, candidate, [(self.items[target], "duplicate")])
			elif outcome == "covered":
				self._decide(key, candidate, "covered", target)
			else:
				yield from self._judged(key, candidate)

		proposal_job = self._proposal_job()

		if proposal_job is not None:
			yield proposal_job



	def save(self):
		(self.directory / "items").mkdir(parents=True, exist_ok=True)

		for item_id, item in self.items.items():

			updated = _recount(item, self.counts)
			path = self.directory / "items" / f"{item_id}.md"

			if not candidates._flagged(updated) and (not path.exists() or updated != candidates.read(path, ITEM_FIELDS)):
				candidates.write(path, updated, ITEM_FIELDS)



def run(config, root, *, lock=True) -> dict:

	directory = gitsync.worktree_state("ingest")

	with runstate.Lock(directory, uuid.uuid4().hex, worktree=True) if lock else nullcontext():
		if config["persist"]["remote"] not in gitsync.git(root, "remote").splitlines():
			raise RuntimeError("ingest needs a git remote")

		for attempt in range(1, 4):

			worktree = gitsync.private_worktree(root, config, "ingest")
			ingest = _Ingest(config, worktree)
			jobs = ingest.jobs()
			first = next(jobs, None)

			if first is not None:
				judged = stage.run_items(config, root, "ingest-judge", chain((first,), jobs), lambda job: job[1](), lambda job: job[0], resume=False, lock=False, state_directory=directory)

				for field in ("failed", "stopped"):
					if judged.get(field):
						ingest.result[field] = judged[field]

			ingest.save()

			decided = sum(ingest.result[outcome] for outcome in OUTCOMES if outcome != "skipped")
			push = gitsync.push_head(worktree, config, f"af: ingest {decided} candidates", [REGISTRY])

			if push != "rejected":
				break

	return {**ingest.result, "attempts": attempt, "pushed": push == "ok"}
