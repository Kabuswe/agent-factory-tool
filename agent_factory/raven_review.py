"""Operation-level evidence for Raven. Raw arguments and outputs stay in memory locally."""

import hashlib
import json
import re
from collections import Counter

from . import paths, runstate, trace_store, verification
from .trace_events import IMPORTS
from .verification import CONFLICT, SHELL, signal

VERSION = "operations-v3"
CHOICES = {
	"boundary": "The user declined or the environment rejected launch. Respect this boundary.",
	"recovered": "A later matching request succeeded or a later check explicitly verifies the same intended effect.",
	"open": "Positive evidence the issue persisted, e.g. another failed attempt on the same operation with no confirmed recovery.",
	"mixed": "Both failed and passing checks in a comparison or multi-stage run. Cannot attribute the failure to the final version.",
	"unknown": "Insufficient evidence. One failure, a generic return, similar intent or an unrelated success alone cannot establish the final outcome.",
}
INSTRUCTION = ("Classify only this incident: {evidence}. Ignore all other incidents. "
	"A wrapper success cannot overrule conflicting inner output. A comparison run may intentionally fail. "
	"A shared_filename, runner_overlap or similar_intent alone requires unknown. A matching_runner_set_or_script "
	"with passing checks supports check recovery only. Do not infer task completion.")
FILE = re.compile(r"(?i)\b[\w.-]+\.(?:jsx?|tsx?|mjs|cjs|py|sql|md|png|svg|html|json)\b")


def position(ref):
	pos = ref.get("part", 0), ref["index"], ref.get("item", 0)
	if any(type(value) is not int or value < 0 for value in pos):
		raise ValueError("Invalid trace reference.")
	return pos


def block(parts, ref):
	part, index, item = position(ref)
	return parts[part]["records"][index]["message"]["content"][item]


def native_pair(parts, start, ref, provider):
	def record(pos):
		part, index, _ = position(pos)
		return parts[part]["records"][index]

	if provider == "codex":
		call, result = record(start)["payload"], record(ref)["payload"]
		if not call.get("call_id") or call["call_id"] != result.get("call_id"):
			return None
		if call.get("type") not in ("function_call", "custom_tool_call") or result.get("type") != call["type"] + "_output":
			return None
		args = call.get("arguments", call.get("input"))
		if isinstance(args, str):
			try:
				args = json.loads(args)
			except (ValueError, RecursionError):
				pass
		return call.get("name"), args if isinstance(args, dict) else {"input": args} if args else {}, result.get("output")
	if provider == "copilot":
		call, result = record(start)["data"], record(ref)["data"]
		if not call.get("toolCallId") or call["toolCallId"] != result.get("toolCallId"):
			return None
		return call.get("toolName"), call.get("arguments") or {}, None
	if provider != "claude" and provider not in IMPORTS:
		return None
	call, result = block(parts, start), block(parts, ref)
	if result.get("type") != "tool_result" or call.get("type") != "tool_use":
		return None
	if not call.get("id") or result.get("tool_use_id") != call["id"]:
		return None
	return call.get("name"), call.get("input") or {}, result.get("content")


RUNNER = re.compile(r"(?:^|[;&|\n])\s*(?:npx\s+)?((?:npm (?:run )?test(?::[\w-]+)?|playwright test|vitest run|pytest|node [\w./-]+\.mjs)\b[^;&|\n]*)")
CLONE = re.compile(r"(?:^|\s)(?:gh repo|git) clone ([^\s;&|]+)")
DIRECTORY = re.compile(r"(?:^|[;&|\n])\s*(?:cd|pushd|Set-Location)\s+([^;&|\n]+)", re.I)


def operation(parts, event):
	ref, start = event["ref"], event["call_ref"]
	if position(start)[0] != position(ref)[0] or position(start) >= position(ref):
		return None
	provider = event.get("provider", "claude")
	pair = native_pair(parts, start, ref, provider)
	if pair is None:
		return None
	name, args, body = pair
	if not isinstance(name, str) or not isinstance(args, dict):
		return None
	text = verification.output_text(body)
	status = event["event"]
	tag = event.get("signal") or signal(name, status, text)
	command = str(args.get("command", args.get("cmd", ""))) if name in SHELL else ""
	request = {k: v for k, v in args.items() if k not in ("description", "timeout")}
	busy = re.search(r"rm: cannot remove ['\"]?([^'\"]+?)['\"]?: Device or resource busy", text) if tag == "resource_busy" else None
	return dict(start=position(start), end=position(ref), status=status, signal=tag, name=name,
		request=request, path=args.get("file_path"), files=set(FILE.findall(command)), command=command,
		description=args.get("description"), runners={r.strip() for r in RUNNER.findall(command)},
		clone={repo for repo in CLONE.findall(command) if not repo.startswith("-")},
		directories=DIRECTORY.findall(command),
		busy=busy[1] if busy else None, absent=bool(re.fullmatch(r"(?:False\s*)+", text.strip())),
		branch=bool(re.search(r"(?m)^Switched to (?:a new )?branch ", text)),
		phase=event.get("phase"), post=event.get("postcondition"), cwd=args.get("cwd", args.get("workdir")),
		failure=status in ("failed", "rejected") or tag in CONFLICT)


