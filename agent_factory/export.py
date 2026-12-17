"""Progressive capture; the ledger is authoritative after interrupted snapshots."""

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timedelta

from . import antigravity, claudex, gitsync, paths, runstate

FINGERPRINT_FIELDS = ("file_path", "message_count", "date", "duration_ms", "last_activity")
QUARANTINE_AFTER = 3



def fingerprint(rows):

	values = []
	for row in rows:
		fields = [row.get(field) for field in FINGERPRINT_FIELDS]
		# Re-export older Antigravity snapshots once, leaving Claudex fingerprints intact.
		if "capture_version" in row:
			fields.append(row["capture_version"])
		values.append(json.dumps(fields, separators=(",", ":")))

	return hashlib.sha256(json.dumps(sorted(values), separators=(",", ":")).encode()).hexdigest()



def _normal_path(value) -> str:
	return re.sub(r"/+", "/", (value or "").replace("\\", "/")).rstrip("/").casefold()



def factory_session(rows) -> bool:
	"""True for sessions agent-factory itself started: their working folder is under AF_HOME."""

	home = _normal_path(str(paths.home()))
	project = _normal_path(rows[0].get("project"))

	return bool(project) and (project == home or project.startswith(home + "/"))



def project_label(project, config):

	normal = _normal_path(project)
	settings = config["projects"]

	if any(part.replace("\\", "/").casefold() in normal for part in settings["allow"] if part):
		return normal.rsplit("/", 1)[-1]

	return "p-" + hashlib.sha256((settings["salt"] + normal).encode()).hexdigest()[:10]



def metadata(rows, config):

	dates = [row["date"] for row in rows if row.get("date")]
	activities = [row.get("last_activity") or row.get("date") for row in rows if row.get("last_activity") or row.get("date")]
	extras = [row.get("extras") or {} for row in rows]
	helpers = [extra for extra in extras if isinstance(extra.get("source"), dict) and "subagent" in extra["source"]]
	parents = {extra.get("parent_session_id") for extra in extras}

	for extra in helpers:

		subagent = extra["source"]["subagent"]

		if isinstance(subagent, dict):
			parents.add(subagent.get("parent_session_id"))

	parents.discard(None)

	models = sorted({model for row in rows for model in ([row["model"]] if row.get("model") else []) + list((row.get("extras") or {}).get("models") or ())})

	return {"project_label": project_label(rows[0].get("project"), config), "started": min(dates, key=datetime.fromisoformat) if dates else None, "last_activity": max(activities, key=datetime.fromisoformat) if activities else None, "message_count": sum(row.get("message_count") or 0 for row in rows), "files": len(rows), "models": models, "is_helper": rows[0]["provider"] == "codex" and bool(helpers), "parent_session_id": next(iter(parents)) if len(parents) == 1 else None}



def valid_export(payload):
	# claudex returns one object, or an array when several files share the session ID.
	if isinstance(payload, dict):
		return True

	return isinstance(payload, list) and bool(payload) and all(isinstance(item, dict) for item in payload)



def quarantine(record, rows):
	# After 3 failures a session is skipped until claudex reports it changed.
	return bool(record) and record["fingerprint"] == fingerprint(rows) and record["attempts"] >= QUARANTINE_AFTER



