"""Bounds, path validation, and versioned local snapshots for skill traces."""

import hashlib
import json
import re
import stat
from pathlib import PureWindowsPath

from . import digest, paths, runstate, trace_events

SCHEMA_VERSION = 1
EXTRACTOR_VERSION = "skill-trace-v1"
MAX_RAW_BYTES = 16 * 2**20
MAX_SIDECAR_BYTES = 2**20
MAX_ATTEMPTS = 2
SHA256 = re.compile(r"[0-9a-f]{64}")
COVERAGES = {"structured", "text_only", "partial", "unsupported", "unknown"}
FAILURES = {"unreadable", "failed", "integrity_error"}



def safe_id(value):
	value = paths.safe_part(value)

	if len(value) > 128 or value.endswith(".") or PureWindowsPath(value).is_reserved():
		raise ValueError("Unsafe trace identifier")

	return value



def checked_path(home, path):
	if not path.is_relative_to(home) or ".." in path.relative_to(home).parts:
		raise ValueError("Unsafe trace path")

	# Reject junctions as well as symlinks, including dangling links and in-tree aliases.
	for part in reversed((path, *path.parents)):
		if part == home or not part.is_relative_to(home):
			continue

		try:
			info = part.lstat()
		except FileNotFoundError:
			break

		if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
			raise ValueError("Unsafe trace path")

	return path



def local_path(root):
	home = paths.home()

	if home.is_relative_to(root.resolve()) or home.is_relative_to(paths.repo_root()):
		raise RuntimeError("Skill traces require AF_HOME outside the repository")

	return home, checked_path(home, home / "skill-traces")



def identity(machine, entry):
	if not isinstance(entry.get("sha256"), str) or not SHA256.fullmatch(entry["sha256"]):
		raise ValueError("Invalid raw hash")

	if type(entry.get("version")) is not int or entry["version"] < 1:
		raise ValueError("Invalid ledger version")

	return {
		"schema_version": SCHEMA_VERSION, "extractor_version": EXTRACTOR_VERSION,
		"machine": machine, "provider": safe_id(entry["provider"]), "session_id": safe_id(entry["session_id"]),
		"ledger_version": entry["version"], "raw_sha256": entry["sha256"],
	}



def raw_info(home, entry, cap):
	try:
		path = checked_path(home, digest.raw_path(entry))
		info = path.stat()

		if not stat.S_ISREG(info.st_mode):
			return "unreadable", None, None

		signature = [info.st_size, info.st_mtime_ns]
		return ("oversize" if info.st_size > cap else "available"), path, signature
	except FileNotFoundError:
		return "missing", None, None
	except ValueError:
		return "unsafe", None, None
	except OSError:
		return "unreadable", None, None



def read_json(path):
	try:
		with path.open("rb") as stream:
			data = stream.read(MAX_SIDECAR_BYTES + 1)

		if len(data) <= MAX_SIDECAR_BYTES:
			return json.loads(data)
	except (OSError, ValueError, RecursionError):
		pass

	return None



def load_cache(path, key):
	value = read_json(path)

	if not isinstance(value, dict) or value.get("status") != "complete":
		return None, False

	if any(value.get(name) != field for name, field in key.items()):
		return None, True

	events = value.get("events")

	if (
		not isinstance(value.get("coverage"), str) or value["coverage"] not in COVERAGES or type(value.get("truncated")) is not bool
		or not isinstance(events, list) or len(events) > trace_events.MAX_EVENTS
	):
		return None, False

	for event in events:
		if (
			not isinstance(event, dict) or not isinstance(event.get("event"), str) or event["event"] not in trace_events.EVENTS
			or not isinstance(event.get("component_kind"), str) or event["component_kind"] not in trace_events.KINDS
			or not isinstance(event.get("component_id"), str) or not SHA256.fullmatch(event["component_id"])
			or not isinstance(event.get("ref"), dict)
		):
			return None, False

	return value, False



def failure_count(value, key, signature):
	if not isinstance(value, dict) or value.get("source") != signature:
		return 0

	if any(value.get(name) != field for name, field in key.items()):
		return 0

	value = value.get("attempts")
	return value if type(value) is int and 0 < value <= MAX_ATTEMPTS else 0



def process(path, raw_hash, cap):
	try:
		with path.open("rb") as stream:
			data = stream.read(cap + 1)
	except OSError:
		return "unreadable", 0, None

	size = len(data)

	if size > cap:
		return "oversize", size, None

	if hashlib.sha256(data).hexdigest() != raw_hash:
		return "integrity_error", size, None

	try:
		return "complete", size, json.loads(data)
	except (ValueError, MemoryError, RecursionError):
		return "failed", size, None



def save(path, value):
	# Persist only controlled observation fields and opaque identities.
	runstate.atomic_json(path, value)
