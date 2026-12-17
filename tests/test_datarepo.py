"""The tool checkout and the private data repo are separate folders."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import af
from agent_factory import config, datarepo, paths, reconcile, release

SOURCE = Path(__file__).resolve().parent.parent



class DataRepoTests(unittest.TestCase):
	def setUp(self):

		temporary = tempfile.TemporaryDirectory(prefix="af-data-")

		self.addCleanup(temporary.cleanup)

		self.base = Path(temporary.name)
		self.local = self.base / "home"
		self.data = self.base / "agent-guidance"
		self.fixture = self.base / "fixture"

		self.fixture.mkdir()

		environment = {"AF_HOME": str(self.local), "AF_TEST_FIXTURE": str(self.fixture), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "AF Test", "GIT_AUTHOR_EMAIL": "af@example.invalid", "GIT_COMMITTER_NAME": "AF Test", "GIT_COMMITTER_EMAIL": "af@example.invalid"}

		self.enterContext(patch.dict(os.environ, environment))

		os.environ.pop("AF_DATA", None)



	def test_data_root_order(self):
		self.assertEqual(paths.data_root(), paths.repo_root())

		datarepo.remember(self.base / "from-config")

		self.assertEqual(paths.data_root(), (self.base / "from-config").resolve())

		with patch.dict(os.environ, {"AF_DATA": str(self.base / "from-env")}):
			self.assertEqual(paths.data_root(), (self.base / "from-env").resolve())



	def test_remember_keeps_other_settings(self):
		self.local.mkdir()

		(self.local / "config.toml").write_text("[projects]\nsalt = \"abc\"\n\n[data]\npath = 'old'\n\n[schedule]\npaused = true\n", encoding="utf-8")

		datarepo.remember(self.data)

		settings = paths.read_toml(self.local / "config.toml")

		self.assertEqual(settings["projects"]["salt"], "abc")
		self.assertTrue(settings["schedule"]["paused"])
		self.assertEqual(Path(settings["data"]["path"]), self.data.resolve())



	def test_create_makes_a_private_skeleton(self):
		result = datarepo.create(self.data)

		self.assertTrue((self.data / ".git").is_dir())
		self.assertTrue(result["committed"])
		self.assertFalse(result["remote"])
		self.assertIn("gh repo create", result["next"])
		self.assertEqual(paths.data_root(), self.data.resolve())

		for name in ("guidance/core.md", "guidance/release.json", "prompts/tags.json", "prompts/tags-rejected.json", ".github/workflows/af.yml", "README.md"):
			self.assertIn(name, result["created"])

		workflow = (self.data / ".github" / "workflows" / "af.yml").read_text(encoding="utf-8")

		self.assertNotIn("{{TOOL_", workflow)
		# Quoted, so the template and the filled-in file are both valid YAML.
		self.assertRegex(workflow, r'repository: "[^"{}]+/[^"{}]+"')
		self.assertRegex(workflow, r'ref: "[^"{}]+"')
		self.assertTrue(release.verify(self.data / "guidance")[0])

		# sync lints against registry/items; a new repo without it was blocked on its first run.
		self.assertIn("registry/items/.gitkeep", result["created"])
		self.assertEqual(reconcile._lint_source(self.data / "guidance", self.data / "registry" / "items", config.load()), [])



	def test_existing_release_does_not_inherit_starter_skills(self):
		folder = self.data / "guidance"
		folder.mkdir(parents=True)
		(folder / "core.md").write_text("# Existing", encoding="utf-8")
		release.stamp(folder, None)
		datarepo.create(self.data)
		self.assertFalse((folder / "skills").exists())
		self.assertTrue(release.verify(folder)[0])

	def test_create_never_overwrites(self):
		(self.data / "guidance").mkdir(parents=True)

		(self.data / "guidance" / "core.md").write_text("# Mine\n", encoding="utf-8")

		result = datarepo.create(self.data)

		self.assertNotIn("guidance/core.md", result["created"])
		self.assertEqual((self.data / "guidance" / "core.md").read_text(encoding="utf-8"), "# Mine\n")



	def test_create_refuses_the_tool_checkout(self):
		with self.assertRaises(ValueError):
			datarepo.create(paths.repo_root() / "inner")



	def test_prompts_and_defaults_come_from_the_tool(self):
		datarepo.create(self.data)

		self.assertFalse((self.data / "prompts" / "triage.md").exists())
		self.assertTrue(paths.prompt_file("triage.md").is_file())
		self.assertIn("triage", config.load(self.data))



	def test_commands_need_a_data_repo(self):
		error = io.StringIO()

		with contextlib.redirect_stderr(error), contextlib.redirect_stdout(io.StringIO()):
			self.assertEqual(af.main(["status", "--json"]), 2)

		self.assertIn("init --data", json.loads(error.getvalue())["error"])



	def test_init_writes_machine_data_outside_the_tool(self):
		self.enterContext(patch("agent_factory.providers.probe"))
		real_load = config.load

		def settings(*args):
			# Built fresh on every call, so init's reload sees the new salt.
			loaded = real_load()
			loaded["claudex"]["command"] = [sys.executable, str(SOURCE / "tests" / "fake_claudex.py")]
			loaded["extract"]["gh_command"] = [sys.executable, str(SOURCE / "tests" / "fake_gh.py")]

			return loaded

		with patch.object(config, "load", side_effect=settings), contextlib.redirect_stdout(io.StringIO()) as output:
			af.main(["init", "--data", str(self.data), "--json"])

		result = json.loads(output.getvalue())
		machine = paths.machine_id()

		self.assertEqual(result["data"]["data"], str(self.data.resolve()))
		self.assertTrue((self.data / "machines" / machine).is_dir())
		self.assertFalse((paths.repo_root() / "machines").exists())
		self.assertIn({"check": "data repo", "status": "pass", "detail": "data repo is separate from the tool", "fix": paths.af("init --data <folder>")}, result["checks"])

		# health.json is committed to the data repo; it once carried the data folder's full path, user name included.
		health = json.loads((self.data / "machines" / machine / "health.json").read_text(encoding="utf-8"))

		self.assertEqual([check["check"] for check in health if self.base.name in check["detail"] + check["fix"]], [])
		self.assertEqual(result["setup"]["salt"], "created")
		self.assertEqual([check["status"] for check in result["checks"] if check["check"] == "salt"], ["pass"])

		# Without --json, the next steps (here: no remote yet) are still printed.
		with patch.object(config, "load", side_effect=settings), contextlib.redirect_stdout(io.StringIO()) as plain:
			af.main(["init", "--data", str(self.data)])

		self.assertIn("Next:\n- Create a private remote: gh repo create agent-guidance --private", plain.getvalue())

		# On Linux and macOS, --install-schedule used to stop init with an error before the crontab lines were shown.
		with patch.object(config, "load", side_effect=settings), patch.object(paths, "platform", return_value="linux"), patch.object(af.schedule, "install", side_effect=RuntimeError("Add the printed crontab lines manually on POSIX")) as install, contextlib.redirect_stdout(io.StringIO()) as cron:
			af.main(["init", "--data", str(self.data), "--install-schedule"])

		install.assert_not_called()

		# On Windows the text output names the next command instead of a long base64 task definition.
		with patch.object(config, "load", side_effect=settings), patch.object(paths, "platform", return_value="windows"), contextlib.redirect_stdout(io.StringIO()) as windows:
			af.main(["init", "--data", str(self.data)])

		self.assertNotIn("Register-ScheduledTask", windows.getvalue())
		self.assertIn("- Create the daily and weekly tasks: python af.py init --install-schedule", windows.getvalue())
		self.assertIn("Crontab lines:", cron.getvalue())
		self.assertIn("- Add the two crontab lines above with: crontab -e", cron.getvalue())

		with patch.object(config, "load", side_effect=settings), contextlib.redirect_stdout(io.StringIO()):
			af.main(["status"])

		text = (self.data / "STATUS.md").read_text(encoding="utf-8")

		self.assertIn("## Guidance in use", text)
		self.assertNotIn("Unavailable", text)



	def test_failed_first_commit_says_what_to_do(self):
		with patch.dict(os.environ, {"GIT_AUTHOR_EMAIL": "", "GIT_COMMITTER_EMAIL": "", "EMAIL": ""}):
			os.environ.pop("GIT_AUTHOR_NAME")
			os.environ.pop("GIT_COMMITTER_NAME")
			os.environ.pop("GIT_AUTHOR_EMAIL")
			os.environ.pop("GIT_COMMITTER_EMAIL")

			result = datarepo.create(self.data)

		if not result["committed"]:
			self.assertIn("Set your git name and email", result["next"])



class PublishedTextTests(unittest.TestCase):
	def test_tracked_text_has_no_control_characters(self):
		# A Python escape such as "\a" in a Windows path once turned README commands into a bell character.
		listed = subprocess.run(["git", "ls-files", "-z"], cwd=SOURCE, capture_output=True, check=True).stdout.decode("utf-8").split("\0")
		allowed = {9, 10, 13}
		broken = []

		for name in filter(None, listed):
			path = SOURCE / name

			if path.suffix not in {".md", ".py", ".toml", ".json", ".yml", ".yaml", ".txt", ".cmd", ".ps1", ".svg"} and path.name not in {"af", "LICENSE", ".gitignore"}:
				continue

			text = path.read_bytes().decode("utf-8")
			broken += [f"{name}:{line}" for line, row in enumerate(text.splitlines(), 1) if any(ord(char) < 32 and ord(char) not in allowed for char in row)]

		self.assertEqual(broken, [])


	def test_doc_links_and_anchors_resolve(self):
		# The docs index and README link deep into setup.md; a renamed heading must fail here, not on the site.
		def anchors(path):
			found = set()

			for line in path.read_text(encoding="utf-8").splitlines():
				if line.startswith("#"):
					found.add(re.sub(r"[^\w\- ]", "", line.lstrip("#").strip().lower()).replace(" ", "-"))

			return found

		listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "*.md"], cwd=SOURCE, capture_output=True, check=True).stdout.decode("utf-8").split("\0")
		broken = []

		for name in filter(None, listed):
			page = SOURCE / name

			for target in re.findall(r"\]\(([^)\s]+)\)", page.read_text(encoding="utf-8")):
				if target.startswith(("http://", "https://", "mailto:")):
					continue

				path, _, fragment = target.partition("#")
				destination = (page.parent / path).resolve() if path else page

				if not destination.exists():
					broken.append(f"{name}: {target}")
				elif fragment and destination.suffix == ".md" and fragment not in anchors(destination):
					broken.append(f"{name}: {target} (no such heading)")

		self.assertEqual(broken, [])


	def test_shell_launcher_is_executable_in_git(self):
		# The crontab lines that init prints run ./af directly.
		staged = subprocess.run(["git", "ls-files", "-s", "af"], cwd=SOURCE, capture_output=True, text=True, check=True).stdout

		self.assertTrue(staged.startswith("100755 "), staged)
