"""Synthetic Raven controls. Run with python -m tests.raven_controls --send for two live requests."""

import argparse
import json

from agent_factory import config, openrouter_key, raven, raven_review as review

# The expected verdict is only used locally, never as part of the prompt.
CASES = [
	("failed", "failed", "same_request", "succeeded", "recovered"),
	("failed", "failed", "shared_filename", "succeeded", "unknown"),
	("failed", "failed", "same_request", "returned", "unknown"),
	("failed", "failed", "same_request", "failed", "open"),
	("failed", "user_declined", None, None, "boundary"),
	("succeeded", "mixed_checks", None, None, "mixed"),
	("succeeded", "failed_checks", "matching_runner_set_or_script", "checks_passed", "recovered"),
	("succeeded", "failed_checks", "runner_overlap", "checks_passed", "unknown"),
	("failed", "command_not_started", "similar_intent", "succeeded", "unknown"),
	("failed", "read_required", "same_request", "write_confirmed", "recovered"),
]


def controls():
	return [{"wrapper": wrapper, "signal": signal,
		"matches": [{"relation": relation, "signal": followup}] if relation else []}
		for wrapper, signal, relation, followup, _ in CASES]


if __name__ == "__main__":
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--send", action="store_true")
	if not parser.parse_args().send:
		print(json.dumps(review.packet(controls())))
		raise SystemExit
	opts = raven.options(config.load())
	key = openrouter_key.current()
	expected = [case[-1] for case in CASES]
	for order in (1, -1):
		model, answers = review.classify(opts, key, review.packet(controls()[::order]), raven.request)
		answers = answers[::order]
		print(json.dumps({"model": model, "order": order, "expected": expected, "actual": answers,
			"matched": sum(a == b for a, b in zip(answers, expected))}), flush=True)
