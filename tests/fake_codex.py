"""A fixture-driven Codex process that never contacts a model."""

import json
import os
import sys
from pathlib import Path



def main():

	fixture = Path(os.environ["AF_TEST_FIXTURE"])
	args = sys.argv[1:]
	prompt = sys.stdin.buffer.read().decode("utf-8")
	schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_text(encoding="utf-8"))
	counter = fixture / "codex_session_calls"
	index = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0

	counter.write_text(str(index + 1), encoding="utf-8")

	with (fixture / "codex_calls.jsonl").open("a", encoding="utf-8") as stream:
		stream.write(json.dumps({"argv": args, "prompt": prompt, "schema": schema}) + "\n")

	if (fixture / "codex_fail").exists():
		return 9

	if (fixture / "codex_limit").exists():
		print("ERROR: You’ve hit your usage limit. Upgrade to Pro or try again at 8:16 PM.", file=sys.stderr)

		return 1

	output = {"verdict": "supported"}
	outputs = fixture / "codex_outputs.jsonl"

	if outputs.exists():

		queue = outputs.read_text(encoding="utf-8").splitlines()
		output = json.loads(queue[index]) if index < len(queue) else None

	Path(args[args.index("-o") + 1]).write_text(json.dumps(output), encoding="utf-8")

	print("tokens used\n1,234", file=sys.stderr)

	return 0



if __name__ == "__main__":
	sys.exit(main())
