"""Local, provider-neutral model preferences and the models subcommands."""

import json
import re
import shutil

from . import claude, codex
from .config import save_preferences

# CLI identity is separate from its backend. Multi-provider CLIs use backend/model.
REGISTRY = {
	"codex": ("Codex", False), "claude": ("Claude Code", False), "gemini": ("Gemini CLI", False),
	"opencode": ("OpenCode", True), "grok": ("Grok Build", False), "hermes": ("Hermes Agent", True),
}
PROVIDERS = tuple(REGISTRY)
MAX_ROUTES = 8
FIELDS = ("primary", "model", "fallback", "fallback_model")


def defaults(config):
	base = {"claude": config["triage"]["model"], "codex": config["extract"]["codex_model"], "gemini": "auto"}
	return {name: config.get("model_preferences", {}).get(name, base.get(name, "")) for name in PROVIDERS}


def command(config, name):
	if name == "claude":
		return claude.command(config)
	if name == "codex":
		return [codex.find_exe(config) or "codex", *config["extract"]["codex_command"][1:]]
	if name not in REGISTRY:
		raise RuntimeError("Unknown harness.")
	return config["extract"].get(name + "_command") or [shutil.which(name) or name]


def installed(config):
	return [name for name in PROVIDERS if shutil.which(command(config, name)[0])]


def for_run(config):
	"""Keep existing stage aliases unless this host has only other providers."""
	if "models" not in config:
		available = [name for name in installed(config) if defaults(config)[name]]
		if available and "claude" not in available:
			return {**config, "models": choose(config, {"primary": available[0]})}
	return config


def validate_pair(name, model):
	if name not in REGISTRY:
		raise RuntimeError("Unknown harness. Run models list for choices.")
	if not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/+~-]{0,127}", model):
		raise RuntimeError("Enter a valid model ID for each selected provider.")
	if REGISTRY[name][1] and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._:/+~-]*", model):
		raise RuntimeError("Use provider/model for OpenCode and Hermes.")


def parse_route(value):
	if not isinstance(value, str) or "=" not in value:
		raise RuntimeError("Each route must be harness=model.")
	name, model = value.split("=", 1)
	validate_pair(name, model)
	return name, model


def ordered(values):
	if not 1 <= len(values) <= MAX_ROUTES:
		raise RuntimeError(f"Choose 1 to {MAX_ROUTES} routes.")
	pairs = [parse_route(v) for v in values]
	if len(set(pairs)) != len(pairs):
		raise RuntimeError("A route may appear only once.")
	second = pairs[1] if len(pairs) > 1 else ("none", "")
	return dict(primary=pairs[0][0], model=pairs[0][1], fallback=second[0],
		fallback_model=second[1], extra_routes=values[2:])


def remember(choice, **sections):
	# Prefer the highest priority model when a CLI appears more than once.
	pairs = plan({"models": choice})
	preferences = {}
	for name, model in reversed(pairs):
		preferences[name] = model
		if REGISTRY[name][1]:
			backend = model.split("/", 1)[0]
			preferences[name + "_" + backend.encode().hex()] = model
	save_preferences(models=choice, model_preferences=preferences, **sections)


def validate(choice):
	for key in ("primary", "fallback"):
		if choice.get(key) not in PROVIDERS and not (key == "fallback" and choice.get(key) == "none"):
			raise RuntimeError("Choose a listed harness. Use none to disable fallback.")
	for field in ("model", "fallback_model"):
		name = choice.get(field)
		if field == "fallback_model" and choice["fallback"] == "none" and not name:
			continue
		validate_pair(choice["primary" if field == "model" else "fallback"], name)
	if choice["fallback"] == "none" and choice.get("fallback_model"):
		raise RuntimeError("A fallback model requires a fallback provider.")
	if (choice["primary"], choice["model"]) == (choice["fallback"], choice.get("fallback_model")):
		raise RuntimeError("Choose a different fallback provider or model, or disable fallback.")


def plan(config):
	choice = {"fallback": "none", **config["models"]}
	validate(choice)
	result = [(choice["primary"], choice["model"])]
	if choice["fallback"] != "none":
		result.append((choice["fallback"], choice["fallback_model"]))
	extra = choice.get("extra_routes", [])
	if not isinstance(extra, list) or (extra and len(result) == 1) or len(extra) + len(result) > MAX_ROUTES:
		raise RuntimeError("Invalid additional routes. Reconfigure with models set --route.")
	result.extend(parse_route(v) for v in extra)
	if len(set(result)) != len(result):
		raise RuntimeError("Duplicate route. Reconfigure with models set --route.")
	return result


