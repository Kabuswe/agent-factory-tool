"""Compose budgeted guidance from registry items; lint it and summarise it for people."""

import json
import re
import shutil

from . import claude, paths, privacy, runstate

AGENTS = ("claude", "codex", "copilot", "gemini")
AGENT_NAMES = {"claude": "Claude", "codex": "Codex", "copilot": "Copilot", "gemini": "Gemini"}
SKILL_AGENTS = ("claude", "codex", "gemini")
HOOK_AGENTS = ("claude",)
# Agents that load each render target; status-md is read by people, not agents.
TARGET_AGENTS = {"claude-md": {"claude"}, "agents-md": {"codex"}, "copilot-instructions": {"copilot"}, "gemini-md": {"gemini"}, "skill": set(SKILL_AGENTS), "hook": set(HOOK_AGENTS), "agent": {"claude"}, "status-md": set()}
REF = re.compile(r"\s*<!-- af: ([^|>]*?)(?: \| agents: ([^>]*?))? -->")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
FENCE = re.compile(r"```.*?```", re.DOTALL)
# Rooted, home-relative or multi-folder paths say where something is; a bare name such as a manifest does not.
LOCATED_PATH = re.compile(
	r"(?<!\w)[a-zA-Z]:[/\\]"
	r"|(?<![\w.~+-])(?:~|\.{1,2})[/\\][\w.~+-]+"
	r"|(?<![\w.~+-])[/\\][\w.~+-]+[/\\][\w.~+-]+"
	r"|(?<![\w.~+-])[\w.~+-]+(?:[/\\][\w.~+-]+){2,}"
)
SKILL_SECTIONS = ("## When to use", "## Steps", "## Checklist", "## Examples")
TOKENS_PER_WORD = 1.35
INACTIVE = ("retired", "held")



def tokens(text) -> int:
	return round(len(text.split()) * TOKENS_PER_WORD)



def _ids(text):
	return [part.strip() for part in (text or "").split(",") if part.strip()]



def _marker(ids, agents=None):
	return f"<!-- af: {', '.join(ids)}" + (f" | agents: {', '.join(agents)}" if agents else "") + " -->"



def _ordered_agents(agents):
	return [agent for agent in AGENTS if agent in agents]



def item_agents(item) -> set:
	return set().union(*(TARGET_AGENTS.get(target, set()) for target in item["renders_to"]))



def evidence(ids, items) -> dict:

	parents = set()
	projects = set()

	# Occasions are parent groups, unioned per machine so overlapping items count once.
	for item_id in ids:
		for machine, block in items.get(item_id, {}).get("evidence", {}).get("by_machine", {}).items():

			parents.update((machine, parent) for parent in block.get("parents", ()))
			projects.update(block.get("projects", ()))

	return {"occasions": len(parents), "projects": len(projects)}



def _documents(directory):

	for path in sorted(directory.rglob("*.md")):

		relative = path.relative_to(directory).as_posix()
		parts = relative.split("/")

		if relative == "README.md":
			continue

		if parts[0] == "skills" and len(parts) > 2:
			yield f"skills/{parts[1]}", path
		elif parts[0] == "hooks":
			yield f"hooks/{path.stem}", path
		else:
			yield relative, path



def references(directory) -> dict:

	found = {}

	if not directory.exists():
		return found

	for location, path in _documents(directory):
		for match in REF.finditer(path.read_text(encoding="utf-8")):
			for item_id in _ids(match[1]):
				found.setdefault(item_id, []).append(location)

	return found



def _lines(directory, name):

	path = directory / name

	return path.read_text(encoding="utf-8").splitlines() if path.exists() else []



def core_rules(directory) -> list:

	rules = []
	theme = ""

	for line in _lines(directory, "core.md"):

		match = REF.search(line)

		if line.startswith("## "):
			theme = line[3:].strip()
		elif line.startswith("- ") and match:
			rules.append({"theme": theme, "text": line[2:match.start()].strip(), "items": _ids(match[1]), "agents": _ids(match[2])})

	return rules



