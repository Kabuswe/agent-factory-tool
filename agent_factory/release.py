"""Versioned guidance bundles, canonical content digests and promotion gating."""

import hashlib
import json
import shutil
from pathlib import Path

from . import guidance, paths, runstate

MANIFEST = "release.json"
SCHEMA_VERSION = 1
MANAGED_DOCS = ("core.md", "practices.md")
FORBIDDEN_SUFFIXES = (".exe", ".bat", ".cmd", ".ps1", ".sh", ".py", ".js", ".mjs", ".dll", ".so", ".com", ".vbs")
VALID_STATUSES = ("baseline", "promoted")



def collect_files(directory: Path) -> dict[str, bytes]:
	"""Return managed guidance files as normalized UTF-8 bytes keyed by POSIX path."""

	root = directory.resolve()
	files = {}

	for name in MANAGED_DOCS:

		path = directory / name

		if path.is_symlink():
			raise ValueError(f"symlink not allowed in guidance bundle: {name}")

		if path.is_file():
			files[name] = path.read_bytes().replace(b"\r\n", b"\n")

	skills_root = directory / "skills"

	if skills_root.exists():
		if skills_root.is_symlink():
			raise ValueError("symlink not allowed for guidance skills directory")

		for path in sorted(skills_root.rglob("*")):
			if path.is_symlink():
				raise ValueError(f"symlink not allowed in guidance bundle: {path.name}")

			if not path.is_file():
				continue

			resolved = path.resolve()

			try:
				relative = resolved.relative_to(root).as_posix()
			except ValueError:
				raise ValueError("path escapes guidance bundle") from None

			if path.suffix.lower() in FORBIDDEN_SUFFIXES:
				raise ValueError(f"unexpected executable file in guidance bundle: {relative}")

			if len(relative.split("/")) == 3 and relative.endswith("/SKILL.md"):
				files[relative] = path.read_bytes().replace(b"\r\n", b"\n")

	return dict(sorted(files.items()))



def canonical_digest(directory: Path) -> str:
	"""Deterministic SHA-256 over managed guidance filenames and normalized contents."""

	files = collect_files(directory)
	hasher = hashlib.sha256()

	for relative, content in files.items():

		file_hash = hashlib.sha256(content).hexdigest()

		hasher.update(f"{relative}\0{file_hash}\n".encode("utf-8"))

	return hasher.hexdigest()



def read_manifest(directory: Path) -> dict | None:

	path = directory / MANIFEST

	if not path.is_file():
		return None

	data = json.loads(path.read_text(encoding="utf-8"))

	if not isinstance(data, dict):
		raise ValueError("release manifest must be a JSON object")

	return data



def verify(directory: Path, manifest: dict | None = None) -> tuple[bool, str, dict | None]:
	"""Validate manifest structure, canonical digest and evaluation promotion gate."""

	try:
		manifest = read_manifest(directory) if manifest is None else manifest
	except (OSError, ValueError) as exc:
		return False, f"invalid manifest ({type(exc).__name__})", None

	if not manifest:
		return False, "missing release manifest", None

	if manifest.get("schema_version") != SCHEMA_VERSION:
		return False, "unsupported release schema version", manifest

	version = manifest.get("version")

	if not isinstance(version, str) or not version.strip():
		return False, "missing release version", manifest

	status = manifest.get("status")

	if status not in VALID_STATUSES:
		return False, f"release status '{status}' is not eligible for adoption", manifest

	try:
		actual = canonical_digest(directory)
	except (OSError, ValueError) as exc:
		return False, f"bundle rejected ({exc})", manifest

	declared = manifest.get("digest")

	if declared != actual:
		return False, "bundle digest mismatch", manifest

	evaluation = manifest.get("evaluation")

	if not isinstance(evaluation, dict):
		return False, "missing evaluation contract", manifest

	if evaluation.get("digest") != actual:
		return False, "evaluation digest does not match bundle digest", manifest

	if status == "promoted" and evaluation.get("status") != "passed":
		return False, "promoted release requires passing evaluation", manifest

	if status == "baseline" and evaluation.get("status") != "baseline":
		return False, "baseline release must record baseline evaluation status", manifest

	targets = manifest.get("targets")

	if not isinstance(targets, list) or not targets or any(target not in guidance.AGENTS for target in targets):
		return False, "invalid release targets", manifest

	return True, "ok", manifest



