# agent-factory docs

**Stop telling your coding agents the same thing twice.** agent-factory reads your past Claude Code, Codex, GitHub Copilot and Gemini CLI sessions, finds the corrections you keep repeating, and turns them into short rules and skills for `CLAUDE.md`, `AGENTS.md`, `GEMINI.md` and agent skills. You approve every change in a pull request.

![Your sessions are captured daily, rules are drafted weekly, you approve the PR, and sync --apply writes them into your agents.](assets/diagrams/weekly-loop.svg)

Code: [Kabuswe/agent-factory-tool](https://github.com/Kabuswe/agent-factory-tool)

## Start here

1. [Overview and quick start](https://github.com/Kabuswe/agent-factory-tool#readme): what it does and doesn't do, and setup commands for each system.
2. Install claudex: [Windows (in WSL)](setup.md#installing-claudex-in-wsl) or [Linux and macOS](setup.md#installing-claudex-on-linux-or-macos).
3. Run `init`, then check with `doctor`: [First machine](setup.md#first-machine).

## Pages

| Page | Read it when |
|---|---|
| [Setup and operations](setup.md) | Setting up, adding a machine, or something fails |
| [Linux and macOS](setup.md#linux-and-macos) | You're not on Windows: what differs |
| [Checking a machine](setup.md#checking-a-machine) | You want to know if it's working |
| [Recovery](setup.md#recovery) | A run failed or a PR went wrong |
| [Weekly extract and approvals](setup.md#weekly-extract-and-approvals) | You want to know what the weekly run and approval PR do |
| [Configuration](setup.md#configuration) | You want to change limits, schedules or paths |
| [Pause or remove](setup.md#pause-or-remove) | You want to stop it |
| [Known limitations](setup.md#known-limitations) | Something looks odd and may be expected |
| [Design notes](spec.md) | You want the original design. Draft; parts are out of date |
| [Security and privacy](https://github.com/Kabuswe/agent-factory-tool/blob/main/SECURITY.md) | You want to know what data goes where |
| [Contributing](https://github.com/Kabuswe/agent-factory-tool/blob/main/CONTRIBUTING.md) | You want to change the code |

## Help

Something not working the way you want? [Open an issue](https://github.com/Kabuswe/agent-factory-tool/issues/new/choose). Say what you expected and what happened.