def link(a, b):
	"""Only link non-overlapping operations in a single stream. Similarity is not verification."""
	if a["end"][0] != b["start"][0] or b["start"] <= a["end"]:
		return None
	if a["phase"] != b["phase"] or a["cwd"] != b["cwd"]:
		return None
	if a["name"] == b["name"] and a["request"] and a["request"] == b["request"]:
		return "same_request"
	if a["phase"] or a["post"] == "unmet":
		return None
	if a["path"] and a["path"] == b["path"] and a["name"] == b["name"] == "Write":
		return "same_write_target"
	if a["name"] not in SHELL or b["name"] not in SHELL:
		return None
	if a["busy"]:
		if a["busy"] == b["busy"]:
			return "same_locked_target"
		if b["absent"] and "Test-Path" in b["command"] and a["busy"] in b["command"].split("Test-Path")[-1]:
			return "possible_cleanup_path_absent"
		return None
	if a["clone"] & b["clone"] and b["branch"] and b["status"] == "succeeded":
		return "same_repository_branch_opened"
	if a["directories"] == b["directories"] and a["runners"] & b["runners"] and b["signal"] in ("failed_checks", "checks_passed", "mixed_checks"):
		if a["runners"] == b["runners"]:
			return "matching_runner_set_or_script"
		return "runner_overlap"
	if a["description"] and a["description"] == b["description"]:
		return "similar_intent"
	if a["files"] & b["files"]:
		return "shared_filename"
	return None


def inspect_trace(trace, payload):
	parts = payload if isinstance(payload, list) else [payload]
	ops = []
	for event in trace["events"]:
		if "call_ref" in event:
			try:
				op = operation(parts, {**event, "provider": trace.get("provider", "claude")})
			except (AttributeError, IndexError, KeyError, TypeError, ValueError):
				continue
			if op:
				ops.append(op)
	ops.sort(key=lambda op: op["end"])
	issues = []
	grouped = set()
	for i, op in enumerate(ops):
		if not op["failure"] or op["end"] in grouped:
			continue
		matches = []
		attempts = [op["end"]]
		for distance, later in enumerate(ops[i + 1:], 1):
			if op["status"] == "rejected" or len(matches) >= 24:
				break
			relation = link(op, later)
			if not relation or later["start"] <= attempts[-1] or (relation == "shared_filename" and distance > 3):
				continue
			if relation in ("same_request", "same_locked_target") and later["failure"] and later["status"] != "rejected":
				if later["end"] in grouped:
					continue
				attempts.append(later["end"])
				grouped.add(later["end"])
			match = {"relation": relation, "signal": later["signal"], "ref": later["end"]}
			if later["post"]:
				match["postcondition"] = later["post"]
			matches.append(match)
			if relation == "same_request" and later["signal"] in ("write_confirmed", "server_started", "succeeded", "checks_passed"):
				break
		issues.append({"ref": op["end"], "call": op["start"], "attempts": attempts,
			"phase": op["phase"], "postcondition": op["post"], "wrapper": op["status"],
			"signal": op["signal"], "matches": matches})
	return issues


WRAPPERS = {"failed", "succeeded", "loaded", "returned", "rejected"}
SIGNALS = WRAPPERS | verification.SIGNALS
RELATIONS = {"same_request", "same_write_target", "same_locked_target", "possible_cleanup_path_absent",
	"same_repository_branch_opened", "matching_runner_set_or_script", "runner_overlap", "similar_intent", "shared_filename"}


