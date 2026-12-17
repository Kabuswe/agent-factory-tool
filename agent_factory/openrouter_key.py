"""Keep the OpenRouter key out of the project, configuration and subprocess arguments."""

from contextlib import contextmanager
import ctypes
import os
import stat

from . import paths, runstate


def _file():
	home = paths.home()
	if home.is_relative_to(paths.repo_root()) or home.is_relative_to(paths.data_root()):
		raise RuntimeError("Keep AF_HOME outside the repository before storing a key.")
	return home / ("openrouter.dpapi" if os.name == "nt" else "openrouter.key")


def _dpapi(data, encrypt):
	"""Protect data for this Windows user. Suppress any OS credential prompts."""
	from ctypes import wintypes

	class Blob(ctypes.Structure):
		_fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

	buffer = ctypes.create_string_buffer(data)
	source = Blob(len(data), ctypes.addressof(buffer))
	target = Blob()
	api = ctypes.windll.crypt32
	call = api.CryptProtectData if encrypt else api.CryptUnprotectData
	if not call(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
		raise RuntimeError("Windows could not access the protected OpenRouter key. Run setup_raven.py again.")
	try:
		return ctypes.string_at(target.data, target.size)
	finally:
		ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(target.data))


def current():
	value = os.environ.get("OPENROUTER_API_KEY", "").strip()
	if value:
		return value
	path = _file()
	if not path.exists():
		return ""
	if path.is_symlink() or (os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077):
		raise RuntimeError("Unsafe OpenRouter key file permissions. Restrict access to your account.")
	raw = path.read_bytes()
	return (_dpapi(raw, False) if os.name == "nt" else raw).decode("ascii").strip()


@contextmanager
def replacement(key):
	"""Restore the prior protected key if the TOML patch fails."""
	if not key:
		yield
		return
	path = _file()
	if path.is_symlink():
		raise RuntimeError("Refusing to write an OpenRouter credential through a symlink.")
	previous = path.read_bytes() if path.exists() else None
	raw = key.encode("ascii")
	# atomic_bytes creates the temporary file with mkstemp (0600 on POSIX).
	runstate.atomic_bytes(path, _dpapi(raw, True) if os.name == "nt" else raw)
	try:
		yield
	except BaseException:
		if previous is None:
			path.unlink(missing_ok=True)
		else:
			runstate.atomic_bytes(path, previous)
		raise
