"""Draft guidance from local tag evidence and check it against raw sessions."""

import json
import re
import stat
import uuid
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

from . import claude, codex, count, digest, inventory, paths, privacy, runstate, stage, tags, triage

ITEM_FIELDS = ("id", "kind", "capability", "trigger", "scope", "renders_to", "supersedes")
FILE_FIELDS = (*ITEM_FIELDS, "tags", "evidence", "check", "prompt_versions")
TEXT_FIELDS = ("id", "kind", "capability", "trigger", "scope", "body")
PRIVATE_FIELDS = ("id", "capability", "trigger", "body")
SPEC_KINDS = ("skill", "hook", "agent")
HEADINGS = {"## Purpose", "## Trigger", "## Behaviour", "## Acceptance checks"}
SCOPES = {"global", "harness:claude", "harness:codex", "harness:copilot", "harness:gemini"}
RENDER_TARGETS = {"claude-md", "agents-md", "copilot-instructions", "gemini-md", "status-md", *SPEC_KINDS}
VERDICTS = ("supported", "weak", "unsupported")
INVENTORY_FIELDS = ("source", "kind", "harnesses", "machine", "capability", "trigger", "first_seen")



def file_text(value: dict, fields=FILE_FIELDS) -> str:

	header = "\n".join(f"{key}: {json.dumps(value[key])}" for key in fields)
	body = value["body"].replace("\r\n", "\n").replace("\r", "\n")

	return f"---\n{header}\n---\n{body}"



def write(path, value: dict, fields=FILE_FIELDS) -> None:
	runstate.atomic_bytes(path, file_text(value, fields).encode("utf-8"))



def read(path, fields=FILE_FIELDS) -> dict:
	return parse(path.read_text(encoding="utf-8"), fields)



def parse(text, fields=FILE_FIELDS) -> dict:

	header, delimiter, body = text.removeprefix("---\n").partition("\n---\n")

	if not text.startswith("---\n") or not delimiter:
		raise ValueError("Invalid candidate front matter")

	values = {}

	for line in header.split("\n"):

		key, _, value = line.partition(": ")

		if key in values or key not in fields:
			raise ValueError("Invalid candidate front matter key")

		values[key] = json.loads(value)

	if values.keys() != set(fields):
		raise ValueError("Missing candidate front matter key")

	return {**values, "body": body}



def _model_files(root, name):

	prompt = paths.prompt_file(f"{name}.md").read_text(encoding="utf-8").rstrip()
	schema = runstate.read_json(paths.prompt_file(f"{name}.schema.json"))

	return prompt, schema



def _add_claude_metrics(metrics, call):
	for field in ("output_tokens", "cost_usd", "duration_ms"):
		metrics[field] += call[field]

	metrics["input_tokens"] += sum(call[field] for field in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))



def _metrics(model):
	return {**stage.CALL_FIELDS, "model": model, "codex_tokens": 0}



def _entries(directory, evidence):

	sessions = set(evidence["sessions"])
	entries = [entry for entry in triage.latest_entries(directory) if entry["session_id"] in sessions]

	return sorted(entries, key=lambda entry: (entry.get("started") or "", entry["session_id"], entry["provider"]))



def _phrases(entries, tag, version, limit):
	if limit <= 0:
		return []

	groups = []
	polarity = tag["polarity"]

	for entry in entries:
		try:
			facet = runstate.read_json(triage.facet_path(entry))
		except (OSError, ValueError):
			continue

		if not isinstance(facet, dict) or facet.get("ledger_version") != entry["version"]:
			continue

		saved = tags._current_tags({**entry, "ledger_version": entry["version"]}, version)

		if saved is None:
			continue

		phrases = facet.get(polarity, [])
		matches = [phrases[index] for index, tag_id in saved.get(polarity, ()) if tag_id == tag["id"] and 0 <= index < len(phrases)]

		if matches:
			groups.append(matches)

	# Give each session one slot before taking a second phrase from any session.
	sample = []
	index = 0

	while groups and len(sample) < limit:

		chosen = triage.spread(groups, limit - len(sample), tag["id"])

		sample.extend(phrases[index] for phrases in chosen)

		index += 1

		groups = [phrases for phrases in groups if len(phrases) > index]

	return sample



