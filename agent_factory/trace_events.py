"""Content-free observations from native records in retained Claudex exports."""

import hashlib
import re
from collections import defaultdict

from . import verification

IMPORTS = ("opencode", "grok", "hermes")
PROVIDERS = {**{k: k for k in IMPORTS}, "claude": "claude", "codex": "codex", "copilot": "copilot", "copilot-vscode": "copilot", "gemini": "gemini"}
KINDS = {"skill", "tool", "plugin_tool"}
EVENTS = {"selected", "read_requested", "invoked", "returned", "succeeded", "failed", "rejected", "loaded"}
FEEDBACK = {
	"this works.": "accepted", "this works, thanks.": "accepted",
	"this doesn't work.": "rejected", "this does not work.": "rejected",
	"that's incorrect.": "correction", "that is incorrect.": "correction",
}
MAX_RECORDS = 50_000
MAX_EVENTS = 1000
ATTRIBUTION_VERSION = 1
COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
MCP_NAME = re.compile(r"mcp__[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+")
SKILL_PATH = re.compile(
	r"(?:^|/)(?:\.(?:claude|codex|agents|grok|hermes)|\.config/opencode|\.opencode)/skills/([A-Za-z0-9][A-Za-z0-9_-]{0,95})/SKILL\.md$", re.I,
)



def obj(value):
	return value if isinstance(value, dict) else {}



def native_id(value):
	return value if isinstance(value, str) and 0 < len(value) <= 256 else None



def opaque(kind, value):
	return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()



def component(name, kind=None):
	if not isinstance(name, str) or not COMPONENT.fullmatch(name):
		return None

	kind = kind or ("plugin_tool" if MCP_NAME.fullmatch(name) else "tool")
	return kind, opaque(kind, name)



def skill_read(path):
	if isinstance(path, str) and len(path) <= 1024:
		match = SKILL_PATH.search(path.replace("\\", "/"))

		if match:
			return component(match[1], "skill")

	return None



def outcome(flag, *, error=False):
	if type(flag) is bool:
		return "failed" if flag == error else "succeeded"

	return "returned"



class Scan:
	def __init__(self):
		self.events = []
		self.calls = {}
		self.names = {}
		self.conflicts = set()
		self.results = {}
		self.outputs = {}
		self.replies = []
		self.records = 0
		self.truncated = False
		self.partial = False
		self.native = False
		self.text = False



	def items(self, value):
		if not isinstance(value, list):
			self.partial |= value is not None
			return

		for index, item in enumerate(value):
			self.records += 1

			if self.records > MAX_RECORDS:
				self.truncated = True
				break

			if isinstance(item, dict):
				yield index, item
			else:
				self.partial = True



	def emit(self, ref, identity, event, **links):
		if len(self.events) >= MAX_EVENTS:
			self.truncated = True
			return

		kind, component_id = identity
		self.events.append({
			"ref": ref, "component_kind": kind, "component_id": component_id,
			"event": event, "certainty": "observed", "version": None, **links,
		})
		return self.events[-1]



	def call(self, call_id, ref, identity, event="invoked"):
		if identity is None:
			self.partial = True
			return

		if call_id in self.calls:
			previous = self.calls[call_id]

			if (previous["component_kind"], previous["component_id"]) != identity:
				self.conflicts.add(call_id)
				self.partial = True
			elif previous["event"] == "selected" and event == "invoked":
				previous.update(ref=ref, event=event)

			return

		observation = self.emit(ref, identity, event)

		if observation is not None and call_id is not None:
			self.calls[call_id] = observation



	def result(self, call_id, ref, event, provider=None, output=None):
		if call_id is None:
			self.partial = True
			return

		event, details = verification.evidence(provider, self.names.get(call_id, ""), event, output)
		previous = self.results.get(call_id)

		if previous is None:
			self.results[call_id] = (ref, event, details)
		elif previous[1:] != (event, details):
			self.results[call_id] = (previous[0], "returned", {})
			self.partial = True



	def finish(self, provider):
		for call_id, (ref, result, details) in self.results.items():
			call = self.calls.get(call_id)

			if call is None or call_id in self.conflicts:
				self.partial = True
				continue

			identity = call["component_kind"], call["component_id"]
			event = "loaded" if result == "succeeded" and call["event"] == "read_requested" else result
			self.emit(ref, identity, event, call_ref=call["ref"], **details)

		self.events.sort(key=lambda event: tuple(event["ref"].get(k, 0) for k in ("part", "index", "request", "item")))

		replies = defaultdict(dict)

		for reply_id, parent_id, ref, feedback in self.replies:
			if parent_id in self.outputs:
				replies[parent_id].setdefault(reply_id, (ref, feedback))

		episodes = []

		for parent_id, evidence in replies.items():
			feedback = {label for _, label in evidence.values()}
			episodes.append({
				"output_ref": self.outputs[parent_id],
				"feedback_refs": [ref for ref, _ in evidence.values()],
				"feedback": feedback.pop() if len(feedback) == 1 else "mixed",
				"verification": "unknown", "certainty": "inferred",
			})

		coverage = (
			"unsupported" if provider not in PROVIDERS else
			"partial" if self.truncated or self.partial else
			"structured" if self.native else
			"text_only" if self.text else "unknown"
		)
		return {
			"status": "complete", "coverage": coverage, "truncated": self.truncated,
			"events": self.events,
			"attribution": {"version": ATTRIBUTION_VERSION, "status": "inferred" if episodes else "unknown", "episodes": episodes},
		}