def practices(directory) -> list:

	found = []

	for line in _lines(directory, "practices.md"):

		match = REF.search(line)

		if line.startswith("- ") and match:
			found.append({"text": line[2:match.start()].strip(), "items": _ids(match[1])})

	return found



def _front_matter(text):

	values = {}

	if text.startswith("---\n"):
		for line in text[4:].split("\n---", 1)[0].splitlines():

			name, _, value = line.partition(":")
			value = value.strip()

			try:
				values[name.strip()] = json.loads(value) if value.startswith('"') else value
			except ValueError:
				values[name.strip()] = value

	return values



def skills(directory) -> list:

	found = []

	for path in sorted((directory / "skills").glob("*/SKILL.md")):

		text = path.read_text(encoding="utf-8")
		match = REF.search(text)
		values = _front_matter(text)

		found.append({"name": path.parent.name, "description": values.get("description", ""), "items": _ids(match[1]) if match else [], "lines": len(text.splitlines()), "front": values})

	return found



def hooks(directory) -> list:

	found = []

	for path in sorted((directory / "hooks").glob("*.md")):

		match = REF.search(path.read_text(encoding="utf-8"))

		found.append({"name": path.stem, "items": _ids(match[1]) if match else []})

	return found



def _private(text, *, allow_code=False):

	text = REF.sub(" ", text)

	if not allow_code:
		return sorted(set(privacy.findings(text)))

	# Skills may name APIs, versions and bare file names, and hold short commands in examples,
	# but never a located path, URL or address.
	def located(part, kinds):

		if "path" in kinds and not LOCATED_PATH.search(privacy.URL.sub(" ", part)):
			kinds.discard("path")

		return kinds

	prose = FENCE.sub(" ", text)
	found = located(prose, set(privacy.findings(prose)))

	for block in FENCE.findall(text):

		block = block.strip("`")
		found |= located(block, set(privacy.findings(block)) - {"code"})

	return sorted(found)



def _short(text):

	words = text.split()

	return " ".join(words[:8]) + (" ..." if len(words) > 8 else "")



def _budget_problems(rules, settings):

	problems = []

	if len(rules) > settings["core_max_rules"]:
		problems.append(f"{len(rules)} core rules; the limit is {settings['core_max_rules']}")

	for rule in rules:

		words = len(rule["text"].split())

		if words > settings["core_max_words"]:
			problems.append(f"core rule '{_short(rule['text'])}' has {words} words; the limit is {settings['core_max_words']}")

	for agent in AGENTS:

		used = sum(tokens(rule["text"]) for rule in rules if agent in rule["agents"])

		if used > settings["agent_max_tokens"]:
			problems.append(f"always-on text for {agent} is about {used} tokens; the limit is {settings['agent_max_tokens']}")

	return problems



def plan_problems(plan, items, settings) -> list:

	problems = []
	placed = {}

	def place(item_id, where):
		if item_id not in items:
			problems.append(f"{where} names unknown item {item_id}")
		elif item_id in placed:
			problems.append(f"item {item_id} is placed more than once ({placed[item_id]} and {where})")
		else:
			placed[item_id] = where

	core = plan.get("core", [])
	texts = []

	for rule in core:

		allowed = set().union(*(item_agents(items[item_id]) for item_id in rule["items"] if item_id in items))
		extra = set(rule["agents"]) - allowed

		if not rule["items"]:
			problems.append(f"core rule '{_short(rule['text'])}' carries no items")

		if not rule["agents"]:
			problems.append(f"core rule '{_short(rule['text'])}' lists no agents")
		elif extra and rule["items"]:
			problems.append(f"core rule '{_short(rule['text'])}' lists {', '.join(sorted(extra))}, which its items do not target")

		for item_id in rule["items"]:
			place(item_id, "core")

		texts += [("a core theme", rule["theme"]), (f"core rule '{_short(rule['text'])}'", rule["text"])]

	problems += _budget_problems(core, settings)

	for kind, entries, limit in (("skill", plan.get("skills", []), settings["skills_max"]), ("hook", plan.get("hooks", []), None)):

		names = set()

		if limit is not None and len(entries) > limit:
			problems.append(f"{len(entries)} skills; the limit is {limit}")

		for entry in entries:

			name = entry["name"]

			if not SLUG.fullmatch(name) or name in names:
				problems.append(f"{kind} name '{name}' must be unique, lowercase and hyphenated")

			if not entry["items"]:
				problems.append(f"{kind} '{name}' carries no items")

			names.add(name)

			for item_id in entry["items"]:
				place(item_id, f"{kind} {name}")

			texts += [(f"{kind} '{name}'", " ".join(str(value) for field, value in entry.items() if field not in ("name", "items")))]

	for practice in plan.get("practices", []):
		for item_id in practice["items"]:
			place(item_id, "practices")

		texts.append(("a practice", practice["text"]))

	for entry in plan.get("deferred", []):

		item_id = entry["id"]

		if items.get(item_id, {}).get("status") == "active":
			problems.append(f"item {item_id} is approved and in use, so it cannot be deferred")

		place(item_id, "deferred")

		texts.append((f"the reason for deferring {item_id}", entry["reason"]))

	problems += [f"item {item_id} is not placed" for item_id in items if item_id not in placed]
	problems += [f"{label} contains private text ({', '.join(kinds)})" for label, text in texts if (kinds := _private(text))]

	return problems



