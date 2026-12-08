"""Bounded, best-effort diagnostics. Checks never initialize a machine."""

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

from . import claudex, codex, paths, runstate, setup, status, tags

# Install and clean-up commands per paths.platform(). Linux assumes Debian or Ubuntu.
INSTALL = {
	"git": {"windows": "winget install --id Git.Git -e", "macos": "brew install git", "linux": "sudo apt-get install git"},
	"python": {"windows": "winget install --id Python.Python.3.11 -e", "macos": "brew install python@3.12", "linux": "sudo apt-get install python3"},
	"disk": {"windows": "cleanmgr.exe", "macos": "open x-apple.systempreferences:com.apple.settings.Storage", "linux": "sudo apt-get clean"},
}



def install_hint(name):
	return INSTALL[name][paths.platform()]



def windows_task(name) -> str:
	"""present, absent, or other: a task of that name that runs a different checkout."""

	ok, output = command(["schtasks", "/Query", "/TN", name, "/XML"])

	if not ok:
		return "absent"

	return "present" if str(paths.repo_root() / "af.ps1").lower() in output.replace("\0", "").lower() else "other"



def command(args, timeout=20, cwd=None):
	try:

		result = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout)

		return result.returncode == 0, result.stdout.decode("utf-8", errors="replace")
	except (OSError, subprocess.TimeoutExpired):
		return False, ""



def provider_health(rows):
	# claudex 0.15 returns one object per provider: provider, enabled, discovered_files, parse_failures, root_dirs.
	if not isinstance(rows, list):
		return "fail", "unexpected providers output"

	active = [row for row in rows if isinstance(row, dict) and row.get("enabled") and (row.get("discovered_files") or 0) > 0]
	failing = [row["provider"] for row in active if row.get("parse_failures")]
	detail = ", ".join(f'{row["provider"]} {row["discovered_files"]}' for row in active) or "no provider has session files"

	if not active:
		return "fail", detail

	if failing:
		return "warn", detail + "; parse failures: " + ", ".join(failing)

	return "pass", detail



def notify():
	if os.name == "nt":

		script = "$ErrorActionPreference='Stop'; [Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime] > $null; $x=New-Object Windows.Data.Xml.Dom.XmlDocument; $x.LoadXml('<toast><visual><binding template=\"ToastText01\"><text id=\"1\">agent-factory doctor failed. Run python af.py doctor.</text></binding></visual></toast>'); [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('agent-factory').Show([Windows.UI.Notifications.ToastNotification]::new($x))"

		command(["powershell.exe", "-NoProfile", "-Command", script], timeout=10)



