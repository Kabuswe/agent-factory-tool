"""A fixture-driven `claude -p` stream; never contacts a model."""

import json
import os
import sys
from pathlib import Path

RESETS = 1795569600



def setting(fixture, name, default=None):

	path = fixture / name

	return path.read_text(encoding="utf-8").strip() if path.exists() else default



def main():

	fixture = Path(os.environ["AF_TEST_FIXTURE"])
	args = sys.argv[1:]
	text = sys.stdin.buffer.read().decode("utf-8")
	session = "--json-schema" in args
	counter = fixture / "claude_session_calls"
	index = int(setting(fixture, "claude_session_calls", "0"))

	if session:
		counter.write_text(str(index + 1), encoding="utf-8")

	with (fixture / "claude_calls.jsonl").open("a", encoding="utf-8") as stream:
		stream.write(json.dumps({"argv": args, "stdin": text, "stdin_len": len(text), "session": session}) + "\n")

	mode = setting(fixture, "claude_mode", "ok")
	fail_after = setting(fixture, "claude_fail_after")
	limit_after = setting(fixture, "claude_limit_after")
	fail_session = setting(fixture, "claude_fail_session")

	if session and fail_after is not None and index >= int(fail_after):
		return 9

	if session and limit_after is not None and index >= int(limit_after):
		mode = "limited"

	if session and fail_session is not None and index == int(fail_session):
		mode = "error"

	if mode == "badjson":
		print("not json at all")

		return 0

	utilization = float(setting(fixture, "claude_util", "0.10"))
	status = {"limited": "rejected", "warning": "allowed_warning"}.get(mode, "allowed")

	print(json.dumps({"type": "system", "subtype": "init", "tools": []}))

	# An API-key login reports no plan meters.
	if mode != "nometers":
		print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": status, "unifiedWindows": {"five_hour": {"utilization": utilization, "resetsAt": RESETS, "status": status}, "seven_day": {"utilization": 0.36, "resetsAt": RESETS + 86400, "status": "allowed"}}}}))

	if mode == "limited":
		print(json.dumps({"type": "result", "subtype": "error", "is_error": True, "api_error_status": 429}))

		return 1

	if mode == "error":
		print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "TRANSCRIPT-ECHO " + text[:50]}))

		return 1

	facet = {"goal": "Fix the thing", "session_type": "bugfix", "outcome": "achieved", "friction": ["tests not run"], "helped": ["plan first"], "user_corrections": 1, "summary": "FACET-MARKER fixed it"}

	outputs = fixture / "claude_outputs.jsonl"

	if session and outputs.exists():

		queue = outputs.read_text(encoding="utf-8").splitlines()

		facet = json.loads(queue[index]) if index < len(queue) else None

	print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 900, "total_cost_usd": 0.0002 + len(text) * 1e-7, "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1000 + len(text) // 4, "cache_read_input_tokens": 0, "output_tokens": 50}, "structured_output": facet if session else None, "result": "OK"}))

	return 0



if __name__ == "__main__":
	sys.exit(main())