def claude(scan, record, ref):
	role = record.get("type")
	message = obj(record.get("message"))

	if isinstance(record.get("records"), list):
		# Nested helper transcripts can also have independent ledger entries.
		scan.partial = True

	if role not in ("assistant", "user") or message.get("role") != role:
		return

	scan.native = True
	blocks = message.get("content")
	text_refs = []
	has_tools = False

	for index, block in scan.items(blocks if isinstance(blocks, list) else None):
		block_ref = {**ref, "item": index}
		kind = block.get("type")

		if kind == "text" and isinstance(block.get("text"), str) and block["text"].strip():
			text_refs.append(block["text"])
		elif kind == "tool_use" and role == "assistant":
			has_tools = True
			name, args = block.get("name"), obj(block.get("input"))
			identity = skill_read(args.get("file_path")) if name == "Read" else None
			call_id = native_id(block.get("id"))
			if call_id and isinstance(name, str):
				scan.names[call_id] = name

			if identity:
				scan.call(call_id, block_ref, identity, "read_requested")
			else:
				skill = component(args.get("skill"), "skill") if name == "Skill" else None
				scan.call(call_id, block_ref, skill or component(name))
		elif kind == "tool_result" and role == "user":
			has_tools = True
			scan.result(native_id(block.get("tool_use_id")), block_ref, outcome(block.get("is_error"), error=True), "claude", block.get("content"))

	if isinstance(blocks, str):
		text_refs = [blocks] if blocks.strip() else []

	message_id = native_id(record.get("uuid"))

	if not message_id or has_tools or not text_refs:
		return

	if role == "assistant":
		scan.outputs.setdefault(message_id, ref)
	elif len(text_refs) == 1 and len(text_refs[0]) <= 64 and not record.get("isMeta"):
		parent = native_id(record.get("parentUuid"))
		feedback = FEEDBACK.get(text_refs[0].strip().lower().replace("’", "'"))

		if parent and feedback:
			if len(scan.replies) < MAX_EVENTS:
				scan.replies.append((message_id, parent, ref, feedback))
			else:
				scan.truncated = True



def codex(scan, record, ref):
	if record.get("type") != "response_item" or not isinstance(record.get("payload"), dict):
		return

	scan.native = True
	payload = record["payload"]
	kind = payload.get("type")
	call_id = native_id(payload.get("call_id"))

	if kind in ("function_call", "custom_tool_call"):
		scan.call(call_id, ref, component(payload.get("name")))
		if call_id and isinstance(payload.get("name"), str):
			scan.names[call_id] = payload["name"]
	elif kind in ("function_call_output", "custom_tool_call_output"):
		scan.result(call_id, ref, "returned", "codex", payload.get("output"))



def copilot(scan, record, ref):
	data = record.get("data")

	if not isinstance(data, dict):
		return

	scan.native = True
	kind = record.get("type")
	call_id = native_id(data.get("toolCallId"))

	if kind == "tool.execution_start":
		scan.call(call_id, ref, component(data.get("toolName")))
	elif kind == "tool.execution_complete":
		scan.result(call_id, ref, outcome(data.get("success")))



def vscode(scan, record, ref):
	if "requests" not in record:
		# Retained edit state and fragments can lack a chat request snapshot.
		scan.partial = True
		return

	for request_index, request in scan.items(record["requests"]):
		scan.native = True
		request_id = native_id(request.get("requestId"))

		for index, block in scan.items(request.get("response")):
			if block.get("kind") != "toolInvocationSerialized":
				continue

			source = obj(block.get("source")).get("type")
			kind = "plugin_tool" if source == "mcp" else None
			identity = component(block.get("toolId"), kind)
			call_id = native_id(block.get("toolCallId"))
			confirmed = block.get("isConfirmed")
			reason = obj(confirmed).get("type")
			allowed = confirmed is True or type(reason) is int and 1 <= reason <= 4
			event = "invoked" if allowed and block.get("isComplete") is True else "selected"
			key = (request_id, call_id) if call_id else None
			block_ref = {**ref, "request": request_index, "item": index}

			scan.call(key, block_ref, identity, event)



def gemini(scan, record, ref):
	if record.get("type") != "PLANNER_RESPONSE":
		return

	scan.native = True
	# Antigravity's GENERIC rows have no stable link to tool calls. DONE on
	# the planner step is not proof that an individual tool succeeded.
	scan.partial = True
	for index, call in scan.items(record.get("tool_calls", [])):
		scan.call(None, {**ref, "item": index}, component(call.get("name")))



PARSERS = {**dict.fromkeys(IMPORTS, claude), "gemini": gemini, "claude": claude, "codex": codex, "copilot": copilot, "copilot-vscode": vscode}



def extract(payload, provider):
	scan = Scan()

	for part_index, part in scan.items(payload if isinstance(payload, list) else [payload]):
		scan.text |= bool(part.get("normalized_messages"))

		if provider not in PARSERS:
			break

		for index, record in scan.items(part.get("records")):
			PARSERS[provider](scan, record, {"part": part_index, "stream": "records", "index": index})

			if scan.records > MAX_RECORDS:
				break

	return scan.finish(provider)
