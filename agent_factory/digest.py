"""Trimmed, provider-neutral text of one raw export; the digest never leaves this machine."""

import json

from . import paths

ROLES = ("user", "assistant")



def raw_path(entry):
	return paths.home() / "raw" / paths.safe_part(entry["provider"]) / paths.safe_part(entry["session_id"]) / (entry["sha256"][:12] + ".json")



def messages(payload):

	parts = payload if isinstance(payload, list) else [payload]
	found = []

	for part in parts:

		for item in (part.get("normalized_messages") or []) if isinstance(part, dict) else []:

			if isinstance(item, dict) and item.get("role") in ROLES and isinstance(item.get("text"), str) and item["text"].strip():
				found.append(item)

	# Grouped exports hold several files of one session; order their turns by time.
	return sorted(found, key=lambda item: item.get("timestamp") or "")



def build(payload, config):

	settings = config["triage"]
	limit = settings["max_message_chars"]
	head = settings["message_head_chars"]
	cap = settings["max_digest_chars"]
	truncated = False
	lines = []

	turns = messages(payload)
	# Antigravity also logs background work without a user request. It cannot
	# establish whether the user's goal was satisfied.
	if isinstance(payload, dict) and payload.get("provider") == "gemini" and not any(item["role"] == "user" for item in turns):
		return "", False

	for item in turns:

		text = item["text"].strip()

		if len(text) > limit:

			text = text[:head] + " […] " + text[-(limit - head):]
			truncated = True

		lines.append(f'[{item["role"]}] {text}')

	if sum(len(line) + 1 for line in lines) - 1 <= cap:
		return "\n".join(lines), truncated

	# Keep the opening (task framing) and the end (outcome) of long sessions.
	start, end = [], []
	budget_start = int(cap * 0.4)
	used = 0

	for line in lines:

		if used + len(line) + 1 > budget_start:
			break

		start.append(line)

		used += len(line) + 1

	marker_room = 40
	budget_end = cap - used - marker_room

	for line in reversed(lines[len(start):]):

		if budget_end - (len(line) + 1) < 0:
			break

		end.insert(0, line)

		budget_end -= len(line) + 1

	omitted = len(lines) - len(start) - len(end)

	return "\n".join(start + [f"[… {omitted} messages omitted …]"] + end), True



def load(path):
	# Same parse as export's validation: bytes, so a UTF-8 byte-order mark is accepted.
	return json.loads(path.read_bytes())



def size(entry, config):

	path = raw_path(entry)

	try:
		length = path.stat().st_size
	except FileNotFoundError:
		return {"chars": 0, "truncated": False, "status": "missing"}

	if length > config["triage"]["max_raw_bytes"]:
		return {"chars": config["triage"]["max_digest_chars"], "truncated": True, "status": "oversize"}

	try:
		text, truncated = build(load(path), config)
	except (ValueError, MemoryError):
		# One unreadable export must not stop sizing for every other session.
		return {"chars": 0, "truncated": False, "status": "unreadable"}

	return {"chars": len(text), "truncated": truncated, "status": "ok" if text else "empty"}
