"""A fixture-driven GitHub CLI that never contacts GitHub."""

import json
import os
import sys
from pathlib import Path



def main():

	fixture = Path(os.environ["AF_TEST_FIXTURE"])
	args = sys.argv[1:]
	log = fixture / "gh_calls.jsonl"
	call = {"argv": args, "cwd": str(Path.cwd())}

	if "--body-file" in args:
		call["body"] = Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")

	with log.open("a", encoding="utf-8") as stream:
		stream.write(json.dumps(call) + "\n")

	if (fixture / "gh_fail").exists():
		return 4

	if args[:2] == ["pr", "create"]:

		counter = fixture / "gh_counter"
		number = int(counter.read_text(encoding="utf-8")) + 1 if counter.exists() else 1

		counter.write_text(str(number), encoding="utf-8")

		print(f"https://github.example/test/fixture/pull/{number}")
	elif args[:2] == ["pr", "view"]:

		state = fixture / f"gh_state_{args[2]}.json"

		print(state.read_text(encoding="utf-8") if state.exists() else '{"state": "OPEN", "mergedAt": null}')
	elif args[:2] != ["pr", "edit"]:
		return 2

	return 0



if __name__ == "__main__":
	sys.exit(main())