def skill_problems(skill, output, settings) -> list:

	if not isinstance(output, dict) or not isinstance(output.get("body"), str):
		return ["the answer has no body"]

	body = output["body"]
	problems = [f"the body lacks the section '{section}'" for section in SKILL_SECTIONS if section not in body]
	lines = len(_skill_text(skill, body).splitlines())

	if lines > settings["skill_max_lines"]:
		problems.append(f"the skill has {lines} lines; the limit is {settings['skill_max_lines']}")

	if kinds := _private(body, allow_code=True):
		problems.append(f"skill {skill['name']} contains private text ({', '.join(kinds)})")

	return problems



def lint(directory, items, settings) -> list:

	problems = []

	for item_id, locations in references(directory).items():
		if item_id not in items:
			problems.append(f"{', '.join(locations)} names unknown item {item_id}")
		elif items[item_id]["status"] in INACTIVE:
			problems.append(f"{', '.join(locations)} names item {item_id}, which is {items[item_id]['status']}")

		if len(locations) > 1:
			problems.append(f"item {item_id} is referenced in more than one place ({', '.join(locations)})")

	problems += _budget_problems(core_rules(directory), settings)

	found = skills(directory)

	if len(found) > settings["skills_max"]:
		problems.append(f"{len(found)} skills; the limit is {settings['skills_max']}")

	for skill in found:
		if skill["lines"] > settings["skill_max_lines"]:
			problems.append(f"skills/{skill['name']} has {skill['lines']} lines; the limit is {settings['skill_max_lines']}")

		if skill["front"].get("name") != skill["name"] or not skill["description"]:
			problems.append(f"skills/{skill['name']} needs a name matching its folder and a description")

	for location, path in _documents(directory):
		if kinds := _private(path.read_text(encoding="utf-8"), allow_code=location.startswith("skills/")):
			problems.append(f"{location} contains private text ({', '.join(kinds)})")

	return problems



def _call(config, root, name, payload, result):

	settings = config["guidance"]
	prompt = paths.prompt_file(f"{name}.md").read_text(encoding="utf-8")
	schema = runstate.read_json(paths.prompt_file(f"{name}.schema.json"))
	call = claude.call(config, prompt, schema, json.dumps(payload, ensure_ascii=False), model=settings["compose_model"], effort=settings["compose_effort"])

	result["calls"] += 1
	result["cost_usd"] += call["cost_usd"]

	return call["output"]



def _until_valid(config, root, name, payload, check, result):

	output = _call(config, root, name, payload, result)
	problems = check(output)

	# One rewrite with the problems listed; the problem text goes only to the model.
	if problems:

		output = _call(config, root, name, {**payload, "previous": output, "problems": problems}, result)

		if check(output):
			raise RuntimeError(f"compose could not produce valid {name} output; {len(check(output))} problems remain")

	return output



