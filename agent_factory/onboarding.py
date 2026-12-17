"""Optional terminal UI. The Python setup code remains the only preferences writer."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import adapters, models, paths, trace_store


def collect(settings, args):
	if not (sys.stdin.isatty() and sys.stdout.isatty()):
		raise RuntimeError("Ink requires a terminal. Omit --ink for unattended setup.")
	root = paths.repo_root()
	data = Path(args.data).expanduser().resolve() if args.data else paths.data_root()
	if os.environ.get("AF_DATA") and data != paths.data_root():
		raise RuntimeError("AF_DATA points to another folder. Match --data to AF_DATA or unset AF_DATA first.")
	if data == root or data.is_relative_to(root) or paths.home().is_relative_to(data):
		raise RuntimeError("Use --data with a private folder outside the tool checkout and AF_HOME.")
	node = shutil.which("node")
	ui = root / "onboarding"
	if not node or not (ui / "node_modules/ink/package.json").is_file():
		raise RuntimeError("Ink needs Node 22+ and npm ci --prefix onboarding. Or rerun without --ink.")

	installed = models.installed(settings)
	if "models" not in settings and installed and not any(models.defaults(settings)[key] for key in installed):
		# A new multi-provider CLI needs an explicit ID from the model screen.
		choice = dict(primary=installed[0], model="", fallback="none", fallback_model="")
	else:
		choice = models.choose(settings, {})
	initial = {
		"providers": list(models.PROVIDERS), "installed": installed,
		"catalog": adapters.catalog(settings, installed), "maxRoutes": models.MAX_ROUTES,
		"defaults": models.defaults(settings), "choice": choice,
		"limit": settings["skill_traces"]["max_raw_mib"], "max": trace_store.MAX_RAW_MIB,
		"ceiling": settings["triage"]["max_raw_bytes"] // trace_store.MIB,
		"data": str(data), "schedule": bool(args.install_schedule and paths.platform() == "windows"),
	}
	with tempfile.TemporaryDirectory(prefix="af-onboarding-") as folder:
		result = Path(folder) / "selection.json"
		try:
			source = Path(folder) / "choices.json"
			source.write_text(json.dumps(initial), encoding="utf8")
			run = subprocess.run([node, str(ui / "index.js"), str(source), str(result)])
		except KeyboardInterrupt:
			raise RuntimeError("Setup cancelled. Preferences unchanged.") from None
		if run.returncode == 130 or (not run.returncode and not result.exists()):
			raise RuntimeError("Setup cancelled. Preferences unchanged.")
		if run.returncode or not result.is_file() or result.stat().st_size > 4096:
			raise RuntimeError("Ink could not finish. Check Node 22+ and npm ci --prefix onboarding or omit --ink.")
		try:
			response = json.loads(result.read_text(encoding="utf-8"))
			if isinstance(response, dict) and set(response) == {"routes", "limit"} and isinstance(response["routes"], list):
				return models.ordered(response["routes"]), trace_store.validate_limit(response["limit"])
			if not isinstance(response, dict) or set(response) != {*models.FIELDS, "limit"}:
				raise ValueError
			limit = trace_store.validate_limit(response.pop("limit"))
			if not all(isinstance(v, str) for v in response.values()):
				raise ValueError
			models.validate(response)
		except (ValueError, TypeError):
			raise RuntimeError("Invalid onboarding response. Preferences unchanged.") from None
	return response, limit