def _timestamp(value):
	if not value:
		return None

	try:
		stamp = datetime.fromisoformat(value)
	except ValueError:
		return None

	return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)



def _inventory_context(root, machine, tag, entries):

	lines = [row for path in sorted((root / "machines").glob("*/inventory.jsonl")) for row in runstate.ledger(path)]
	nearest = inventory.nearest(lines, f'{tag["label"]} {tag["definition"]}')
	starts = [(_timestamp(entry.get("started")), entry["provider"]) for entry in entries]
	context = []

	for row in nearest:

		first_seen = _timestamp(row.get("first_seen"))
		since = Counter(provider for started, provider in starts if row["machine"] == machine and first_seen and started and started > first_seen)

		context.append({**{field: row.get(field) for field in INVENTORY_FIELDS}, "sessions_since": dict(sorted(since.items()))})

	return context, {row["source"] for row in lines}



def _valid_id(value):
	return isinstance(value, str) and len(value) <= 48 and tags.TAG_ID.fullmatch(value) is not None



def _draft_error(output, projects, sources):
	if not isinstance(output, dict) or output.keys() != {"result", "reason", "candidate"}:
		return "result shape"

	if not isinstance(output["reason"], str):
		return "reason"

	candidate = output["candidate"]

	if output["result"] == "none":
		return None if candidate == {} else "candidate must be empty for result none"

	if output["result"] != "candidate" or not isinstance(candidate, dict) or candidate.keys() != {*ITEM_FIELDS, "body"}:
		return "candidate shape"

	for field in TEXT_FIELDS:
		if not isinstance(candidate[field], str) or not candidate[field].strip():
			return field

	if not _valid_id(candidate["id"]):
		return "id"

	kind = candidate["kind"]
	scope = candidate["scope"]
	targets = candidate["renders_to"]
	supersedes = candidate["supersedes"]

	if kind not in ("rule", "practice", *SPEC_KINDS):
		return "kind"

	if scope not in SCOPES and scope not in {f"project:{project}" for project in projects if count.PROJECT_HASH.fullmatch(project)}:
		return "scope"

	if not isinstance(targets, list) or not targets or any(not isinstance(target, str) or target not in RENDER_TARGETS for target in targets) or targets != sorted(set(targets)):
		return "renders_to"

	if kind == "practice" and targets != ["status-md"]:
		return "renders_to for practice"

	if not isinstance(supersedes, list) or any(not isinstance(source, str) or (source not in sources and not _valid_id(source)) for source in supersedes):
		return "supersedes"

	if kind in SPEC_KINDS:

		headings = re.findall(r"^[ \t]*(#{1,6} +[^\n]+)", candidate["body"], re.MULTILINE)

		if len(headings) != len(HEADINGS) or {heading.strip() for heading in headings} != HEADINGS:
			return "body headings"

	return None



def _draft(config, root, tag_id, counts, entries, metrics):

	settings = config["extract"]
	vocabulary = tags.load(root)
	tag = next(tag for tag in vocabulary["tags"] if tag["id"] == tag_id)
	evidence = counts["tags"][tag_id]
	totals = {**{field: len(evidence[field]) for field in count.EVIDENCE_LISTS}, "providers": evidence["providers"]}
	nearest, sources = _inventory_context(root, counts["machine"], tag, entries)
	phrases = _phrases(entries, tag, vocabulary["version"], settings["draft_phrases"])
	payload = {"tag": {field: tag[field] for field in tags.TAG_FIELDS}, "counts": {**totals, "project_hashes": evidence["projects"]}, "phrases": phrases, "inventory": nearest}
	prompt, schema = _model_files(root, "draft")

	for _ in range(3):

		call = claude.call(config, prompt, schema, json.dumps(payload, ensure_ascii=False), model=settings["draft_model"], effort=settings["draft_effort"])

		_add_claude_metrics(metrics, call)
		metrics["model"] = call.get("model", metrics["model"])
		if "codex_tokens" in call:
			metrics["codex_tokens"] += call["codex_tokens"]

		output = call["output"]
		error = _draft_error(output, evidence["projects"], sources)

		if error:
			payload["rewrite"] = f"Invalid draft field: {error}."

			outcome = "dropped:invalid"

			continue

		if output["result"] == "none":
			return {"none": output["reason"]}

		candidate = output["candidate"]
		flagged = [field for field in PRIVATE_FIELDS if privacy.findings(candidate[field])]

		if flagged:
			payload["rewrite"] = "Draft privacy check failed in " + ", ".join(flagged) + "."

			outcome = "dropped:privacy"

			continue

		return {**candidate, "tags": [tag_id], "evidence": {"machine": counts["machine"], **totals, "refs": []}, "prompt_versions": {"tags": vocabulary["version"], "draft": "draft-v1", "check": "check-v1"}}

	return {"none": outcome}



