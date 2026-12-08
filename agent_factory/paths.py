"""Repository and local-only paths."""

import os
import re
import secrets
import socket
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path



def now():
	return datetime.now(timezone.utc).isoformat(timespec="milliseconds")



def repo_root():
	"""The tool checkout: code, prompts, schemas and default config."""

	return Path(__file__).resolve().parent.parent



def platform() -> str:
	"""windows, macos or linux: picks the install and run commands that hints print."""

	if os.name == "nt":
		return "windows"

	return "macos" if sys.platform == "darwin" else "linux"



def af(arguments: str) -> str:
	"""The command to run the tool on this machine: python on Windows, python3 elsewhere."""

	return ("python" if platform() == "windows" else "python3") + " af.py " + arguments



def home():
	return Path(os.environ.get("AF_HOME", Path.home() / ".agent-factory")).expanduser().resolve()



def data_root():
	"""Where machines/, registry/, guidance/ and STATUS.md live: AF_DATA, then [data] path in the local config, then the tool checkout."""

	value = os.environ.get("AF_DATA")

	if not value:

		local = home() / "config.toml"

		value = read_toml(local).get("data", {}).get("path") if local.exists() else None

	return Path(value).expanduser().resolve() if value else repo_root()



def prompt_file(name):
	"""Prompts and schemas belong to the tool, never to the data repo."""

	return repo_root() / "prompts" / name



def safe_part(value):
	if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", value):
		raise ValueError("Unsafe metadata identifier")

	return value



def read_toml(path):
	# Notepad and Windows PowerShell 5.1 often save UTF-8 with a byte-order mark.
	return tomllib.loads(path.read_text(encoding="utf-8-sig"))



def machine_id():

	data = read_toml(home() / "machine.toml")

	return safe_part(data["id"])



def machine_dir(root=None, machine=None):
	return (root or data_root()) / "machines" / safe_part(machine or machine_id())



def initialize(root=None):

	local = home()

	local.mkdir(parents=True, exist_ok=True)

	identity = local / "machine.toml"

	if not identity.exists():

		slug = re.sub(r"[^a-z0-9]+", "-", socket.gethostname().lower()).strip("-") or "machine"
		machine = slug + "-" + secrets.token_hex(2)

		try:
			with identity.open("x", encoding="utf-8") as stream:
				stream.write(f'id = "{machine}"\ncreated = "{now()}"\n')
		except FileExistsError:
			pass

	(local / "raw").mkdir(exist_ok=True)

	(local / "config.toml").touch(exist_ok=True)

	machine = machine_id()

	machine_dir(root, machine).mkdir(parents=True, exist_ok=True)

	return machine
