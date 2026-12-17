"""Read local Antigravity transcript.jsonl files into agent-factory's normalized export shape."""

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

CAPTURE_VERSION = 2
USER_WRAP = re.compile(r"^\s*<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>\s*$", re.DOTALL)


def brain_dir(config) -> Path:
	configured = config.get("antigravity", {}).get("brain_dir") or "~/.gemini/antigravity/brain"

	return Path(os.path.expanduser(configured))



def discover(config) -> list[tuple[str, Path]]:

	settings = config.get("antigravity", {})

	if not settings.get("enabled", True):
		return []

	root = brain_dir(config)

	if not root.is_dir():
		return []

	return [(path.parents[2].name, path) for path in sorted(root.glob("*/.system_generated/logs/transcript.jsonl")) if path.is_file()]



def scan_row(session_id: str, path: Path) -> dict:

	stat = path.stat()
	modified = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="milliseconds")

	return {
		"provider": "gemini",
		"session_id": session_id,
		"file_path": str(path),
		"message_count": stat.st_size,
		"capture_version": CAPTURE_VERSION,
		"date": modified,
		"last_activity": modified,
		"duration_ms": stat.st_mtime_ns,
		"model": None,
		"project": None,
		"present_on_disk": True,
		"extras": {},
	}



def export_session(session_id: str, path: Path) -> tuple[bytes, dict]:

	messages = []
	records = []
	models = set()
	timestamps = []

	for line in path.read_text(encoding="utf-8").splitlines():
		if not line.strip():
			continue

		row = json.loads(line)
		timestamp = row.get("created_at")

		if timestamp:
			timestamps.append(timestamp)

		kind = row.get("type")
		# Keep tool evidence locally. Never retain planner thinking, system prompts or media.
		if kind in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "ERROR_MESSAGE"):
			fields = ("type", "step_index", "created_at", "status", "content", "model", "tool_calls", "error", "truncated_fields")
			records.append({key: row[key] for key in fields if key in row})

		if kind == "USER_INPUT" and isinstance(row.get("content"), str) and row["content"].strip():

			text = row["content"].strip()

			if match := USER_WRAP.match(text):
				text = match.group(1).strip()

			messages.append({"role": "user", "text": text, "timestamp": timestamp or ""})
		elif kind == "PLANNER_RESPONSE":

			if row.get("model"):
				models.add(row["model"])

			if isinstance(row.get("content"), str) and row["content"].strip():
				messages.append({"role": "assistant", "text": row["content"].strip(), "timestamp": timestamp or ""})

	payload = {"provider": "gemini", "session_id": session_id, "normalized_messages": messages, "records": records, "capture_version": CAPTURE_VERSION}
	raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
	meta = {
		"provider": "gemini",
		"session_id": session_id,
		"file_path": str(path),
		"message_count": len(messages),
		"date": min(timestamps) if timestamps else None,
		"last_activity": max(timestamps) if timestamps else None,
		"model": sorted(models)[0] if len(models) == 1 else None,
		"project": None,
		"extras": {"models": sorted(models)},
	}

	return raw, meta
