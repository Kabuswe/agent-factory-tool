"""Restricted, headless inference adapters. Diagnostics never include CLI text."""

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from . import claude, models


def catalog(settings, installed, *, discover=True):
	"""Saved choices plus bounded discovery. Only doctor confirms actual model access."""
	items = {key: [] for key in models.PROVIDERS}
	for key, model in settings.get("model_preferences", {}).items():
		name = key.partition("_")[0]
		if name in items:
			try:
				models.validate_pair(name, model)
			except RuntimeError:
				continue
			items[name].append(model)
	for name, model in models.defaults(settings).items():
		if model:
			items[name].append(model)
	if "models" in settings:
		for name, model in models.plan(settings):
			items[name].insert(0, model)
	if discover and "opencode" in installed:
		try:
			with tempfile.TemporaryDirectory(prefix="af-catalog-") as cwd:
				run = subprocess.run([*models.command(settings, "opencode"), "models", "--standalone"],
					cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=12)
			if not run.returncode:
				for value in run.stdout.decode("utf8").splitlines()[:2000]:
					try:
						models.validate_pair("opencode", value.strip())
					except RuntimeError:
						continue
					items["opencode"].append(value.strip())
		except (OSError, UnicodeError, subprocess.TimeoutExpired):
			pass
	return {k: list(dict.fromkeys(v)) for k, v in items.items()}


def read_output(name, raw):
	text = raw.decode("utf-8-sig").strip()
	if name == "opencode":
		parts = []
		complete = False
		for line in text.splitlines():
			if not line.strip():
				continue
			item = json.loads(line)
			kind, part = item["type"], item.get("part", {})
			if kind == "error":
				raise claude.CallFailed("ErrorResult")
			if kind in ("tool_use", "tool", "tool_call"):
				raise claude.CallFailed("InvalidOutput")
			if kind == "text":
				parts.append(part["text"])
			if kind == "step_finish":
				complete = part.get("reason") == "stop"
		if not complete or not parts:
			raise ValueError
		text = "".join(parts)
	elif name == "grok":
		wrapper = json.loads(text)
		if wrapper.get("type") == "error" or wrapper.get("is_error") or wrapper.get("error"):
			raise claude.CallFailed("ErrorResult")
		text = wrapper.get("result", wrapper.get("response", wrapper.get("text")))
		if isinstance(text, dict):
			return text
	elif name == "hermes":
		text = re.sub(r"\n(?:session_id|Session ID):\s*[\w-]+\s*$", "", text)
	if not isinstance(text, str):
		raise ValueError
	text = text.strip()
	if text.startswith("```json") and text.endswith("```"):
		text = text[7:-3].strip()
	return json.loads(text)


def invoke(settings, name, model, prompt, schema, cwd, timeout):
	models.validate_pair(name, model)
	command = list(models.command(settings, name))
	started = time.monotonic()
	content = ("No tools. Return ONLY a JSON value matching this schema:\n" + json.dumps(schema) + "\n" + prompt).encode()
	env = {**os.environ, "NO_COLOR": "1"}
	try:
		with tempfile.TemporaryDirectory(dir=cwd, prefix="af-inference-") as directory:
			if name == "opencode":
				env.update(OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_DISABLE_CLAUDE_CODE="1")
				policy = {"permissions": [{"action": "*", "resource": "*", "effect": "deny"}]}
				(Path(directory) / "opencode.json").write_text(json.dumps(policy), encoding="utf8")
				command += ["run", "--standalone", "--format", "json", "--archived", "--model", model]
			elif name == "grok":
				path = Path(directory) / "request.txt"
				path.write_bytes(content)
				content = b""
				command += ["--no-auto-update", "--no-memory", "--no-subagents", "--disable-web-search",
					"--deny", "*", "--tools=", "--model", model, "--output-format", "json", "--prompt-file", str(path)]
			elif name == "hermes":
				backend, identifier = model.split("/", 1)
				command += ["chat", "--safe-mode", "--toolsets", "none", "--quiet", "--query-file", "-",
					"--provider", backend, "--model", identifier]
			else:
				raise claude.CallFailed("UnknownHarness")
			run = subprocess.run(command, env=env, cwd=directory, input=content, capture_output=True, timeout=timeout)
	except (OSError, subprocess.TimeoutExpired) as exc:
		raise claude.CallFailed(type(exc).__name__) from None
	if run.returncode:
		output = run.stdout + b"\n" + run.stderr
		if re.search(rb'\b429\b|provider\.free-limit|rate.limit', output, re.I):
			raise claude.LimitReached()
		if re.search(rb"\b401\b|not signed in|unauthenticated", output, re.I):
			raise claude.CallFailed("HTTP401")
		raise claude.CallFailed(f"Exit{run.returncode}")
	if re.search(rb"falling back model_id|names no tool", run.stderr, re.I):
		raise claude.CallFailed("UnexpectedRoute")
	try:
		result = read_output(name, run.stdout)
	except (ValueError, AttributeError, KeyError, TypeError, RecursionError):
		raise claude.CallFailed("InvalidOutput") from None
	return {"output": result, "duration_ms": round((time.monotonic() - started) * 1000)}
