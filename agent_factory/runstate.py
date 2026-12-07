"""Atomic snapshots, an append-only journal and an exclusive local lock."""

import json
import os
import socket
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import paths



class Locked(RuntimeError):
	pass



def read_json(path, default=None):
	if not path.exists():
		return {} if default is None else default

	return json.loads(path.read_text(encoding="utf-8"))



def atomic_json(path, value):

	data = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")

	atomic_bytes(path, data)



def atomic_bytes(path, data):
	path.parent.mkdir(parents=True, exist_ok=True)

	fd, name = tempfile.mkstemp(prefix=".snapshot-", dir=path.parent)

	try:
		with os.fdopen(fd, "wb") as stream:
			stream.write(data)

			stream.flush()

			os.fsync(stream.fileno())

		os.replace(name, path)
	finally:
		Path(name).unlink(missing_ok=True)



def append(path, value):
	path.parent.mkdir(parents=True, exist_ok=True)

	with path.open("ab") as stream:
		stream.write((json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))

		stream.flush()

		os.fsync(stream.fileno())



def ledger(path, *, repair=True):
	if not path.exists():
		return []

	data = path.read_bytes()
	end = data.rfind(b"\n") + 1

	# An interrupted append can leave only the final line incomplete.
	if repair and end != len(data):
		with path.open("r+b") as stream:
			stream.truncate(end)

	return [json.loads(line) for line in data[:end].splitlines() if line]



def log(directory, run_id, stage, item, outcome, duration_ms=0):

	stamp = paths.now()

	append(directory / f"log-{stamp[:7]}.jsonl", {"ts": stamp, "run_id": run_id, "stage": stage, "item": item, "outcome": outcome, "duration_ms": duration_ms})



def alive(pid):
	if not isinstance(pid, int) or pid <= 0:
		return False

	if os.name == "nt":
		import ctypes

		kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
		handle = kernel32.OpenProcess(0x1000, False, pid)

		if not handle:
			return ctypes.get_last_error() == 5

		code = ctypes.c_ulong()

		# An exited process stays openable while any handle to it remains, so check its exit code.
		try:
			kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
		finally:
			kernel32.CloseHandle(handle)

		return code.value == 259

	try:
		os.kill(pid, 0)
	except PermissionError:
		return True
	except ProcessLookupError:
		return False

	return True



class Lock:
	def __init__(self, directory, run_id, *, worktree=False):

		self.path = (directory if worktree else paths.home()) / "lock"
		self.directory = directory
		self.run_id = run_id
		self.token = {"pid": os.getpid(), "host": socket.gethostname(), "started": paths.now(), "run_id": run_id}



	def __enter__(self):
		self.path.parent.mkdir(parents=True, exist_ok=True)

		while True:
			try:
				with self.path.open("x", encoding="utf-8") as stream:
					json.dump(self.token, stream)

				return self
			except FileExistsError:
				try:

					stat = self.path.stat()
					old = read_json(self.path)
					age = time.time() - datetime.fromisoformat(old["started"]).timestamp()
					stale = age > 21600 or (old.get("host") == socket.gethostname() and not alive(old.get("pid")))
				except FileNotFoundError:
					continue
				except (ValueError, KeyError):
					# A new owner may still be writing its lock.

					stale = time.time() - self.path.stat().st_mtime > 60
					stat = self.path.stat()

				if not stale:
					raise Locked("Another capture run holds AF_HOME/lock (exit 3)")

				try:
					if self.path.stat() != stat:
						continue

					self.path.unlink()
				except FileNotFoundError:
					continue

				log(self.directory, self.run_id, "export", None, "stale lock taken over")



	def __exit__(self, *args):
		if read_json(self.path).get("run_id") == self.run_id:
			self.path.unlink(missing_ok=True)
