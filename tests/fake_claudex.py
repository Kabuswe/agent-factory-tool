"""A fixture-driven claudex process; never reads any real agent directory."""

import json
import os
import sys
from pathlib import Path



def main():

	fixture = Path(os.environ["AF_TEST_FIXTURE"])
	args = sys.argv[1:]

	if args[0] == "--version":
		print("claudex 0.15.1")
	elif args[0] == "index":
		print("synced")
	elif args[0] == "providers":
		print(json.dumps([{"provider": "claude", "enabled": True, "discovered_files": 3, "parse_failures": None, "root_dirs": ["/fake/root"]}]))
	elif args[0] == "sessions":
		sys.stdout.buffer.write((fixture / "sessions.json").read_bytes())
	elif args[0] == "export":
		with (fixture / "calls.jsonl").open("a", encoding="utf-8") as stream:
			stream.write(json.dumps(args) + "\n")

		if (fixture / "fail").exists():
			return 7

		sys.stdout.buffer.write((fixture / f"{args[1]}.json").read_bytes())
	else:
		return 2

	return 0



if __name__ == "__main__":
	sys.exit(main())
