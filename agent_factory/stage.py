"""Run extract work one item at a time with shared state and resume tracking."""

import json
import time
import uuid
from contextlib import nullcontext

from . import claude, codex, paths, runstate, spend
from .triage import ABORT_AFTER

CALL_FIELDS = {"model": None, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "duration_ms": 0, "outcome": "ok"}



def _append_call(journal, row, metrics):
	row.update({field: metrics.get(field, default) for field, default in CALL_FIELDS.items()})

	if "codex_tokens" in metrics:
		row["codex_tokens"] = metrics["codex_tokens"]

	runstate.append(journal, row)



def run_items(config, root, name, items, work, key, *, lock=True, resume=True, state_directory=None) -> dict:
	"""Run work for each item with a JSON-compatible resume key and journal its call metrics.

	Pass lock=False when the caller already holds the machine lock.
	Pass resume=False when local output files determine which items are pending.
	Use state_directory to keep stage writes outside the user checkout.
	"""

	directory = paths.machine_dir(root)
	state_directory = directory if state_directory is None else state_directory
	journal = state_directory / "extract-calls.jsonl"
	state_path = state_directory / "state.json"
	run_id = uuid.uuid4().hex
	result = {"done": 0, "failed": 0, "skipped": 0, "stopped": None}

	with runstate.Lock(directory, run_id) if lock else nullcontext():

		completed = {json.dumps(row["item"], sort_keys=True) for row in runstate.ledger(journal) if row.get("stage") == name and row.get("outcome") == "ok"} if resume else set()
		state = runstate.read_json(state_path)
		consecutive = 0

		state.update(run_id=run_id, stage=name, current=None, updated=paths.now())

		runstate.atomic_json(state_path, state)

		try:
			for item in items:

				item_key = None

				try:
					spend.check_cap(config, directory)

					item_key = key(item)
					resume_key = json.dumps(item_key, sort_keys=True)

					if resume_key in completed:
						result["skipped"] += 1

						continue

					state.update(current=item_key, updated=paths.now())

					runstate.atomic_json(state_path, state)

					row = {"ts": paths.now(), "run_id": run_id, "stage": name, "item": item_key}
					started = time.monotonic()

					try:
						metrics = work(item)
					except (claude.CallFailed, codex.CallFailed) as exc:

						metrics = {**getattr(exc, "metrics", {}), "outcome": "failed:CallFailed", "duration_ms": int((time.monotonic() - started) * 1000)}

						consecutive += 1

						result["failed"] += 1
					else:
						consecutive = 0

						result["done"] += 1
				except spend.CapReached:
					result["stopped"] = "cap"

					runstate.log(state_directory, run_id, name, item_key, "stopped: monthly spend cap reached")

					break
				except claude.LimitReached as exc:
					result["stopped"] = "limit"

					if getattr(exc, "metrics", None):
						_append_call(journal, row, {**exc.metrics, "outcome": "stopped:limit"})

					runstate.log(state_directory, run_id, name, item_key, f"stopped: plan usage limit, resets_at={exc.resets_at}")

					break

				_append_call(journal, row, metrics)

				runstate.log(state_directory, run_id, name, item_key, row["outcome"], row["duration_ms"])

				if row["outcome"] == "ok":
					completed.add(resume_key)

				if consecutive >= ABORT_AFTER:
					raise RuntimeError(f"{name} stopped after {ABORT_AFTER} consecutive failed calls; rerun to resume")

			if result["stopped"] is None and not result["failed"]:
				state.setdefault("last_success", {})[name] = paths.now()
		finally:
			state.update(current=None, updated=paths.now())

			runstate.atomic_json(state_path, state)

	return result
