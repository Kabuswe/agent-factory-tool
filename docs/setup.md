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

These steps use Windows PowerShell. For other systems, follow the [Linux and macOS instructions](#linux-and-macos). If you already have a private guidance repository, [add this machine](#adding-another-machine) instead.

1. **Prerequisites.** Each one is checked by `python af.py doctor`, which prints the fix command for anything missing.
   - git, and the GitHub CLI signed in: `gh auth login`
   - Python 3.11 or later. On Windows the scheduled task runs `af.ps1`, which calls `py -3.11` when the `py` launcher exists, so `py -0` must list `-V:3.11`. A 3.11 registered under another name (for example `Astral/CPython3.11.15` from uv) does not count: `winget install --id Python.Python.3.11 -e`
   - claudex 0.15 or later: native on PATH, or in WSL on Windows (your default distro unless `claudex.wsl_distro` is set). See [Installing claudex in WSL](#installing-claudex-in-wsl).
   - Sign in to one [supported model CLI](model-routes.md). Choose OpenCode, Codex, Claude Code, Gemini CLI, Grok Build or Hermes Agent.

2. **Clone the tool.**

   ```powershell
   gh repo clone Kabuswe/agent-factory-tool "$HOME\Projects\agent-factory"
   Set-Location "$HOME\Projects\agent-factory"
   ```

3. **Initialise, create the data repo and install the schedule.** Use the [optional Ink wizard](#interactive-terminal-setup) or run the Python prompts below.

   ```powershell
   python af.py init --data "$HOME\Projects\agent-guidance" --install-schedule
   ```

   Choose the [provider, model and optional fallback](#model-selection-and-recovery). Then choose a [trace file limit](#choose-a-trace-size-limit). Press Enter for **16 MiB** on a new machine. For unattended setup, add `--primary codex --model gpt-6.2-sol --fallback none --trace-max-mib 16` and substitute a model your account can access.

   Setup creates the private Git repo and remembers its path. Existing files are preserved. It creates a machine identity and a private salt in `~/.agent-factory/config.toml`. On Windows it also creates the WSL claudex configuration if missing.

   With `--install-schedule`, Windows registers daily capture at 09:00 and at logon, plus weekly review on Monday at 07:00. Both tasks run on AC power and catch up after missed starts. Setup finishes with live doctor checks. On a new repo, the remote check can fail until you complete step 4.

   Optionally, add path fragments to `projects.allow` in `~/.agent-factory/config.toml` to publish those projects' folder names instead of hashes.

4. **Give the data repo a private remote.**

   ```powershell
   gh repo create agent-guidance --private --source "$HOME\Projects\agent-guidance" --push
   ```

   The data repo's CI uses the public tool to check proposed changes.

5. **Start the first run now** instead of waiting for 09:00.

   ```powershell
   schtasks /Run /TN agent-factory-run
   ```

6. **Verify the setup.** Follow [Checking a machine](#checking-a-machine). After the first capture finishes, [compare trace limits](#choose-a-trace-size-limit) to check how many files fit.

## Interactive terminal setup

After cloning, install the optional interface with Node.js 22+ and npm. From the tool checkout, use the following commands in place of the usual Windows initialization step.

```powershell
npm ci --prefix onboarding
python af.py init --ink --data "$HOME\Projects\agent-guidance" --install-schedule
```

On Linux or macOS, use `python3 af.py init --ink --data "$HOME/Projects/agent-guidance"`. Add the cron entries printed after setup if you want scheduled runs. Keep your private data folder outside the tool checkout. If `AF_DATA` is set, use that same location.

These screenshots were captured from the running terminal wizard using example provider availability, model IDs and a sample path. The selections on your machine may differ.

### 1. Choose a provider and model

![OpenCode selected as primary](assets/onboarding/primary.png)

![Browse provider and model IDs](assets/onboarding/model.png)

Use the arrow keys to choose a CLI and press Enter. Browse saved or discovered model IDs with Up and Down. OpenCode and Hermes take `provider/model`. On the next screen, type a model ID to replace the displayed value or press Enter to keep it. Use Ctrl+U to clear an entry. A detected CLI still needs a working sign-in and model access.

### 2. Decide what happens on failure

![Codex selected as the fallback for OpenCode](assets/onboarding/fallback.png)

Choose **No fallback** or select a second provider and enter its model ID. Two models on one provider are allowed if the IDs differ. Selected providers may receive session data when you run analysis.

![Arrange OpenCode and Codex](assets/onboarding/routes.png)

On the order screen, use Up and Down to select a route, Left and Right to move it, `a` to add and `x` to remove. The first entry becomes primary. Press Enter to continue.

### 3. Set the local trace limit

![Trace size screen with 64 MiB entered as an example](assets/onboarding/limit.png)

A fresh setup starts at 16 MiB. Higher limits can include larger traces and use more memory. The wizard shows a lower effective cap if the configured byte ceiling applies. This setting does not change model prompt sizes.

### 4. Review before saving

![Review showing the primary and fallback models, trace size, private folder and scheduling choice](assets/onboarding/review.png)

Press Esc to go back, or Ctrl+C to cancel before you save. Enter on this last screen hands the selections to Python for validation, local setup and live checks. Scheduling follows the command flags. Continue with the remaining [first machine steps](#first-machine). Use `python af.py models configure` to change providers later and `python af.py models test` to check availability.

For an ordinary terminal without Node, omit `--ink`. For scripts, use the existing non-interactive flags. Combining `--ink` with `--json`, explicit model choices or `--trace-max-mib` is rejected to avoid overriding your inputs.

## Adding another machine

1. **Copy `~/.agent-factory/config.toml` from an existing machine** over a private channel (USB, password manager, scp). Never commit it. Every machine must share the salt so the same project gets the same hash everywhere. `init` refuses to create a new salt once another machine has published one, and `doctor` fails if salts differ.
2. Clone the tool and your data repo.
3. From the tool folder, run `python af.py init --data "$HOME/Projects/agent-guidance" --install-schedule` on Windows, using the path to your cloned data repo. On Linux or macOS, use `python3`, omit `--install-schedule` and add the printed cron entries. Run `python af.py models test` (`python3 af.py models test` on Linux or macOS) to check access on this machine.

## Linux and macOS

For a first installation, use Python 3.11+, Git and the GitHub CLI. Sign in to GitHub with `gh auth login` and authenticate one [supported model CLI](model-routes.md). If you already have a guidance repository, follow [Adding another machine](#adding-another-machine).

**macOS is untested.** With Homebrew, install the prerequisites using `brew install git gh python@3.12 rust`. Check `python3 --version` before continuing.

1. [Install claudex](#installing-claudex-on-linux-or-macos) version 0.15 or later.
2. Clone the tool and create your local guidance repository. To use the [Ink wizard](#interactive-terminal-setup), run `npm ci --prefix onboarding` from the tool folder and add `--ink` to the `init` command.

   ```bash
   gh repo clone Kabuswe/agent-factory-tool "$HOME/Projects/agent-factory"
   cd "$HOME/Projects/agent-factory"
   python3 af.py init --data "$HOME/Projects/agent-guidance"
   ```

3. Save the two cron lines printed by `init`. The remote check may fail until you create the private GitHub repository. Once initialization has created the local repository and its first commit, run the following commands.

   ```bash
   gh repo create agent-guidance --private --source "$HOME/Projects/agent-guidance" --push
   python3 af.py doctor
   ```

4. For automatic capture and weekly review, open `crontab -e` and paste the two lines. Run `python3 af.py run` to start the first capture now.

### Scheduling on Linux and macOS

- The cron entries call the `af` launcher in the tool folder. The Windows flag `--install-schedule` only prints a reminder on these systems.
- cron skips runs while the machine is off or asleep. Capture is incremental, so the next run picks up what was missed.
- On macOS, keep the tool and data repo folders out of `Documents`, `Desktop` and `Downloads`, or give `/usr/sbin/cron` Full Disk Access in System Settings > Privacy & Security. Otherwise macOS blocks cron from reading them.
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
2. **Sync** checks for approved guidance when enabled. By default it previews changes. Set `auto_apply = true` under `[sync]` only if you want scheduled runs to install updates.
3. **Status** regenerates `STATUS.md` from every machine's folder.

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
| Plan limit reached with no available fallback | Remaining model work waits and finished work is published | Run `python af.py weekly` again after the window resets |
| Optional spend cap reached (only if `extract.monthly_cap_usd` is set) | Remaining extract model work waits and finished work is published | Wait for the next month, or raise or remove the cap |
| Selected model unavailable | The configured fallback can take over | Check live access with `python af.py models test` |
| Weekly run started from a branch other than `main` | Candidates are pushed to that branch and ingest on `main` never sees them | Switch the checkout to `main`, pull, run `python af.py weekly` again |
| Item held for a conflict | The item stays out of the approval PR and STATUS.md shows the reason | Review the held item in `registry/items/` and resolve the conflicting guidance |

## Choose a trace size limit

The local scanner reads each raw session into memory and parses its JSON to identify tool and skill activity. Large files can take longer to parse and occupy several times their file size in memory. Start at **16 MiB**. Try **32 or 64 MiB** if long sessions are often excluded. Files above the limit stay on disk, so you can include them later without capturing them again.

After the first capture, compare two reports.

```sh
python af.py skill-traces --report --json
python af.py skill-traces --report --trace-max-mib 64 --json
```

Compare `raw_files.available`, `raw_files.oversize` and `pending`. A missing count means zero. `pending` counts files eligible for a new scan. Reports check file sizes and cached traces without opening raw exports, changing settings or calling a model. Raising the limit can make more files eligible. Whether they contain usable tool events depends on the capture format.

To save a new limit after setup, run `python af.py init --trace-max-mib 64`. This keeps your saved models and reruns the live doctor checks, which can use quota. To change only the setting, edit the existing section in `~/.agent-factory/config.toml` or add it once.

```toml
[skill_traces]
max_raw_mib = 64
```

Use a whole number from 1 to 256. The effective per-file limit is the smaller of this setting and `triage.max_raw_bytes` (default 256 MiB). `raw_limit_bytes` shows the effective value. Daily capture, the triage file limit and model prompt sizes stay unchanged.

Weekly usage collection picks up the saved limit. For an immediate local scan, run `python af.py skill-traces --scan-limit 5`. On `skill-traces`, `--trace-max-mib` applies to that command only. Scans reuse cached results and check a 256 MiB read budget and a 60-second time budget between files. Rerun to continue pending work.

## Connect Raven-1 through OpenRouter

This optional evaluator checks for tool failures without a recorded recovery. It uses the [OpenRouter Decisions API](https://openrouter.ai/langchain/raven-1). Your normal generation provider, fallback, daily capture and weekly jobs stay unchanged.

1. [Create an OpenRouter key](https://openrouter.ai/settings/keys). Keep it out of chat, shell commands, Git and TOML.
2. Run `python setup_raven.py` from the tool checkout. With Windows and Tk, click **Paste key** or press Ctrl+V in the masked field. Check the character count and choose **Verify and save**. In a terminal, press Enter to retain each displayed value. A blank key keeps the existing credential. Use `python setup_raven.py --terminal` to force terminal setup.
3. Keep `langchain/raven-1:free` and the 45-second timeout or explicitly choose the standard route, which can incur charges. Setup sends a synthetic example to verify access before storing a new key. It updates only `model` and `timeout_s` under `[openrouter]` in `AF_HOME/config.toml`.
4. Run `python af.py raven status` for local settings or `python af.py raven test` for a live synthetic check. With `[openrouter]` configured, `doctor` performs the same check and warns if it fails. Missing keys, quota limits or an unavailable free route do not switch to a paid model.

An existing `OPENROUTER_API_KEY` environment variable takes precedence. Leave the key field blank to use it. Otherwise Windows uses user-bound DPAPI encryption for `AF_HOME/openrouter.dpapi`. On macOS and Linux an entered key is stored unencrypted in `AF_HOME/openrouter.key` with owner-only permissions. Use an environment variable to avoid storing a local key file. Never share the key file when copying preferences to another machine.

### Preview and evaluate

```sh
python af.py skill-traces --scan-limit 5
python af.py raven evaluate --sample 1 --json
```

The preview counts uncached evaluations for current, untruncated traces with an explicit failure. To send one event sequence to OpenRouter, run `python af.py raven evaluate --sample 1 --send --json`. Only event labels, component kinds and per-session component numbers are sent. Messages, commands, outputs, paths, hashes and session IDs stay local. Each selected session uses one request.

Scores and local source references are cached under `AF_HOME/raven/`. A high `unresolved_probability` suggests reviewing the original session. Partial traces may omit a successful recovery, and a later success on the same tool could belong to another task. These scores do not establish code quality or change guidance automatically.

### Review individual failures and retries

Run `python af.py skill-traces` until the pending count reaches zero or the reported limit needs attention. The first scan after an extractor update refreshes stale local snapshots within the existing time, disk and size limits. `python af.py skill-traces --report --json` lists per-provider execution and verification counts. Raw records stay on the machine that captured them.

Use `python af.py raven review --ambiguous --sample 5 --json` for a local preview. Add `--send` to submit up to five uncached batches of ten incidents each to the configured OpenRouter route. Charges may apply. Omit `--ambiguous` to include locally resolved cases and permission boundaries. The original session-level `raven evaluate` command remains separate.

The reviewer pairs Claude, Codex, Copilot and supported imported results with their calls and orders them by source position. It checks raw hashes and limits, skips truncated sessions and retains unsupported results as unknown. A session can qualify through a conflicting inner result alone. The extractor separates launch rejection from process failure, recognizes selected shell and test summaries, and records a nested Codex exit only for a complete process envelope. A nonzero exit can be an expected search miss. Generic returns, incomplete output and unsupported tools cannot prove success.

Matched retries share one incident within a stream. Different phases and explicit working directories stay separate. A similar filename or a successful unrelated command is weak evidence. A matching runner still cannot prove identical suite contents. Check the relevant revision and artifact before closing an issue.

Only fixed categories go into [Raven choice questions](https://raw.githubusercontent.com/langchain-ai/docs/main/src/snippets/langsmith/raven-1-questions.mdx). Commands, raw output, names, identifiers, hashes and paths stay local. Compare `local` against `decision`. Disagreements leave `triage` unknown. The cache is under `AF_HOME/raven/operations-v3/`. Older decisions remain intact. Cache identity includes the source version, selected evidence, model and prompt.

### Verify a command phase

Run one child process per phase. Use the working directory for the intended revision. The wrapper streams combined output and emits a final AF_VERIFY_V1 record with the phase, child exit, verdict and postcondition. It never executes a command read from a trace. A current or baseline failure exits nonzero even if the child reports success alongside a recognized failure summary.

```text
python af.py verify --phase current -- python -m unittest discover -s tests
python af.py verify --phase baseline --exists README.md -- python -m unittest tests.test_verification
python af.py verify --phase negative --expect-failure "AssertionError: regression witness" -- python -c "assert False, 'regression witness'"
```

Use `--absent` or `--exists` with the exact intended path. A negative control requires a nonzero exit and the specified literal in the output. Choose a unique assertion, review any other failures and keep comparison runs separate. This is an opt-in wrapper. No shell interception is installed.

### Challenge guidance before adoption

`python af.py raven challenge --json` previews six fixed synthetic counterexamples. Add `--send` to repeat them in forward and reverse order using two requests. Compare both votes with the expected result. Use disagreements to review the wording of a proposed rule. No user-written rule, trace or credential enters the challenge text. For the other ten synthetic cases use `python -m tests.raven_controls --send` from a checkout.

Share reviewed rules and skills through the versioned guidance bundle. Keep trace snapshots, local evidence and credentials outside the bundle. Each machine validates the release digest and retains its own configuration. After review and publication, run `python af.py sync` to check adoption and `python af.py sync --apply` to install the approved release on a receiving machine. Raven cannot promote a release, change schedules or edit live guidance.

New public data repositories include starter verification guidance and four portable AF skills. Existing releases keep their current bundle. Merge reviewed changes through the normal guidance release process.

## Triage baseline

Triage summarises eligible sessions with the selected model. Daily capture makes no model calls. Weekly runs catch up on untriaged sessions.

```powershell
python af.py triage --sample 100
```

Triages a stratified sample of 100 sessions by source and size. Rerunning resumes pending work.

```powershell
python af.py triage --report
```

Writes `machines/<id>/triage-report.md` with measured activity. Selections that include Codex or Gemini omit Claude cost projections.

```powershell
python af.py triage --estimate
```

Sizes the backlog without model calls and writes `machines/<id>/triage-estimate.json`. Unknown costs are null.

Facets stay in `~/.agent-factory/facets/` and never go to git. The `[triage]` keys in `config/defaults.toml` set the model, quotas and digest caps.

## Weekly extract and approvals

`agent-factory-weekly` runs Mondays at 07:00, on AC power, with catch-up after a missed start. It settles the previous approval PR, pulls shared changes, retags phrases marked `other` against newly approved tags, inventories installed guidance and catches up on triage. It builds the first vocabulary if needed, tags facets, proposes tags, counts evidence and drafts and checks candidates. It publishes the machine results, ingests candidates across machines, opens or updates the approval PR and refreshes `STATUS.md`.

### Model selection and recovery

Daily capture and guidance preview make no model calls. Antigravity exports retain tool calls, result text, statuses and errors under `AF_HOME`. The next capture refreshes old exports once. Background logs without a user request can show tool activity but are excluded from goal triage. An unlinked result never proves tool success.

The first interactive `init` asks for a primary provider, model ID and optional fallback pair. Choose `opencode`, `codex`, `claude`, `gemini`, `grok` or `hermes` and sign in with that CLI. See [model routes](model-routes.md) for OpenCode discovery, ordered fallbacks, session imports and guidance destinations. Claude is optional. Capture sources are independent of this choice. The same selection runs sample and full triage, weekly tagging, drafting, verification and composition. A candidate can be checked by the model that drafted it.

```sh
python af.py models list
python af.py models configure
python af.py models set --primary codex --model gpt-6.2-sol --fallback gemini --fallback-model auto
python af.py models test
python af.py models set --fallback none
```

For unattended setup, add `--primary codex --model gpt-6.2-sol --fallback none` to the normal `init` command. Use a model ID your account supports. The same flags work with `models set`, which also accepts partial changes. A second `init` keeps saved choices. Auto selection prefers an installed CLI with a saved or built-in default in Codex, Claude, Gemini, OpenCode, Grok and Hermes order. Supply an explicit model for a new CLI without a default. `--fallback auto` selects another installed CLI with a default, if available. Auto selection is saved once. Fallback defaults to off.

Preferences live in `~/.agent-factory/config.toml` (or `AF_HOME/config.toml`). You can edit them directly.

```toml
[models]
primary = "codex"
model = "gpt-6.2-sol"
fallback = "none"
fallback_model = ""
```

`models list` shows local installation and defaults. `models test`, `init` and `doctor` send a small structured arithmetic prompt to each selected model, with a 60 second request timeout per model. These checks can use quota. They send no session data. A failed route warns when another route works. If none works the model check fails. Check sign-in, plan access and the exact model ID. The next scheduled run reads saved changes automatically.

Selecting a fallback permits it to receive the same work, including session evidence. On service errors, access failures, timeouts or limits, routing advances in order and keeps the working route for the rest of the run. The next invocation starts with the primary again. Malformed replies do not trigger replay. Gemini verification uses bounded message excerpts and requires a CLI supporting `--admin-policy`. Review your CLI's own retention settings. `AF_HOME/model-routing.jsonl` records attempts without prompt or reply text.

`[models]` overrides legacy Claude stage aliases and `extract.codex_fallback`. Older installations without a selection can use `models configure` to migrate. The optional `extract.monthly_cap_usd` applies to recorded Claude costs. Codex usage is tracked in tokens. The cap cannot enforce a dollar budget for providers without cost data.

On Windows, rerun `python af.py init --install-schedule` to update an existing launcher. The scheduled tasks run non-interactively. Check `AF_HOME/scheduled-run.jsonl` and `AF_HOME/scheduled-weekly.jsonl` for start and exit records. A start without an exit can indicate interruption. Compare the timestamps with the machine log. An incomplete weekly run returns a nonzero exit code and preserves the previous weekly success time. Resume with `python af.py weekly` once the failure is resolved.

### Enabling extract on a machine

Either machine can run extract first; the order does not matter.

1. **Run from `main`.** The weekly run pushes this machine's results to the branch the checkout is on, while ingest and the approval PR work against the default branch. A checkout on any other branch splits the two. Check with `git branch --show-current`, then `git pull`.
2. **Prerequisites.** Run `python af.py doctor` and check model access, `gh` and `tags`.
   - At least one selected model should pass the live check.
   - `gh auth login` with push access to this repository;
   - a valid `prompts/tags.json`.
3. **Schedule.** `python af.py init --install-schedule` registers `agent-factory-weekly` next to the daily task.
4. **First run.** `python af.py weekly`, or wait for Monday 07:00.
   - **Tag list.** If `prompts/tags.json` already has tags, the machine tags against them. Do not rebuild it: every machine must share one list.
   - **Triage.** The run first triages any sessions without a facet.

**The first weekly review may use substantial model quota.** Run `python af.py triage --estimate` to size the backlog without model calls. Drafting and checking proposals use additional quota.
- When all selected models reach their limits, resume with `python af.py weekly` after access returns.

Later weeks only redraft a tag on its first correction, or when its parents, projects or corrected sessions moved by `extract.redraft_change` (25%) since its last draft. Ingest still recounts evidence for every item.

### Guidance and the approval PR

After collecting evidence, the selected model drafts the contents of `guidance/` from approved items and eligible suggestions. The default limits keep the guidance short.

| File | What it is | Loaded by |
|---|---|---|
| `guidance/README.md` | Generated overview: per agent, the always-on rules and tokens used against the budget, the skills, hook specs, practices and waiting items, each with its evidence | You |
| `guidance/core.md` | Always-on rules, one line each, grouped by theme; at most 12 rules and about 500 tokens per agent | Each configured agent that reads the rule |
| `guidance/skills/<name>/SKILL.md` | Themed procedures with a checklist and short invented examples; at most 8 | An agent, when the description matches the task |
| `guidance/hooks/<name>.md` | Enforcement specs; not active until built | Nobody yet |
| `guidance/practices.md` | Advice for you | You |

Every rule and practice line ends with a comment such as `<!-- af: verify-before-claiming-done | agents: claude, codex -->`. It links the text to the items, and so the evidence, behind it.

The approval PR is a diff of `guidance/` plus any proposed tags in `approvals/tags/`. Start with its README. Merge to approve. Reword any line or skill freely: your wording is kept. To reject, delete the rule or practice line, the skill folder or the hook file (or a tag file) before merging; the items it carried are recorded in `registry/rejected.jsonl` and not proposed again. Items listed under Waiting stay candidates and are reconsidered when the guidance is next composed. Closing the PR without merging rejects nothing.

The **Guidance in use** section shows which skills loaded and how often the problems targeted by rules appeared before and after adoption. A work day means one project on one day across all agents. Missing trace data limits what can be measured. A drop in frequency alone cannot establish that the rule caused it. Run `python af.py usage` to see the report locally.

`python af.py lint` checks `guidance/` against the budget, privacy and the registry.

### Rendering into your agents

After merging, run `python af.py sync` to preview the remote release with default settings. Run `python af.py sync --apply` on each machine to install it. To restore a previous saved release, use `python af.py sync --rollback`. This pins that release until you run `python af.py sync --resume`. [Configure additional destinations for OpenCode, Grok and Hermes](model-routes.md#share-approved-guidance).

`python af.py render` previews what each agent's own files would contain once the approved `guidance/` on `main` is applied. It writes the preview under `AF_HOME/render-preview/` and lists the files it would change. `python af.py render --apply` writes them:

- `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md` and `~/.gemini/GEMINI.md` contain the always-on rules for that agent, between `<!-- agent-factory:begin -->` and `<!-- agent-factory:end -->`. Everything outside the markers is kept.
- `~/.claude/skills/`, `~/.codex/skills/` and `~/.gemini/config/skills/` each receive one `af-<name>/` folder per skill. Render creates and removes only `af-` folders.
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
| `skill_traces.max_raw_mib` | `16` | Maximum MiB per raw export for local tool and skill analysis |
| `triage.max_raw_bytes` | `268435456` | Upper bound in bytes for triage and trace scanning |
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

- Older Windows tasks may still show a PowerShell window. Run `python af.py init --install-schedule` to update both tasks to use the hidden launcher.
- claudex also indexes VS Code Copilot debug logs and state files under IDs such as `main`, `state` or `models`. They are not sessions, so anything whose ID does not match `export.session_id_pattern` (a UUID by default) is skipped and counted as non-session.
- Claude uses no session persistence and Codex runs ephemeral. Check Gemini CLI history settings if you select Gemini.
- When several files share one session ID (a VS Code chat and its editing state, or a Claude session and its subagents), claudex exports them as one JSON array. That is stored as a single version.
- Hook specs in `guidance/hooks/` are not built into working hooks yet, and Copilot gets a file to copy by hand.
