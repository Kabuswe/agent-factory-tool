"""Defaults with local TOML overrides; no configuration is written by reads."""

from . import paths



def _deep_merge(base, overrides):
	for key, value in overrides.items():
		if isinstance(value, dict) and isinstance(base.get(key), dict):
			_deep_merge(base[key], value)
		else:
			base[key] = value



def load(root=None):

	# Defaults ship with the tool; root is accepted for older callers but no longer read.
	config = paths.read_toml(paths.repo_root() / "config" / "defaults.toml")
	local = paths.home() / "config.toml"

	if local.exists():

		overrides = paths.read_toml(local)

		for section, values in overrides.items():
			if not isinstance(values, dict):
				raise ValueError("Configuration sections must be tables")

			_deep_merge(config.setdefault(section, {}), values)

	return config