def draft(config, root, tag_id) -> dict:

	directory = paths.machine_dir(root)
	counts = runstate.read_json(directory / "tag-counts.json")
	entries = _entries(directory, counts["tags"][tag_id])

	return _draft(config, root, tag_id, counts, entries, _metrics(config["extract"]["draft_model"]))



def _raw_sessions(config, entries, corrected, tag_id):

	limit = config["extract"]["check_sessions"]

	if limit <= 0:
		return []

	priority = set(corrected)
	max_bytes = config["triage"]["max_raw_bytes"]
	pools = {True: [], False: []}

	for entry in entries:

		session_id = entry["session_id"]
		path = digest.raw_path(entry)

		try:

			info = path.stat()

			if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
				continue

			with path.open("rb"):
				pass

		except OSError:
			continue

		pools[session_id in priority].append((info.st_size, session_id, path))

	chosen = []

	for pool in pools.values():

		remaining = limit - len(chosen)

		if remaining <= 0:
			break

		chosen.extend(triage.spread(sorted(pool), remaining, tag_id))

	return [{"session_id": session_id, "path": str(path)} for _, session_id, path in chosen]



def _check(config, root, candidate, tag_id, evidence, entries, metrics, codex_state=None):

	sessions = _raw_sessions(config, entries, evidence["corrected"], tag_id)

	if not sessions:
		return {"verdict": "weak", "refs": [], "why": "no readable sessions", "model": None}

	settings = config["extract"]
	codex_state = {"limited": False} if codex_state is None else codex_state
	prompt, schema = _model_files(root, "check")
	payload = json.dumps({"candidate": candidate, "sessions": sessions}, ensure_ascii=False)
	use_claude = False
	if "models" in config:
		from . import providers

		call = providers.request(config, prompt, schema, payload, verification=True)
		model = call["model"]
		metrics["codex_tokens"] += call.get("codex_tokens", 0)
		_add_claude_metrics(metrics, call)
	else:
		use_claude = codex_state["limited"] or codex.find_exe(config) is None

	if "models" not in config and not use_claude:

		model = settings["codex_model"]
		cwd = paths.home() / "check-cwd"

		cwd.mkdir(parents=True, exist_ok=True)

		try:
			call = codex.run(config, f"{prompt}\n\n{payload}", schema, cwd)
		except codex.LimitReached:
			# The Codex plan is exhausted: check with Claude for the rest of this run.
			codex_state["limited"] = True
			use_claude = True
		else:
			metrics["codex_tokens"] += call["tokens"]

			metrics["duration_ms"] += call["duration_ms"]

	if use_claude:

		model = settings["judge_model"]
		directories = sorted({Path(session["path"]).parent for session in sessions})
		call = claude.call(config, prompt, schema, payload, model=model, tools="Read,Grep,Glob", add_dirs=directories)

		_add_claude_metrics(metrics, call)

	output = call["output"]

	if not isinstance(output, dict) or output.keys() != {"verdict", "refs", "why"} or output["verdict"] not in VERDICTS or not isinstance(output["refs"], list) or not isinstance(output["why"], str):
		raise (claude.CallFailed if use_claude else codex.CallFailed)("InvalidCheckOutput")

	allowed = {row["session_id"] for row in sessions}
	refs = []

	for ref in output["refs"]:
		if isinstance(ref, str):

			session, _, index = ref.rpartition("#")

			if session in allowed and re.fullmatch(r"[0-9]+", index):
				refs.append(ref)

	return {"verdict": output["verdict"], "refs": refs, "why": "" if privacy.findings(output["why"]) else output["why"], "model": model}



