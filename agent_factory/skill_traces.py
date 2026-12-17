"""Bounded, manual local enrichment of the latest captured sessions."""

import shutil
import time
import uuid
from collections import Counter, defaultdict

from . import count, paths, runstate, trace_events, trace_store, triage

DEFAULT_LIMIT = 100
MAX_SAMPLE = 1000
RUN_BYTES = trace_store.RUN_BYTES
RUN_SECONDS = 60
MIN_FREE_BYTES = 512 * 2**20



def inspect(directory, home, local, machine, cap):
	rows = []

	for entry in triage.latest_entries(directory, repair=False):
		row = {"entry": entry, "raw": "unsafe", "trace": None, "stale": False, "pending": False, "attempts": 0}
		rows.append(row)

		try:
			key = trace_store.identity(machine, entry)
			target = local / key["provider"] / (key["session_id"] + ".json")
			trace_store.checked_path(home, target)
			failure = trace_store.checked_path(home, local / "_failures" / key["provider"] / target.name)
		except (ValueError, KeyError):
			continue
		except OSError:
			row["raw"] = "unreadable"
			continue

		trace, stale = trace_store.load_cache(target, key)
		raw, path, signature = trace_store.raw_info(home, entry, cap)
		previous = trace_store.read_json(failure) if raw == "available" and trace is None else None
		attempts = trace_store.failure_count(previous, key, signature)
		row.update(
			key=key, target=target, failure_path=failure, trace=trace, stale=stale,
			raw=raw, path=path, signature=signature, attempts=attempts,
			error=previous.get("error") if attempts else None,
			pending=trace is None and raw == "available" and attempts < trace_store.MAX_ATTEMPTS,
		)

	return rows



def sample_group(row):
	try:
		facet = runstate.read_json(triage.facet_path(row["entry"]))
	except (OSError, ValueError, RecursionError):
		return "unclassified"

	if not isinstance(facet, dict) or facet.get("ledger_version") != row["key"]["ledger_version"]:
		return "unclassified"

	corrections = facet.get("user_corrections")
	outcome = facet.get("outcome")

	if type(corrections) is int and corrections > 0:
		return "corrected"

	if outcome in ("achieved", "mostly_achieved", "unclear", "partial", "not_achieved"):
		return outcome

	return "unclassified"



def allocations(pools, limit):
	quotas = dict.fromkeys(sorted(pools), 0)

	while limit:
		before = limit

		for name in quotas:
			if quotas[name] < len(pools[name]):
				quotas[name] += 1
				limit -= 1

				if not limit:
					break

		if before == limit:
			break

	return quotas



def sample(rows, home, local, size, machine):
	eligible = defaultdict(list)
	by_key = {}

	for row in rows:
		if "key" in row:
			entry = row["key"]
			key = (entry["provider"], entry["session_id"])
			by_key[key] = row

			if row["raw"] == "available":
				eligible[key[0]].append(row)

	plan = trace_store.checked_path(home, local / f"_sample-{size}.json")
	saved = trace_store.read_json(plan)

	if isinstance(saved, dict) and saved.get("machine") == machine and isinstance(saved.get("sessions"), list):
		keys = saved["sessions"]

		if len(keys) <= size and all(isinstance(key, list) and len(key) == 2 and all(isinstance(part, str) for part in key) for key in keys):
			return [by_key[key] for key in dict.fromkeys(map(tuple, keys)) if key in by_key]

	if len(eligible) > size:
		raise RuntimeError(f"Sample needs at least {len(eligible)} slots to include every available provider")

	chosen = []

	for provider, quota in allocations(eligible, size).items():
		groups = defaultdict(list)

		for row in eligible[provider]:
			groups[sample_group(row)].append(row)

		for label, amount in allocations(groups, quota).items():
			ordered = sorted(groups[label], key=lambda row: (row["signature"][0], row["key"]["session_id"]))
			chosen.extend(triage.spread(ordered, amount, f"{machine}:{provider}:{label}"))

	trace_store.save(plan, {"machine": machine, "sessions": [[row["key"]["provider"], row["key"]["session_id"]] for row in chosen]})
	return chosen



