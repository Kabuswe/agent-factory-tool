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

![Your sessions are captured daily, rules are drafted weekly, you approve the PR, and sync --apply writes them into your agents.](docs/assets/diagrams/weekly-loop.svg)

- **Daily:** captures new sessions on each machine with [claudex](https://github.com/utensils/claudex). Raw transcripts stay on the machine. Only metadata goes to git.
- **Weekly:** triages and tags sessions, then drafts and checks candidate rules. It merges evidence from every machine and opens one **approval PR** that changes `guidance/`.
- **You approve** by merging that PR. You can edit or delete any line first.
- **You apply** approved guidance to Claude, Codex and Gemini with `render --apply` or `sync --apply`.

## What it doesn't do

- It doesn't change anything without your approval. Nothing reaches your agents until you merge the PR and run `sync --apply`.
- It doesn't send transcripts to git. Git gets only IDs, dates, counts, hashes and short summaries.
- It doesn't touch text outside its own markers in your agent files.
- It doesn't run without Claude Code. Claude does the triage and drafting, on your own plan.
- It doesn't build hooks yet, and Copilot rules are a file you copy by hand.
- It isn't built for teams yet: one person, several machines.

## Requirements

- Python 3.11 or later, standard library only
- git and GitHub CLI, signed in: `gh auth status`
- Claude Code, signed in: `claude --version`
- [claudex](https://github.com/utensils/claudex) 0.15+. It has no Windows build, so on Windows it runs inside WSL: [Windows steps](docs/setup.md#installing-claudex-in-wsl), [Linux and macOS steps](docs/setup.md#installing-claudex-on-linux-or-macos)
- Optional: Codex, for checking drafts. Falls back to Claude.

## By operating system

| | Windows | Linux | macOS |
|---|---|---|---|
| Run the tool with | `python af.py` | `python3 af.py` | `python3 af.py` |
| claudex runs | inside WSL; `init` points it at your session folders | natively | natively |
| Schedule | `init --install-schedule` creates the tasks | `init` prints two crontab lines; you add them | same as Linux |
| Missed runs (machine off or asleep) | caught up at next start | skipped; the next run captures what was missed | same as Linux |
| Tested | yes, daily use | yes, Ubuntu 24.04 | not yet: [tell us](https://github.com/Kabuswe/agent-factory-tool/issues/new/choose) what breaks |

## Set up on Windows

Install claudex in WSL first: [steps](docs/setup.md#installing-claudex-in-wsl). Check `python --version` shows 3.11 or later; if it doesn't, use `py -3.11` in place of `python`.

```powershell
gh repo clone Kabuswe/agent-factory-tool "$HOME\Projects\agent-factory"
```

```powershell
cd "$HOME\Projects\agent-factory"
```

```powershell
python af.py init --data "$HOME\Projects\agent-guidance" --install-schedule
```

```powershell
gh repo create agent-guidance --private --source "$HOME\Projects\agent-guidance" --push
```

## Set up on Linux

Install git, the GitHub CLI and Python 3.11+ from your package manager, then claudex: [steps](docs/setup.md#installing-claudex-on-linux-or-macos).

```bash
gh repo clone Kabuswe/agent-factory-tool ~/Projects/agent-factory
cd ~/Projects/agent-factory
python3 af.py init --data ~/Projects/agent-guidance
gh repo create agent-guidance --private --source ~/Projects/agent-guidance --push
crontab -e    # paste the two lines init printed under "Crontab lines"
```

## Set up on macOS

Not tested yet. The steps match Linux, with these differences:

```bash
brew install git gh python@3.12 rust
```

- Install claudex with cargo: [steps](docs/setup.md#installing-claudex-on-linux-or-macos).
- Keep both folders out of `Documents`, `Desktop` and `Downloads`. macOS blocks cron from reading them unless you give `/usr/sbin/cron` Full Disk Access (System Settings > Privacy & Security).
- cron doesn't run while the Mac sleeps. The next run captures what it missed.

## What `init` does

- Creates your private data repo at the folder you name, and remembers it. Never overwrites existing files.
- Creates your private salt. Project paths reach git only as salted hashes.
- On Windows, points claudex in WSL at your session folders.
- Schedules the daily capture and weekly run (Windows), or prints the crontab lines (Linux, macOS).
- Runs a health check. Fix any line that fails: each prints the fix for your system. Then follow the "Next" lines.

**Second machine:** first copy `~/.agent-factory/config.toml` from the first machine over a private channel (USB, password manager), clone the data repo, then run the same `init` with its folder. `init` refuses to make a new salt once another machine has one, so hashes always match.

Every command accepts `--json`. The commands below use the Windows form; on Linux and macOS, write `python3` instead of `python`.

## Use it

| When | Command | What it does |
|---|---|---|
| Daily, automatic | `python af.py run` | Captures new sessions |
| Weekly, automatic | `python af.py weekly` | Drafts rules and opens the approval PR. Run again to resume after a plan limit |
| Before the first weekly run | `python af.py triage --estimate` | Estimates the cost of a large history, without model calls |
| After you merge the PR | `python af.py sync --apply` | Writes the new rules and skills into your agents, with a backup |
| Undo the last apply | `python af.py sync --rollback` | Restores the previous release and pins it |
| Unpin | `python af.py sync --resume` | Goes back to the latest release |
| Is it working? | `python af.py usage` | Which skills loaded and which rules cut their target problems |
| Anything wrong | `python af.py doctor` | Checks setup and prints fixes |
| Where things stand | `python af.py status` | Updates `STATUS.md` in the data repo |

## Review the approval PR

- **Merge** to approve.
- **Edit** any line. Your wording is kept.
- **Delete** a rule or skill to reject it. It won't come back.
- **Close** to skip this week.

The PR also shows **Guidance in use**: work days each skill loaded, and whether each rule's target problems got rarer. A work day is one project on one day, whichever agents worked on it. Agents whose traces can't show this are listed as "not measured".

## Where things live

![Code is public, raw transcripts and the salt stay on your machine, and only metadata reaches your private data repo.](docs/assets/diagrams/what-goes-where.svg)

| Path | Holds | In git |
|---|---|---|
| This repo | Code, prompts, defaults, tests | Public tool |
| Your data repo | `guidance/`, `machines/`, `registry/`, your tag list, `STATUS.md` | Private |
| `~/.agent-factory/` | Salt, machine identity, raw transcripts, backups | Never |

## More

- [All docs](docs/README.md)
- [Setup, recovery and configuration](docs/setup.md)
- [How it works](docs/spec.md)
- [Security and privacy](SECURITY.md)
- [Contributing](CONTRIBUTING.md)

## Something not working the way you want?

[Open an issue](https://github.com/Kabuswe/agent-factory-tool/issues/new/choose). Say what you expected and what happened. For setup problems, paste the output of `python af.py doctor --json` (`python3 af.py doctor --json` on Linux and macOS), with your user name removed from paths. Requests are welcome too.
