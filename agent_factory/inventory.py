"""Summarise installed guidance without persisting source text."""

import hashlib
import json
import re
import uuid
from contextlib import nullcontext
from itertools import takewhile
from pathlib import Path
from textwrap import dedent

from . import claude, claudex, export, paths, privacy, runstate, stage

BATCH_SIZE = 10
TEXT_LIMIT = 6000
HEADING = re.compile(r"^ {0,3}#{2,3}(?:[ \t]+(.*)|$)")
FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
BLOCK_SCALAR = re.compile(r"[|>][+-]?(?:\s+#.*)?")
WORDS = re.compile(r"[^\W\d_]{4,}")
PROJECT_RULES = (
	("CLAUDE.md", "claude-md", ["claude"]),
	("AGENTS.md", "agents-md", ["codex", "copilot"]),
	(".github/copilot-instructions.md", "copilot", ["copilot"]),
	("GEMINI.md", "gemini-md", ["gemini"]),
)



def _hash(text):
	return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]



def _component(name):
	if privacy.findings(name) or not re.fullmatch(r"[\w.@+ -]+", name):
		return _hash(name)

	return name



def _text(path):
	try:
		return path.read_bytes().decode("utf-8-sig")
	except FileNotFoundError:
		return ""



def _sections(text):

	start = 0
	heading = ""
	fence = ""
	offset = 0

	for line in text.splitlines(keepends=True):

		fenced = FENCE.match(line.rstrip("\r\n"))
		match = HEADING.match(line.rstrip("\r\n"))

		if fenced:

			marker, tail = fenced.groups()

			if not fence:
				fence = marker
			elif marker.startswith(fence) and not tail.strip():
				fence = ""
		elif not fence and match:
			if text[start:offset].strip():
				yield heading, text[start:offset]

			start = offset
			heading = re.sub(r"[ \t]+#+[ \t]*$", "", match[1] or "").strip()

		offset += len(line)

	if text[start:].strip():
		yield heading, text[start:]



def _rules(path, prefix, harnesses, *, numbered=False):
	if not path.is_file():
		return

	used = set()

	for n, (heading, text) in enumerate(_sections(_text(path)), 1):

		slug = re.sub(r"[\W_]+", "-", heading.lower()).strip("-")[:40].rstrip("-")

		if numbered or privacy.findings(heading) or not slug or slug in used:
			slug = str(n)

		used.add(slug)

		yield (path, n), {"source": f"{prefix}#{slug}", "kind": "rule", "harnesses": harnesses, "text": text}



def _front_matter(text):

	lines = text.splitlines()
	fields = {}

	if not lines or lines[0].strip() != "---":
		return fields

	for index, line in enumerate(lines[1:], 1):
		if line.strip() == "---":
			return fields

		key, _, value = line.partition(":")

		if key in ("name", "description"):

			value = value.strip()

			if BLOCK_SCALAR.fullmatch(value):

				body = takewhile(lambda line: not line or line[0].isspace(), lines[index + 1:])
				block = dedent("\n".join(body)).strip()
				value = re.sub(r"(?<=\S)\n(?=\S)", " ", block) if value.startswith(">") else block
			elif len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
				value = value[1:-1]

			fields[key] = value

	return {}



def _named(files, prefix, kind, harness):
	for path in sorted(files):
		if not path.is_file():
			continue

		text = _text(path)
		fields = _front_matter(text)
		fallback = path.parent.name if kind == "skill" else path.stem
		name = _component(fields.get("name") or fallback)

		yield (path, None), {"source": prefix + name, "kind": kind, "harnesses": [harness], "text": text, "description": fields.get("description", "")}



def _hooks(path, settings, prefix):
	for event, value in settings.get("hooks", {}).items():

		name = _component(event)
		text = json.dumps(value, sort_keys=True)

		yield (path, event), {"source": prefix + name, "kind": "hook", "harnesses": ["claude"], "text": text, "event": name}



def _plugins(claude_home, settings):

	enabled = [name for name, value in settings.get("enabledPlugins", {}).items() if value is True]

	if not enabled:
		return

	registry = claude_home / "plugins" / "installed_plugins.json"
	installed = runstate.read_json(registry).get("plugins", {})

	for name in sorted(enabled):

		records = installed.get(name, [])

		if not records or not records[0].get("installPath"):
			continue

		folder = Path(records[0]["installPath"])
		prefix = f"plugin:{_component(name)}/"
		hooks = folder / "hooks" / "hooks.json"

		yield from _named(folder.glob("skills/*/SKILL.md"), prefix, "skill", "claude")

		yield from _named(folder.glob("agents/*.md"), prefix, "agent", "claude")

		yield from _hooks(hooks, runstate.read_json(hooks), prefix + "hook:")



