# agent-factory

**Stop telling your coding agents the same thing twice.**

agent-factory reads your past Claude Code, Codex, GitHub Copilot and Gemini CLI sessions, finds the corrections you keep repeating, and turns them into short rules and skills for your agents: `CLAUDE.md`, `AGENTS.md`, `GEMINI.md` and agent skills. You review every change in a pull request before any agent sees it.

## Why

You correct your agent: "run the tests before saying it's done." Next week, in another session or another agent, you say it again. Lessons from one session don't carry over to the next, to another agent, or to your other machines.

agent-factory closes that loop:

- **Learns from real sessions.** Every proposed rule shows its evidence: how many sessions and projects it came from. Weak patterns wait until they recur.
- **Works across agents.** One set of lessons, written into each agent's own instruction file and skills folder for Claude Code, Codex and Gemini CLI. Copilot gets a ready file to copy.
- **Works across machines.** Evidence from every machine is merged before anything is proposed.
- **You stay in control.** Nothing reaches your agents until you merge the approval PR. Edit or delete any line first.
- **Stays small.** At most 12 always-on rules (about 500 tokens per agent) and 8 on-demand skills, so your context isn't flooded.
- **Private by default.** Raw transcripts never leave the machine. Git only gets IDs, counts, hashes and short summaries.

## How it works

