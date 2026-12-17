"""Pull-based guidance reconciliation, managed-artifact drift detection and rollback."""

import hashlib
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from . import candidates, gitsync, guidance, paths, release, render, runstate
from .ingest import ITEM_FIELDS

MANAGED_TARGETS = {agent: (md_key, skills_key) for agent, md_key, skills_key in render.TARGETS}



def _expand(value):
	return Path(os.path.expanduser(value))



def _hash_text(text: str) -> str:
	return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()



def managed_block(text: str) -> str:
	"""Return only the agent-factory marker block (normalized to LF), or empty string."""

	has_begin, has_end = render.BEGIN in text, render.END in text

	if has_begin != has_end:
		raise ValueError("malformed agent-factory markers")

	if not has_begin:
		return ""

	start = text.find(render.BEGIN)
	end = text.find(render.END, start + 1)

	if end == -1:
		raise ValueError("malformed agent-factory markers")

	return text[start:end + len(render.END)].replace("\r\n", "\n") + "\n"



def _desired_for_target(source: Path, agent: str) -> tuple[str, dict[str, str]]:

	rules = guidance.core_rules(source)
	desired_block = render.block(rules, agent)
	desired_skills = {f"{render.PREFIX}{skill['name']}": render._skill_text(source / "skills" / skill["name"] / "SKILL.md", skill["name"]) for skill in guidance.skills(source)} if agent in guidance.SKILL_AGENTS + render.PORTABLE_TARGETS else {}

	return desired_block, desired_skills



def _actual_hashes(target_md: Path, skills_dir: Path) -> tuple[str, dict[str, str]]:

	before = target_md.read_bytes().decode("utf-8") if target_md.exists() else ""
	skill_hashes = {}

	if skills_dir.is_dir():
		for path in sorted(skills_dir.glob(f"{render.PREFIX}*/SKILL.md")):
			if path.is_symlink() or path.parent.is_symlink():
				raise ValueError("symlink not allowed in managed skill directory")

			skill_hashes[path.parent.name] = _hash_text(path.read_bytes().decode("utf-8"))

	return _hash_text(managed_block(before)), skill_hashes



def _apply_target(target_md: Path, skills_dir: Path, desired_block: str, desired_skills: dict[str, str], backup_dir: Path) -> dict:

	if target_md.is_symlink():
		raise ValueError("refusing to write through symlink")

	before = target_md.read_bytes().decode("utf-8") if target_md.exists() else None
	existing_skills = {path.parent.name: path.read_bytes() for path in sorted(skills_dir.glob(f"{render.PREFIX}*/SKILL.md"))} if skills_dir.is_dir() else {}

	if before is not None:
		(backup_dir / "md").parent.mkdir(parents=True, exist_ok=True)
		(backup_dir / "md").write_bytes(before.encode("utf-8"))

	for name, data in existing_skills.items():
		saved = backup_dir / "skills" / name / "SKILL.md"
		saved.parent.mkdir(parents=True, exist_ok=True)
		saved.write_bytes(data)

	try:
		if before is not None or desired_block:
			updated = render.replace_block(before or "", desired_block)

			if updated != before:
				target_md.parent.mkdir(parents=True, exist_ok=True)
				runstate.atomic_bytes(target_md, updated.encode("utf-8"))

		for name in set(existing_skills) - set(desired_skills):
			shutil.rmtree(skills_dir / name)

		for name, text in desired_skills.items():
			dest = skills_dir / name / "SKILL.md"
			encoded = text.encode("utf-8")

			if not dest.exists() or dest.read_bytes() != encoded:
				dest.parent.mkdir(parents=True, exist_ok=True)
				runstate.atomic_bytes(dest, encoded)
	except OSError as exc:
		# Restore only this target's prior managed state; do not undo other targets.
		if before is not None:
			target_md.parent.mkdir(parents=True, exist_ok=True)
			target_md.write_bytes(before.encode("utf-8"))
		elif target_md.exists():
			target_md.unlink()

		if skills_dir.is_dir():
			for path in sorted(skills_dir.glob(f"{render.PREFIX}*/SKILL.md")):
				shutil.rmtree(path.parent)

		for name, data in existing_skills.items():
			dest = skills_dir / name / "SKILL.md"
			dest.parent.mkdir(parents=True, exist_ok=True)
			dest.write_bytes(data)

		return {"status": "failed", "error": type(exc).__name__}

	return {"status": "synced"}



