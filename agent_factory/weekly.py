"""Run the weekly extract and approval pipeline under the machine lock."""

import uuid
from functools import partial

from . import approvals, candidates, claude, count, gitsync, ingest, inventory, paths, runstate, status, tags, triage, usage



def _retag(config, root):

	state = count.load_extract_state()
	active = {tag["id"] for tag in tags.load(root)["tags"] if tag["status"] == "active"}

	# Before the first vocabulary exists, record nothing: the tags it builds are not newly approved ones.
	if not active:
		return {"skipped": "no_vocabulary"}

	known = set(state.get("known_tags", active))
	new_ids = sorted(active - known)
	result = tags.retag_other(config, root, new_ids, lock=False) if new_ids else {"skipped": "no_new_tags"}

	if not result.get("stopped") and not result.get("failed"):

		# Retagging saves its own resume records; keep newly approved IDs pending if interrupted.
		state["known_tags"] = sorted(known | active)

		count.save_extract_state(state)

	return result



def _vocabulary(config, root, no_commit):

	path = root / tags.VOCABULARY
	before = path.read_bytes()
	result = tags.build_vocabulary(config, root, lock=False)

	if not no_commit and path.read_bytes() != before:
		gitsync.git(root, "add", "--", tags.VOCABULARY)

		gitsync.git(root, "commit", "-m", "af: first tag vocabulary", "--", tags.VOCABULARY)

	return result



def _set_stage(state_path, run_id, name):

	state = runstate.read_json(state_path)

	state.update(run_id=run_id, stage=name, current=None, updated=paths.now())

	runstate.atomic_json(state_path, state)



def _step(directory, run_id, name, action, skipped=None):
	_set_stage(directory / "state.json", run_id, name)

	if skipped:
		runstate.log(directory, run_id, name, None, f"weekly skipped: {skipped}")

		return {"skipped": skipped}

	runstate.log(directory, run_id, name, None, "weekly started")

	try:
		result = action()
	except Exception as exc:
		runstate.log(directory, run_id, name, None, type(exc).__name__)

		raise

	runstate.log(directory, run_id, name, None, "weekly complete")

	return result



def _finish(root, directory, run_id, succeeded):

	state_path = directory / "state.json"
	state = runstate.read_json(state_path)
	previous = state.get("last_success", {})

	if succeeded:
		state.pop("weekly_error", None)
		state["last_success"] = {**previous, "weekly": paths.now()}
	else:
		state["weekly_error"] = "weekly incomplete; check the run log and resume"
	runstate.atomic_json(state_path, state)

	try:
		return _step(directory, run_id, "status", partial(status.generate, root))
	except Exception:
		if succeeded:
			runstate.atomic_json(state_path, {**runstate.read_json(state_path), "last_success": previous, "weekly_error": "weekly status failed"})

		raise



def run(config, root, *, no_commit=False, limit=None) -> dict:

	config = claude.routed(config)
	machine = paths.machine_id()
	directory = paths.machine_dir(root, machine)
	run_id = uuid.uuid4().hex
	sync = partial(gitsync.sync, root, machine, "weekly", 0, config, run_id)
	git_skip = "no_commit" if no_commit else None
	result = {}
	stopped = None
	steps = (
		("settle", partial(approvals.settle, config, root), git_skip),
		("pull", sync, git_skip),
		("retag", partial(_retag, config, root), None),
		("inventory", partial(inventory.refresh, config, root, lock=False), None),
		("triage", partial(triage.baseline, config, root, no_commit=True, everything=True, lock=False), "limit" if limit is not None else None),
		("vocabulary", partial(_vocabulary, config, root, no_commit), None),
		("assign", partial(tags.assign, config, root, lock=False, limit=limit), None),
		("propose", partial(tags.propose, config, root, lock=False), None),
		("count", partial(count.tally, config, root, lock=False), None),
		("usage", partial(usage.weekly, config, root), None),
		("extract", partial(candidates.extract, config, root, lock=False), None),
		("publish", sync, git_skip),
		("ingest", partial(ingest.run, config, root), git_skip),
		("approvals", partial(approvals.open_or_update, config, root), git_skip),
	)
	model_steps = {"inventory", "triage", "vocabulary", "assign", "propose", "extract"}

	with runstate.Lock(directory, run_id):
		try:
			for name, action, skipped in steps:

				outcome = _step(directory, run_id, name, action, skipped or (stopped if name in model_steps else None))

				result[name] = outcome

				if isinstance(outcome, dict) and outcome.get("stopped") in ("limit", "cap"):
					stopped = outcome["stopped"]
		except Exception:
			try:
				_finish(root, directory, run_id, False)
			except Exception:
				# The status failure was logged by its step. Preserve the original error.
				pass

			raise

		state = runstate.read_json(directory / "state.json")
		failed = [name for name, outcome in result.items() if isinstance(outcome, dict) and outcome.get("failed")]
		succeeded = not failed and not stopped and all(result[name] is not False for name in ("pull", "publish")) and result["ingest"].get("pushed") is not False and not state.get("approval_error")

		if not succeeded:
			result["incomplete"] = failed or [stopped or "publication"]
			runstate.log(directory, run_id, "weekly", None, "incomplete: " + ", ".join(result["incomplete"]))

		result["status"] = _finish(root, directory, run_id, succeeded)

	return result
