"""Content-free verification evidence shared by capture and the optional command wrapper."""

import argparse
import json
import os
import re
import subprocess
import sys

SHELL = {"Bash", "PowerShell", "shell", "shell_command", "exec_command"}
CONFLICT = {"resource_busy", "failed_checks", "subcommand_failed", "mixed_checks", "unmet_postcondition", "unexpected_control"}
FAIL_COUNT = re.compile(r"(?im)^[ \t]*(?:(?:Tests[ \t]+)?[1-9]\d* failed\b|FAIL[ \t]+R\d+\s+|# fail [1-9]\d*\b|FAILED \((?:failures|errors)=[1-9])")
PASSED = re.compile(r"(?im)^[ \t]*(?:(?:Tests[ \t]+)?[1-9]\d* (?:checks )?passed\b|# pass [1-9]\d*\b)")
PHASES = ("current", "baseline", "negative")
MARKER = re.compile(r"^AF_VERIFY_V1 (current|baseline|negative) (-?\d{1,12}) (passed|failed_checks|expected_failure|unexpected_control|unmet_postcondition) (unchecked|met|unmet)$")
SIGNALS = CONFLICT | {"checks_passed", "command_not_started", "read_required", "user_declined",
	"launch_rejected", "script_failed", "expected_failure", "write_confirmed", "server_started"}


def output_text(body):
	if isinstance(body, str):
		return body
	if isinstance(body, list):
		return "\n".join(b["text"] for b in body if isinstance(b, dict) and isinstance(b.get("text"), str))
	return ""


def signal(name, status, text):
	if status == "failed":
		if "user declined to trust" in text.lower() or "user denied permission" in text.lower():
			return "user_declined"
		if "too long to hand to the shell" in text:
			return "command_not_started"
		if "File has not been read yet" in text:
			return "read_required"
	if name in SHELL:
		if FAIL_COUNT.search(text):
			if re.search(r"(?im)^[ \t]*Tests\s+[1-9]\d* passed\b|^[ \t]*PASS\s+R\d+\s+", text):
				return "mixed_checks"
			return "failed_checks"
		if re.search(r"(?im)^rm: cannot remove .*: Device or resource busy", text):
			return "resource_busy"
		if re.search(r"(?im)^failed to run git: exit status [1-9]", text):
			return "subcommand_failed"
		if status == "succeeded" and PASSED.search(text):
			return "checks_passed"
	if status == "returned" and name == "Write" and "has been updated successfully" in text:
		return "write_confirmed"
	if status == "returned" and name.endswith("__preview_start"):
		try:
			info, _ = json.JSONDecoder().raw_decode(text.lstrip())
			if isinstance(info, dict) and info.get("serverId") and info.get("port"):
				return "server_started"
		except (ValueError, RecursionError):
			pass
	return status


def evidence(provider, name, status, body):
	"""Use native statuses and narrow envelopes. Never persist command text or error messages."""
	text = output_text(body)
	meta = {}
	if provider == "codex":
		if name in ("exec", "wait") and re.match(r"^Script failed(?:\r?\n|$)", text):
			if re.search(r'(?m)^Script error:(?: |\r?\n)exec_command failed: CreateProcess \{ message: "Rejected\(', text[:512]):
				return "rejected", {"signal": "launch_rejected"}
			return "failed", {"signal": "script_failed"}
		nested = name in ("exec", "wait")
		if nested:
			header = re.match(r"^Script completed\r?\nWall time \d+(?:\.\d+)? seconds\r?\nOutput:\r?\n", text)
			if not header:
				return status, {}
			text = text[header.end():]
		elif name not in SHELL:
			return status, {}
		try:
			envelope = json.loads(text)
		except (ValueError, RecursionError):
			envelope = None
		if nested:
			if (not isinstance(envelope, dict) or not isinstance(envelope.get("chunk_id"), str)
				or type(envelope.get("wall_time_seconds")) not in (int, float)
				or type(envelope.get("exit_code")) is not int or not isinstance(envelope.get("output"), str)):
				return status, {}
			name = "exec_command"
		if isinstance(envelope, dict) and isinstance(envelope.get("output"), str):
			info = envelope if nested else envelope.get("metadata", envelope)
			code = info.get("exit_code") if isinstance(info, dict) else None
			if type(code) is int:
				status = "failed" if code else "succeeded"
				meta["exit_code"] = code
				if nested:
					meta["script_status"] = "completed"
				text = envelope["output"]
	if name in SHELL:
		last = text.rstrip().rsplit("\n", 1)[-1]
		marker = MARKER.fullmatch(last)
		if marker:
			phase, code, tag, post = marker.groups()
			if (tag == "expected_failure" and (phase != "negative" or int(code) <= 0)
				or tag == "passed" and (phase == "negative" or int(code) != 0)
				or post == "unmet" and tag != "unmet_postcondition"):
				return status, meta
			meta.update(phase=phase, exit_code=int(code), postcondition=post,
				signal="checks_passed" if tag == "passed" else tag)
			return status, meta
	tag = signal(name, status, text)
	if tag in SIGNALS:
		meta["signal"] = tag
	return ("rejected" if tag == "user_declined" else status), meta


def main(argv):
	parser = argparse.ArgumentParser(prog="af.py verify", description="Run one verification phase and emit a content-free result.")
	parser.add_argument("--phase", choices=PHASES, required=True)
	parser.add_argument("--expect-failure", help="literal failing assertion required for a negative control")
	post = parser.add_mutually_exclusive_group()
	post.add_argument("--exists")
	post.add_argument("--absent")
	parser.add_argument("command", nargs=argparse.REMAINDER)
	args = parser.parse_args(argv)
	if not args.command or args.command[0] != "--" or len(args.command) < 2:
		parser.error("supply an executable and arguments after --")
	if (args.phase == "negative") != bool((args.expect_failure or "").strip()):
		parser.error("only negative controls require --expect-failure")
	try:
		process = subprocess.Popen(args.command[1:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
	except OSError:
		print("Could not start the verification command.", file=sys.stderr)
		return 2
	found = conflict = False
	with process, process.stdout:
		for raw in process.stdout:
			line = raw.decode("utf-8", errors="replace")
			print(line, end="", flush=True)
			conflict |= signal("Bash", "succeeded", line) in CONFLICT
			found |= bool(args.expect_failure and args.expect_failure in line)
	code = process.returncode
	if args.phase == "negative":
		tag = "expected_failure" if code > 0 and found else "unexpected_control"
	else:
		tag = "failed_checks" if code or conflict else "passed"
	postcondition = "unchecked"
	if args.exists is not None or args.absent is not None:
		target = args.exists if args.exists is not None else args.absent
		try:
			os.lstat(target)
			met = args.exists is not None
		except FileNotFoundError:
			met = bool(target) and args.absent is not None
		except OSError:
			met = False
		postcondition = "met" if met else "unmet"
		if not met:
			tag = "unmet_postcondition"
	print(f"\nAF_VERIFY_V1 {args.phase} {code} {tag} {postcondition}")
	return 0 if tag in ("passed", "expected_failure") else 1
