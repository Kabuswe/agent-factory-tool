#!/usr/bin/env python3
"""Run locally to patch only OpenRouter preferences and verify Raven access."""

import os
import sys

from agent_factory import config, raven


def main():
	if os.name == "nt" and "--terminal" not in sys.argv[1:]:
		try:
			from agent_factory import raven_ui
		except ImportError:
			print("Tk is unavailable. Switching to terminal setup.")
		else:
			return raven_ui.run(config.load())
	return raven.main(["configure"])


if __name__ == "__main__":
	raise SystemExit(main())
