"""Optional Raven trajectory evaluator via OpenRouter's Decisions API."""

import argparse
import getpass
import hashlib
import http.client
import json
import os
import sys
import warnings

from . import config, openrouter_key, paths, runstate, skill_traces, trace_store

MODELS = ("langchain/raven-1:free", "langchain/raven-1")
DEFAULTS = {"model": MODELS[0], "timeout_s": 45}
QUESTION = "Do the recorded events show a failed operation without a subsequent explicit success for that same component? A return alone does not prove success."
EXAMPLE = [{"component": 1, "kind": "tool", "event": "invoked"}, {"component": 1, "kind": "tool", "event": "failed"}]


def options(settings):
	value = {**DEFAULTS, **settings.get("openrouter", {})}
	if value["model"] not in MODELS:
		raise RuntimeError("Select a Raven-1 model with python setup_raven.py.")
	if type(value["timeout_s"]) is not int or not 1 <= value["timeout_s"] <= 300:
		raise RuntimeError("OpenRouter timeout must be 1 to 300 seconds.")
	return {key: value[key] for key in DEFAULTS}


def trajectory(events):
	"""Raven requires role-bearing messages, even though Decisions also permits strings."""
	lines = [f"{item['kind']}_{item['component']} {item['event']}" for item in events]
	return [
		{"role": "human", "content": "Report the component events in chronological order."},
		{"role": "ai", "content": "\n".join(lines)},
	]


def decide(opts, key, events):
	reply = request(opts, key, {"state": trajectory(events),
		"questions": {"unresolved": {"type": "noul", "instructions": QUESTION}}})
	answer = reply["answers"].get("unresolved")
	probability = answer.get("noul") if isinstance(answer, dict) else None
	if type(probability) not in (int, float) or not 0 <= probability <= 1 or answer.get("type") != "noul":
		raise RuntimeError("OpenRouter returned an invalid or incomplete Raven decision.")
	return {"model": reply["model"], "unresolved_probability": probability}


