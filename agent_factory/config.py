"""Load defaults and local overrides, and save explicitly selected preferences."""

import json
import re
import tomllib

from . import paths, runstate



def _deep_merge(base, overrides):
	for key, value in overrides.items():
		if isinstance(value, dict) and isinstance(base.get(key), dict):
			_deep_merge(base[key], value)
		else:
			base[key] = value



def _update_section(lines, section, values, nl):
	start = next((i for i, line in enumerate(lines) if re.match(rf"^\s*\[\s*{section}\s*\]\s*(?:#.*)?$", line)), None)
	if start is None:
		lines.append((nl if lines else "") + f"[{section}]" + nl)
		start = len(lines) - 1
	end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
	pending = dict(values)
	for i in range(start + 1, end):
		match = re.fullmatch(r'(\s*(\w+)\s*=\s*)(?:"[^"]*"|\'[^\']*\'|[+-]?[0-9_]+|\[[^\r\n]*\])([ \t]*(?:#[^\r\n]*)?\r?\n?)', lines[i])
		if match and match[2] in pending:
			lines[i] = match[1] + json.dumps(pending.pop(match[2])) + match[3]
	if not lines[end - 1].endswith("\n"):
		lines[end - 1] += nl
	lines[end:end] = [f"{key} = {json.dumps(value)}{nl}" for key, value in pending.items()]


def save_preferences(**sections):
	"""Replace only owned TOML keys. Validate the whole file before an atomic write."""
	path = paths.home() / "config.toml"
	raw = path.read_bytes() if path.exists() else b""
	text = raw.decode("utf-8-sig")
	previous = tomllib.loads(text)
	expected = dict(previous)
	nl = "\r\n" if "\r\n" in text else "\n"
	lines = text.splitlines(keepends=True)
	for section, values in sections.items():
		expected[section] = {**previous.get(section, {}), **values}
		if expected[section] != previous.get(section):
			_update_section(lines, section, values, nl)
	if previous == expected:
		return
	updated = "".join(lines)
	try:
		if tomllib.loads(updated) != expected:
			raise ValueError
	except ValueError:
		raise RuntimeError("Cannot safely edit preferences. Use a separate table with one key per line.") from None
	encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
	runstate.atomic_bytes(path, updated.encode(encoding))


def load(root=None):

	# Defaults ship with the tool; root is accepted for older callers but no longer read.
	config = paths.read_toml(paths.repo_root() / "config" / "defaults.toml")
	local = paths.home() / "config.toml"

	if local.exists():

		overrides = paths.read_toml(local)

		for section, values in overrides.items():
			if not isinstance(values, dict):
				raise ValueError("Configuration sections must be tables")

			_deep_merge(config.setdefault(section, {}), values)

	return config
