"""Explicit single-session import. Keep transcript content out of the shared ledger."""

import argparse
import hashlib
import json
import uuid
from pathlib import Path

from . import config, digest, export, paths, runstate, trace_store, triage
from .trace_events import IMPORTS, MAX_RECORDS, native_id, obj


def decode(raw):
	text = raw.decode("utf-8-sig")
	try:
		data = json.loads(text)
	except json.JSONDecodeError:
		data = [json.loads(line) for line in text.splitlines() if line.strip()]
	if isinstance(data, dict) and "messages" not in data:
		data = [data]
	rows = data if isinstance(data, list) else obj(data).get("messages")
	if not isinstance(rows, list) or not 0 < len(rows) <= MAX_RECORDS:
		raise ValueError("Invalid session")
	info = obj(data)
	return native_id(obj(info.get("info")).get("id") or info.get("session_id") or info.get("id")), rows


def normalize(rows):
	"""Translate OpenCode parts, function calls and content blocks to paired records."""
	records, messages = [], []

	def emit(role, block):
		if len(records) >= MAX_RECORDS:
			raise ValueError("Too many events")
		records.append({"type": role, "message": {"role": role, "content": [block]}})

	def result(key, body, state):
		if not native_id(key):
			raise ValueError("Missing result ID")
		error = state.get("is_error")
		if state.get("status") in ("failed", "error") or state.get("error"):
			error = True
		elif state.get("status") in ("completed", "success", "succeeded") and error is None:
			error = False
		emit("user", {"type": "tool_result", "tool_use_id": key, "content": body, "is_error": error})

	for row in rows:
		if not isinstance(row, dict):
			raise ValueError("Invalid message")
		msg = obj(row.get("message")) or row
		role = msg.get("role") or obj(row.get("info")).get("role") or row.get("type")
		content = msg.get("parts", msg.get("content", msg.get("text")))
		if role == "tool":
			result(msg.get("tool_call_id"), content, msg)
			continue
		if role not in ("user", "assistant"):
			continue
		blocks = list(content) if isinstance(content, list) else [{"type": "text", "text": content}]
		if role == "assistant":
			for call in msg.get("tool_calls") or []:
				blocks.append({**obj(call.get("function")), "id": call.get("id"), "type": "function"})
		for block in blocks:
			kind = obj(block).get("type")
			if kind == "text" and isinstance(block["text"], str) and block["text"].strip():
				messages.append({"role": role, "text": block["text"]})
			elif kind == "tool_result" and role == "user":
				result(block.get("tool_use_id"), block.get("content"), block)
			elif kind in ("tool", "tool_use", "function") and role == "assistant":
				state = obj(block.get("state"))
				key = native_id(block.get("callID") or block.get("id"))
				name = block.get("tool") or block.get("name")
				if not key or not isinstance(name, str) or not name:
					raise ValueError("Invalid tool call")
				args = state.get("input", block.get("input", block.get("arguments")))
				if isinstance(args, str):
					args = json.loads(args)
				args = obj(args).copy()
				name = {"bash": "Bash", "terminal": "shell", "read": "Read", "skill": "Skill"}.get(name, name)
				if name == "Read":
					args.setdefault("file_path", args.get("filePath") or args.get("path"))
				if name == "Skill":
					args.setdefault("skill", args.get("name"))
				emit("assistant", {"type": "tool_use", "id": key, "name": name, "input": args})
				if state.get("status") in ("completed", "error", "failed", "success", "succeeded"):
					output = state.get("output", state.get("error"))
					result(key, obj(output).get("message", output), state)
	if not messages and not records:
		raise ValueError("No supported messages")
	return {"normalized_messages": messages, "records": records}


def ingest(settings, root, provider, source):
	if provider not in IMPORTS or not source.is_file():
		raise ValueError("Invalid source")
	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	if not directory.is_dir():
		raise RuntimeError("Initialize this machine in the selected data repository first")
	home, _ = trace_store.local_path(root)
	cap = trace_store.raw_limit(settings)
	with source.open("rb") as stream:
		raw = stream.read(cap + 1)
	if len(raw) > cap:
		raise ValueError("Input exceeds limit")
	session, rows = decode(raw)
	payload = normalize(rows)
	content = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
	if len(content) > cap:
		raise ValueError("Snapshot exceeds limit")
	sha = hashlib.sha256(content).hexdigest()
	identity = session or sha
	session_id = hashlib.sha256(json.dumps([settings["projects"]["salt"], provider, identity]).encode()).hexdigest()
	with runstate.Lock(directory, uuid.uuid4().hex):
		previous = next((e for e in triage.latest_entries(directory)
			if e["provider"] == provider and e["session_id"] == session_id), {})
		row = {"provider": provider, "date": previous.get("started") or paths.now(),
			"message_count": len(payload["normalized_messages"])}
		entry = {"ts": paths.now(), "machine": machine, "provider": provider, "session_id": session_id,
			"version": previous.get("version", 0) + 1, "fingerprint": sha, "sha256": sha,
			"bytes": len(content), **export.metadata([row], settings)}
		target = trace_store.checked_path(home, digest.raw_path(entry))
		if target.exists():
			if target.stat().st_size != len(content) or target.read_bytes() != content:
				raise ValueError("Snapshot mismatch")
		else:
			target.parent.mkdir(parents=True, exist_ok=True)
			runstate.atomic_bytes(target, content)
		changed = previous.get("sha256") != sha
		if changed:
			runstate.append(directory / "ledger.jsonl", entry)
		return {"provider": provider, "status": "imported" if changed else "unchanged",
			"version": entry["version"] if changed else previous["version"], "messages": row["message_count"]}


def main(argv, root):
	parser = argparse.ArgumentParser(description="Import one exported session into local AF storage and the triage ledger.")
	parser.add_argument("provider", choices=IMPORTS)
	parser.add_argument("source", type=Path)
	parser.add_argument("--json", action="store_true")
	args = parser.parse_args(argv)
	try:
		result = ingest(config.load(), root(), args.provider, args.source)
	except (AttributeError, KeyError, OSError, RecursionError, RuntimeError, TypeError, ValueError) as exc:
		message = f"Import failed ({type(exc).__name__}). Check initialization, export format, size limit and local storage."
		print(json.dumps({"error": message}) if args.json else message)
		return 1
	print(json.dumps(result) if args.json else f"{args.provider} session {result['status']}, version {result['version']}.")
	return 0
