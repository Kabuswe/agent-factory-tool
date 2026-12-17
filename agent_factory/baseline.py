"""Triage cost report and backlog estimate; reads committed numbers and local raw sizes only."""

import statistics
from collections import Counter
from datetime import datetime

from . import digest, paths, runstate, triage

WINDOWS = ("five_hour", "seven_day")
BILLED = ("ok", "oversize")



def ok_rows(rows):

	latest = {}

	# A session retried after a failure counts once, by its successful call.
	for row in rows:

		# Codex reports plan tokens, not a Claude-equivalent dollar amount.
		if row.get("outcome") == "ok" and "codex_tokens" not in row and row.get("evaluator", "claude") == "claude":
			latest[(row.get("provider"), row.get("session_id"))] = row

	return list(latest.values())



def fit(rows):

	points = [(row["digest_chars"], row["cost_usd"]) for row in rows if row.get("outcome") == "ok"]

	if not points:
		raise RuntimeError("no successful triage calls to fit; run af.py triage --sample 100 first")

	xs = [x for x, _ in points]
	ys = [y for _, y in points]
	mean_x = statistics.fmean(xs)
	mean_y = statistics.fmean(ys)
	spread = sum((x - mean_x) ** 2 for x in xs)

	if spread == 0:
		return {"intercept": mean_y, "per_char": 0.0, "r2": 0.0, "n": len(points)}

	slope = sum((x - mean_x) * (y - mean_y) for x, y in points) / spread
	intercept = mean_y - slope * mean_x
	total = sum((y - mean_y) ** 2 for y in ys)
	residual = sum((y - intercept - slope * x) ** 2 for x, y in points)

	return {"intercept": intercept, "per_char": slope, "r2": 1 - residual / total if total else 1.0, "n": len(points)}



def window_delta(before, after):

	result = {}

	for name in WINDOWS:

		first = (before or {}).get(name)
		last = (after or {}).get(name)

		if not first or not last or first.get("utilization") is None or last.get("utilization") is None:
			result[name] = {"invalid": "missing"}
		elif first.get("resets_at") != last.get("resets_at"):
			# The window rolled over during the batch, so before and after measure different windows.
			result[name] = {"invalid": "reset"}
		else:
			result[name] = {"delta": round(last["utilization"] - first["utilization"], 6)}

	return result



def source(root, machine):

	folders = [root / "machines" / machine] + sorted(path for path in (root / "machines").glob("*/") if path.name != machine)

	for folder in folders:

		rows = runstate.ledger(folder / "triage-calls.jsonl")

		if ok_rows(rows):
			return folder.name, ok_rows(rows), runstate.read_json(folder / "triage-baseline.json")

	raise RuntimeError("no triage baseline in any machine folder; run af.py triage --sample 100 first")



def sample_cost(rows, meta):

	# The baseline's meter change belongs to its own sample, not to every call made since.
	keys = {tuple(key) for key in meta.get("sample") or []}

	return sum(row["cost_usd"] for row in rows if not keys or (row.get("provider"), row.get("session_id")) in keys)



def scale(cost, delta, measured):

	if "delta" not in delta or delta["delta"] <= 0 or measured <= 0:
		return None

	return round(cost * delta["delta"] / measured, 3)



def routed_rows(config, directory):
	"""Use local measurements for the selected models without mixing pricing schemes."""
	if "models" not in config:
		return None
	from . import models

	targets = models.plan(config)
	if all(provider == "claude" for provider, _ in targets):
		return None
	latest = {}
	for row in runstate.ledger(directory / "triage-calls.jsonl"):
		if row["outcome"] == "ok" and (row.get("evaluator"), row.get("model")) in targets:
			latest[(row["provider"], row["session_id"])] = row
	return latest