def choose(config, changes, interactive=False):
	"""Resolve auto once, so installing another CLI cannot redirect existing sessions."""
	if "route" in changes:
		if len(changes) != 1:
			raise RuntimeError("Use --route alone to replace the ordered routes.")
		return ordered(changes["route"])
	available = installed(config)
	default = defaults(config)
	old = config.get("models", {})
	first = next((p for p in available if default[p]), available[0] if available else "codex")
	if interactive:
		print("Installed CLIs: " + (", ".join(available) or "none detected"))
		print("Choose codex, claude, gemini, opencode, grok, hermes or auto. Use provider/model for OpenCode and Hermes. Selected providers may receive session data.")
		print("An optional fallback handles failures. Live checks use a short test prompt.")

	def ask(key, label, initial):
		if changes.get(key) is not None:
			return changes[key]
		if not interactive:
			return initial
		try:
			return input(f"{label} [{initial}]: ").strip() or initial
		except EOFError:
			raise RuntimeError("Setup cancelled. Use --primary and --model for non-interactive setup.") from None

	primary = ask("primary", "Primary provider", old.get("primary", first)).lower()
	if primary == "auto":
		primary = first
	model = ask("model", "Primary model", old.get("model") if primary == old.get("primary") else default.get(primary, ""))
	previous = old.get("fallback", "none")
	if previous == primary and primary != old.get("primary"):
		previous = "none"
	fallback = ask("fallback", "Fallback provider (none to disable)", previous).lower()
	if fallback == "auto":
		fallback = next((p for p in available if p != primary and default[p]), "none")
	secondary = ""
	if fallback != "none":
		secondary = ask("fallback_model", "Fallback model", old.get("fallback_model") if fallback == old.get("fallback") else default.get(fallback, ""))
	elif changes.get("fallback_model"):
		raise RuntimeError("Select a fallback provider first.")
	choice = dict(primary=primary, model=model, fallback=fallback, fallback_model=secondary)
	if "extra_routes" in old:
		choice["extra_routes"] = old["extra_routes"] if fallback != "none" else []
	plan({"models": choice})
	return choice


def arguments(parser):
	parser.add_argument("model_action", nargs="?", choices=("list", "configure", "set", "test", "discover"))
	parser.add_argument("--route", action="append", help="repeat harness=model in priority order, replacing all routes")
	parser.add_argument("--primary", choices=(*PROVIDERS, "auto"), help="primary CLI for init or models set")
	parser.add_argument("--model", help="primary model ID")
	parser.add_argument("--fallback", choices=(*PROVIDERS, "none", "auto"))
	parser.add_argument("--fallback-model", help="fallback model ID")


def changes(args):
	return {field: getattr(args, field) for field in (*FIELDS, "route") if getattr(args, field, None) is not None}


def describe(choice):
	text = f"Primary {choice['primary']} ({choice['model']}). Fallback {choice['fallback']}"
	if choice["fallback"] != "none":
		text += f" ({choice['fallback_model']})"
	if choice.get("extra_routes"):
		text += ". Then " + ", ".join(choice["extra_routes"])
	return text + "."


def manage(config, args):
	from . import doctor, providers

	action = args.model_action or "list"
	if action == "test":
		checked = providers.health(for_run(config), doctor.command)
		print(json.dumps(checked) if args.json else doctor.human(checked))
		return int(any(row["status"] == "fail" for row in checked))

	choice = config.get("models")
	if choice is not None and action in ("list", "discover"):
		plan(config)
		choice = {"fallback": "none", **choice}
	if action in ("configure", "set"):
		if action == "set" and not changes(args):
			raise RuntimeError("Supply --route, --primary, --model, --fallback or --fallback-model.")
		choice = choose(config, changes(args), interactive=action == "configure")
		remember(choice)
	available = installed(config)
	from . import adapters
	updated = {**config, "models": choice} if choice else config
	options = adapters.catalog(updated, available, discover=action == "discover")
	rows = [{"provider": key, "installed": key in available, "default_model": value, "models": options[key],
		"qualified": REGISTRY[key][1]} for key, value in defaults(config).items()]
	if args.json:
		print(json.dumps({"models": choice, "providers": rows, "routes": plan({"models": choice}) if choice else []}))
	else:
		for row in rows:
			print(f"{row['provider']:8} {'installed' if row['installed'] else 'missing':10} default {row['default_model']}")
			if action == "discover":
				for identifier in row["models"]:
					print("  " + identifier)
		print(describe(choice) if choice else "No saved preference. Run models configure to choose a provider.")
		print("Run models test to check live access.")
	return 0