def _projects(config, overrides):

	folders = overrides["projects"] if "projects" in overrides else [row.get("project") for row in claudex.Claudex(config).sessions()]
	hash_config = {"projects": {**config["projects"], "allow": []}}
	seen = set()

	for folder in filter(None, folders):

		folder = Path(folder)
		key = folder.as_posix().casefold()

		if key in seen or not folder.is_dir():
			continue

		label = export.project_label(str(folder), hash_config)

		seen.add(key)

		for relative, suffix, harnesses in PROJECT_RULES:
			yield from _rules(folder / relative, f"project:{label}:{suffix}", harnesses, numbered=True)



def _discover(config):

	overrides = config["extract"].get("inventory_roots", {})
	home = Path(overrides["home"]) if "home" in overrides else Path.home()
	claude_home = home / ".claude"
	codex_home = home / ".codex"
	gemini_home = home / ".gemini"
	skills = claude_home / "skills"
	settings_path = claude_home / "settings.json"
	settings = runstate.read_json(settings_path)

	yield from _rules(claude_home / "CLAUDE.md", "user:claude-md", ["claude"])

	yield from _rules(codex_home / "AGENTS.md", "user:agents-md", ["codex"])

	yield from _rules(gemini_home / "GEMINI.md", "user:gemini-md", ["gemini"])

	for depth in range(1, 4):
		yield from _named(skills.glob("*/" * depth + "SKILL.md"), "skill:", "skill", "claude")

	for folder in (codex_home, home / ".agents"):
		yield from _named(folder.glob("skills/*/SKILL.md"), "skill:", "skill", "codex")

	for folder in (gemini_home / "config", home / ".agents"):
		yield from _named(folder.glob("skills/*/SKILL.md"), "skill:", "skill", "gemini")

	for plugin_dir in sorted((gemini_home / "config" / "plugins").glob("*")):
		if not plugin_dir.is_dir():
			continue

		prefix = f"antigravity-plugin:{_component(plugin_dir.name)}/"

		yield from _named(plugin_dir.glob("skills/*/SKILL.md"), prefix, "skill", "gemini")

		for rule_file in sorted(plugin_dir.glob("rules/*.md")):
			yield from _rules(rule_file, prefix + "rule:" + _component(rule_file.stem), ["gemini"])

	yield from _named(claude_home.glob("agents/*.md"), "agent:", "agent", "claude")

	yield from _hooks(settings_path, settings, "hook:")

	yield from _plugins(claude_home, settings)

	yield from _projects(config, overrides)



def _entries(config):

	files = {}
	sources = set()

	for (path, part), entry in _discover(config):

		resolved = path.resolve()
		key = (resolved, part)

		if key in files:
			files[key]["harnesses"] = sorted(set(files[key]["harnesses"]) | set(entry["harnesses"]))

			continue

		source = entry["source"]

		if source in sources:
			entry["source"] += "#" + _hash(f"{config['projects']['salt']}{resolved}#{part}")

		sources.add(entry["source"])

		files[key] = entry

	return sorted(files.values(), key=lambda entry: entry["source"])



def sources(config) -> list[dict]:
	return [{field: entry[field] for field in ("source", "kind", "harnesses", "text")} for entry in _entries(config)]



def _direct(entry):
	if entry["kind"] == "hook":
		return {"capability": "hook on " + entry["event"], "trigger": entry["event"]}

	description = entry.get("description", "")
	end = SENTENCE_END.search(description)
	capability = description[:min(end.end(), 200) if end else 200]
	trigger = description[:300]

	if description and not (privacy.findings(capability) or privacy.findings(trigger)):
		return {"capability": capability, "trigger": trigger}

	return None



def _batch_key(batch):
	return "inventory-" + _hash("".join(sorted(row["hash"] for _, row in batch)))