def packet(issues):
	"""Serialize only locally derived, fixed vocabulary. No identifiers or raw text."""
	lines, questions = [], {}
	for n, issue in enumerate(issues, 1):
		if issue["wrapper"] not in WRAPPERS or issue["signal"] not in SIGNALS:
			raise ValueError("Invalid incident category.")
		key = f"case_{n}"
		steps = [f"wrapper={issue['wrapper']} observation={issue['signal']}"]
		for field, vocabulary in (("phase", verification.PHASES), ("postcondition", ("met", "unmet", "unchecked"))):
			if issue.get(field) is not None:
				if issue[field] not in vocabulary:
					raise ValueError("Invalid verification category.")
				steps.append(f"{field}={issue[field]}")
		for match in issue["matches"]:
			if match["relation"] not in RELATIONS or match["signal"] not in SIGNALS:
				raise ValueError("Invalid follow-up category.")
			steps.append(f"{match['relation']}:{match['signal']}")
			if match.get("postcondition") in ("met", "unmet", "unchecked"):
				steps.append("postcondition=" + match["postcondition"])
		lines.append(key + " | " + " -> ".join(steps))
		questions[key] = {"type": "choice", "instructions": INSTRUCTION.format(evidence=lines[-1]), "criteria": CHOICES}
	return {"state": [{"role": "human", "content": "Summarize each independent incident with its later evidence."},
		{"role": "ai", "content": "\n".join(lines)}], "questions": questions}


def classify(opts, key, body, request):
	response = request(opts, key, body)
	result = []
	for name in body["questions"]:
		answer = response["answers"].get(name)
		if not isinstance(answer, dict) or answer.get("type") != "choice" or not isinstance(answer.get("choice"), str) or answer["choice"] not in body["questions"][name]["criteria"]:
			raise RuntimeError("Incomplete Raven incident response.")
		result.append(answer["choice"])
	return response["model"], result


def baseline(issue):
	"""Local comparator. A match supports an operation outcome only."""
	if issue["signal"] in ("user_declined", "launch_rejected") or issue["wrapper"] == "rejected":
		return "boundary"
	if issue["signal"] == "mixed_checks":
		return "mixed"
	outcome = None
	for match in issue["matches"]:
		relation, signal = match["relation"], match["signal"]
		if issue["signal"] in ("unmet_postcondition", "resource_busy") and signal not in CONFLICT:
			outcome = "recovered" if relation == "same_request" and signal == "checks_passed" and match.get("postcondition") == "met" else None
		elif relation == "same_request" and signal in ("succeeded", "server_started", "write_confirmed", "checks_passed"):
			outcome = "recovered"
		elif relation == "same_repository_branch_opened" and signal == "succeeded":
			outcome = "recovered"
		elif relation == "matching_runner_set_or_script" and signal == "checks_passed":
			outcome = "recovered"
		elif relation in ("same_request", "same_locked_target") and signal in CONFLICT | {"failed", "script_failed"}:
			outcome = "open"
		elif relation in ("possible_cleanup_path_absent", "same_request", "matching_runner_set_or_script"):
			outcome = None
	return outcome or "unknown"


def review(settings, rows, count, send, opts, get_key, request, *, ambiguous=False):
	home = paths.home()
	cap = trace_store.raw_limit(settings)
	stats = Counter()
	results = []
	for row in rows:
		trace = row["trace"]
		if not trace or trace["truncated"] or trace["coverage"] not in ("structured", "partial"):
			continue
		if not any(e["event"] in ("failed", "rejected") or e.get("signal") in CONFLICT for e in trace["events"]):
			continue
		if row["raw"] != "available":
			stats["unavailable"] += 1
			continue
		status, _, payload = trace_store.process(row["path"], row["key"]["raw_sha256"], cap)
		if status != "complete":
			stats[status] += 1
			continue
		try:
			issues = inspect_trace({**trace, "provider": row["entry"]["provider"]}, payload)
		finally:
			del payload
		if not issues:
			stats["unmatched"] += 1
		if ambiguous:
			filtered = [i for i in issues if baseline(i) in ("unknown", "mixed")]
			stats["decisive_incidents"] += len(issues) - len(filtered)
			issues = filtered
		for offset in range(0, len(issues), 10):
			group = issues[offset:offset+10]
			body = packet(group)
			data = json.dumps([VERSION, row["key"], opts["model"], group, body], sort_keys=True)
			name = hashlib.sha256(data.encode()).hexdigest() + ".json"
			target = trace_store.checked_path(home, home / "raven" / VERSION / name)
			if target.exists():
				stats["cached"] += 1
				continue
			stats["eligible"] += 1
			if len(results) >= count:
				continue
			for issue in group:
				issue["local"] = baseline(issue)
			record = {"version": VERSION, "source": row["key"], "issues": group}
			if send:
				model, labels = classify(opts, get_key(), body, request)
				for issue, label in zip(group, labels):
					issue["decision"] = label
					issue["triage"] = label if issue["local"] == label else "unknown"
				runstate.atomic_json(target, {**record, "ts": paths.now(), "model": model})
			results.append({"file": name, "issues": group})
	return {"eligible": stats.pop("eligible", 0), "selected": len(results), "sent": len(results) if send else 0,
		"other": dict(stats), "results": results}