def build_manifest(directory: Path, version: str, *, status="baseline", evaluation_status=None, previous=None, commit=None, targets=None) -> dict:

	digest = canonical_digest(directory)
	eval_status = evaluation_status or ("baseline" if status == "baseline" else "passed")
	target_list = list(targets) if targets is not None else list(guidance.SKILL_AGENTS)

	return {
		"schema_version": SCHEMA_VERSION,
		"version": version,
		"digest": digest,
		"status": status,
		"commit": commit,
		"previous": previous,
		"evaluation": {"required": status == "promoted", "status": eval_status, "digest": digest},
		"targets": target_list,
	}



def next_version(version: str) -> str:

	major, minor, *_ = (version.split(".") + ["0", "0"])[:3]

	return f"{int(major)}.{int(minor) + 1}.0"



def _write(directory: Path, manifest: dict) -> bool:

	try:
		if read_manifest(directory) == manifest:
			return False
	except (OSError, ValueError):
		pass

	runstate.atomic_json(directory / MANIFEST, manifest)

	return True



def stamp(directory: Path, base: dict | None) -> bool:
	"""Write the manifest for composed guidance that follows base, the default branch's release. Returns True when the file changed."""

	if base and verify(directory, base)[0]:
		return _write(directory, base)

	if base:
		manifest = build_manifest(directory, next_version(str(base.get("version", "0.0"))), previous=base.get("version"), targets=base.get("targets"))
	else:
		manifest = build_manifest(directory, "1.0.0")

	return _write(directory, manifest)



def restamp(directory: Path) -> bool:
	"""Refresh the digest after hand edits, keeping the version. Returns True when the file changed."""

	try:
		manifest = read_manifest(directory)
	except (OSError, ValueError):
		return False

	if not manifest or verify(directory, manifest)[0]:
		return False

	return _write(directory, build_manifest(directory, manifest.get("version") or "1.0.0", previous=manifest.get("previous"), targets=manifest.get("targets")))



def releases_dir() -> Path:
	return paths.home() / "releases"



def snapshot(directory: Path, manifest: dict, items_dir: Path | None = None) -> Path:
	"""Persist a verified immutable release bundle under AF_HOME/releases/<digest[:12]>."""

	ok, reason, checked = verify(directory, manifest)

	if not ok or checked is None:
		raise ValueError(f"cannot snapshot invalid release: {reason}")

	files = collect_files(directory)
	target = releases_dir() / checked["digest"][:12]

	if target.is_dir():

		existing_ok, _, existing = verify(target)

		if existing_ok and existing and existing["digest"] == checked["digest"]:
			return target

	staging = target.parent / f"{target.name}.tmp"

	if staging.exists():
		shutil.rmtree(staging)

	staging.mkdir(parents=True, exist_ok=True)

	for relative, content in files.items():

		dest = staging / relative

		dest.parent.mkdir(parents=True, exist_ok=True)

		dest.write_bytes(content)

	runstate.atomic_json(staging / MANIFEST, checked)

	if items_dir and items_dir.is_dir():

		dest_items = staging / "items"

		dest_items.mkdir(parents=True, exist_ok=True)

		for path in sorted(items_dir.glob("*.md")):
			shutil.copy2(path, dest_items / path.name)

	if target.exists():
		shutil.rmtree(target)

	staging.rename(target)

	return target



def load_snapshot(digest: str) -> tuple[Path, dict] | None:

	if not isinstance(digest, str) or len(digest) < 12:
		return None

	folder = releases_dir() / paths.safe_part(digest[:12])

	if not folder.is_dir():
		return None

	ok, _, manifest = verify(folder)

	if not ok or manifest is None or not manifest["digest"].startswith(digest[:12]):
		return None

	return folder, manifest