def summarize(rows):
	raw = Counter(row["raw"] for row in rows)
	coverage, events, sessions, feedback, errors = (Counter() for _ in range(5))
	parents = set()
	evidence = Counter()
	current = 0
	truncated = 0

	for row in rows:
		trace = row["trace"]

		if row.get("error") in tuple(trace_store.FAILURES):
			errors[row["error"]] += 1

		if trace is None:
			continue

		current += 1
		truncated += trace["truncated"]
		coverage[trace["coverage"]] += 1
		observations = {(event["component_kind"], event["event"]) for event in trace["events"]}

		for kind, event in sorted(observations):
			sessions[f"{kind}.{event}"] += 1

		for event in trace["events"]:
			events[f'{event["component_kind"]}.{event["event"]}'] += 1
			for field in ("signal", "phase", "postcondition"):
				if field in event:
					evidence[f"{field}.{event[field]}"] += 1

		if observations:
			parents.add(count.parent_key(row["entry"]))

		attribution = trace_events.obj(trace.get("attribution"))
		episodes = attribution.get("episodes")

		if attribution.get("version") != trace_events.ATTRIBUTION_VERSION or not isinstance(episodes, list):
			feedback["stale_attribution_sessions"] += 1
			continue

		labels = [episode.get("feedback") for episode in episodes if isinstance(episode, dict)]
		labels = [label for label in labels if label in ("accepted", "rejected", "correction", "mixed")]
		feedback.update(labels)
		feedback["verification_unknown"] += len(labels)
		feedback["known_sessions" if labels else "unknown_sessions"] += 1

	return {
		"ledger": len(rows), "raw": dict(raw), "current": current, "pending": sum(row["pending"] for row in rows),
		"stale": sum(row["stale"] for row in rows), "truncated": truncated,
		"retry_exhausted": sum(row["trace"] is None and row["attempts"] >= trace_store.MAX_ATTEMPTS for row in rows),
		"helpers": sum(bool(row["entry"].get("is_helper")) for row in rows), "errors": dict(errors),
		"coverage": dict(coverage), "verification": dict(evidence), "events": dict(events), "sessions": dict(sessions), "feedback": dict(feedback),
		"parents_with_events": len(parents),
	}



def report(rows):
	providers, families = defaultdict(list), defaultdict(list)

	for row in rows:
		provider = row.get("key", {}).get("provider", "invalid")
		providers[provider].append(row)
		family = trace_events.PROVIDERS.get(provider)

		if family:
			families[family].append(row)

	return {
		"raw_files": dict(Counter(row["raw"] for row in rows)),
		"pending": sum(row["pending"] for row in rows),
		"providers": {name: summarize(group) for name, group in sorted(providers.items())},
		"families": {name: summarize(group) for name, group in sorted(families.items())},
	}



def harvest(chosen, limit, cap, started):
	result = {"attempted": 0, "completed": 0, "cache_hits": 0, "bytes_read": 0, "bytes_parsed": 0, "outcomes": {}, "stopped": None}
	outcomes = Counter()

	for row in chosen:
		if row["trace"] is not None:
			result["cache_hits"] += 1
			continue

		if not row["pending"]:
			continue

		if result["attempted"] >= limit:
			result["stopped"] = "scan_limit"
			break

		if time.monotonic() - started >= RUN_SECONDS:
			result["stopped"] = "time"
			break

		byte_budget = RUN_BYTES - result["bytes_read"]

		if row["signature"][0] > byte_budget or byte_budget <= 0:
			result["stopped"] = "bytes"
			break

		key = row["key"]
		status, size, payload = trace_store.process(row["path"], key["raw_sha256"], min(cap, byte_budget))
		result["attempted"] += 1
		result["bytes_read"] += size
		outcomes[status] += 1

		if status == "complete":
			result["bytes_parsed"] += size
			trace = {**key, **trace_events.extract(payload, key["provider"])}
			del payload  # Release the parsed export before opening the next one.
			trace_store.save(row["target"], trace)
			row.update(trace=trace, stale=False, pending=False, error=None)
			result["completed"] += 1
		elif status in trace_store.FAILURES:
			attempts = row["attempts"] + 1
			trace_store.save(row["failure_path"], {**key, "source": row["signature"], "attempts": attempts, "error": status})
			row.update(attempts=attempts, error=status, pending=attempts < trace_store.MAX_ATTEMPTS)
		elif status == "oversize":
			row.update(raw="oversize", pending=False)

	result["outcomes"] = dict(outcomes)
	return result



def run(config, root, *, report_only=False, sample_size=None, scan_limit=None):
	started = time.monotonic()
	home, local = trace_store.local_path(root)
	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	cap = trace_store.raw_limit(config)
	limit = sample_size if sample_size is not None else DEFAULT_LIMIT if scan_limit is None else scan_limit
	result = {"model_calls": 0, "raw_limit_bytes": cap}

	if report_only or limit == 0:
		rows = inspect(directory, home, local, machine, cap)
	else:
		trace_store.checked_path(home, home / "lock")

		with runstate.Lock(local, uuid.uuid4().hex):
			rows = inspect(directory, home, local, machine, cap)

			if shutil.disk_usage(home).free < MIN_FREE_BYTES:
				result["scan"] = {"stopped": "disk_space"}
			else:
				chosen = sample(rows, home, local, sample_size, machine) if sample_size is not None else rows
				result["scan"] = harvest(chosen, limit, cap, started)
				result["scan"]["selected"] = len(chosen)

	result.update(report(rows))
	result["duration_ms"] = round((time.monotonic() - started) * 1000)
	return result
