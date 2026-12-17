"""First-run setup that init does for you: the salt, its cross-machine check, and claudex's config in WSL."""

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path, PureWindowsPath

from . import config, models, paths, runstate, trace_store

DEFAULT_SALT = "agent-factory"
SALT_CHECK = "salt-check.json"

# Session folders claudex should read, relative to the Windows user folder.
SESSION_DIRS = {
	"claude": [".claude/projects"],
	"codex": [".codex/sessions", ".codex/archived_sessions"],
	"copilot": [".copilot/session-state"],
	"copilot-vscode": ["AppData/Roaming/Code/User/workspaceStorage", "AppData/Roaming/Code/User/globalStorage/emptyWindowChatSessions"],
}



def preferences(settings, args):
	"""Collect both choices before writing either to the local configuration."""
	if getattr(args, "ink", False):
		from . import onboarding

		choice, limit = onboarding.collect(settings, args)
		trace_store.raw_limit(settings, limit)
		models.remember(choice, skill_traces={"max_raw_mib": limit})
		return choice, limit
	options = models.changes(args)
	interactive = not (args.json or options or args.trace_max_mib is not None) and sys.stdin.isatty() and sys.stdout.isatty()
	if "models" in settings and not options:
		models.plan(settings)
		choice = {"fallback": "none", **settings["models"]}
	else:
		choice = models.choose(settings, options, interactive=interactive)

	limit = args.trace_max_mib
	if limit is None:
		limit = settings["skill_traces"]["max_raw_mib"]
		local = paths.home() / "config.toml"
		if interactive and (not local.exists() or "max_raw_mib" not in paths.read_toml(local).get("skill_traces", {})):
			print("Larger local trace files need more memory and time. This does not change model prompts.")
			try:
				answer = input(f"Maximum MiB per trace file (1-{trace_store.MAX_RAW_MIB}) [{limit}]: ").strip()
			except EOFError:
				raise RuntimeError("Setup cancelled. Use --trace-max-mib for unattended setup.") from None
			if answer:
				try:
					limit = int(answer)
				except ValueError:
					raise RuntimeError("Enter a whole number of MiB for the trace limit.") from None

	trace_store.raw_limit(settings, limit)
	models.remember(choice, skill_traces={"max_raw_mib": limit})
	return choice, limit



def set_local(section, key, value):
	"""Set one string value in ~/.agent-factory/config.toml, keeping everything else."""

	local = paths.home() / "config.toml"

	local.parent.mkdir(parents=True, exist_ok=True)

	text = local.read_text(encoding="utf-8-sig") if local.exists() else ""
	line = f"{key} = '{value}'"
	block = re.search(rf"(?ms)^\[{re.escape(section)}\]\s*$(.*?)(?=^\[|\Z)", text)
	pattern = rf"(?m)^{re.escape(key)}\s*=.*$"

	if block and re.search(pattern, block[1]):
		body = re.sub(pattern, line.replace("\\", "\\\\"), block[1], count=1)
		text = text[:block.start(1)] + body + text[block.end(1):]
	elif block:
		text = text[:block.end(0)].rstrip("\n") + "\n" + line + "\n" + text[block.end(0):]
	else:
		text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + f"[{section}]\n" + line + "\n"

	local.write_text(text, encoding="utf-8", newline="\n")



def _local_salt():

	local = paths.home() / "config.toml"

	return paths.read_toml(local).get("projects", {}).get("salt") if local.exists() else None



def fingerprint(salt):
	# A one-way check value: lets machines compare salts without publishing them.
	return hashlib.sha256(f"agent-factory salt check\0{salt}".encode()).hexdigest()[:16]



def ensure_salt(root, machine) -> dict:
	"""Create a salt on the first machine; on later machines, insist it is copied so hashes match."""

	salt = _local_salt()
	others = [path.name for path in sorted((root / "machines").glob("*")) if path.is_dir() and path.name != machine and (path / SALT_CHECK).exists()]

	if not salt or salt == DEFAULT_SALT:

		if others:
			return {"salt": "missing", "detail": "other machines already use a salt; copy ~/.agent-factory/config.toml from one of them"}

		salt = secrets.token_hex(32)

		set_local("projects", "salt", salt)

		created = True
	else:
		created = False

	runstate.atomic_json(paths.machine_dir(root, machine) / SALT_CHECK, {"check": fingerprint(salt)})

	return {"salt": "created" if created else "kept"}



def salt_status(root, machine, salt) -> tuple[str, str]:
	"""Doctor's view: default salt, or a fingerprint that differs from another machine's."""

	if not salt or salt == DEFAULT_SALT:
		return "fail", "no private salt; project hashes can be guessed"

	mine = fingerprint(salt)
	different = sorted(path.parent.name for path in (root / "machines").glob(f"*/{SALT_CHECK}") if path.parent.name != machine and runstate.read_json(path, {}).get("check") != mine)

	if different:
		return "fail", "salt differs from " + ", ".join(different)

	return "pass", "private salt set"



def wsl_path(path) -> str:
	"""C:\\Users\\you -> /mnt/c/Users/you"""

	windows = PureWindowsPath(path)

	return "/mnt/" + windows.drive.rstrip(":").lower() + "/" + "/".join(windows.parts[1:])



def claudex_config(user_home) -> dict:
	"""claudex's providers block for the session folders that exist on this Windows machine."""

	providers = {}

	for provider, relatives in SESSION_DIRS.items():

		found = [wsl_path(Path(user_home) / relative) for relative in relatives if (Path(user_home) / relative).is_dir()]

		if found:
			providers[provider] = {"session_dirs": found}

	return {"providers": providers}



def ensure_claudex_config(settings, user_home=None, run=subprocess.run) -> dict:
	"""On Windows with claudex in WSL, write ~/.claudex/config.json there if it is missing. Never overwrites."""

	command = settings["claudex"]["command"]

	if os.name != "nt" or command:
		return {"claudex_config": "skipped"}

	config = claudex_config(user_home or Path.home())
	distro = settings["claudex"].get("wsl_distro") or ""
	prefix = ["wsl.exe", *(["-d", distro] if distro else []), "-e", "bash", "-lc"]
	script = 'test -e ~/.claudex/config.json && exit 3; mkdir -p ~/.claudex && cat > ~/.claudex/config.json'

	try:
		result = run([*prefix, script], input=json.dumps(config, indent=2).encode(), capture_output=True, timeout=60)
	except (OSError, subprocess.TimeoutExpired) as exc:
		return {"claudex_config": "unavailable", "reason": type(exc).__name__}

	if result.returncode == 3:
		return {"claudex_config": "kept"}

	if result.returncode:
		return {"claudex_config": "failed", "exit": result.returncode}

	return {"claudex_config": "written", "providers": sorted(config["providers"])}
