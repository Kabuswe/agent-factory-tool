"""One lean headless `claude -p` call: tokens, cost and plan meters. Never persist its output on failure."""

import json
import shutil
import subprocess

from . import paths

WINDOWS = ("five_hour", "seven_day")



class CallFailed(RuntimeError):
	pass



class LimitReached(RuntimeError):
	def __init__(self, resets_at=None):

		super().__init__("plan usage limit reached")

		self.resets_at = resets_at



def command(config):

	configured = config["triage"]["command"]

	if configured:
		return list(configured)

	# Resolve the native executable so argument quoting is not left to a .cmd shim.
	return [shutil.which("claude") or "claude"]



def windows(info):

	unified = (info or {}).get("unifiedWindows") or {}

	return {name: {"utilization": unified[name].get("utilization"), "resets_at": unified[name].get("resetsAt")} for name in WINDOWS if isinstance(unified.get(name), dict)} or None



def call(config, system_prompt, schema, stdin_text, model=None, effort=None, tools="", *, add_dirs=()):

	settings = config["triage"]
	# Only extract stages name a model; their calls (vocabulary, drafting) need longer than one triage call.
	timeout = settings["timeout_s"] if model is None else config.get("extract", {}).get("timeout_s", settings["timeout_s"])
	model = settings["model"] if model is None else model
	args = command(config) +["-p", "--model", model, "--output-format", "stream-json", "--verbose", "--tools", tools, "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence", "--system-prompt", system_prompt]

	if effort is not None:
		args += ["--effort", effort]

	for directory in add_dirs:
		args += ["--add-dir", str(directory)]

	if schema is not None:
		args += ["--json-schema", json.dumps(schema)]

	# Claude Code puts the working directory into context; use an empty folder.
	cwd = paths.home() / "triage-cwd"

	cwd.mkdir(parents=True, exist_ok=True)

	try:
		completed = subprocess.run(args, input=stdin_text.encode("utf-8"), cwd=cwd, capture_output=True, timeout=timeout)
	except (OSError, subprocess.TimeoutExpired) as exc:
		raise CallFailed(type(exc).__name__) from None

	meters = None
	result = None
	rejected = None

	for line in completed.stdout.decode("utf-8", errors="replace").splitlines():

		if not line.strip():
			continue

		try:
			event = json.loads(line)
		except ValueError:
			raise CallFailed("UnparseableStream") from None

		if event.get("type") == "rate_limit_event":

			info = event.get("rate_limit_info") or {}
			meters = windows(info) or meters

			# Only "rejected" is a limit; "allowed_warning" means close to one.
			for window in [info] + [((info.get("unifiedWindows") or {}).get(name) or {}) for name in WINDOWS]:

				if window.get("status") == "rejected" and rejected is None:
					rejected = window.get("resetsAt") or info.get("resetsAt")
		elif event.get("type") == "result":
			result = event

	succeeded = result is not None and not result.get("is_error") and not completed.returncode

	# A call that succeeded was billed, so it is recorded even if a window reports a limit.
	if not succeeded and (rejected is not None or (result or {}).get("api_error_status") == 429):
		raise LimitReached(rejected or (meters or {}).get("five_hour", {}).get("resets_at"))

	if not succeeded:
		raise CallFailed("ErrorResult" if result is not None else f"Exit{completed.returncode}")

	usage = result.get("usage") or {}

	return {"windows": meters, "output": result.get("structured_output"), "input_tokens": usage.get("input_tokens", 0), "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0), "cache_read_input_tokens": usage.get("cache_read_input_tokens", 0), "output_tokens": usage.get("output_tokens", 0), "cost_usd": result.get("total_cost_usd") or 0.0, "duration_ms": result.get("duration_ms") or 0}



def probe(config):
	return call(config, "Reply with OK.", None, "Reply with OK")
