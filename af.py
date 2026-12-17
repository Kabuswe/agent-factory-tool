#!/usr/bin/env python3
"""Local session capture and weekly extract commands."""

import argparse
import json
import sys

from agent_factory import baseline, candidates, config, count, datarepo, doctor, export, guidance, ingest, inventory, models, paths, reconcile, release, render, runstate, schedule, setup, skill_traces, status, trace_store, triage, usage, weekly

STAGES = [export.capture, status.generate]



def main(argv=None):

	argv = sys.argv[1:] if argv is None else argv
	if argv[:1] == ["import-trace"]:
		from agent_factory import trace_import

		return trace_import.main(argv[1:], paths.data_root)
	if argv[:1] == ["verify"]:
		from agent_factory import verification

		return verification.main(argv[1:])
	if argv[:1] == ["raven"]:
		from agent_factory import raven

		return raven.main(argv[1:])

	parser = argparse.ArgumentParser(description="Local session capture with content-free git metadata", epilog="Session import: python af.py import-trace --help. Verification: python af.py verify --help. Optional evaluation: python af.py raven --help")

	parser.add_argument("command", choices=("init", "models", "doctor", "export", "status", "run", "triage", "inventory", "extract", "ingest", "weekly", "lint", "render", "sync", "skill-traces", "usage"))

	parser.add_argument("--json", action="store_true")

	parser.add_argument("--no-commit", action="store_true")

	parser.add_argument("--install-schedule", action="store_true")

	parser.add_argument("--ink", action="store_true", help="init: open the optional interactive terminal setup")
	parser.add_argument("--data", metavar="FOLDER", help="init: create or adopt the private data repo at FOLDER and remember it")

	parser.add_argument("--limit", type=int, metavar="N", help="weekly: tag up to N pending facets and skip triage catch-up")

	# Triage spends plan usage and is kept out of the daily run.
	parser.add_argument("--sample", type=int, metavar="N", help="triage or skill-traces: select a stratified sample of N sessions")

	parser.add_argument("--scan-limit", type=int, metavar="N", help="skill-traces: attempt up to N uncached snapshots")

	parser.add_argument("--all", action="store_true", help="triage: every usable session that has no facet yet")

	parser.add_argument("--report", action="store_true", help="triage: regenerate baseline report; skill-traces: read coverage and backlog")

	parser.add_argument("--estimate", action="store_true", help="triage: estimate the full backlog without model calls")

	# Render previews by default; writing into agent files is always an explicit step.
	parser.add_argument("--apply", action="store_true", help="render/sync: write approved guidance into agent files, with a backup")

	parser.add_argument("--local", action="store_true", help="sync: reconcile from the local checkout instead of fetching the remote")

	parser.add_argument("--repair-drift", action="store_true", help="sync: repair local drift in managed blocks and af- skills")

	parser.add_argument("--rollback", action="store_true", help="sync: restore the previous validated release and pin it locally")

	parser.add_argument("--resume", action="store_true", help="sync: clear a local rollback pin")

	parser.add_argument("--trace-max-mib", type=int, metavar="N", help=f"1-{trace_store.MAX_RAW_MIB} MiB per local trace file. init saves it, skill-traces overrides it for one run.")
	models.arguments(parser)
	args = parser.parse_args(argv)
	if args.ink and (args.command != "init" or args.json or models.changes(args) or args.trace_max_mib is not None):
		parser.error("--ink requires interactive init without --json, model flags or --trace-max-mib")
	if args.trace_max_mib is not None and args.command not in ("init", "skill-traces"):
		parser.error("--trace-max-mib requires init or skill-traces")
	if args.model_action and args.command != "models":
		parser.error("model actions require the models command")
	if models.changes(args) and not (args.command == "init" or (args.command == "models" and args.model_action in ("set", "configure"))):
		parser.error("model preferences require init, models set or models configure")
	if args.model_action == "configure" and args.json:
		parser.error("use models set --json for non-interactive configuration")

	if args.data is not None and args.command != "init":
		parser.error("--data is only available for init")

	if args.limit is not None:
		if args.command != "weekly":
			parser.error("--limit is only available for weekly")

		if args.limit < 0:
			parser.error("--limit must be non-negative")

	if args.scan_limit is not None and args.command != "skill-traces":
		parser.error("--scan-limit is only available for skill-traces")

	if args.command == "skill-traces":
		if args.all or args.estimate or args.apply or args.install_schedule or args.local or args.repair_drift or args.rollback or args.resume:
			parser.error("skill-traces accepts --report, --sample, or --scan-limit")

		selected = (args.report, args.sample is not None, args.scan_limit is not None)

		if sum(selected) > 1:
			parser.error("choose only one of --report, --sample, and --scan-limit")

		if args.sample is not None and not 0 <= args.sample <= skill_traces.MAX_SAMPLE:
			parser.error(f"--sample must be between 0 and {skill_traces.MAX_SAMPLE}")

		if args.scan_limit is not None and args.scan_limit < 0:
			parser.error("--scan-limit must be non-negative")

	try:

		settings = config.load()
		if args.command == "models":
			return models.manage(settings, args)
		if args.command == "init":
			choice, trace_mib = setup.preferences(settings, args)
		elif args.command == "skill-traces" and args.trace_max_mib is not None:
			settings = {**settings, "skill_traces": {**settings["skill_traces"], "max_raw_mib": trace_store.validate_limit(args.trace_max_mib)}}
		elif args.command in ("doctor", "weekly", "triage", "inventory", "extract", "ingest"):
			settings = models.for_run(settings)

		created = datarepo.create(args.data) if args.data else None
		root = paths.data_root()

		if not datarepo.ready(root):
			print(json.dumps({"error": datarepo.SETUP_HINT}) if args.json else datarepo.SETUP_HINT, file=sys.stderr)

			return 2

		if not root.is_dir():
			message = f"Data folder not found: {root}. Run: {paths.af('init --data <folder>')}"

			print(json.dumps({"error": message}) if args.json else message, file=sys.stderr)

			return 2

		if args.command in ("run", "weekly") and settings["schedule"].get("paused"):
			result = {"paused": True, "reason": "schedule.paused is set in the local config"}

			print(json.dumps(result) if args.json else "paused: schedule.paused is set in the local config; nothing ran")

			return 0

		if args.command in ("init", "doctor"):
			if args.command == "init":
				machine = paths.initialize(root)
				first_run = {**setup.ensure_salt(root, machine), **setup.ensure_claudex_config(settings)}
				# Reload the salt and keep the provider the user just selected.
				settings = {**config.load(), "models": choice, "skill_traces": {**settings["skill_traces"], "max_raw_mib": trace_mib}}

				if args.install_schedule:
					# Only Windows tasks can be installed; cron is the user's own file, so print its lines instead of failing.
					if paths.platform() == "windows":
						schedule.install(settings, paths.repo_root())
					else:
						first_run["schedule"] = "Add the two crontab lines above with: crontab -e"

			checks = doctor.check(settings, root)
			result = checks
			text = doctor.human(checks)

			if args.command == "init":

				trace_bytes = trace_store.raw_limit(settings)
				text = models.describe(choice) + f"\nLocal trace limit {trace_bytes / trace_store.MIB:g} MiB per file (configured {trace_mib} MiB).\n" + text
				if "openrouter" not in settings:
					text += "\nOptional Raven evaluation setup: python setup_raven.py"
				command = schedule.preview(settings, paths.repo_root())
				result = {"checks": checks, "schedule_command": command, "data": created, "setup": first_run, "models": choice, "trace_max_mib": trace_mib, "raw_limit_bytes": trace_bytes}

				if paths.platform() != "windows":
					text += "\nCrontab lines:\n" + command
				elif not args.install_schedule:
					# The full Register-ScheduledTask command is long; --json still carries it.
					first_run["schedule"] = "Create the daily and weekly tasks: " + paths.af("init --install-schedule")

				data_steps = ((created or {}).get("next") or "").split(" Then: ")
				steps = [note for note in (*data_steps, first_run.get("detail"), first_run.get("schedule")) if note]

				if steps:
					text += "\n\nNext:\n" + "\n".join(f"- {step}" for step in steps)

			print(json.dumps(result) if args.json else text)

			return int(any(check["status"] == "fail" for check in checks))

		if args.command == "triage":

			if args.all:
				result = triage.baseline(settings, root, no_commit=args.no_commit, everything=True)
			elif args.sample:
				result = triage.baseline(settings, root, args.sample, args.no_commit)
			elif args.report:
				result = baseline.report(settings, root)
			elif args.estimate:
				result = baseline.estimate(settings, root)
			else:
				print("usage: af.py triage (--sample N | --all | --report | --estimate) [--no-commit] [--json]", file=sys.stderr)

				return 2
		elif args.command == "skill-traces":
			result = skill_traces.run(settings, root, report_only=args.report, sample_size=args.sample, scan_limit=args.scan_limit)
		elif args.command == "export":

			result = export.capture(settings, root, args.no_commit)
		elif args.command == "status":

			result = status.generate(root)
		elif args.command == "inventory":

			result = inventory.refresh(settings, root)
		elif args.command == "extract":
			count.tally(settings, root)

			result = candidates.extract(settings, root)
		elif args.command == "ingest":

			result = ingest.run(settings, root)
		elif args.command == "weekly":

			result = weekly.run(settings, root, no_commit=args.no_commit, limit=args.limit)
		elif args.command == "lint":

			items = {path.stem: candidates.read(path, ingest.ITEM_FIELDS) for path in sorted((root / "registry" / "items").glob("*.md"))}
			problems = guidance.lint(root / "guidance", items, settings["guidance"])

			print(json.dumps({"problems": problems}) if args.json else "\n".join(problems) or "guidance passes lint")

			return int(bool(problems))
		elif args.command == "usage":

			report = usage.report(root)

			print(json.dumps(report) if args.json else usage.markdown(report))

			return 0
		elif args.command == "render":

			result = render.render(settings, root, apply=args.apply)
		elif args.command == "sync":

			if args.rollback:
				result = reconcile.rollback(settings, root)
			elif args.resume:
				result = reconcile.resume(settings, root)
			else:
				result = reconcile.sync(settings, root, apply=True if args.apply else None, local=args.local, repair_drift=True if args.repair_drift else None)
		else:

			result = {}
			capture_error = None

			try:
				result["export"] = export.capture(settings, root, args.no_commit)
			except Exception as exc:
				capture_error = exc

			if settings.get("sync", {}).get("enabled", True):
				try:
					result["sync"] = reconcile.sync(settings, root)
				except Exception as exc:
					result["sync"] = {"status": "failed", "reason": type(exc).__name__}

			result["status"] = status.generate(root)

			if capture_error is not None:
				raise capture_error

		print(json.dumps(result) if args.json else "; ".join(f"{key}: {value}" for key, value in result.items()))

		if args.command == "weekly" and result.get("incomplete"):
			return 1
		if args.command == "run":
			capture = result["export"]
			if capture.get("synced") is False or capture.get("failed") or capture.get("quarantined") or result.get("sync", {}).get("status") in ("failed", "partial_failure"):
				return 1

		return 0
	except runstate.Locked as exc:
		print(json.dumps({"error": str(exc)}) if args.json else str(exc), file=sys.stderr)

		return 3
	except Exception as exc:

		# RuntimeError messages are composed by agent_factory and never carry transcript content.
		message = "Machine not initialized; run " + paths.af("init") if isinstance(exc, FileNotFoundError) else (f"Command failed: {exc}" if isinstance(exc, RuntimeError) else f"Command failed ({type(exc).__name__}); run {paths.af('doctor')}")

		print(json.dumps({"error": message}) if args.json else message, file=sys.stderr)

		return 1



if __name__ == "__main__":
	sys.exit(main())
