"""Write approved guidance into each agent's own files, between markers and with a backup."""

import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from . import candidates, guidance, paths
from .ingest import ITEM_FIELDS

BEGIN = "<!-- agent-factory:begin -->"
END = "<!-- agent-factory:end -->"
PREFIX = "af-"
# Agent, always-on file setting, skills folder setting.
TARGETS = (("claude", "claude_md", "claude_skills"), ("codex", "codex_md", "codex_skills"), ("gemini", "gemini_md", "gemini_skills"))
PORTABLE_TARGETS = ("opencode", "grok", "hermes")
TARGETS += tuple((key, key + "_md", key + "_skills") for key in PORTABLE_TARGETS)
NAME = re.compile(r"^name:.*$", re.MULTILINE)



def _expand(value):
	return Path(os.path.expanduser(value))



def block(rules, agent) -> str:

	required = set(guidance.SKILL_AGENTS) if agent in PORTABLE_TARGETS else {agent}
	own = [rule for rule in rules if required.issubset(rule["agents"])]

	if not own:
		return ""

	lines = [BEGIN, "## Agent factory", "", "Generated from approved agent-factory guidance. Change it there; edits here are replaced.", ""]

	for theme in dict.fromkeys(rule["theme"] for rule in own):
		lines += [f"### {theme}", "", *(f"- {rule['text']}" for rule in own if rule["theme"] == theme), ""]

	lines.append(END)

	return "\n".join(lines) + "\n"



def replace_block(text, new) -> str:

	newline = "\r\n" if "\r\n" in text else "\n"
	new = new.replace("\n", newline)
	start = text.find(BEGIN)
	end = text.find(END, start + 1) if start != -1 else -1

	# Only the marked block is ours; everything around it is kept byte for byte.
	if start != -1 and end != -1:

		end += len(END)

		if text.startswith(newline, end):
			end += len(newline)

		return text[:start] + new + text[end:]

	if not new:
		return text

	separator = "" if not text else newline if text.endswith(newline) else newline * 2

	return text + separator + new



def _skill_text(skill_path, name):

	text = skill_path.read_text(encoding="utf-8")
	text = guidance.REF.sub("", text, count=1)

	return NAME.sub(f"name: {PREFIX}{name}", text, count=1)



def _read(path):
	return path.read_bytes().decode("utf-8") if path.exists() else None



def plan(config, root, source=None) -> dict:

	directory = source or root / "guidance"
	rules = guidance.core_rules(directory)
	found = guidance.skills(directory)
	settings = config["render"]
	files = {}

	for agent, md_key, skills_key in TARGETS:

		if not settings.get(md_key) or not settings.get(skills_key):
			continue

		target = _expand(settings[md_key])
		folder = _expand(settings[skills_key])
		before = _read(target)
		rendered = block(rules, agent)

		if before is not None or rendered:
			files[target] = replace_block(before or "", rendered)

		wanted = {folder / f"{PREFIX}{skill['name']}" / "SKILL.md": _skill_text(directory / "skills" / skill["name"] / "SKILL.md", skill["name"]) for skill in found}

		# Only af- skill folders belong to render; a stale one is removed.
		for existing in sorted(folder.glob(f"{PREFIX}*/SKILL.md")):
			if existing not in wanted:
				files[existing] = None

		files.update(wanted)

	# Copilot's user-level location is not settled, so it gets a file to copy by hand.
	files[paths.home() / "render" / "copilot-instructions.md"] = block(rules, "copilot")

	return files



def _relative(path):

	try:
		return Path("home") / path.relative_to(Path.home())
	except ValueError:
		return Path(*path.parts[1:])



def _change(path, before, after):

	old = set((before or "").splitlines())
	new = set((after or "").splitlines())

	return {"path": str(path), "action": "remove" if after is None else "create" if before is None else "update", "added": len(new - old), "removed": len(old - new)}



def render(config, root, *, apply=False, source=None) -> dict:

	directory = source or root / "guidance"
	items = {path.stem: candidates.read(path, ITEM_FIELDS) for path in sorted((root / "registry" / "items").glob("*.md"))}

	if problems := guidance.lint(directory, items, config["guidance"]):
		raise RuntimeError(f"guidance fails lint ({len(problems)} problems); run {paths.af('lint')}")

	files = plan(config, root, source)
	changes = [_change(path, _read(path), text) for path, text in files.items() if _read(path) != text]

	if not apply:

		preview = paths.home() / "render-preview"

		if preview.exists():
			shutil.rmtree(preview)

		for path, text in files.items():
			if text is not None:

				target = preview / _relative(path)

				target.parent.mkdir(parents=True, exist_ok=True)

				target.write_bytes(text.encode("utf-8"))

		return {"applied": False, "preview": str(preview), "changes": changes}

	backup = paths.home() / "backups" / datetime.now().strftime("%Y%m%d-%H%M%S")

	for path, text in files.items():

		before = _read(path)

		if before == text:
			continue

		if before is not None:

			saved = backup / _relative(path)

			saved.parent.mkdir(parents=True, exist_ok=True)

			shutil.copy2(path, saved)

		if text is None:
			shutil.rmtree(path.parent)
		else:
			path.parent.mkdir(parents=True, exist_ok=True)

			path.write_bytes(text.encode("utf-8"))

	return {"applied": True, "backup": str(backup), "changes": changes}
