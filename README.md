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
- [claudex](https://github.com/utensils/claudex) 0.15+. It has no Windows build, so on Windows it runs inside WSL: [install steps](docs/setup.md#installing-claudex-in-wsl)
- Optional: Codex, for checking drafts. Falls back to Claude.

## Set up

```powershell
gh repo clone Kabuswe/agent-factory-tool "$HOME\Projects\agent-factory"
```

```powershell
cd "$HOME\Projects\agent-factory"
```

```powershell
py -3.11 af.py init --data "$HOME\Projects\agent-guidance" --install-schedule
```

`init` does the setup for you:

- creates your private data repo at the folder you name, and remembers it;
- creates your private salt (project paths reach git only as salted hashes);
- on Windows, points claudex in WSL at your session folders;
- schedules a daily capture and a weekly run, then runs a health check. Fix any line that fails: each one prints its fix.

Then give the data repo a private remote:

```powershell
gh repo create agent-guidance --private --source "$HOME\Projects\agent-guidance" --push
```

**Second machine:** first copy `~/.agent-factory/config.toml` from the first machine over a private channel (USB, password manager), clone the data repo, then run the same `init` with its folder. `init` refuses to make a new salt once another machine has one, so hashes always match.

On Linux and macOS, use `python3 af.py`. Every command accepts `--json`.

## Use it

| When | Command | What it does |
|---|---|---|
| Daily, automatic | `py -3.11 af.py run` | Captures new sessions |
| Weekly, automatic | `py -3.11 af.py weekly` | Drafts rules and opens the approval PR. Run again to resume after a plan limit |
| Before the first weekly run | `py -3.11 af.py triage --estimate` | Estimates the cost of a large history, without model calls |
| After you merge the PR | `py -3.11 af.py sync --apply` | Writes the new rules and skills into your agents, with a backup |
| Undo the last apply | `py -3.11 af.py sync --rollback` | Restores the previous release and pins it |
| Unpin | `py -3.11 af.py sync --resume` | Goes back to the latest release |
| Is it working? | `py -3.11 af.py usage` | Which skills loaded and which rules cut their target problems |
| Anything wrong | `py -3.11 af.py doctor` | Checks setup and prints fixes |
| Where things stand | `py -3.11 af.py status` | Updates `STATUS.md` in the data repo |

## Review the approval PR

- **Merge** to approve.
- **Edit** any line. Your wording is kept.
- **Delete** a rule or skill to reject it. It won't come back.
- **Close** to skip this week.

The PR also shows **Guidance in use**: work days each skill loaded, and whether each rule's target problems got rarer. A work day is one project on one day, whichever agents worked on it. Agents whose traces can't show this are listed as "not measured".

## Where things live

| Path | Holds | In git |
|---|---|---|
| This repo | Code, prompts, defaults, tests | Public tool |
| Your data repo | `guidance/`, `machines/`, `registry/`, your tag list, `STATUS.md` | Private |
| `~/.agent-factory/` | Salt, machine identity, raw transcripts, backups | Never |

## More

- [Setup, recovery and configuration](docs/setup.md)
- [How it works](docs/spec.md)
- [Security and privacy](SECURITY.md)
- [Contributing](CONTRIBUTING.md)

## Something not working the way you want?

[Open an issue](https://github.com/Kabuswe/agent-factory-tool/issues/new/choose). Say what you expected and what happened. For setup problems, paste the output of `py -3.11 af.py doctor --json`. Requests are welcome too.