def _model_rows(output, size):
	if not isinstance(output, dict) or not isinstance(output.get("entries"), list):
		raise claude.CallFailed("NoStructuredOutput")

	results = {}

	for row in output["entries"]:
		if not isinstance(row, dict):
			continue

		n = row.get("n")

		if type(n) is int and 1 <= n <= size and n not in results and all(isinstance(row.get(field), str) for field in ("capability", "trigger")):
			results[n] = {field: row[field] for field in ("capability", "trigger")}

	return results



def _write_inventory(path, rows):

	text = "".join(json.dumps(rows[source], sort_keys=True, separators=(",", ":")) + "\n" for source in sorted(rows))

	runstate.atomic_bytes(path, text.encode("utf-8"))



def _refresh(config, root, machine, directory, run_id):

	path = directory / "inventory.jsonl"
	previous = {row["source"]: row for row in runstate.ledger(path)}
	rows = {}
	pending = []
	result = {"entries": 0, "summarised": 0, "reused": 0, "unsummarised": 0}
	stamp = paths.now()

	for entry in _entries(config):

		source = entry["source"]
		old = previous.get(source)
		row = {field: entry[field] for field in ("source", "kind", "harnesses")}

		row.update(machine=machine, hash=_hash(entry["text"]), first_seen=stamp)

		if old and old["hash"] == row["hash"]:
			rows[source] = {**row, **{field: old[field] for field in ("capability", "trigger", "first_seen")}}
			result["reused"] += 1
			result["unsummarised"] += old["capability"] == f"unsummarised {old['kind']}" and not old["trigger"]

			continue

		direct = _direct(entry)

		if direct is not None:
			rows[source] = {**row, **direct}
		else:
			pending.append((entry["text"], row))

			if old:
				rows[source] = old

	model = config["extract"]["tag_model"]
	batches = [pending[index:index + BATCH_SIZE] for index in range(0, len(pending), BATCH_SIZE)]
	remaining = {row["source"] for _, row in pending}
	prompt = paths.prompt_file("inventory.md").read_text(encoding="utf-8") if batches else ""
	schema = runstate.read_json(paths.prompt_file("inventory.schema.json")) if batches else {}

	def work(batch):

		payload = {"entries": [{"n": n, "kind": row["kind"], "text": text[:TEXT_LIMIT]} for n, (text, row) in enumerate(batch, 1)]}

		result["summarised"] += len(batch)

		call = claude.call(config, prompt, schema, json.dumps(payload, ensure_ascii=False), model=model)
		summaries = _model_rows(call["output"], len(batch))
		metrics = {field: call[field] for field in ("output_tokens", "cost_usd", "duration_ms")}

		for n, summary in summaries.items():

			_, row = batch[n - 1]
			source = row["source"]

			if any(privacy.findings(value) for value in summary.values()):
				summary = {"capability": f"unsummarised {row['kind']}", "trigger": ""}
				result["unsummarised"] += 1

				runstate.log(directory, run_id, "inventory", _hash(source), "unsummarised: privacy")

			rows[source] = {**row, **summary}

			remaining.remove(source)

		if summaries:
			_write_inventory(path, rows)

		if "codex_tokens" in call:
			metrics["codex_tokens"] = call["codex_tokens"]

		metrics.update(model=call.get("model", model), input_tokens=sum(call[field] for field in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")), outcome="ok" if len(summaries) == len(batch) else "partial")

		return metrics

	# The snapshot is the resume record. Identical text can occur at different sources.
	stage_result = stage.run_items(config, root, "inventory", batches, work, _batch_key, lock=False, resume=False)

	_write_inventory(path, rows)

	result["entries"] = len(rows)

	result["unsummarised"] += len(remaining)

	if stage_result["failed"]:
		result["failed"] = stage_result["failed"]

	if stage_result["stopped"]:
		result["stopped"] = stage_result["stopped"]

	return result



def refresh(config, root, *, lock=True) -> dict:

	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	run_id = uuid.uuid4().hex

	with runstate.Lock(directory, run_id) if lock else nullcontext():
		return _refresh(config, root, machine, directory, run_id)



def word_overlap(left, right) -> float:

	words = set(WORDS.findall(left.lower()))
	other = set(WORDS.findall(right.lower()))
	union = words | other

	return len(words & other) / len(union) if union else 0



def nearest(lines, text, k=5) -> list[dict]:
	def rank(row):

		score = word_overlap(text, row["capability"] + " " + row["trigger"])

		return -score, row["source"]

	return sorted(lines, key=rank)[:k]
