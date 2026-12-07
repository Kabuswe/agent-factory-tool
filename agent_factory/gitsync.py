"""Persist machine metadata and publish shared files from private worktrees."""

import subprocess
import uuid
from pathlib import Path

from . import paths, runstate



def git(root, *args):

	result = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=120)

	if result.returncode:
		raise RuntimeError(f"git {args[0]} failed (exit {result.returncode})")

	return result.stdout.decode("utf-8", errors="replace").strip()



def sync(root, machine, stage, count, config, run_id):

	directory = paths.machine_dir(root, machine)
	relative = f"machines/{paths.safe_part(machine)}"
	settings = config["persist"]

	try:
		if git(root, "status", "--porcelain", "--", relative):
			git(root, "add", "--", relative)

			git(root, "commit", "-m", f"af: {machine} {stage} {count} items", "--", relative)

		if not settings["auto_push"]:
			clear_error(directory)

			return True

		if settings["remote"] not in git(root, "remote").splitlines():
			clear_error(directory)

			runstate.log(directory, run_id, "git", None, "push skipped: no remote")

			return True

		git(root, "pull", "--rebase", "--autostash", settings["remote"])

		git(root, "push", settings["remote"])

		state = runstate.read_json(directory / "state.json")

		state.setdefault("last_success", {})["push"] = paths.now()
		state["git_error"] = None

		runstate.atomic_json(directory / "state.json", state)

		runstate.log(directory, run_id, "git", None, "push succeeded")

		return True
	except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:

		state = runstate.read_json(directory / "state.json")

		state["git_error"] = f"git sync failed ({type(exc).__name__}); check git status and remote authentication"

		runstate.atomic_json(directory / "state.json", state)

		runstate.log(directory, run_id, "git", None, state["git_error"])

		return False



def clear_error(directory):

	state = runstate.read_json(directory / "state.json")

	if state.get("git_error"):

		state["git_error"] = None

		runstate.atomic_json(directory / "state.json", state)



def _remote_branch(root, remote):

	prefix = f"refs/remotes/{remote}/"

	try:
		head = git(root, "symbolic-ref", "--quiet", prefix + "HEAD")
	except RuntimeError:
		try:

			head_ref = git(root, "ls-remote", "--symref", remote, "HEAD").splitlines()

		except RuntimeError:
			return "main"

		for row in head_ref:
			if row.startswith("ref: refs/heads/") and row.endswith("\tHEAD"):
				return row.removeprefix("ref: refs/heads/").removesuffix("\tHEAD")

		return "main"

	return head.removeprefix(prefix) if head.startswith(prefix) else "main"



def worktree_state(name) -> Path:
	return paths.home() / "worktree-state" / paths.safe_part(name)



def private_worktree(root, config, name) -> Path:
	"""Prepare a detached worktree reserved for this operation."""

	remote = config["persist"]["remote"]
	worktree = paths.home() / "worktrees" / paths.safe_part(name)
	registered = {Path(row.removeprefix("worktree ")) for row in git(root, "worktree", "list", "--porcelain", "-z").split("\0") if row.startswith("worktree ")}
	ref = f"refs/remotes/{remote}/{_remote_branch(root, remote)}"

	if worktree.exists():
		if worktree.is_symlink() or worktree not in registered or worktree == root.resolve() or not (worktree / ".git").is_file() or git(worktree, "rev-parse", "--abbrev-ref", "HEAD") != "HEAD":
			raise RuntimeError("private worktree path is occupied")

		common_dir = ("rev-parse", "--path-format=absolute", "--git-common-dir")

		if git(root, *common_dir) != git(worktree, *common_dir):
			raise RuntimeError("private worktree path is occupied")

		git(worktree, "fetch", remote)

		git(worktree, "reset", "--hard", ref)

		git(worktree, "clean", "-fd")
	else:
		if worktree in registered:
			git(root, "worktree", "prune", "--expire=now")

		worktree.parent.mkdir(parents=True, exist_ok=True)

		git(root, "fetch", remote)

		git(root, "worktree", "add", "--detach", str(worktree), ref)

	return worktree



def push_ref(worktree, remote, ref) -> str:

	result = subprocess.run(["git", "push", "--porcelain", remote, f"HEAD:{ref}"], cwd=worktree, capture_output=True, timeout=120)

	if result.returncode:
		if any(b"\t[rejected] (" in line and line.endswith((b"(non-fast-forward)", b"(fetch first)")) for line in result.stdout.splitlines()):
			return "rejected"

		raise RuntimeError("git push failed")

	return "ok"



def push_head(worktree, config, message, paths_to_add) -> str:

	directory = worktree_state(worktree.name)
	state_path = directory / "state.json"
	run_id = uuid.uuid4().hex
	remote = config["persist"]["remote"]
	paths_to_add = tuple(paths_to_add)

	try:
		if not paths_to_add:
			clear_error(directory)

			return "ok"

		git(worktree, "add", "--", *paths_to_add)

		if not git(worktree, "diff", "--cached", "--name-only", "--", *paths_to_add):
			clear_error(directory)

			return "ok"

		git(worktree, "commit", "-m", message, "--", *paths_to_add)

		branch = _remote_branch(worktree, remote)

		if push_ref(worktree, remote, branch) == "rejected":
			return "rejected"

		state = runstate.read_json(state_path)

		state.setdefault("last_success", {})["push"] = paths.now()
		state["git_error"] = None

		runstate.atomic_json(state_path, state)

		runstate.log(directory, run_id, "git", None, "push succeeded")

		return "ok"
	except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:

		state = runstate.read_json(state_path)
		state["git_error"] = f"git sync failed ({type(exc).__name__}); check git status and remote authentication"

		runstate.atomic_json(state_path, state)

		runstate.log(directory, run_id, "git", None, state["git_error"])

		return "failed"