def _item_view(item, items):
	return {
		"id": item["id"],
		"status": "approved" if item["status"] == "active" else "new",
		"kind": item["kind"],
		"capability": item["capability"],
		"trigger": item["trigger"],
		"agents": _ordered_agents(item_agents(item)),
		"body": item.get("body", "")[:800],
		"evidence": evidence([item["id"]], items),
	}



def _current_view(current):

	if not current or not current.exists():
		return {}

	view = {name: (current / name).read_text(encoding="utf-8") for name in ("core.md", "practices.md") if (current / name).exists()}

	view["skills"] = {path.parent.name: path.read_text(encoding="utf-8") for path in sorted((current / "skills").glob("*/SKILL.md"))}
	view["hooks"] = {path.stem: path.read_text(encoding="utf-8") for path in sorted((current / "hooks").glob("*.md"))}

	return view



def _skill_text(skill, body):
	return f"---\nname: {skill['name']}\ndescription: {json.dumps(skill['description'], ensure_ascii=False)}\n---\n{_marker(skill['items'])}\n\n{body.strip()}\n"



def _skill_body(path):

	text = path.read_text(encoding="utf-8")
	match = REF.search(text)

	return text[match.end():].strip() if match else ""



def _files(plan, bodies):

	files = {}
	lines = ["# Core rules", "", "Always loaded by the agents named on each line. Keep each rule to one line; edit or delete lines in the approval PR.", ""]
	themes = list(dict.fromkeys(rule["theme"] for rule in plan["core"]))

	for theme in themes:

		lines += [f"## {theme}", ""]
		lines += [f"- {rule['text']} {_marker(rule['items'], _ordered_agents(rule['agents']))}" for rule in plan["core"] if rule["theme"] == theme]
		lines.append("")

	files["core.md"] = "\n".join(lines)

	if plan["practices"]:
		files["practices.md"] = "\n".join(["# Practices", "", "Advice for you; agents do not load this file.", "", *(f"- {practice['text']} {_marker(practice['items'])}" for practice in plan["practices"]), ""])

	for skill in plan["skills"]:
		files[f"skills/{skill['name']}/SKILL.md"] = _skill_text(skill, bodies[skill["name"]])

	for hook in plan["hooks"]:
		files[f"hooks/{hook['name']}.md"] = "\n".join([
			f"# {hook['name']}", "", _marker(hook["items"]), "",
			"Spec only: the hook is built and reviewed in a later step and is not active yet.", "",
			"## Purpose", "", hook["purpose"], "", "## Trigger", "", hook["trigger"], "", "## Behaviour", "", hook["behaviour"], "",
			"## Acceptance checks", "", *(f"- {check}" for check in hook["acceptance"]), "",
		])

	return files



def compose(config, root, items, current, out) -> dict:

	settings = config["guidance"]
	result = {"calls": 0, "cost_usd": 0.0}
	budget = {field: settings[field] for field in ("core_max_rules", "core_max_words", "agent_max_tokens", "skills_max", "skill_max_lines")}
	payload = {"budget": budget, "items": [_item_view(item, items) for item in items.values()], "current": _current_view(current)}
	plan = _until_valid(config, root, "compose-plan", payload, lambda output: plan_problems(output, items, settings) if isinstance(output, dict) else ["the answer is not a plan"], result)
	bodies = {}
	kept = []

	for skill in plan["skills"]:

		existing = current / "skills" / skill["name"] / "SKILL.md" if current else None
		skill_payload = {"name": skill["name"], "description": skill["description"], "max_lines": settings["skill_max_lines"], "items": [_item_view(items[item_id], items) for item_id in skill["items"]], "current": _skill_body(existing) if existing and existing.exists() else ""}

		try:
			bodies[skill["name"]] = _until_valid(config, root, "compose-skill", skill_payload, lambda output, skill=skill: skill_problems(skill, output, settings), result)["body"]
		except RuntimeError:
			# An approved skill keeps its current text; a new one that will not pass its checks waits.
			if skill_payload["current"] and not skill_problems(skill, {"body": skill_payload["current"]}, settings):
				bodies[skill["name"]] = skill_payload["current"]

				kept.append(skill)

				continue

			plan["deferred"] += [{"id": item_id, "reason": f"Its skill ({skill['name']}) did not pass the checks this time"} for item_id in skill["items"]]

			continue

		kept.append(skill)

	plan["skills"] = kept

	staging = out.parent / f"{out.name}.new"

	if staging.exists():
		shutil.rmtree(staging)

	for relative, text in _files(plan, bodies).items():

		path = staging / relative

		path.parent.mkdir(parents=True, exist_ok=True)

		path.write_text(text, encoding="utf-8", newline="\n")

	if problems := lint(staging, items, settings):
		shutil.rmtree(staging)

		raise RuntimeError(f"composed guidance fails lint; {len(problems)} problems")

	(staging / "README.md").write_text(readme(staging, items, plan["deferred"], settings), encoding="utf-8", newline="\n")

	if out.exists():
		shutil.rmtree(out)

	staging.rename(out)

	result.update(placed=sorted(references(out)), deferred=plan["deferred"], cost_usd=round(result["cost_usd"], 4))

	return result



