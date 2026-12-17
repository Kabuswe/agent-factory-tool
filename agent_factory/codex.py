"""Headless Codex runner for structured checks in a read-only sandbox."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import claude

TOKENS_USED = re.compile(r"^[ \t]*tokens used[ \t]*:?[ \t]*(?:\r?\n[ \t]*)?([0-9][0-9,]*)[ \t]*\r?$", re.IGNORECASE | re.MULTILINE)
USAGE_LIMIT = re.compile(r"usage limit(?:.*?try again at ([^.\r\n]+))?", re.IGNORECASE)



class CallFailed(RuntimeError):
	pass



class LimitReached(claude.LimitReached):
	"""The Codex plan is exhausted; callers that cannot fall back stop cleanly, as for a Claude plan limit."""



def find_exe(config) -> str | None:

	configured = config.get("extract", {}).get("codex_command")
	local = os.environ.get("LOCALAPPDATA")

	if configured:
		return configured[0]

	if local:

		executables = [path for path in (Path(local) / "OpenAI" / "Codex" / "bin").glob("*/codex.exe") if path.is_file()]

		# Folder names are content hashes; after an app update the newest exe is the current one.
		if executables:
			return str(max(executables, key=lambda path: path.stat().st_mtime))

	return shutil.which("codex")



def run(config, prompt, schema, cwd, *, isolated=False, timeout=None) -> dict:

	executable = find_exe(config)
	settings = config["extract"]

	if executable is None:
		raise CallFailed("CodexUnavailable")

	prefix = [executable, *settings["codex_command"][1:]]
	creationflags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0

	try:
		with tempfile.TemporaryDirectory(prefix="af-codex-") as temporary:

			output_path = Path(temporary) / "output.json"
			schema_path = Path(temporary) / "schema.json"
			args = prefix + ["exec", "--ephemeral", "--skip-git-repo-check", "-m", settings["codex_model"], "-c", "model_reasoning_effort=medium", "-s", "read-only", "-C", str(cwd), "-o", str(output_path), "--output-schema", str(schema_path), "-"]

			if isolated:
				args[-1:-1] = ["--ignore-user-config", "--ignore-rules", "--disable", "apps", "--disable", "shell_tool", "-c", 'web_search="disabled"']

			schema_path.write_text(json.dumps(schema), encoding="utf-8")

			started = time.monotonic()
			completed = subprocess.run(args, input=prompt.encode("utf-8"), capture_output=True, timeout=timeout if timeout is not None else config["triage"]["timeout_s"] * 5, creationflags=creationflags)
			duration_ms = int((time.monotonic() - started) * 1000)

			if completed.returncode:

				limit = USAGE_LIMIT.search(completed.stderr.decode("utf-8", errors="replace"))

				if limit:
					raise LimitReached((limit[1] or "").strip() or None)

				raise CallFailed(f"Exit{completed.returncode}")

			if not output_path.is_file():
				raise CallFailed("NoStructuredOutput")
			output = json.loads(output_path.read_text(encoding="utf-8"))

	except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
		raise CallFailed(type(exc).__name__) from None

	if not isinstance(output, dict):
		raise CallFailed("NoStructuredOutput")

	match = TOKENS_USED.search(completed.stderr.decode("utf-8", errors="replace"))
	tokens = int(match[1].replace(",", "")) if match else 0

	return {"output": output, "tokens": tokens, "duration_ms": duration_ms}
