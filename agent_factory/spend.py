"""Monthly API-rate-equivalent spend across triage and extract calls."""

import json
from decimal import Decimal

from . import gitsync, paths



class CapReached(RuntimeError):
	pass



def month_usd(directory, month=None, *, include_ingest=True) -> float:

	month = month or paths.now()[:7]
	total = Decimal(0)
	journals = [directory / "triage-calls.jsonl", directory / "extract-calls.jsonl"]

	if include_ingest:
		journals.append(gitsync.worktree_state("ingest") / "extract-calls.jsonl")

	for path in dict.fromkeys(journals):
		try:
			with path.open("rb") as stream:
				for line in stream:
					# The writer may still be appending the last record.
					if not line.endswith(b"\n") or not line.strip():
						continue

					row = json.loads(line, parse_float=Decimal)

					if (row.get("ts") or "")[:7] == month:
						total += row.get("cost_usd") or 0
		except FileNotFoundError:
			continue

	return float(total)



def check_cap(config, directory) -> None:

	cap = config["extract"]["monthly_cap_usd"]

	# No cap by default: the Claude and Codex plan limits already stop a run cleanly.
	if not cap:
		return

	if month_usd(directory) >= cap:
		raise CapReached("monthly extract spend cap reached")
