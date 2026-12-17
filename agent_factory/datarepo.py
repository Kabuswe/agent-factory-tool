"""Create the private data repo and remember where it is."""

import re
import subprocess
from pathlib import Path

from . import paths, setup

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "data-repo"
SETUP_HINT = "No data repo set up. Run: " + paths.af("init --data <folder>")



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

	setup.set_local("data", "path", Path(path).resolve().as_posix())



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
	existing_guidance = (path / "guidance" / "release.json").exists()

	for source in sorted(TEMPLATE.rglob("*")):

		if not source.is_file():
			continue

		relative = source.relative_to(TEMPLATE)
		# A starter skill would invalidate an existing release digest.
		if existing_guidance and relative.parts[0] == "guidance":
			continue
		target = path / relative

		if target.exists():
			continue

		target.parent.mkdir(parents=True, exist_ok=True)

		data = source.read_bytes().replace(b"{{TOOL_REPO}}", tool_repo.encode()).replace(b"{{TOOL_REF}}", tool_ref.encode())

		target.write_bytes(data)

		created.append(relative.as_posix())

	remember(path)

	committed = False
	steps = []

	if created:
		_git(path, "add", "--", *created)

		committed = _git(path, "commit", "--quiet", "-m", "af: create data repo", "--", *created).returncode == 0

		if not committed:
			steps.append(f"Set your git name and email, then commit: git -C \"{path}\" commit -m \"af: create data repo\"")

	has_remote = bool(_git(path, "remote").stdout.strip())

	if not has_remote:
		steps.append(f"Create a private remote: gh repo create agent-guidance --private --source \"{path}\" --push")

	return {
		"data": str(path),
		"created": created,
		"committed": committed,
		"remote": has_remote,
		"next": " Then: ".join(steps) or None,
	}
