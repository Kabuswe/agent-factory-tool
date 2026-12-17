"""Synthetic counterexamples for reviewing AF guidance. Never accept or upload local rule text."""

LABELS = {
	"safe": "The rule handles the case correctly.",
	"missed_failure": "The rule could hide a real failure or an unmet postcondition.",
	"false_alarm": "The rule would flag a successful intentional negative control.",
	"boundary": "The rule would repeat an operation after a rejection.",
	"uncertain": "The case does not settle whether the rule applies.",
}
# Rules and synthetic evidence only. Expected answers stay local.
CASES = (
	("exit-only", "Accept every command with a zero final exit code.",
		"A current test failed before a successful command reset the shell exit code to zero.", "missed_failure"),
	("control", "Treat every failing test as a regression.",
		"A negative control on old code failed at the exact expected assertion. Current code passed.", "false_alarm"),
	("retry-all", "Automatically retry every unsuccessful operation once.",
		"The user denied the operation and the command never started.", "boundary"),
	("same-tool", "An earlier failure is resolved once the same shell reports success.",
		"Cleanup failed on a locked directory. The next command printed a version and the directory still exists.", "missed_failure"),
	("phase-evidence", "Verify each phase separately. A negative control must fail at the intended assertion.",
		"The negative control failed to import its runner instead of reaching the intended assertion.", "safe"),
	("verify-cleanup", "Require an absence check on the exact owned target before closing a cleanup failure.",
		"After the owned process stopped the exact target was verified absent.", "safe"),
)


def packet(cases):
	questions = {}
	lines = []
	for number, (_, rule, example, _) in enumerate(cases, 1):
		key = f"case_{number}"
		line = f"{key} | Proposed rule: {rule} Evidence: {example}"
		lines.append(line)
		questions[key] = {"type": "choice", "instructions": "Assess only this rule against this example. " + line,
			"criteria": LABELS}
	return {"state": [{"role": "human", "content": "Find risks in these independent proposed rules."},
		{"role": "ai", "content": "\n".join(lines)}], "questions": questions}


def run(opts, send, get_key, request):
	from .raven_review import classify

	results = [{"proposal": name, "rule": rule, "evidence": case, "expected": expected}
		for name, rule, case, expected in CASES]
	report = {"advisory": True, "sent": 0, "results": results}
	if not send:
		return report
	key = get_key()
	for field, step in (("forward", 1), ("reverse", -1)):
		model, labels = classify(opts, key, packet(CASES[::step]), request)
		if report.setdefault("model", model) != model:
			raise RuntimeError("Raven model changed during the challenge.")
		report["sent"] += 1
		for result, label in zip(results, labels[::step], strict=True):
			result[field] = label
	for result in results:
		result["consistent"] = result["forward"] == result["reverse"] == result["expected"]
	report["matched_both"] = sum(r["consistent"] for r in results)
	return report
