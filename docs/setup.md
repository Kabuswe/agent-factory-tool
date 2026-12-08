# Setup and operations

How to set up agent-factory on a machine, what it does once installed, and how to recover when something goes wrong. Commands are PowerShell unless marked otherwise.

## What runs where

| Piece | Location | In git |
|---|---|---|
| Code, prompts, defaults, docs | this repo (the tool) | yes, public |
| Machine metadata: ledger, state, logs, health, usage | `machines/<id>/` in your data repo | yes, private; committed and pushed by each run |
| Guidance, evidence registry, tag list, `STATUS.md` | your data repo | yes, private |
| Machine identity, private salt, raw transcripts, lock | `~/.agent-factory/` (`AF_HOME`) | never |
| Session index | claudex, `~/.claudex/index.db` (inside WSL on Windows) | never |

The data repo is found from `AF_DATA`, then `[data] path` in `~/.agent-factory/config.toml`. `init --data` writes that setting. A tool checkout that already holds `machines/` from before the split keeps working as its own data repo.

Capture calls no AI model. It uses no Claude or Codex plan usage.

## First machine

1. **Prerequisites.** Each one is checked by `python af.py doctor`, which prints the fix command for anything missing.
   - git, and the GitHub CLI signed in: `gh auth login`
   - Python 3.11 or later. On Windows the scheduled task runs `af.ps1`, which calls `py -3.11` when the `py` launcher exists, so `py -0` must list `-V:3.11`. A 3.11 registered under another name (for example `Astral/CPython3.11.15` from uv) does not count: `winget install --id Python.Python.3.11 -e`
   - claudex 0.15 or later: native on PATH, or in WSL on Windows (your default distro unless `claudex.wsl_distro` is set). See [Installing claudex in WSL](#installing-claudex-in-wsl).

2. **Clone the tool.**

   ```powershell
   gh repo clone Kabuswe/agent-factory-tool C:\Users\<you>\Projects\agent-factory
   ```

3. **Initialise, create the data repo and install the schedule.**

   ```powershell
   python af.py init --data C:\Users\<you>\Projects\agent-guidance --install-schedule
   ```

   This:
   - creates the data repo (git, an empty `guidance/` at release 1.0.0, empty tag lists, a CI workflow and a README) and remembers its path. Existing files are never overwritten;
   - creates the machine identity and a private salt in `~/.agent-factory/config.toml`;
   - on Windows, writes `~/.claudex/config.json` in WSL from the session folders that exist, if it is missing;
   - registers `agent-factory-run` (daily at 09:00 and at logon) and `agent-factory-weekly` (Monday at 07:00). Both run on AC power only and catch up after missed starts;
   - prints the doctor report.

   Optional: add path fragments to `projects.allow` in `~/.agent-factory/config.toml` (for example `["my-tool"]`) to publish those projects' folder names instead of hashes.

4. **Give the data repo a private remote.**

   ```powershell
   gh repo create agent-guidance --private --source C:\Users\<you>\Projects\agent-guidance --push
   ```

   The data repo's CI checks it with the tool. While the tool repo is private, add a read-only token as the `AF_TOOL_TOKEN` secret.

5. **Start the first run now** instead of waiting for 09:00.

   ```powershell
   schtasks /Run /TN agent-factory-run
   ```

6. **Verify** (see [Checking a machine](#checking-a-machine)).

## Adding another machine

1. **Copy `~/.agent-factory/config.toml` from an existing machine** over a private channel (USB, password manager, scp). Never commit it. Every machine must share the salt so the same project gets the same hash everywhere. `init` refuses to create a new salt once another machine has published one, and `doctor` fails if salts differ.
2. Clone the tool and your data repo.
3. Run `python af.py init --data <data repo folder> --install-schedule`.

## Linux and macOS

The steps above apply, with these differences:

- Run the tool with `python3 af.py`. `doctor` prints fixes for your system: `apt-get` on Linux (Debian and Ubuntu), `brew` on macOS.
- claudex runs natively: see [Installing claudex on Linux or macOS](#installing-claudex-on-linux-or-macos).
- `init` doesn't install a schedule. It prints two crontab lines, a daily capture and the weekly run. Add them with `crontab -e`. The `af` launcher they call is already executable in git. `--install-schedule` is accepted and only reminds you to do this.
- cron skips runs while the machine is off or asleep. Capture is incremental, so the next run picks up what was missed.
- macOS (not tested yet): keep the tool and data repo folders out of `Documents`, `Desktop` and `Downloads`, or give `/usr/sbin/cron` Full Disk Access in System Settings > Privacy & Security. Otherwise macOS blocks cron from reading them.
- To pause, comment out the lines in `crontab -e`. To remove, delete them.

## Installing claudex in WSL

claudex publishes Linux and macOS builds only, so on Windows it runs inside WSL. These commands use your default distro; add `-d <name>` to pick another, and set `claudex.wsl_distro` to match.

1. **Build tools.** A fresh distro has no compiler, git or curl. If `sudo` asks for a password, run apt as root:

   ```powershell
   wsl.exe -u root -e bash -c "apt-get update && apt-get install -y build-essential pkg-config libssl-dev git curl ca-certificates"
   ```

2. **Rust and claudex.** The binary is in the `claudex-cli` crate; `cargo install --git … claudex` fails with "has no binaries". The symlink puts claudex in `~/.local/bin`, which a login shell has on PATH:

   ```powershell
   wsl.exe -e bash -lc 'curl --proto =https --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal && . ~/.cargo/env && cargo install --git https://github.com/utensils/claudex claudex-cli && mkdir -p ~/.local/bin && ln -sf ~/.cargo/bin/claudex ~/.local/bin/claudex && claudex --version'
   ```

3. **Point claudex at the Windows session folders.** `init` does this for you if `~/.claudex/config.json` doesn't exist in WSL. To write it by hand, replace `<you>` with your Windows user name and leave out folders that don't exist:

   ```json
   {
     "providers": {
       "claude": { "session_dirs": ["/mnt/c/Users/<you>/.claude/projects"] },
       "codex": { "session_dirs": ["/mnt/c/Users/<you>/.codex/sessions", "/mnt/c/Users/<you>/.codex/archived_sessions"] },
       "copilot": { "session_dirs": ["/mnt/c/Users/<you>/.copilot/session-state"] },
       "copilot-vscode": { "session_dirs": ["/mnt/c/Users/<you>/AppData/Roaming/Code/User/workspaceStorage", "/mnt/c/Users/<you>/AppData/Roaming/Code/User/globalStorage/emptyWindowChatSessions"] }
     }
   }
   ```

4. **Index and check.** The first index takes a few minutes. After that, an index takes seconds (measured: 5.5s with WSL starting cold, 0.7s warm). Each provider should report a non-zero file count:

   ```powershell
   wsl.exe -e bash -lc "claudex index && claudex providers"
   ```

## Installing claudex on Linux or macOS

The binary is in the `claudex-cli` crate. It needs Rust: on macOS `brew install rust`; on Linux, build tools first (Debian and Ubuntu shown):

```bash
sudo apt-get install -y build-essential pkg-config libssl-dev git curl ca-certificates
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal && . ~/.cargo/env
```

Then, on both:

```bash
cargo install --git https://github.com/utensils/claudex claudex-cli
claudex --version
claudex index && claudex providers
```

Each agent you use should show a non-zero file count. If one shows none, add its session folder to `~/.claudex/config.json` in the format shown in [Installing claudex in WSL](#installing-claudex-in-wsl), step 3, with your own home paths (for example `/home/<you>/.claude/projects` or `/Users/<you>/.claude/projects`).

## What a run does

`af run` (what the task starts) runs these stages in order:

1. **export**
   - `claudex index`, then lists all sessions. Through WSL this takes seconds once WSL is running.
   - Groups rows by provider and session ID. Claude subagent transcripts share their parent's ID and are grouped with it.
   - Exports only sessions whose fingerprint changed, oldest first, at most 200 per run (`export.max_items_per_run`). Each export is written to `~/.agent-factory/raw/` and gets one ledger line.
   - Commits `machines/<id>/` only, then pulls with rebase and pushes.
2. **status**: regenerates `STATUS.md` from every machine's folder.

The first backfill takes several runs for a large history: at most 200 sessions per run. To finish sooner, raise `max_items_per_run` in `~/.agent-factory/config.toml` for a while, or start the task again with `schtasks /Run`.

## Checking a machine

```powershell
python af.py doctor
```

Each line is `pass`, `warn` or `fail`, with the exact fix command. After a successful run, everything should pass. Doctor also shows a Windows notification when anything fails.

```powershell
python af.py status
```

```powershell
Get-Content machines\<id>\log-$(Get-Date -Format yyyy-MM).jsonl -Tail 20
```

`STATUS.md` shows each machine's capture queue, failures, doctor summary, candidate count, share of phrases tagged `other`, monthly extract cost and next step. The shared section shows item counts, held conflicts and the open approval PR.

## Recovery

| Situation | What happens | What to do |
|---|---|---|
| Run killed, crash, reboot, sleep | The ledger and snapshot are written after every session. The next run continues without duplicates. | Nothing |
| Second run while one is active | Exits with code 3 | Nothing |
| Lock left by a dead run | Taken over automatically (dead process, or older than 6 hours) | Nothing |
| A session fails to export | Logged, skipped, retried next run. After 3 failures it is quarantined until claudex reports it changed. | Only if doctor warns repeatedly: inspect `failed` in `machines/<id>/state.json` |
| Session file deleted from disk | claudex keeps it in its index; counted as off-disk and skipped | Nothing |
| Many sessions fail at once | Usually a change in claudex output | `python af.py doctor`, then compare `claudex export <id> --format json` with `valid_export` in `agent_factory/export.py` |
| Push fails (offline, auth) | Local capture is kept; the error is recorded and shown by doctor | Fix auth (`gh auth login`), then `python af.py run` |
| Config edited in Notepad | A UTF-8 byte-order mark is accepted | Nothing |
| Approval PR closed without merging | Its items and tags come back next week | Wait for the scheduled run or run `python af.py weekly` |
| GitHub CLI sign-in problem | Items remain candidates and doctor reports the approval error | Run `gh auth login`, then `python af.py weekly` |
| Claude plan limit reached during a weekly run | Remaining model work waits and finished work is published | Run `python af.py weekly` again after the window resets |
| Optional spend cap reached (only if `extract.monthly_cap_usd` is set) | Remaining extract model work waits and finished work is published | Wait for the next month, or raise or remove the cap |
| Codex usage limit reached | Checks switch to Claude for the rest of the run; nothing is lost | Nothing; Codex is used again on the next run |
| Weekly run started from a branch other than `main` | Candidates are pushed to that branch and ingest on `main` never sees them | Switch the checkout to `main`, pull, run `python af.py weekly` again |
| Item held for a conflict | The item stays out of the approval PR and STATUS.md shows the reason | Review the held item in `registry/items/` and resolve the conflicting guidance |

## Triage baseline

Triage summarises each session into a facet with Haiku through headless `claude -p`, which uses your Claude plan usage. The daily run only captures sessions. Run the baseline by hand and keep other Claude use quiet while it runs, because the plan meters it records cover your whole account. The weekly task catches up on untriaged sessions.

```powershell
python af.py triage --sample 100
```

Triages a stratified sample of 100 sessions (by provider, spread from small to large). It reads the 5-hour and 7-day plan meters before and after. It resumes where it stopped, and stops cleanly at a plan limit.

```powershell
python af.py triage --report
```

Writes `machines/<id>/triage-report.md`: totals, plan usage change, cost per provider, a cost-per-size model, and the extrapolation to every session on this machine.

```powershell
python af.py triage --estimate
```

Applies the cost model to every session on this machine without calling a model. On a machine without its own baseline, it uses another machine's. It writes `machines/<id>/triage-estimate.json`.

Facets stay in `~/.agent-factory/facets/` and never go to git. The `[triage]` keys in `config/defaults.toml` set the model, quotas and digest caps.

## Weekly extract and approvals

`agent-factory-weekly` runs Mondays at 07:00, on AC power, with catch-up after a missed start. It settles the previous approval PR, pulls shared changes, retags phrases marked `other` against newly approved tags, inventories installed guidance and catches up on triage. It builds the first vocabulary if needed, tags facets, proposes tags, counts evidence and drafts and checks candidates. It publishes the machine results, ingests candidates across machines, opens or updates the approval PR and refreshes `STATUS.md`.

Inventory summaries, triage, vocabulary, tagging, proposals, drafting and overlap checks use the Claude plan. Candidate verification uses the Codex plan. When Codex is not installed, or reports that its usage limit is reached, verification switches to Claude (Sonnet, read-only on the raw session folders) for the rest of that run. There is no spending cap by default: the plan limits stop a run cleanly, and the next run continues. To add one, set `extract.monthly_cap_usd` (API-rate equivalent, triage included). Counting, git sync and PR operations use no model calls.

### Enabling extract on a machine

Either machine can run extract first; the order does not matter.

1. **Run from `main`.** The weekly run pushes this machine's results to the branch the checkout is on, while ingest and the approval PR work against the default branch. A checkout on any other branch splits the two. Check with `git branch --show-current`, then `git pull`.
2. **Prerequisites.** Run `python af.py doctor`; `claude`, `gh` and `tags` must pass:
   - Codex is optional: the Codex desktop app's bundled executable or `codex` on PATH. Without it, `doctor` warns and drafts are checked with Claude;
   - `gh auth login` with push access to this repository;
   - a valid `prompts/tags.json`.
3. **Schedule.** `python af.py init --install-schedule` registers `agent-factory-weekly` next to the daily task.
4. **First run.** `python af.py weekly`, or wait for Monday 07:00.
   - **Tag list.** If `prompts/tags.json` already has tags, the machine tags against them. Do not rebuild it: every machine must share one list.
   - **Triage.** The run first triages any sessions without a facet.

**The first backfill is the expensive run.** With every session tagged, most tags clear the drafting bar, so expect about one Opus draft and one check per tag (roughly 100 per machine).
- The Codex plan usually runs out partway through. Checks then move to Claude.
- If the Claude plan's 5-hour window runs out, the run stops cleanly and publishes what it finished. Run `python af.py weekly` again once the window resets instead of waiting for Monday; it continues where it stopped.

Later weeks only redraft a tag on its first correction, or when its parents, projects or corrected sessions moved by `extract.redraft_change` (25%) since its last draft. Ingest still recounts evidence for every item.

### Guidance and the approval PR

Items are evidence, not what agents read. After ingest, a compose step (Opus) writes the `guidance/` folder from the approved and eligible items, under a fixed budget:

| File | What it is | Loaded by |
|---|---|---|
| `guidance/README.md` | Generated overview: per agent, the always-on rules and tokens used against the budget, the skills, hook specs, practices and waiting items, each with its evidence | You |
| `guidance/core.md` | Always-on rules, one line each, grouped by theme; at most 12 rules and about 500 tokens per agent | Every Claude and Codex session |
| `guidance/skills/<name>/SKILL.md` | Themed procedures with a checklist and short invented examples; at most 8 | An agent, when the description matches the task |
| `guidance/hooks/<name>.md` | Enforcement specs; not active until built | Nobody yet |
| `guidance/practices.md` | Advice for you | You |

Every rule and practice line ends with a comment such as `<!-- af: verify-before-claiming-done | agents: claude, codex -->`. It links the text to the items, and so the evidence, behind it.

The approval PR is a diff of `guidance/` plus any proposed tags in `approvals/tags/`. Start with its README. Merge to approve. Reword any line or skill freely: your wording is kept. To reject, delete the rule or practice line, the skill folder or the hook file (or a tag file) before merging; the items it carried are recorded in `registry/rejected.jsonl` and not proposed again. Items listed under Waiting stay candidates and are reconsidered when the guidance is next composed. Closing the PR without merging rejects nothing.

`python af.py lint` checks `guidance/` against the budget, privacy and the registry.

### Rendering into your agents

`python af.py render` previews what each agent's own files would contain once the approved `guidance/` on `main` is applied. It writes the preview under `AF_HOME/render-preview/` and lists the files it would change. `python af.py render --apply` writes them:

- `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`: the always-on rules for that agent, between `<!-- agent-factory:begin -->` and `<!-- agent-factory:end -->`. Everything outside the markers is kept.
- `~/.claude/skills/af-<name>/` and `~/.codex/skills/af-<name>/`: one folder per skill. Render creates and removes only `af-` folders.
- Copilot's user-level location is not settled, so its rules go to `AF_HOME/render/copilot-instructions.md` to copy by hand.

Every file that `--apply` changes is first copied to `AF_HOME/backups/<time>/`. Rendering is not scheduled: you apply it when you choose.

### Where things live

Raw sessions, facets and phrase assignments stay under `AF_HOME`. Everything below is in your data repo. The shared vocabulary lives in `prompts/tags.json`. Inventory, counts, usage, tag proposals and supported candidates live under `machines/<id>/`. The evidence registry (`registry/items/`), decisions, rejections and the pending approval record live in `registry/`. What tunes your agents lives in `guidance/`.

Run `python af.py weekly` to start it manually. For a local run, `python af.py weekly --no-commit --limit 50` skips git and PR steps and triage catch-up, then tags up to 50 pending facets. It still uses plan usage. To pause the automatic run, use `schtasks /Change /TN agent-factory-weekly /DISABLE` on Windows or comment out the weekly line in `crontab -e` on Linux or macOS.

## Configuration

Defaults are in `config/defaults.toml`. Override any key in `~/.agent-factory/config.toml`; overrides are never committed.

| Key | Default | Meaning |
|---|---|---|
| `claudex.command` | `[]` (auto) | Argument array to run claudex. Auto: native `claudex`, else WSL. |
| `claudex.wsl_distro` | empty (your default distro) | WSL distro that has claudex |
| `data.path` | set by `init --data` | Your private data repo |
| `claudex.timeout_s` | `900` | Per-command timeout |
| `export.max_items_per_run` | `200` | Sessions exported per run |
| `export.session_id_pattern` | UUID regex | IDs that count as sessions; others are skipped as non-session |
| `projects.salt` | set locally | Private salt for project hashes; must match across machines |
| `projects.allow` | `[]` | Path fragments whose folder names may appear in git |
| `persist.auto_commit` / `auto_push` | `true` | Commit and push `machines/<id>/` after export |
| `notify.on_failure` | `toast` | `none` to silence doctor notifications |
| `schedule.daily_time` | `09:00` | Rerun `af init --install-schedule` after changing it |
| `schedule.at_logon` / `ac_power_only` | `true` | Task triggers and power condition |
| `schedule.paused` | `false` | Scheduled `run` and `weekly` exit without doing anything |
| `extract.inventory_roots` | `{}` | Inventory path overrides for tests |
| `extract.codex_command` | `[]` (auto) | Codex argument array. Auto searches for an installed executable. |
| `extract.gh_command` | `[]` (auto) | GitHub CLI argument array. Auto uses `gh` from PATH. |
| `extract.codex_model` | `gpt-6.2-sol` | Candidate verification model |
| `extract.tag_model` | `haiku` | Tag assignment and inventory summaries |
| `extract.vocab_model` | `sonnet` | Vocabulary and tag proposals |
| `extract.draft_model` / `draft_effort` | `opus` / `medium` | Candidate drafting model and effort |
| `extract.judge_model` | `sonnet` | Overlap judge and fallback verification |
| `extract.monthly_cap_usd` | `0` (none) | Optional monthly API-rate-equivalent spend cap |
| `extract.tag_batch` | `40` | Facets per tagging call |
| `extract.draft_phrases` | `30` | Most phrases shown per draft |
| `extract.redraft_change` | `0.25` | Share of evidence that must move before a tag is redrafted; `0` redrafts on any change |
| `extract.check_sessions` | `5` | Most sessions checked per candidate |
| `extract.weekly_day` / `weekly_time` | `MON` / `07:00` | Weekly schedule. Reinstall the Windows tasks or update the crontab after changing it. |

`--no-commit` on `export` or `run` skips git for one run. `AF_HOME` moves `~/.agent-factory`, which the tests use.

## Pause or remove

To pause a machine that will be away, set this in `~/.agent-factory/config.toml`:

```toml
[schedule]
paused = true
```

Scheduled `run` and `weekly` then exit at once, with no capture, sync, triage or model calls. Manual commands still work. Remove the line to resume. To stop the tasks from starting at all:

```powershell
schtasks /Change /TN agent-factory-run /DISABLE
```

```powershell
schtasks /Change /TN agent-factory-weekly /DISABLE
```

```powershell
schtasks /Change /TN agent-factory-run /ENABLE
```

```powershell
schtasks /Change /TN agent-factory-weekly /ENABLE
```

```powershell
schtasks /Delete /TN agent-factory-run /F
```

Removing `~/.agent-factory` deletes the raw exports and the machine identity. A new identity starts a new `machines/<id>/` folder, and the old folder stays in git.

## Known limitations

- The scheduled task runs in your session, so a PowerShell window briefly appears while it runs.
- claudex also indexes VS Code Copilot debug logs and state files under IDs such as `main`, `state` or `models`. They are not sessions, so anything whose ID does not match `export.session_id_pattern` (a UUID by default) is skipped and counted as non-session.
- agent-factory's own model calls are not analysed. Claude calls are not saved, and Codex checks run with `--ephemeral`. Export also skips any session whose working folder is under `AF_HOME`, and marks already captured ones as excluded, so triage, tagging and counts ignore them. Sessions captured before this rule existed are marked excluded on each machine's next export.
- When several files share one session ID (a VS Code chat and its editing state, or a Claude session and its subagents), claudex exports them as one JSON array. That is stored as a single version.
- Hook specs in `guidance/hooks/` are not built into working hooks yet, and Copilot gets a file to copy by hand.
