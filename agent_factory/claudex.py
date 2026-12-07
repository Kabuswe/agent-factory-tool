"""The claudex 0.15 CLI boundary. Never persist subprocess output on failure."""

import json
import os
import shutil
import subprocess



def wsl_command(distro):
	# `wsl -e claudex` skips the login shell, so ~/.local/bin and ~/.cargo/bin are not on PATH.
	# An empty distro means your default WSL distro.
	return ["wsl.exe", *(["-d", distro] if distro else []), "-e", "bash", "-lc", 'exec claudex "$@"', "claudex"]



class Claudex:
	def __init__(self, config):

		settings = config["claudex"]
		command = settings["command"]

		if not isinstance(command, list) or any(not isinstance(part, str) for part in command):
			raise ValueError("claudex.command must be a list of strings")

		if not command:

			native = shutil.which("claudex")

			command = [native] if native else (wsl_command(settings["wsl_distro"]) if os.name == "nt" else ["claudex"])

		self.command = command
		self.timeout = settings["timeout_s"]



	def call(self, *args):
		try:

			result = subprocess.run([*self.command, *args], capture_output=True, timeout=self.timeout)
		except (OSError, subprocess.TimeoutExpired) as exc:
			raise RuntimeError(f"claudex {args[0]} unavailable ({type(exc).__name__})") from None

		if result.returncode:
			raise RuntimeError(f"claudex {args[0]} failed (exit {result.returncode})")

		return result.stdout



	def sessions(self):

		rows = json.loads(self.call("sessions", "--json", "--limit", "1000000"))

		if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
			raise ValueError("claudex sessions must return an array of objects")

		return rows
