# agent-factory documentation

Use agent-factory to turn recurring corrections into guidance you can reuse across your coding agents. It’s designed for one person working on one or more machines.

## Set up

1. Follow the [Windows](setup.md#first-machine) or [Linux and macOS](setup.md#linux-and-macos) guide. You’ll need Python 3.11+, Git, the GitHub CLI, [claudex](https://github.com/utensils/claudex) and a signed-in model CLI.
2. Choose a model and optional fallbacks using the Python prompts or the [interactive terminal wizard](setup.md#interactive-terminal-setup). Claude is optional.
3. [Check the first capture](setup.md#checking-a-machine). To share approved guidance, [add another machine](setup.md#adding-another-machine) using the same private data repository.

## Review and apply suggestions

Daily capture indexes changed sessions without calling a model. The weekly run combines evidence across machines and proposes changes when it finds enough support.

Open the pull request in your **private data repository** and start with `guidance/README.md`. Edit the wording, remove suggestions you want to reject, then merge to approve the rest. Close without merging to skip this review. [How approvals work](setup.md#guidance-and-the-approval-pr)

After merging, run the following commands from the tool folder on each machine. Use `python3` on Linux and macOS.

```sh
python af.py sync
python af.py sync --apply
```

The first command previews changes under the default settings. The second applies them with a backup. [See which files change](setup.md#rendering-into-your-agents).

## Common commands

| I want to… | Run |
|---|---|
| Check setup and model access | `python af.py doctor` |
| Capture new sessions now | `python af.py run` |
| Estimate the first review workload without model calls | `python af.py triage --estimate` |
| Start or resume the weekly review | `python af.py weekly` |
| Refresh the private repository’s `STATUS.md` | `python af.py status` |
| See skill usage and trends in recurring problems | `python af.py usage` |
| Check which session files fit the trace limit | `python af.py skill-traces --report` |
| Restore and pin the previous saved release | `python af.py sync --rollback` |
| Clear the pin so sync can follow new releases | `python af.py sync --resume` |

## Guides

- **Models and sessions** · [Model choice and fallback order](model-routes.md) · [Import a session](model-routes.md#import-one-exported-session) · [Trace size limits](setup.md#choose-a-trace-size-limit)
- **Optional Raven-1 analysis** · [Connect OpenRouter](setup.md#connect-raven-1-through-openrouter) · [Review failed calls and retries](setup.md#review-individual-failures-and-retries) · [Test guidance against counterexamples](setup.md#challenge-guidance-before-adoption)
- **Maintenance** · [Configuration](setup.md#configuration) · [Recovery](setup.md#recovery) · [Pause or remove](setup.md#pause-or-remove) · [Known limitations](setup.md#known-limitations)
- **Project** · [Source code](https://github.com/Kabuswe/agent-factory-tool) · [Design notes (draft)](spec.md) · [Privacy and security](https://github.com/Kabuswe/agent-factory-tool/blob/main/SECURITY.md) · [Contributing](https://github.com/Kabuswe/agent-factory-tool/blob/main/CONTRIBUTING.md)

## Help

[Open an issue](https://github.com/Kabuswe/agent-factory-tool/issues/new/choose) with what you expected and what happened. For setup problems, include the relevant lines from `python af.py doctor --json` after removing personal paths, identifiers and secrets. Report security concerns [privately](https://github.com/Kabuswe/agent-factory-tool/blob/main/SECURITY.md#report-a-problem).
