"""Create the private data repo and remember where it is."""

import re
import subprocess
from pathlib import Path

from . import paths

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "data-repo"
SETUP_HINT = "No data repo set up. Run: python af.py init --data <folder>"



def legacy(root):
	"""A tool checkout that already holds machine data from before the split."""

	return root == paths.repo_root() and (root / "machines").is_dir()



def ready(root):
	return root != paths.repo_root() or legacy(root)



def _git(cwd, *args):
	return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=60)



def _tool_identity():

	tool = paths.repo_root()
	url = _git(tool, "remote", "get-url", "origin").stdout.strip()
	match = re.search(r"github\.com[:/]+([^/\s]+/[^/\s]+?)(?:\.git)?/?$", url)
	# A local commit may never be pushed; pin to the latest release tag, or follow main.
	tag = _git(tool, "describe", "--tags", "--abbrev=0").stdout.strip()

	return (match[1] if match else "OWNER/agent-factory"), (tag or "main")



def remember(path):
	"""Write [data] path into the local config, keeping everything else."""

	local = paths.home() / "config.toml"

	local.parent.mkdir(parents=True, exist_ok=True)

	text = local.read_text(encoding="utf-8-sig") if local.exists() else ""
	line = f"path = '{path.as_posix()}'"
	section = re.search(r"(?ms)^\[data\]\s*$(.*?)(?=^\[|\Z)", text)

	if section and re.search(r"(?m)^path\s*=.*$", section[1]):
		body = re.sub(r"(?m)^path\s*=.*$", line, section[1], count=1)
		text = text[:section.start(1)] + body + text[section.end(1):]
	elif section:
		text = text[:section.end(0)].rstrip("\n") + "\n" + line + "\n" + text[section.end(0):]
	else:
		text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + "[data]\n" + line + "\n"

	local.write_text(text, encoding="utf-8", newline="\n")



def create(path) -> dict:
	"""Create or adopt a data folder: git repo, skeleton files, local config. Existing files are never overwritten."""

	path = Path(path).expanduser().resolve()
	tool = paths.repo_root()

	if path == tool or path.is_relative_to(tool):
		raise ValueError("The data folder must be outside the tool checkout")

	if paths.home().is_relative_to(path):
		raise ValueError("AF_HOME must not be inside the data folder")

	path.mkdir(parents=True, exist_ok=True)

	if not (path / ".git").exists():
		_git(path, "init", "--quiet", "--initial-branch=main")

	tool_repo, tool_ref = _tool_identity()
	created = []

	for source in sorted(TEMPLATE.rglob("*")):

		if not source.is_file():
			continue

		relative = source.relative_to(TEMPLATE)
		target = path / relative

		if target.exists():
			continue

		target.parent.mkdir(parents=True, exist_ok=True)

		data = source.read_bytes().replace(b"{{TOOL_REPO}}", tool_repo.encode()).replace(b"{{TOOL_REF}}", tool_ref.encode())

		target.write_bytes(data)

		created.append(relative.as_posix())

	remember(path)

	committed = False

	if created:
		_git(path, "add", "--", *created)

		committed = _git(path, "commit", "--quiet", "-m", "af: create data repo", "--", *created).returncode == 0

	has_remote = bool(_git(path, "remote").stdout.strip())

	return {
		"data": str(path),
		"created": created,
		"committed": committed,
		"remote": has_remote,
		"next": None if has_remote else f"Create a private remote: gh repo create agent-guidance --private --source \"{path}\" --push",
	}