def check(config, root, candidate, tag_id) -> dict:

	directory = paths.machine_dir(root)
	evidence = runstate.read_json(directory / "tag-counts.json")["tags"][tag_id]

	return _check(config, root, candidate, tag_id, evidence, _entries(directory, evidence), _metrics(None))



def _flagged(value):
	if isinstance(value, str):
		return bool(privacy.findings(value))

	if isinstance(value, dict):
		return any(_flagged(item) for item in value.values())

	if isinstance(value, list):
		return any(_flagged(item) for item in value)

	return False



def _save_candidate(directory, tag_id, candidate, checked):

	state = runstate.read_json(directory / "state.json")
	verdict = checked["verdict"]
	name = paths.safe_part(tag_id) + ".md"
	repo_file = directory / "candidates" / name
	local_file = paths.home() / "candidates" / name

	candidate["evidence"]["refs"] = checked["refs"]

	candidate["check"] = {"verdict": verdict, "model": checked["model"], "run": state["run_id"], "date": state["updated"][:10], "why": checked["why"]}

	if verdict == "supported" and _flagged(candidate):
		verdict = "dropped:privacy"

	destination, other = (repo_file, local_file) if verdict == "supported" else (local_file, repo_file)

	write(destination, candidate)

	other.unlink(missing_ok=True)

	return verdict



def extract(config, root, *, lock=True) -> dict:

	directory = paths.machine_dir(root)
	counts_path = directory / "tag-counts.json"
	summary = {"due": 0, "supported": 0, "weak": 0, "unsupported": 0, "none": 0, "dropped": 0, "stopped": None}

	with runstate.Lock(directory, uuid.uuid4().hex) if lock else nullcontext():

		counts = runstate.read_json(counts_path) if counts_path.exists() else count.tally(config, root, lock=False)
		state = count.load_extract_state()

		if count.upgrade_extract_state(state, counts):
			count.save_extract_state(state)

		due = count.drafting_due(counts, state, config["extract"].get("redraft_change", count.REDRAFT_CHANGE))

		summary["due"] = len(due)
		codex_state = {"limited": False}

		def work(tag_id):

			evidence = counts["tags"][tag_id]
			entries = _entries(directory, evidence)
			metrics = _metrics(config["extract"]["draft_model"])

			try:

				candidate = _draft(config, root, tag_id, counts, entries, metrics)

				if "none" in candidate:

					reason = candidate["none"]

					if reason in ("dropped:invalid", "dropped:privacy"):
						outcome = reason
					else:
						outcome = "none:" + ("" if privacy.findings(reason) else " ".join(reason.split())[:60])
				else:

					checked = _check(config, root, candidate, tag_id, evidence, entries, metrics, codex_state)
					outcome = _save_candidate(directory, tag_id, candidate, checked)

			except (claude.CallFailed, claude.LimitReached, codex.CallFailed) as exc:
				if not isinstance(exc, claude.LimitReached) or any(metrics[key] for key in ("duration_ms", "input_tokens", "output_tokens", "cost_usd", "codex_tokens")):
					exc.metrics = metrics

				raise

			summary[outcome.split(":", 1)[0]] += 1

			state.setdefault("drafted", {})[tag_id] = count.snapshot(evidence)

			count.save_extract_state(state)

			metrics["outcome"] = "ok" if outcome == "supported" else outcome

			return metrics

		result = stage.run_items(config, root, "draft", due, work, lambda tag_id: tag_id, resume=False, lock=False)

		if result["failed"]:
			summary["failed"] = result["failed"]

		summary["stopped"] = result["stopped"]

	return summary