def estimate(config, root=None):

	root = root or paths.data_root()
	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	sizes = [digest.size(entry, config) for entry in triage.latest_entries(directory)]
	billed = [size for size in sizes if size["status"] in BILLED]
	selected = routed_rows(config, directory)
	if selected is not None:
		durations = [row["duration_ms"] for row in selected.values()]
		result = {"fit_from": machine if durations else None, "sessions": len(sizes),
			"by_status": dict(Counter(size["status"] for size in sizes)),
			"chars_total": sum(size["chars"] for size in billed), "cost_usd": None,
			"five_hour_windows": None, "seven_day_share": None,
			"hours": round(statistics.fmean(durations) * len(billed) / 3600000, 2) if durations else None}
		runstate.atomic_json(directory / "triage-estimate.json", result)
		return result

	fit_from, rows, meta = source(root, machine)
	model = fit(rows)
	measured = sample_cost(rows, meta)
	deltas = window_delta(meta.get("usage_before"), meta.get("usage_after"))
	cost = sum(model["intercept"] + model["per_char"] * size["chars"] for size in billed)
	mean_ms = statistics.fmean(row["duration_ms"] for row in rows)
	result = {"fit_from": fit_from, "sessions": len(sizes), "by_status": dict(Counter(size["status"] for size in sizes)), "chars_total": sum(size["chars"] for size in billed), "cost_usd": round(cost, 4), "five_hour_windows": scale(cost, deltas["five_hour"], measured), "seven_day_share": scale(cost, deltas["seven_day"], measured), "hours": round(mean_ms * len(billed) / 3600000, 2)}

	runstate.atomic_json(directory / "triage-estimate.json", result)

	return result



def money(value):
	return f"${value:,.4f}"



def span_minutes(meta):

	try:
		return round((datetime.fromisoformat(meta["finished"]) - datetime.fromisoformat(meta["started"])).total_seconds() / 60, 1)
	except (KeyError, TypeError, ValueError):
		return None



