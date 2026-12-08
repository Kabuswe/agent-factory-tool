"""init creates the salt, checks it matches across machines, and writes claudex's config in WSL."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent_factory import claudex, config, doctor, paths, setup



class SetupTests(unittest.TestCase):
	def setUp(self):

		temporary = tempfile.TemporaryDirectory(prefix="af-setup-")

		self.addCleanup(temporary.cleanup)

		self.base = Path(temporary.name)
		self.local = self.base / "home"
		self.root = self.base / "data"

		self.enterContext(patch.dict(os.environ, {"AF_HOME": str(self.local)}))

		(self.root / "machines").mkdir(parents=True)



	def salt(self):
		return paths.read_toml(self.local / "config.toml")["projects"]["salt"]



	def test_first_machine_gets_a_salt_and_a_check(self):
		self.assertEqual(setup.ensure_salt(self.root, "machine-a"), {"salt": "created"})

		salt = self.salt()

		self.assertEqual(len(salt), 64)
		self.assertEqual(json.loads((self.root / "machines" / "machine-a" / setup.SALT_CHECK).read_text())["check"], setup.fingerprint(salt))
		self.assertEqual(setup.ensure_salt(self.root, "machine-a"), {"salt": "kept"})
		self.assertEqual(self.salt(), salt)



	def test_second_machine_must_copy_the_salt(self):
		setup.ensure_salt(self.root, "machine-a")

		(self.local / "config.toml").write_text("", encoding="utf-8")

		result = setup.ensure_salt(self.root, "machine-b")

		self.assertEqual(result["salt"], "missing")
		self.assertIn("copy", result["detail"])
		self.assertFalse((self.local / "config.toml").read_text().strip())



	def test_doctor_flags_default_and_mismatched_salts(self):
		self.assertEqual(setup.salt_status(self.root, "machine-a", "agent-factory")[0], "fail")

		setup.ensure_salt(self.root, "machine-a")

		salt = self.salt()

		self.assertEqual(setup.salt_status(self.root, "machine-b", salt), ("pass", "private salt set"))
		self.assertEqual(setup.salt_status(self.root, "machine-b", "f" * 64), ("fail", "salt differs from machine-a"))



	def test_set_local_keeps_other_sections(self):
		self.local.mkdir()

		(self.local / "config.toml").write_text("[schedule]\npaused = true\n\n[projects]\nallow = []\n", encoding="utf-8")

		setup.set_local("projects", "salt", "abc")
		setup.set_local("projects", "salt", "def")

		settings = paths.read_toml(self.local / "config.toml")

		self.assertEqual(settings, {"schedule": {"paused": True}, "projects": {"allow": [], "salt": "def"}})



	def test_wsl_path(self):
		self.assertEqual(setup.wsl_path(r"C:\Users\you\.claude\projects"), "/mnt/c/Users/you/.claude/projects")



	def test_claudex_config_lists_existing_folders_only(self):
		user = self.base / "user"

		(user / ".claude" / "projects").mkdir(parents=True)

		(user / ".codex" / "sessions").mkdir(parents=True)

		providers = setup.claudex_config(user)["providers"]

		self.assertEqual(sorted(providers), ["claude", "codex"])
		self.assertEqual(len(providers["codex"]["session_dirs"]), 1)



	def test_claudex_config_written_once_in_default_distro(self):
		settings = config.load()
		calls = []

		def run(args, **kwargs):
			calls.append((args, kwargs["input"]))

			return subprocess.CompletedProcess(args, 3 if len(calls) > 1 else 0)

		with patch.object(setup, "os", SimpleNamespace(name="nt")):
			first = setup.ensure_claudex_config(settings, self.base, run=run)
			second = setup.ensure_claudex_config(settings, self.base, run=run)

		self.assertEqual(first["claudex_config"], "written")
		self.assertEqual(second, {"claudex_config": "kept"})
		self.assertEqual(calls[0][0][:2], ["wsl.exe", "-e"])
		self.assertIn("test -e ~/.claudex/config.json", calls[0][0][-1])



	def test_claudex_runs_in_the_default_distro_unless_set(self):
		self.assertEqual(claudex.wsl_command("")[:3], ["wsl.exe", "-e", "bash"])
		self.assertEqual(claudex.wsl_command("Ubuntu")[:3], ["wsl.exe", "-d", "Ubuntu"])



class PlatformHintTests(unittest.TestCase):
	def test_windows_task_must_run_this_checkout(self):
		# A task left by another checkout of the tool once passed as "present".
		mine = str(paths.repo_root() / "af.ps1")
		sibling = str(paths.repo_root()) + "-old" + mine[len(str(paths.repo_root())):]

		for output, expected in (((True, f'<Arguments>-File "{mine}" run</Arguments>'), "present"), ((True, f'<Arguments>-File "{sibling}" run</Arguments>'), "other"), ((False, ""), "absent")):
			with self.subTest(expected), patch.object(doctor, "command", return_value=output):
				self.assertEqual(doctor.windows_task("agent-factory-run"), expected)


	def test_platform_names_this_machine(self):
		expected = "windows" if os.name == "nt" else ("macos" if sys.platform == "darwin" else "linux")

		self.assertEqual(paths.platform(), expected)


	def test_run_command_uses_python3_outside_windows(self):
		for name, command in (("windows", "python af.py init"), ("macos", "python3 af.py init"), ("linux", "python3 af.py init")):
			with self.subTest(name), patch.object(paths, "platform", return_value=name):
				self.assertEqual(paths.af("init"), command)


	def test_install_hints_match_the_platform(self):
		# macOS has no apt-get; it once got Debian commands.
		cases = {"windows": ("winget", "winget", "cleanmgr"), "macos": ("brew install git", "brew install python", "Storage"), "linux": ("apt-get install git", "apt-get install python3", "apt-get clean")}

		for name, (git, python, disk) in cases.items():
			with self.subTest(name), patch.object(paths, "platform", return_value=name):
				self.assertIn(git, doctor.install_hint("git"))
				self.assertIn(python, doctor.install_hint("python"))
				self.assertIn(disk, doctor.install_hint("disk"))

				if name != "linux":
					self.assertNotIn("apt-get", " ".join(doctor.INSTALL[key][name] for key in doctor.INSTALL))
