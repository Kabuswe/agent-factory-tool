"""Build and apply the shared extract vocabulary to local triage facets."""

import hashlib
import json
import re
import uuid
from contextlib import nullcontext
from datetime import date

from . import claude, gitsync, paths, privacy, runstate, stage, triage

VOCABULARY = "prompts/tags.json"
INVALID = VOCABULARY + " is invalid"
TAG_FIELDS = ("id", "label", "definition", "polarity")
POLARITIES = ("friction", "helped")
TAG_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PHRASE_CAP = 3000



def _valid_tag(tag):
	if not isinstance(tag, dict) or any(not isinstance(tag.get(field), str) or not tag[field].strip() for field in TAG_FIELDS):
		return False

	tag_id = tag["id"]

	return tag_id != "other" and len(tag_id) <= 48 and TAG_ID.fullmatch(tag_id) is not None and tag["polarity"] in POLARITIES



def _validate_vocabulary(data):
	if not isinstance(data, dict) or not isinstance(data.get("version"), str) or not data["version"].strip() or not isinstance(data.get("tags"), list):
		raise RuntimeError(f"{INVALID}: expected a version and a tag list")

	seen = set()

	for index, tag in enumerate(data["tags"], 1):

		if not _valid_tag(tag) or tag.get("status") not in ("active", "retired"):
			raise RuntimeError(f"{INVALID}: invalid tag at position {index}")

		tag_id = tag["id"]

		if tag_id in seen:
			raise RuntimeError(f"{INVALID}: duplicate id {tag_id}")

		seen.add(tag_id)

	return data



def load(root) -> dict:
	"""Validate the vocabulary and preserve the published IDs and wording."""

	try:
		data = _validate_vocabulary(json.loads((root / VOCABULARY).read_text(encoding="utf-8-sig")))
	except (OSError, ValueError):
		raise RuntimeError(f"{INVALID}: cannot read a JSON vocabulary") from None

	try:
		published = gitsync.git(root, "show", f"HEAD:{VOCABULARY}")
	except RuntimeError:
		# The initial vocabulary may not be tracked yet.
		return data

	try:
		old = _validate_vocabulary(json.loads(published.lstrip("\ufeff")))
	except ValueError:
		raise RuntimeError(f"{INVALID}: cannot read the published JSON vocabulary") from None

	check_append_only(old, data)

	return data



def check_append_only(old: dict, new: dict) -> None:

	by_id = {tag["id"]: tag for tag in new["tags"]}

	for tag in old["tags"]:

		tag_id = tag["id"]

		if tag_id not in by_id:
			raise RuntimeError(f"{INVALID}: removed tag {tag_id}")

		if any(by_id[tag_id][field] != tag[field] for field in ("label", "definition")):
			raise RuntimeError(f"{INVALID}: changed label or definition for {tag_id}")



def _session(facet):
	return facet["provider"], facet["session_id"]



def _facets(directory):

	entries = sorted(triage.latest_entries(directory), key=_session)

	for entry in entries:
		if triage.has_facet(entry):
			yield runstate.read_json(triage.facet_path(entry))



def _tag_path(facet):
	return paths.home() / "tags" / paths.safe_part(facet["provider"]) / (paths.safe_part(facet["session_id"]) + ".json")



def _current_tags(facet, version):

	try:
		saved = runstate.read_json(_tag_path(facet))
	except ValueError:
		return None

	if isinstance(saved, dict) and saved.get("ledger_version") == facet["ledger_version"] and saved.get("tags_version") == version:
		return saved

	return None