def report(config, root=None):

	root = root or paths.data_root()
	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	rows = runstate.ledger(directory / "triage-calls.jsonl")
	selected = routed_rows(config, directory)
	if selected is not None:
		forecast = estimate(config, root)
		groups = Counter((row["evaluator"], row["model"]) for row in selected.values())
		tokens = sum(row.get("codex_tokens", 0) for row in selected.values())
		ms = sum(row["duration_ms"] for row in selected.values())
		lines = [f"# Triage on {machine}", "", f"{len(selected)} sessions completed with the configured models.",
			f"Recorded call time {ms / 1000:,.1f} s. Recorded Codex tokens {tokens:,}.", ""]
		lines.extend(f"- {name} / {model} completed {n} sessions" for (name, model), n in sorted(groups.items()))
		lines += ["", f"The full backlog contains {forecast['sessions']} sessions and {forecast['chars_total']:,} digest characters.",
			"Dollar and plan usage estimates are unavailable for this selection.", ""]
		path = directory / "triage-report.md"
		path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
		return {"path": str(path.relative_to(root)), "sessions": len(selected), "codex_tokens": tokens,
			"cost_usd": None, "estimate_cost_usd": None, "five_hour_windows": None, "seven_day_share": None}

	good = ok_rows(rows)

	if not good:
		raise RuntimeError("no triage baseline on this machine; run af.py triage --sample 100 first")

	meta = runstate.read_json(directory / "triage-baseline.json")
	failed = {(row["provider"], row["session_id"]) for row in rows if row["outcome"] != "ok"} - {(row["provider"], row["session_id"]) for row in good}
	model = fit(good)
	deltas = window_delta(meta.get("usage_before"), meta.get("usage_after"))
	cost = sum(row["cost_usd"] for row in good)
	tokens = {name: sum(row[name] for row in good) for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")}
	chars = sum(row["digest_chars"] for row in good)
	forecast = estimate(config, root)
	runs = [("baseline", meta)] + ([("full run", runstate.read_json(directory / "triage-full.json"))] if (directory / "triage-full.json").exists() else [])
	spans = [span_minutes(run) for _, run in runs if span_minutes(run) is not None]
	lines = [f"# Triage cost baseline: {machine}", "", f"Model `{meta.get('model')}`, prompt `{meta.get('prompt_version')}`.", ""]

	for label, run in runs:

		count = len(run.get("sample") or []) if label == "baseline" else run.get("sessions")

		lines.append(f"- {label.capitalize()}: {count} sessions, started {run.get('started')}, finished {run.get('finished')} ({span_minutes(run)} min)." + (f" Stopped early: plan limit, resets at {run['stopped'].get('resets_at')}." if run.get("stopped") else ""))

	lines += [""]

	lines += ["## Totals", "", "| Measure | Value |", "|---|---|", f"| Sessions triaged | {len(good)} |", f"| Sessions failed | {len(failed)} |", f"| Input tokens (uncached + cache write + cache read) | {tokens['input_tokens']:,} + {tokens['cache_creation_input_tokens']:,} + {tokens['cache_read_input_tokens']:,} |", f"| Output tokens | {tokens['output_tokens']:,} |", f"| Cost at API rates | {money(cost)} |", f"| Mean cost per session | {money(cost / len(good))} |", f"| Wall time | {round(sum(spans), 1)} min |", ""]

	lines += ["## Plan usage", "", "Plan meters are account-wide: any other Claude use during the run is included. Utilization is reported to 1%.", "", "| Run | Window | Before | After | Change |", "|---|---|---|---|---|"]

	for label, run in runs:

		run_deltas = window_delta(run.get("usage_before"), run.get("usage_after"))

		for name in WINDOWS:

			first = ((run.get("usage_before") or {}).get(name) or {}).get("utilization")
			last = ((run.get("usage_after") or {}).get(name) or {}).get("utilization")
			change = f"{run_deltas[name]['delta']:+.0%}" if "delta" in run_deltas[name] else f"invalid ({run_deltas[name]['invalid']})"

			lines.append(f"| {label} | {name.replace('_', '-')} | {'n/a' if first is None else f'{first:.0%}'} | {'n/a' if last is None else f'{last:.0%}'} | {change} |")

	lines += ["", "## Per provider", "", "| Provider | n | Mean cost | Median cost | Mean digest chars | Truncated | Mean output tokens |", "|---|---|---|---|---|---|---|"]

	for provider in sorted({row["provider"] for row in good}):

		group = [row for row in good if row["provider"] == provider]
		costs = [row["cost_usd"] for row in group]

		lines.append(f"| {provider} | {len(group)} | {money(statistics.fmean(costs))} | {money(statistics.median(costs))} | {statistics.fmean(row['digest_chars'] for row in group):,.0f} | {sum(row['truncated'] for row in group) / len(group):.0%} | {statistics.fmean(row['output_tokens'] for row in group):,.0f} |")

	lines += ["", "## Cost model", "", f"`cost = {money(model['intercept'])} + {money(model['per_char'] * 1000)} per 1,000 digest characters` (least squares over {model['n']} sessions, r² = {model['r2']:.3f}).", "", f"Measured input tokens per digest character: {sum(tokens[name] for name in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')) / chars:.3f}." if chars else "", ""]

	five = forecast["five_hour_windows"]
	seven = forecast["seven_day_share"]

	lines += ["## Extrapolation", "", f"All {forecast['sessions']} sessions on {machine}, sized without model calls ({', '.join(f'{count} {status}' for status, count in sorted(forecast['by_status'].items()))}; oversize sessions counted at the digest cap, empty and missing at zero).", "", "| Measure | Value |", "|---|---|", f"| Digest characters | {forecast['chars_total']:,} |", f"| Cost at API rates | {money(forecast['cost_usd'])} |", f"| 5-hour windows used | {'below 1% resolution or invalid' if five is None else f'{five:.2f} full windows'} |", f"| Share of one 7-day window | {'below 1% resolution or invalid' if seven is None else f'{seven:.0%}'} |", f"| Sequential call time | {forecast['hours']} h |", ""]

	(directory / "triage-report.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")

	return {"path": str((directory / "triage-report.md").relative_to(root)), "sessions": len(good), "failed": len(failed), "cost_usd": round(cost, 4), "estimate_cost_usd": forecast["cost_usd"], "five_hour_windows": five, "seven_day_share": seven}
