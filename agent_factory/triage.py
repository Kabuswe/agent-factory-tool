"""Triage baseline: a stratified sample, one local facet per session, committed numbers only."""

import json
import random
import time
import uuid
from contextlib import nullcontext

from . import claude, digest, gitsync, paths, runstate, spend

ABORT_AFTER = 3



def latest_entries(directory, *, repair=True):

	latest = {}

	for entry in runstate.ledger(directory / "ledger.jsonl", repair=repair):

		key = (entry["provider"], entry["session_id"])

		if entry["version"] >= latest.get(key, {}).get("version", -1):
			latest[key] = entry

	# Excluded entries (the factory's own sessions) are never triaged, tagged or counted.
	return [entry for entry in latest.values() if not entry.get("excluded")]



def spread(items, count, seed):

	if count >= len(items):
		return list(items)

	if count == 1:
		return [items[(len(items) - 1) // 2]]

	# Evenly spaced positions over size order, so small, medium and large sessions are all represented.
	chosen = sorted({round(index * (len(items) - 1) / (count - 1)) for index in range(count)})
	unused = [index for index in range(len(items)) if index not in set(chosen)]

	chosen += random.Random(seed).sample(unused, count - len(chosen))

	return [items[index] for index in sorted(chosen)]



def scaled(quotas, n):

	total = sum(quotas.values())

	if n >= total or total == 0:
		return dict(quotas)

	# A sample smaller than the quotas keeps their proportions (largest remainder).
	exact = {provider: quota * n / total for provider, quota in quotas.items()}
	result = {provider: int(value) for provider, value in exact.items()}

	for provider in sorted(exact, key=lambda name: (-(exact[name] - result[name]), name))[:n - sum(result.values())]:
		result[provider] += 1

	return result



def select(sized, quotas, n, seed):

	pools = {}

	for entry in sized:

		if entry["provider"] in quotas and entry["digest"]["status"] == "ok":
			pools.setdefault(entry["provider"], []).append(entry)

	for provider in pools:
		pools[provider].sort(key=lambda entry: (entry["digest"]["chars"], entry["session_id"]))

	allocation = {provider: min(quota, len(pools.get(provider, []))) for provider, quota in scaled(quotas, n).items()}
	shortfall = n - sum(allocation.values())

	# Quota a small provider cannot fill goes to the providers with the most usable sessions.
	for provider in sorted(pools, key=lambda name: (-len(pools[name]), name)):

		if shortfall <= 0:
			break

		extra = min(shortfall, len(pools[provider]) - allocation[provider])
		allocation[provider] += extra
		shortfall -= extra

	chosen = []

	for provider in sorted(pools):
		chosen += spread(pools[provider], allocation[provider], f"{seed}:{provider}")

	return chosen



def facet_path(entry):
	return paths.home() / "facets" / paths.safe_part(entry["provider"]) / (paths.safe_part(entry["session_id"]) + ".json")



def has_facet(entry):

	path = facet_path(entry)

	if not path.exists():
		return False

	try:
		return runstate.read_json(path).get("ledger_version") == entry["version"]
	except ValueError:
		return False



def sample(config, directory, n, meta):

	latest = {(entry["provider"], entry["session_id"]): entry for entry in latest_entries(directory)}

	# A rerun keeps the recorded sample; only a first run pays for sizing every session.
	if meta.get("sample"):
		return [latest[tuple(key)] for key in meta["sample"] if tuple(key) in latest]

	sized = [{**entry, "digest": digest.size(entry, config)} for entry in latest.values()]

	return [{key: value for key, value in entry.items() if key != "digest"} for entry in select(sized, config["triage"]["quotas"], n, paths.machine_id())]



def remaining(config, directory):

	# Every usable session; oversize, empty, missing and unreadable exports are left out.
	usable = [entry for entry in latest_entries(directory) if digest.size(entry, config)["status"] == "ok"]

	return sorted(usable, key=lambda entry: (entry["provider"], entry["session_id"]))



def baseline(config, root=None, n=None, no_commit=False, everything=False, *, lock=True):

	root = root or paths.data_root()
	if everything or "models" in config:
		config = claude.routed(config)
	settings = config["triage"]
	n = n or settings["sample_size"]
	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	run_id = uuid.uuid4().hex
	prompt = paths.prompt_file("triage.md").read_text(encoding="utf-8")
	schema = json.loads(paths.prompt_file("facet.schema.json").read_text(encoding="utf-8"))
	# The full run keeps its own meters so the 100-session baseline stays as measured.
	meta_path = directory / ("triage-full.json" if everything else "triage-baseline.json")
	result = {"done": 0, "failed": 0, "skipped_resume": 0, "stopped": None, "total_cost_usd": 0.0}

	with runstate.Lock(directory, run_id) if lock else nullcontext():

		meta = runstate.read_json(meta_path)
		state = runstate.read_json(directory / "state.json")

		state.update(run_id=run_id, stage="triage", current=None, updated=paths.now())

		state.setdefault("last_success", {})

		runstate.atomic_json(directory / "state.json", state)

		chosen = remaining(config, directory) if everything else sample(config, directory, n, meta)

		if everything and "_route" in config and all(has_facet(entry) for entry in chosen):
			result["skipped_resume"] = len(chosen)
			runstate.log(directory, run_id, "triage", None, "complete: no pending sessions")
			return result

		if not meta.get("usage_before") or "_route" in config:

			before = {"windows": None}
			if "models" not in config and not config.get("_route", {}).get("reason"):
				try:
					before = claude.probe(config)
					if not before["windows"]:
						raise claude.CallFailed("NoPlanMeters")
				except (claude.CallFailed, claude.LimitReached) as exc:
					if not claude.use_fallback(config, exc):
						if isinstance(exc, claude.LimitReached):
							raise
						if str(exc) == "NoPlanMeters":
							raise RuntimeError("claude reported no plan meters; sign in with your Claude subscription rather than an API key (unset ANTHROPIC_API_KEY)") from None
						raise RuntimeError(f"triage could not reach claude ({exc}); check claude login") from None

			meta = {"model": config.get("models", {}).get("model", settings["model"]), "prompt_version": settings["prompt_version"], "seed": machine, "usage_before": before["windows"], "usage_after": None, "started": paths.now(), "finished": None, "stopped": None}

			if not everything:
				meta["sample"] = [[entry["provider"], entry["session_id"]] for entry in chosen]

			runstate.atomic_json(meta_path, meta)

		if everything:
			meta["sessions"] = len(chosen)

		meta.update(stopped=None, finished=None)

		consecutive = 0
		models = set()

		for entry in chosen:

			if has_facet(entry):
				result["skipped_resume"] += 1

				continue

			key = [entry["provider"], entry["session_id"]]
			started = time.monotonic()

			state.update(current=key, updated=paths.now())

			runstate.atomic_json(directory / "state.json", state)

			text, truncated = digest.build(digest.load(digest.raw_path(entry)), config)

			if not text:
				# A saved sample can now point to a newer, context-free export.
				continue

			row = {"ts": paths.now(), "run_id": run_id, "provider": entry["provider"], "session_id": entry["session_id"], "ledger_version": entry["version"], "digest_chars": len(text), "truncated": truncated, "input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "duration_ms": 0, "outcome": "ok"}

			try:
				if everything:
					spend.check_cap(config, directory)

				call = claude.call(config, prompt, schema, text)

				if not isinstance(call["output"], dict):
					raise claude.CallFailed("NoStructuredOutput")
			except spend.CapReached:
				meta["stopped"] = {"reason": "cap"}

				result["stopped"] = "cap"

				runstate.log(directory, run_id, "triage", key, "stopped: monthly spend cap reached")

				break
			except claude.LimitReached as exc:
				meta["stopped"] = {"reason": "limit", "resets_at": exc.resets_at}
				result["stopped"] = "limit"

				runstate.log(directory, run_id, "triage", key, "stopped: plan usage limit")

				break
			except claude.CallFailed:
				consecutive += 1
				result["failed"] += 1
				row.update(outcome="failed:CallFailed", duration_ms=int((time.monotonic() - started) * 1000))

				runstate.append(directory / "triage-calls.jsonl", row)

				runstate.log(directory, run_id, "triage", key, row["outcome"], row["duration_ms"])

				if consecutive >= ABORT_AFTER:
					runstate.atomic_json(meta_path, meta)

					raise RuntimeError(f"triage stopped after {ABORT_AFTER} consecutive failed calls; rerun to resume") from None

				continue

			consecutive = 0

			facet = {**call["output"], "provider": entry["provider"], "session_id": entry["session_id"], "project_label": entry.get("project_label"), "machine": machine, "ledger_version": entry["version"], "model": call.get("model", settings["model"]), "prompt_version": settings["prompt_version"]}

			if "provider" in call:
				facet["evaluator"] = call["provider"]
				meta["usage_after"] = call["windows"]
			models.add(facet["model"])
			runstate.atomic_json(facet_path(entry), facet)

			if "provider" in call:
				row.update(model=call["model"], evaluator=call["provider"])
			if "codex_tokens" in call:
				row.update(model=call["model"], codex_tokens=call["codex_tokens"])

			row.update({name: call[name] for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens", "cost_usd", "duration_ms")})

			runstate.append(directory / "triage-calls.jsonl", row)

			runstate.log(directory, run_id, "triage", key, "ok", row["duration_ms"])

			result["done"] += 1

			result["total_cost_usd"] += call["cost_usd"]

		if "models" in config:
			meta["usage_before"] = config["_route"].get("usage_before")
		elif result["stopped"] == "cap" or config.get("_route", {}).get("reason"):
			meta["usage_after"] = None
		else:
			try:
				meta["usage_after"] = claude.probe(config)["windows"]
			except (claude.CallFailed, claude.LimitReached):
				meta["usage_after"] = None

		if models:
			meta["model"] = next(iter(models)) if len(models) == 1 else "mixed"
		meta["finished"] = paths.now()

		runstate.atomic_json(meta_path, meta)

		state.update(current=None, updated=paths.now())

		if result["stopped"] is None and not result["failed"]:
			state["last_success"]["triage"] = paths.now()

		runstate.atomic_json(directory / "state.json", state)

		runstate.log(directory, run_id, "triage", None, f"complete: {result['done']} triaged, {result['failed']} failed, {result['skipped_resume']} already done")

		if config["persist"]["auto_commit"] and not no_commit:
			gitsync.sync(root, machine, "triage", result["done"], config, run_id)

	result["total_cost_usd"] = round(result["total_cost_usd"], 6)

	return result