def check(config, root=None):

	root = root or paths.data_root()
	checks = []

	def add(name, status, detail, fix):
		checks.append({"check": name, "status": status, "detail": detail, "fix": fix})

	git_ok, _ = command(["git", "--version"])
	repo_ok, _ = command(["git", "rev-parse", "--show-toplevel"], cwd=root)
	remote_ok, remotes = command(["git", "remote"], cwd=root)
	remote_found = remote_ok and config["persist"]["remote"] in remotes.splitlines()
	gh_args = config.get("extract", {}).get("gh_command") or ["gh"]
	gh_ok, _ = command([*gh_args, "auth", "status"], cwd=root)
	gh_ready = gh_ok and remote_found

	add("git", "pass" if git_ok else "fail", "git available" if git_ok else "git unavailable", install_hint("git"))

	separate = root.resolve() != paths.repo_root()

	add("data repo", "pass" if separate else "warn", "data repo is separate from the tool" if separate else "data is stored in the tool checkout", paths.af("init --data <folder>"))

	add("repository", "pass" if repo_ok else "fail", "inside git repository" if repo_ok else "not inside git repository", "git init")

	add("remote", "pass" if remote_found else "warn", "configured remote found" if remote_found else "configured remote absent", f'git remote add {config["persist"]["remote"]} <repository-url>')

	add("gh", "pass" if gh_ready else "fail", "authenticated with configured remote" if gh_ready else "configured remote absent" if gh_ok else "GitHub authentication unavailable", "gh auth login")

	add("python", "pass" if sys.version_info >= (3, 11) else "fail", f"Python {sys.version.split()[0]}", install_hint("python"))

	client = claudex.Claudex(config)
	version_ok = False

	try:

		match = re.search(r"(\d+)\.(\d+)\.(\d+)", client.call("--version").decode("utf-8"))

		version_ok = bool(match and tuple(map(int, match.groups())) >= (0, 15, 0))
	except (RuntimeError, ValueError):
		pass

	# The binary lives in the claudex-cli crate; installing "claudex" from git fails with "no binaries".
	claudex_fix = "cargo install --git https://github.com/utensils/claudex claudex-cli"

	if os.name == "nt" and not config["claudex"]["command"] and not shutil.which("claudex"):

		distro = config["claudex"].get("wsl_distro")
		claudex_fix = f'wsl.exe {"-d " + distro + " " if distro else ""}-e bash -lc "{claudex_fix}"'

	add("claudex", "pass" if version_ok else "fail", "version >= 0.15.0" if version_ok else "missing, unreachable or outdated", claudex_fix)

	providers_status, providers_detail = "fail", "claudex providers unavailable"

	try:

		providers_status, providers_detail = provider_health(json.loads(client.call("providers", "--json")))
	except (RuntimeError, ValueError):
		pass

	add("providers", providers_status, providers_detail, "claudex providers  (then add missing roots to ~/.claudex/config.json)")

	codex_exe = codex.find_exe(config)
	configured = config.get("extract", {}).get("codex_command", [])
	codex_args = [codex_exe, *configured[1:]] if codex_exe else []
	claude_args = [shutil.which("claude") or "claude"]

	for name, args, fix in (("codex", codex_args, "npm install -g @openai/codex"), ("claude", claude_args, "npm install -g @anthropic-ai/claude-code")):

		ok, _ = command(args + ["--version"]) if args else (False, "")

		# Codex is optional: without it, candidate checks run on Claude.
		missing = ("warn", "not installed; drafts are checked with Claude") if name == "codex" else ("fail", "executable unavailable")

		add(name, *(("pass", "executable responds") if ok else missing), fix)

	try:
		tags.load(root)
	except RuntimeError as exc:
		add("tags", "fail", str(exc), "repair prompts/tags.json")
	else:
		add("tags", "pass", "vocabulary is valid", "")

	directory = None
	state = {}

	try:

		directory = paths.machine_dir(root)
		state = runstate.read_json(directory / "state.json")

		add("machine", "pass" if directory.is_dir() else "fail", "identity present" if directory.is_dir() else "metadata directory missing", paths.af("init"))

		salt_state, salt_detail = setup.salt_status(root, directory.name, config["projects"].get("salt"))

		add("salt", salt_state, salt_detail, paths.af("init  (on a second machine, first copy ~/.agent-factory/config.toml from the first)"))
	except (OSError, ValueError, KeyError):
		add("machine", "fail", "machine not initialized", paths.af("init"))

	if os.name == "nt":

		details = {"present": "scheduled task present", "absent": "scheduled task absent", "other": "scheduled task runs another checkout"}
		daily, weekly = windows_task("agent-factory-run"), windows_task("agent-factory-weekly")

		add("schedule", "pass" if daily == "present" else "fail", details[daily], paths.af("init --install-schedule"))

		add("weekly task", "pass" if weekly == "present" else "warn", details[weekly], paths.af("init --install-schedule"))
	else:

		ok, output = command(["crontab", "-l"])

		add("schedule", "pass" if ok and str(paths.repo_root() / "af") in output else "warn", "check crontab for af run", paths.af("init"))

		weekly_ok = ok and any(str(paths.repo_root() / "af") in line and line.rstrip().endswith(" weekly") and not line.lstrip().startswith("#") for line in output.splitlines())

		add("weekly task", "pass" if weekly_ok else "warn", "check crontab for af weekly", paths.af("init"))

	for stage, hours in (("export", 48), ("push", 72)):

		stamp = state.get("last_success", {}).get(stage)
		fresh = False

		try:

			fresh = bool(stamp and (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds() < hours * 3600)
		except (ValueError, TypeError):
			pass

		add(f"{stage} freshness", "pass" if fresh else "warn", f"success within {hours} h" if fresh else f"no success within {hours} h", paths.af("run") if stage == "export" else f'git push {config["persist"]["remote"]}')

	if state.get("last_success", {}).get("weekly") or (directory and (directory / "tag-counts.json").exists()):

		stale = status.weekly_stale(state)

		add("weekly stale", "warn" if stale else "pass", "no weekly success within 8 days" if stale else "weekly succeeded within 8 days", paths.af("weekly"))

	approval_error = bool(state.get("approval_error"))

	add("approval error", "warn" if approval_error else "pass", "GitHub approval operation failed" if approval_error else "no recorded approval failure", "gh auth login, then " + paths.af("weekly") if approval_error else "")

	add("git sync", "warn" if state.get("git_error") else "pass", state.get("git_error") or "no recorded git failure", "git status")

	failing = state.get("failed", {})

	add("export failures", "warn" if failing else "pass", f"{len(failing)} sessions failing, {state.get('quarantined_count', 0)} quarantined" if failing else "no failing sessions", "see failed in machines/<id>/state.json; a session is retried when claudex reports it changed")

	local = paths.home()

	while not local.exists():

		local = local.parent

	try:

		free = shutil.disk_usage(local).free

		add("disk", "pass" if free >= 5 * 1024**3 else "warn", f"{free / 1024**3:.1f} GiB free", install_hint("disk"))
	except OSError:
		add("disk", "warn", "free space unavailable", paths.af("doctor"))

	if directory and directory.is_dir():
		runstate.atomic_json(directory / "health.json", checks)

	if any(item["status"] == "fail" for item in checks) and config["notify"]["on_failure"] == "toast":
		notify()

	return checks



def human(checks):
	return "\n".join(f"{row['status']:4}  {row['check']:16} {row['detail']} | fix: {row['fix']}" for row in checks)