- **Daily:** captures new sessions on each machine with [claudex](https://github.com/utensils/claudex). Raw transcripts stay on the machine. Only metadata goes to git.
- **Weekly:** triages and tags sessions, then drafts and checks candidate rules. It merges evidence from every machine and opens one **approval PR** that changes `guidance/`.
- **You approve** by merging that PR. You can edit or delete any line first.
- **You apply** approved guidance to Claude, Codex and Gemini with `render --apply` or `sync --apply`.

Python 3.11, standard library only, nothing to install. Windows commands are below. On Linux or macOS, use `python3 af.py` and the crontab lines that `init` prints. Every command accepts `--json`.

> **Status: early.** Code and data are not split yet: each machine commits its capture metadata, evidence and approved guidance into this checkout and pushes to its remote. Run it from your own **private** copy, never from a public one.

Full reference: [docs/setup.md](docs/setup.md). Design: [docs/spec.md](docs/spec.md).

## Set up a new machine

### 1. Prerequisites

| Need | Check | Install |
|---|---|---|
| Python 3.11 | `py -0` lists `-V:3.11` | `winget install --id Python.Python.3.11 -e` |
| git and GitHub CLI, signed in with push access | `gh auth status` | `winget install --id GitHub.cli -e`, then `gh auth login` |
| Claude Code, signed in (triage, tagging, drafting) | `claude --version` | [Claude Code](https://docs.claude.com/en/docs/claude-code) |
| Codex (candidate checks; falls back to Claude if missing) | Codex desktop app or `codex` on PATH | [Codex](https://developers.openai.com/codex) |
| claudex 0.15+ in WSL Debian (or native) | `wsl.exe -d Debian -e bash -lc "claudex --version"` | [Installing claudex in WSL](docs/setup.md#installing-claudex-in-wsl) |

claudex must see your Windows session folders. Point it at them in `~/.claudex/config.json` inside WSL ([example](docs/setup.md#installing-claudex-in-wsl)), then check:

```powershell
wsl.exe -d Debian -e bash -lc "claudex index && claudex providers"
```

### 2. Clone

```powershell
gh repo clone Kabuswe/agent-factory-tool "$HOME\Projects\agent-factory"
```

```powershell
cd "$HOME\Projects\agent-factory"
```

### 3. Private salt

Project paths go to git only as salted hashes, so every machine must use the same salt. It lives in `~/.agent-factory/config.toml`, which is never committed.

- **Another machine already runs agent-factory:** copy its `~/.agent-factory/config.toml` here over a private channel (USB, password manager, scp).
- **This is the first machine:** create the file:

```powershell
py -3.11 -c "import secrets,pathlib; h=pathlib.Path.home()/'.agent-factory'; h.mkdir(exist_ok=True); (h/'config.toml').write_text('[projects]\nsalt = \"'+secrets.token_hex(32)+'\"\nallow = []\n')"
```

### 4. Initialise and schedule

```powershell
py -3.11 af.py init --install-schedule
```

This creates the machine identity, registers two tasks and prints the doctor report. Fix anything that fails; each line gives its fix command. Both tasks run on AC power only and catch up after missed starts.

| Task | When | Does |
|---|---|---|
| `agent-factory-run` | Daily 09:00 and at logon | Capture, guidance sync preview, `STATUS.md` |
| `agent-factory-weekly` | Monday 07:00 | Triage, tag, draft, check, ingest, approval PR |

### 5. First runs

Start the capture now instead of waiting for 09:00:

```powershell
schtasks /Run /TN agent-factory-run
```

The first capture runs 200 sessions per run, so a large history takes several runs. Then start the first weekly run:

```powershell
py -3.11 af.py weekly
```

The first weekly run is the expensive one. It triages every session, then drafts about one candidate per tag. When a Claude plan limit is reached, it stops cleanly and publishes what it finished. Run the same command again after the window resets, and it continues where it stopped. After that, weeks only process new sessions and redraft tags whose evidence changed materially.

### 6. Verify

```powershell
py -3.11 af.py doctor
```

```powershell
py -3.11 af.py status
```

Every doctor line should be `pass`. `STATUS.md` shows each machine's last run, queue, failures, candidates, monthly cost and the open approval PR.

## The weekly cycle

1. **Monday:** each machine's weekly run publishes its candidates. Ingest merges them across machines, and compose writes `guidance/` under a fixed budget:
   - at most 12 always-on rules, about 500 tokens per agent;
   - at most 8 skills.
2. **Review the approval PR.** Start with `guidance/README.md` in the diff.
   - **Merge** to approve.
   - **Reword** any line freely: your wording is kept.
   - **Reject** by deleting a rule, practice line, skill folder or tag file before merging. Rejected items are not proposed again.
   - **Close** without merging to reject nothing; the same items come back next week.
3. **Apply on each machine:**

```powershell
git pull
```

```powershell
py -3.11 af.py render
```

```powershell
py -3.11 af.py render --apply
```

`render` writes a preview under `~/.agent-factory/render-preview/` and lists the files it would change. `--apply` writes:
- the rules between `<!-- agent-factory:begin -->` and `<!-- agent-factory:end -->` in `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md` and `~/.gemini/GEMINI.md`;
- skills to `af-<name>` folders under `~/.claude/skills`, `~/.codex/skills` and `~/.gemini/config/skills`;
- Copilot's rules to `~/.agent-factory/render/copilot-instructions.md`, to copy by hand.

Text outside the markers is never touched. Every changed file is backed up to `~/.agent-factory/backups/<time>/` first.

To apply from a verified release instead, use `sync`. The daily run already previews it, and you can roll back:

```powershell
py -3.11 af.py sync --apply
```

```powershell
py -3.11 af.py sync --rollback
```

```powershell
py -3.11 af.py sync --resume
```

`--rollback` restores the previous release and pins it on this machine. `--resume` removes that pin.

## Manage

| Task | Command |
|---|---|
| Health check with fixes | `py -3.11 af.py doctor` |
| Refresh `STATUS.md` | `py -3.11 af.py status` |
| Capture now | `py -3.11 af.py run` |
| Weekly run now, or resume after a plan limit | `py -3.11 af.py weekly` |
| Weekly run without git or PR steps, tagging at most 50 facets | `py -3.11 af.py weekly --no-commit --limit 50` |
| Check `guidance/` against budget, privacy and registry | `py -3.11 af.py lint` |
| Measure triage cost on a sample; report; estimate the backlog | `py -3.11 af.py triage --sample 100`, `--report`, `--estimate` |
| Skill and tool-call coverage (local, no model calls) | `py -3.11 af.py skill-traces --report` |
| Recent log | `Get-Content machines\<id>\log-$(Get-Date -Format yyyy-MM).jsonl -Tail 20` |
| Run the tests | `py -3.11 -m unittest` |

### Pause a machine (away, travelling, offline)

Add this to `~/.agent-factory/config.toml`. Scheduled `run` and `weekly` then exit at once, with no capture, sync, triage or model calls:

```toml
[schedule]
paused = true
```

To also stop the tasks from starting, disable them:

```powershell
schtasks /Change /TN agent-factory-run /DISABLE
```

```powershell
schtasks /Change /TN agent-factory-weekly /DISABLE
```

To resume, delete the `[schedule]` block, run the same two commands with `/ENABLE`, then `py -3.11 af.py run`.

### Settings worth knowing

Override any key from [config/defaults.toml](config/defaults.toml) in `~/.agent-factory/config.toml`.

| Key | Default | Use |
|---|---|---|
| `projects.allow` | `[]` | Path fragments whose folder names are published instead of hashes |
| `export.max_items_per_run` | `200` | Raise temporarily to finish a first capture sooner |
| `schedule.paused` | `false` | Pause scheduled runs on this machine |
| `extract.redraft_change` | `0.25` | Share of evidence that must change before a tag is redrafted |
| `extract.monthly_cap_usd` | `0` (none) | Optional spend cap; plan limits already stop runs cleanly |
| `sync.auto_apply` | `false` | Let the daily run apply verified releases |

## Where things live

| Path | Holds | In git |
|---|---|---|
| `~/.agent-factory/` (`AF_HOME`) | Salt, machine identity, raw transcripts, facets, tags, backups | Never |
| `machines/<id>/` | Per-machine capture log, counts, candidates, logs | Pushed by each run |
| `prompts/tags.json` | Shared tag list | Yes |
| `registry/` | Evidence items, decisions, rejections | Yes |
| `guidance/` | What tunes your agents: `core.md`, `skills/`, `hooks/`, `practices.md`, `README.md` | Yes, changed only through the approval PR |

## Privacy

- Git holds session IDs, dates, counts, models, hashes and evidence summaries. Records, messages, paths, command output and raw transcripts stay under `AF_HOME`.
- agent-factory's own model calls are never analysed: Claude calls are not saved, and Codex checks run ephemeral.
- Never commit `~/.agent-factory/config.toml`, and keep `AF_HOME` outside this checkout.

Recovery steps for every failure mode: [docs/setup.md#recovery](docs/setup.md#recovery).

## Something not working the way you want?

[Open an issue](../../issues/new). Say what you expected and what happened. For setup problems, paste the output of `py -3.11 af.py doctor --json`. Requests are welcome too.