def capture(config, root=None, no_commit=False, after_item=None):

	root = root or paths.data_root()
	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	run_id = uuid.uuid4().hex
	count = 0
	versions = 0
	errors = 0
	synced = None

	with runstate.Lock(directory, run_id):

		state = runstate.read_json(directory / "state.json")

		state.update(run_id=run_id, stage="export", started=paths.now(), updated=paths.now(), current=None, last_error=None)

		state.setdefault("last_success", {})

		state.setdefault("attempts", {})

		state.setdefault("watermark", None)

		state.setdefault("pending_count", 0)

		try:

			client = claudex.Claudex(config)

			runstate.atomic_json(directory / "state.json", state)

			client.call("index")

			runstate.log(directory, run_id, "export", None, "index synced")

			groups = {}
			local_antigravity = {}

			for row in client.sessions():

				key = (paths.safe_part(row["provider"]), paths.safe_part(row["session_id"]))

				groups.setdefault(key, []).append(row)

			for session_id, transcript_path in antigravity.discover(config):

				key = ("gemini", paths.safe_part(session_id))

				if key not in groups:
					groups[key] = [antigravity.scan_row(session_id, transcript_path)]
					local_antigravity[key] = transcript_path

			latest = {(entry["provider"], entry["session_id"]): entry for entry in runstate.ledger(directory / "ledger.jsonl")}
			failed = state.setdefault("failed", {})
			# claudex also indexes non-session files (VS Code debug logs, state.json); their IDs are not session IDs.
			ignored = [key for key in groups if not re.fullmatch(config["export"]["session_id_pattern"], key[1])]
			# The factory's own model calls (checks, triage) are not user sessions; analysing them would feed the pipeline its own prompts.
			own = [key for key in groups if key not in ignored and factory_session(groups[key])]

			for key in own:

				previous = latest.get(key)

				if previous and not previous.get("excluded"):

					entry = {**previous, "ts": paths.now(), "version": previous["version"] + 1, "excluded": "agent-factory"}

					runstate.append(directory / "ledger.jsonl", entry)

					latest[key] = entry

			ignored += own
			retained = [key for key, rows in groups.items() if key not in ignored and not any(row.get("present_on_disk", True) for row in rows)]
			changed = [key for key, rows in groups.items() if key not in ignored and key not in retained and latest.get(key, {}).get("fingerprint") != fingerprint(rows)]
			quarantined = [key for key in changed if quarantine(failed.get("/".join(key)), groups[key])]
			changed = [key for key in changed if key not in quarantined]

			changed.sort(key=lambda key: (min((datetime.fromisoformat(row["date"]).timestamp() for row in groups[key] if row.get("date")), default=0), key))

			state.pop("pending", None)

			state.update(pending_count=len(changed), quarantined_count=len(quarantined), retained_only_count=len(retained), ignored_count=len(ignored))

			for key in ignored:
				failed.pop("/".join(key), None)

			runstate.atomic_json(directory / "state.json", state)

			for key in changed[:config["export"]["max_items_per_run"]]:

				started = time.monotonic()
				item = "/".join(key)
				rows = groups[key]
				previous = latest.get(key, {})

				state["current"] = list(key)
				state["attempts"][item] = state["attempts"].get(item, 0) + 1

				runstate.atomic_json(directory / "state.json", state)

				meta_rows = rows

				try:

					if key in local_antigravity:
						raw, exported_meta = antigravity.export_session(key[1], local_antigravity[key])
						meta_rows = [exported_meta]
					else:
						raw = client.call("export", key[1], "--format", "json")

					if not valid_export(json.loads(raw)):
						raise ValueError("Export must be a session object or a list of them")
				except (OSError, RuntimeError, ValueError) as exc:
					# One unexportable session must not block the queue; it is retried until quarantined.
					record = failed.get(item) if (failed.get(item) or {}).get("fingerprint") == fingerprint(rows) else None

					failed[item] = {"fingerprint": fingerprint(rows), "attempts": (record or {}).get("attempts", 0) + 1, "error": type(exc).__name__, "ts": paths.now()}

					errors += 1

					state.update(current=None, pending_count=state["pending_count"] - 1, updated=paths.now())

					runstate.atomic_json(directory / "state.json", state)

					runstate.log(directory, run_id, "export", list(key), f"item failed ({type(exc).__name__})", int((time.monotonic() - started) * 1000))

					continue

				digest = hashlib.sha256(raw).hexdigest()
				new_version = digest != previous.get("sha256")
				target = paths.home() / "raw" / key[0] / key[1] / (digest[:12] + ".json")

				target.parent.mkdir(parents=True, exist_ok=True)

				if target.exists() and target.read_bytes() != raw:
					raise ValueError("Raw hash prefix collision")

				if not target.exists():
					runstate.atomic_bytes(target, raw)

				entry = {"ts": paths.now(), "machine": machine, "provider": key[0], "session_id": key[1], "version": previous.get("version", 0) + int(new_version), "fingerprint": fingerprint(rows), "sha256": digest, "bytes": len(raw), **metadata(meta_rows, config)}

				runstate.append(directory / "ledger.jsonl", entry)

				count += 1

				versions += int(new_version)

				failed.pop(item, None)

				state["attempts"].pop(item, None)

				state.update(current=None, pending_count=state["pending_count"] - 1, updated=paths.now())

				if entry["last_activity"]:

					watermark = (datetime.fromisoformat(entry["last_activity"]) - timedelta(hours=config["export"]["watermark_overlap_hours"])).isoformat()

					state["watermark"] = max(state["watermark"] or watermark, watermark)

				runstate.atomic_json(directory / "state.json", state)

				runstate.log(directory, run_id, "export", list(key), "exported" if new_version else "fingerprint refreshed", int((time.monotonic() - started) * 1000))

				if after_item:
					after_item(count)

			state["last_success"]["export"] = paths.now()

			state.update(updated=paths.now(), current=None)

			runstate.atomic_json(directory / "state.json", state)

			runstate.log(directory, run_id, "export", None, f"complete: {count} items, {versions} versions, {errors} failed")

			if config["persist"]["auto_commit"] and not no_commit:
				synced = gitsync.sync(root, machine, "export", count, config, run_id)
		except Exception as exc:
			# Exception messages can include transcript content or local paths.
			state.update(last_error=f"export failed ({type(exc).__name__}); run af doctor", updated=paths.now())

			runstate.atomic_json(directory / "state.json", state)

			runstate.log(directory, run_id, "export", state.get("current"), state["last_error"])

			raise RuntimeError(state["last_error"]) from None

	return {"synced": synced, "processed": count, "versions": versions, "failed": errors, "pending": state["pending_count"], "quarantined": state["quarantined_count"], "retained_only": state["retained_only_count"], "ignored": state["ignored_count"]}