def _lint_source(guidance_dir: Path, items_dir: Path, config: dict) -> list[str]:

	if not items_dir.is_dir():
		return ["missing registry items for lint"]

	items = {path.stem: candidates.read(path, ITEM_FIELDS) for path in sorted(items_dir.glob("*.md"))}

	return guidance.lint(guidance_dir, items, config["guidance"])



def _record_history(state: dict, manifest: dict):

	entry = {"version": manifest["version"], "digest": manifest["digest"], "status": manifest["status"]}
	history = [row for row in state.get("history", []) if row.get("digest") != entry["digest"]]

	history.append(entry)
	state["history"] = history[-10:]
	state["installed"] = entry



def _write_machine_sync(root: Path, summary: dict):

	try:
		directory = paths.machine_dir(root)
	except (OSError, ValueError, KeyError):
		return

	if not directory.is_dir():
		return

	path = directory / "sync.json"
	previous = runstate.read_json(path)

	# Avoid noisy rewrites on no-op reconciliations.
	if {k: v for k, v in previous.items() if k != "updated"} != {k: v for k, v in summary.items() if k != "updated"}:
		runstate.atomic_json(path, summary)



def _apply_bundle(config: dict, root: Path, source: Path, manifest: dict, items_dir: Path, *, do_apply: bool, allow_repair: bool, pinned: bool) -> dict:

	if problems := _lint_source(source, items_dir, config):
		return {"status": "blocked", "reason": f"lint failed ({len(problems)} problems)", "desired_digest": manifest["digest"], "version": manifest["version"], "targets": {}}

	state_path, receipt_path = paths.home() / "sync-state.json", paths.home() / "sync-receipt.json"
	state = runstate.read_json(state_path)
	installed = state.get("installed") or {}
	render_settings = config.get("render", {})
	requested = config.get("sync", {}).get("targets", list(guidance.SKILL_AGENTS))
	backup_root = paths.home() / "backups" / ("sync-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
	targets_report = {}
	any_applied = False

	for agent in requested:
		if agent not in MANAGED_TARGETS:
			targets_report[agent] = {"status": "manual"}
			continue

		md_key, skills_key = MANAGED_TARGETS[agent]

		if not render_settings.get(md_key) or not render_settings.get(skills_key):
			targets_report[agent] = {"status": "unsupported"}
			continue

		target_md, skills_dir = _expand(render_settings[md_key]), _expand(render_settings[skills_key])

		try:
			desired_block, desired_skills = _desired_for_target(source, agent)
			actual_hashes = _actual_hashes(target_md, skills_dir)
			desired_hashes = (_hash_text(desired_block), {k: _hash_text(v) for k, v in sorted(desired_skills.items())})
		except (OSError, ValueError) as exc:
			targets_report[agent] = {"status": "failed", "error": str(exc)}
			continue

		if actual_hashes == desired_hashes:
			targets_report[agent] = {"status": "pinned" if pinned else "synced", "digest": manifest["digest"][:12]}
		elif installed.get("digest") == manifest["digest"] and not allow_repair:
			targets_report[agent] = {"status": "drifted", "digest": manifest["digest"][:12]}
		elif not do_apply:
			targets_report[agent] = {"status": "pending", "digest": manifest["digest"][:12]}
		else:
			outcome = _apply_target(target_md, skills_dir, desired_block, desired_skills, backup_root / agent)

			if outcome["status"] == "synced":
				any_applied = True
				outcome = {"status": "pinned" if pinned else "synced", "digest": manifest["digest"][:12]}

			targets_report[agent] = outcome

	statuses = {row["status"] for row in targets_report.values()}
	overall = ("partial_failure" if statuses & {"synced", "pinned"} else "failed") if "failed" in statuses else ("drifted" if "drifted" in statuses else ("pending" if "pending" in statuses else ("pinned" if pinned else "synced")))

	if any_applied or (overall in ("synced", "pinned") and installed.get("digest") != manifest["digest"]):
		_record_history(state, manifest)
		runstate.atomic_json(state_path, state)

	receipt = {"status": overall, "version": manifest["version"], "desired_digest": manifest["digest"], "installed_digest": (state.get("installed") or {}).get("digest"), "release_status": manifest["status"], "pinned": pinned, "targets": targets_report, "updated": paths.now()}

	runstate.atomic_json(receipt_path, receipt)
	_write_machine_sync(root, {"status": overall, "version": manifest["version"], "digest": manifest["digest"][:12], "release_status": manifest["status"], "pinned": pinned, "targets": {k: v["status"] for k, v in targets_report.items()}, "updated": receipt["updated"]})

	return receipt



def sync(config: dict, root: Path, *, apply: bool | None = None, local: bool = False, repair_drift: bool | None = None) -> dict:
	"""Reconcile guidance from pinned snapshot or trusted remote release manifest."""

	directory = paths.machine_dir(root)
	run_id = uuid.uuid4().hex
	sync_settings = config.get("sync", {})
	do_apply = sync_settings.get("auto_apply", False) if apply is None else apply
	allow_repair = (sync_settings.get("repair_drift", False) or bool(apply)) if repair_drift is None else repair_drift

	with runstate.Lock(directory, run_id):
		state = runstate.read_json(paths.home() / "sync-state.json")
		pin = state.get("pin")

		if pin:
			loaded = release.load_snapshot(pin["digest"])

			if loaded is None:
				return {"status": "blocked", "reason": "pinned snapshot missing or invalid", "pinned": True, "targets": {}}

			folder, manifest = loaded

			return _apply_bundle(config, root, folder, manifest, folder / "items", do_apply=do_apply, allow_repair=allow_repair, pinned=True)

		if local:
			source_root = root
		else:
			try:
				source_root = gitsync.private_worktree(root, config, "sync")
			except (OSError, RuntimeError) as exc:
				installed = state.get("installed") or {}
				receipt = {"status": "offline", "reason": type(exc).__name__, "installed_digest": installed.get("digest"), "version": installed.get("version"), "pinned": False, "targets": {}, "updated": paths.now()}
				runstate.atomic_json(paths.home() / "sync-receipt.json", receipt)

				return receipt

		guidance_dir = source_root / "guidance"
		ok, reason, manifest = release.verify(guidance_dir)

		if not ok or manifest is None:
			installed = state.get("installed") or {}
			receipt = {"status": "blocked", "reason": reason, "installed_digest": installed.get("digest"), "version": installed.get("version"), "pinned": False, "targets": {}, "updated": paths.now()}
			runstate.atomic_json(paths.home() / "sync-receipt.json", receipt)

			return receipt

		release.snapshot(guidance_dir, manifest, source_root / "registry" / "items")

		return _apply_bundle(config, root, guidance_dir, manifest, source_root / "registry" / "items", do_apply=do_apply, allow_repair=allow_repair, pinned=False)



def rollback(config: dict, root: Path) -> dict:
	"""Restore the previous validated release snapshot and pin it across scheduled syncs."""

	directory = paths.machine_dir(root)
	run_id = uuid.uuid4().hex

	with runstate.Lock(directory, run_id):
		state_path = paths.home() / "sync-state.json"
		state = runstate.read_json(state_path)
		current = (state.get("installed") or {}).get("digest")

		for entry in reversed(state.get("history", [])):
			if not entry.get("digest") or entry["digest"] == current:
				continue

			loaded = release.load_snapshot(entry["digest"])

			if loaded is None:
				continue

			folder, manifest = loaded
			result = _apply_bundle(config, root, folder, manifest, folder / "items", do_apply=True, allow_repair=True, pinned=True)

			if result["status"] in ("pinned", "synced"):
				state = runstate.read_json(state_path)
				state["pin"] = {"version": manifest["version"], "digest": manifest["digest"], "reason": "rollback", "ts": paths.now()}
				runstate.atomic_json(state_path, state)

			return result

		return {"status": "blocked", "reason": "no valid previous release snapshot available for rollback", "targets": {}}



def resume(config: dict, root: Path) -> dict:
	"""Clear any local rollback pin so scheduled sync can adopt central releases again."""

	directory = paths.machine_dir(root)
	run_id = uuid.uuid4().hex

	with runstate.Lock(directory, run_id):
		state_path = paths.home() / "sync-state.json"
		state = runstate.read_json(state_path)
		had_pin = bool(state.pop("pin", None))
		runstate.atomic_json(state_path, state)

		return {"status": "resumed", "cleared_pin": had_pin}