def request(opts, key, packet):
	if not key:
		raise RuntimeError("No OpenRouter key. Run python setup_raven.py.")
	if not key.isascii() or not key.isprintable() or " " in key:
		raise RuntimeError("Invalid API key format.")
	body = {**packet, "model": opts["model"]}
	# A fixed HTTPS host and no redirect following keep the bearer token on OpenRouter.
	conn = http.client.HTTPSConnection("openrouter.ai", timeout=opts["timeout_s"])
	try:
		conn.request("POST", "/api/v1/decisions", json.dumps(body).encode(),
			{"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "agent-factory/1.0"})
		response = conn.getresponse()
		if response.status != 200:
			reason = {401: "check the API key", 402: "check credits", 403: "check permissions and privacy settings",
				404: "model or route unavailable", 422: "Raven rejected the trajectory or question format",
				429: "rate or plan limit"}.get(response.status, "request failed")
			raise RuntimeError(f"OpenRouter HTTP {response.status} ({reason}).")
		reply = json.loads(response.read(262144))
		model = reply["model"]
		if model not in (*MODELS, "langchain/raven-1-20261208", "langchain/raven-1-20261208:free") or reply.get("error") or reply.get("truncated") or not isinstance(reply["answers"], dict):
			raise ValueError
		return reply
	except (http.client.HTTPException, OSError):
		raise RuntimeError("OpenRouter connection failed. Check network access and timeout.") from None
	except (ValueError, KeyError, TypeError, RecursionError):
		raise RuntimeError("OpenRouter returned an invalid or incomplete Raven decision.") from None
	finally:
		conn.close()


def probe(opts, key):
	result = decide(opts, key, EXAMPLE)
	return {"model": result["model"], "status": "pass", "detail": "Live synthetic decision verified"}


def health(settings):
	try:
		result = probe(options(settings), openrouter_key.current())
	except (OSError, RuntimeError, ValueError) as error:
		return {"check": "raven", "status": "warn", "detail": str(error) if isinstance(error, RuntimeError) else "Key unavailable",
			"fix": "python setup_raven.py"}
	return {"check": "raven", "status": "pass", "detail": result["model"] + " live decision verified", "fix": ""}


def configure(settings):
	if not sys.stdin.isatty():
		raise RuntimeError("Run python setup_raven.py in an interactive terminal for hidden key entry.")
	current = {**DEFAULTS, **settings.get("openrouter", {})}
	print("OpenRouter / Raven-1    Enter keeps each current value.")
	print("Setup checks one synthetic decision. No local traces are sent. The standard route can incur charges.")
	print("Model options: free or standard.")
	alias = input(f"Model [{current['model']}]: ").strip()
	model = {"free": MODELS[0], "standard": MODELS[1]}.get(alias, alias or current["model"])
	timeout = input(f"Timeout in seconds [{current['timeout_s']}]: ").strip()
	if timeout and (not timeout.isdecimal() or len(timeout) > 3):
		raise RuntimeError("Enter a whole number of seconds from 1 to 300.")
	opts = options({"openrouter": {"model": model, "timeout_s": int(timeout) if timeout else current["timeout_s"]}})
	env = os.environ.get("OPENROUTER_API_KEY", "").strip()
	if env:
		print("Using OPENROUTER_API_KEY. Unset it before running setup to store a replacement.")
		entered = ""
	else:
		print("Create a key at https://openrouter.ai/settings/keys")
		print("New keys use Windows user encryption." if os.name == "nt" else "New keys are saved in AF_HOME/openrouter.key (owner-only, unencrypted).")
		with warnings.catch_warnings():
			warnings.simplefilter("error", getpass.GetPassWarning)
			entered = getpass.getpass("OpenRouter API key (hidden, Enter keeps existing): ").strip()
	result = activate(opts, entered)
	print("Raven online. Verified " + result["model"] + ". Existing generation models and schedules retained.")
	return 0


def activate(opts, entered):
	if entered and os.environ.get("OPENROUTER_API_KEY", "").strip():
		raise RuntimeError("OPENROUTER_API_KEY is set. Leave the key blank to verify it, or unset it before replacing.")
	key = entered or openrouter_key.current()
	if not key:
		raise RuntimeError("No key entered. Current settings retained. Paste the OpenRouter key and try again.")
	result = probe(opts, key)
	with openrouter_key.replacement(entered):
		config.save_preferences(openrouter=opts)
	return result


def observations(trace):
	"""Allow only enum labels and per-session ordinal IDs onto the wire."""
	ids = {}
	return [{"kind": item["component_kind"], "component": ids.setdefault(item["component_id"], len(ids) + 1),
		"event": item["event"]} for item in trace["events"]]


def evaluate(settings, count, send, *, review=False, ambiguous=False):
	root = paths.data_root()
	home, cache = trace_store.local_path(root)
	machine = paths.machine_id()
	rows = skill_traces.inspect(paths.machine_dir(root, machine), home, cache, machine, trace_store.raw_limit(settings))
	opts = options(settings)
	if review:
		from . import raven_review

		return raven_review.review(settings, rows, count, send, opts, openrouter_key.current, request, ambiguous=ambiguous)
	selected = []
	for row in rows:
		trace = row["trace"]
		if not trace or trace["truncated"] or trace["coverage"] not in ("structured", "partial"):
			continue
		events = observations(trace)
		if not any(item["event"] == "failed" for item in events):
			continue
		identity = json.dumps([row["key"], opts["model"], QUESTION, events], sort_keys=True).encode()
		name = hashlib.sha256(identity).hexdigest() + ".json"
		target = trace_store.checked_path(home, home / "raven" / name)
		if not target.exists():
			selected.append((target, row["key"], events))
	result = {"eligible": len(selected), "selected": min(len(selected), count), "sent": 0, "results": []}
	if not send or not selected:
		return result
	key = openrouter_key.current()
	for target, source, events in selected[:count]:
		answer = decide(opts, key, events)
		runstate.atomic_json(target, {"source": source, "ts": paths.now(), "question": QUESTION, **answer})
		result["sent"] += 1
		result["results"].append({"file": target.name, **answer})
	return result


def main(argv):
	parser = argparse.ArgumentParser(prog="af.py raven", description="Check OpenRouter or review cached tool failures with Raven-1.")
	parser.add_argument("action", nargs="?", default="status", choices=("configure", "status", "test", "evaluate", "review", "challenge"))
	parser.add_argument("--json", action="store_true")
	parser.add_argument("--send", action="store_true", help="submit anonymous categories or synthetic challenges to OpenRouter")
	parser.add_argument("--ambiguous", action="store_true", help="review only mixed or unresolved evidence")
	parser.add_argument("--sample", type=int, help="maximum evaluations (default 1, maximum 100)")
	args = parser.parse_args(argv)
	if args.ambiguous and args.action != "review":
		parser.error("--ambiguous requires review")
	if (args.send and args.action != "challenge" or args.sample is not None) and args.action not in ("evaluate", "review"):
		parser.error("only evaluate and review take --sample. Use --send with evaluate, review or challenge")
	if args.sample is not None and not 1 <= args.sample <= 100:
		parser.error("--sample must be between 1 and 100")
	if args.action == "configure" and args.json:
		parser.error("configuration requires an interactive terminal")
	try:
		settings = config.load()
		if args.action == "configure":
			return configure(settings)
		if args.action == "test":
			result = probe(options(settings), openrouter_key.current())
		elif args.action == "challenge":
			from . import raven_challenge

			result = raven_challenge.run(options(settings), args.send, openrouter_key.current, request)
		elif args.action in ("evaluate", "review"):
			result = evaluate(settings, args.sample or 1, args.send, review=args.action == "review", ambiguous=args.ambiguous)
		else:
			result = {**options(settings), "key_present": bool(openrouter_key.current()), "configured": "openrouter" in settings}
		print(json.dumps(result, indent=None if args.json else 2))
		return 0
	except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
		message = "Setup cancelled or hidden input unavailable."
	except RuntimeError as exc:
		message = str(exc)
	except (OSError, ValueError, KeyError):
		message = "Check local configuration, key storage and machine setup."
	print(json.dumps({"error": message}) if args.json else message, file=sys.stderr)
	return 1