def _cell(text):
	return " ".join(str(text).split()).replace("|", "\\|")



def readme(directory, items, deferred, settings) -> str:

	rules = core_rules(directory)
	found_skills = skills(directory)
	found_hooks = hooks(directory)
	found_practices = practices(directory)
	budget = settings["agent_max_tokens"]
	lines = [
		"# How your agents are tuned", "",
		"Generated by agent-factory from the evidence registry. The other files in this folder are what the agents read; edit them in the approval PR. This page is rebuilt from them.", "",
		"| Agent | Always-on rules | Always-on tokens (budget) | Skills | Hook specs |", "|---|---|---|---|---|",
	]

	for agent in AGENTS:

		own = [rule for rule in rules if agent in rule["agents"]]

		lines.append(f"| {AGENT_NAMES[agent]} | {len(own)} | {sum(tokens(rule['text']) for rule in own)} / {budget} | {len(found_skills) if agent in SKILL_AGENTS else 0} | {len(found_hooks) if agent in HOOK_AGENTS else 0} |")

	lines += ["", "Always-on rules load into every session. Skills load only when their description matches the task. Hook specs do nothing until they are built. Occasions count separate sessions or orchestrations where the pattern was seen.", ""]

	def table(title, intro, header, rows):
		if rows:
			lines.extend([title, "", intro, "", header, "|" + "---|" * (header.count("|") - 1), *rows, ""])

	def numbers(ids):

		found = evidence(ids, items)

		return f"{found['occasions']} | {found['projects']} | {', '.join(ids)}"

	table("## Always-on rules", "From core.md, grouped by theme there.", "| Rule | Agents | Occasions | Projects | Items |", [f"| {_cell(rule['text'])} | {', '.join(rule['agents'])} | {numbers(rule['items'])} |" for rule in rules])
	table("## Skills", "Each skill folder holds the procedure, a checklist and short examples.", "| Skill | Loads when | Occasions | Projects | Items |", [f"| {skill['name']} | {_cell(skill['description'])} | {numbers(skill['items'])} |" for skill in found_skills])
	table("## Hook specs", "Not active yet: code is built and reviewed in a later step.", "| Hook | Occasions | Projects | Items |", [f"| {hook['name']} | {numbers(hook['items'])} |" for hook in found_hooks])
	table("## Practices", "For you; agents do not load these.", "| Practice | Occasions | Projects | Items |", [f"| {_cell(practice['text'])} | {numbers(practice['items'])} |" for practice in found_practices])
	table("## Waiting", "Approved by evidence but not placed this time. They are reconsidered when the guidance is next composed.", "| Item | Why it is waiting | Occasions | Projects |", [f"| {entry['id']} | {_cell(entry['reason'])} | {evidence([entry['id']], items)['occasions']} | {evidence([entry['id']], items)['projects']} |" for entry in deferred])

	lines += [
		"## Changing this", "",
		"- In the approval PR, reword any line or skill freely: your wording is kept.",
		"- Delete a rule line, practice line, skill folder or hook file to reject the items it carries. They are not proposed again.",
		"- After merging, `python af.py render` previews what each agent's files would contain, and `python af.py render --apply` writes them.",
		"",
	]

	return "\n".join(lines)