def _model_call(config, root, name, model, payload):

	prompt = paths.prompt_file(name + ".md").read_text(encoding="utf-8")
	schema = runstate.read_json(paths.prompt_file(name + ".schema.json"))
	call = claude.call(config, prompt, schema, json.dumps(payload, ensure_ascii=False), model=model)
	metrics = {field: call[field] for field in ("output_tokens", "cost_usd", "duration_ms")}

	if "codex_tokens" in call:
		metrics["codex_tokens"] = call["codex_tokens"]

	metrics.update(model=call.get("model", model), input_tokens=sum(call[field] for field in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")))

	return call["output"], metrics



def _records(output, field):
	if isinstance(output, dict) and isinstance(output.get(field), list):
		return output[field]

	return None



def _new_tag(tag, seen):
	if not _valid_tag(tag) or tag["id"] in seen or any(privacy.findings(tag[field]) for field in ("label", "definition")):
		return None

	return {field: tag[field] for field in TAG_FIELDS}



def _sample_phrases(facets):

	seen = set()
	groups = {polarity: [] for polarity in POLARITIES}
	half = PHRASE_CAP // 2

	for facet in facets:
		for polarity in POLARITIES:
			for phrase in facet[polarity]:

				phrase = phrase.lower().strip()

				if phrase and phrase not in seen:
					seen.add(phrase)

					groups[polarity].append(phrase)

	limits = {
		"friction": PHRASE_CAP - min(half, len(groups["helped"])),
		"helped": PHRASE_CAP - min(half, len(groups["friction"])),
	}

	# Facets are sorted by provider, so a head slice would leave later providers out of the vocabulary.
	return [(polarity, phrase) for polarity in POLARITIES for phrase in triage.spread(groups[polarity], limits[polarity], polarity)]



def _number_phrases(phrases):
	return [{"n": n, "polarity": polarity, "text": text} for n, (polarity, text) in enumerate(phrases, 1)]



def build_vocabulary(config, root, sample_size=2000, *, lock=True) -> dict:

	directory = paths.machine_dir(root)
	name = "tags-vocab"

	with runstate.Lock(directory, uuid.uuid4().hex) if lock else nullcontext():

		vocabulary = load(root)

		if vocabulary["tags"]:
			return {"skipped": "exists"}

		phrases = _sample_phrases(triage.spread(list(_facets(directory)), sample_size, "vocab"))
		model = config["extract"]["vocab_model"]

		def work(_):

			output, metrics = _model_call(config, root, name, model, {"phrases": _number_phrases(phrases)})
			tags = _records(output, "tags")
			seen = set()
			accepted = []

			if tags is None:
				return {**metrics, "outcome": "partial"}

			for tag in tags:

				accepted_tag = _new_tag(tag, seen)

				if accepted_tag is not None:
					seen.add(accepted_tag["id"])

					accepted.append({**accepted_tag, "status": "active"})

			runstate.atomic_json(root / VOCABULARY, {**vocabulary, "tags": accepted})

			return metrics

		return stage.run_items(config, root, name, ["vocab"], work, str, lock=False, resume=False)



def _tag_list(tags):
	return [{field: tag[field] for field in ("id", "polarity", "definition")} for tag in tags]



def _batch_key(batch, scope=""):

	members = sorted(f"{facet['provider']}/{facet['session_id']}@{facet['ledger_version']}" for facet, _, _ in batch)
	digest = hashlib.sha256((scope + "\n".join(members)).encode("utf-8")).hexdigest()

	return "batch-" + digest[:16]



def _batch_input(batch, tags):

	facets = []

	for n, (facet, indices, _) in enumerate(batch, 1):

		numbered = {polarity: [[number, facet[polarity][index]] for number, index in enumerate(indices[polarity], 1)] for polarity in POLARITIES}

		facets.append({"n": n, **numbered})

	return {"tags": _tag_list(tags), "facets": facets}



def _batch_results(output):

	results = {}

	for facet in _records(output, "facets") or []:

		if isinstance(facet, dict) and type(facet.get("n")) is int:

			n = facet["n"]

			# A duplicate number is ambiguous, so retry that facet.
			results[n] = facet if n not in results else {}

	return results



def _save_assignments(batch, output, allowed):

	results = _batch_results(output)
	complete = True

	for n, (facet, indices, saved) in enumerate(batch, 1):

		result = results.get(n, {})

		if any(not isinstance(result.get(polarity), list) or len(result[polarity]) != len(indices[polarity]) for polarity in POLARITIES):
			complete = False

			continue

		for polarity in POLARITIES:

			by_index = dict(saved[polarity])

			for index, tag_id in zip(indices[polarity], result[polarity]):

				by_index[index] = tag_id if isinstance(tag_id, str) and allowed.get(tag_id) == polarity else "other"

			saved[polarity] = sorted(by_index.items())

		runstate.atomic_json(_tag_path(facet), saved)

	return complete



def _assign_batches(config, root, name, pending, tags, *, scope=""):

	size = config["extract"]["tag_batch"]
	model = config["extract"]["tag_model"]
	batches = [pending[index:index + size] for index in range(0, len(pending), size)]
	allowed = {tag["id"]: tag["polarity"] for tag in tags}

	def work(batch):

		output, metrics = _model_call(config, root, name, model, _batch_input(batch, tags))

		if not _save_assignments(batch, output, allowed):
			metrics["outcome"] = "partial"

		return metrics

	# Assignment resumes from local snapshots. Retagging also remembers attempts
	# that returned "other", scoped to the new tags and the vocabulary version.
	return stage.run_items(config, root, name, batches, work, lambda batch: _batch_key(batch, scope), lock=False, resume=bool(scope))



def assign(config, root, *, lock=True, limit=None) -> dict:

	directory = paths.machine_dir(root)

	with runstate.Lock(directory, uuid.uuid4().hex) if lock else nullcontext():

		vocabulary = load(root)
		version = vocabulary["version"]
		active = [tag for tag in vocabulary["tags"] if tag["status"] == "active"]
		pending = []

		for facet in _facets(directory):

			if _current_tags(facet, version) is not None:
				continue

			saved = {"ledger_version": facet["ledger_version"], "tags_version": version, "friction": [], "helped": []}
			indices = {polarity: range(len(facet[polarity])) for polarity in POLARITIES}

			if any(indices.values()):
				pending.append((facet, indices, saved))
			else:
				runstate.atomic_json(_tag_path(facet), saved)

		return _assign_batches(config, root, "tags-assign", pending[:limit], active)



def _other_indices(facet, saved, polarity):
	return [index for index, tag_id in saved[polarity] if tag_id == "other" and 0 <= index < len(facet[polarity])]



def retag_other(config, root, new_ids, *, lock=True) -> dict:

	directory = paths.machine_dir(root)
	new_ids = set(new_ids)

	with runstate.Lock(directory, uuid.uuid4().hex) if lock else nullcontext():

		vocabulary = load(root)
		version = vocabulary["version"]
		active = [tag for tag in vocabulary["tags"] if tag["id"] in new_ids and tag["status"] == "active"]
		polarities = {tag["polarity"] for tag in active}
		pending = []

		for facet in _facets(directory):

			saved = _current_tags(facet, version)

			if saved is None:
				continue

			indices = {polarity: _other_indices(facet, saved, polarity) if polarity in polarities else [] for polarity in POLARITIES}

			if any(indices.values()):
				pending.append((facet, indices, saved))

		scope = json.dumps([version, sorted(tag["id"] for tag in active)]) + "\n"

		return _assign_batches(config, root, "tags-retag", pending, active, scope=scope)



def _proposal_phrases(directory, version):

	phrases = []
	sessions = []

	for facet in _facets(directory):

		saved = _current_tags(facet, version)

		if saved is None:
			continue

		for polarity in POLARITIES:
			for index in _other_indices(facet, saved, polarity):
				phrases.append((polarity, facet[polarity][index]))

				sessions.append(_session(facet))

	return phrases, sessions



def _proposals(proposals, phrases, sessions, seen):

	accepted = []

	for proposal in proposals:

		tag = _new_tag(proposal, seen)

		if tag is None or not isinstance(proposal.get("members"), list):
			continue

		members = {sessions[n - 1] for n in proposal["members"] if type(n) is int and 1 <= n <= len(phrases) and phrases[n - 1][0] == tag["polarity"]}

		if len(members) >= 3:
			seen.add(tag["id"])

			accepted.append({**tag, "sessions": len(members)})

	return accepted



def propose(config, root, *, lock=True) -> dict:

	directory = paths.machine_dir(root)
	name = "tags-propose"
	output_path = directory / "tag-proposals.json"

	with runstate.Lock(directory, uuid.uuid4().hex) if lock else nullcontext():

		vocabulary = load(root)
		phrases, sessions = _proposal_phrases(directory, vocabulary["version"])

		if len(phrases) < 10:
			return {"proposed": 0}

		model = config["extract"]["vocab_model"]
		iso = date.fromisoformat(paths.now()[:10]).isocalendar()
		week = f"{iso.year}-W{iso.week:02}"
		rejected = runstate.read_json(root / "prompts" / "tags-rejected.json")
		seen = {tag["id"] for tag in vocabulary["tags"] + rejected}

		def work(_):

			output, metrics = _model_call(config, root, name, model, {"tags": _tag_list(vocabulary["tags"]), "phrases": _number_phrases(phrases)})
			proposals = _records(output, "proposals")

			if proposals is None:
				return {**metrics, "outcome": "partial"}

			runstate.atomic_json(output_path, {"week": week, "proposals": _proposals(proposals, phrases, sessions, seen)})

			return metrics

		result = stage.run_items(config, root, name, ["propose-" + week], work, str, lock=False)
		saved = runstate.read_json(output_path)
		summary = {"proposed": len(saved["proposals"]) if saved.get("week") == week else 0}

		if result["stopped"]:
			summary["stopped"] = result["stopped"]

		return summary
