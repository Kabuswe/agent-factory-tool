# Set model priorities

Use `python af.py models discover` to see installed CLIs, remembered IDs and the OpenCode catalog. A listed model may still require sign-in or credit. `python af.py models test` and doctor exercise each route with a small structured question. Live checks can consume quota. Check each result because a working route can leave another as a warning.

## Choose and change the order

In `init --ink`, [choose a CLI](assets/onboarding/primary.png), [browse models](assets/onboarding/model.png) or enter an ID, and [choose a fallback](assets/onboarding/fallback.png). Use Up and Down to select a route, Left and Right to move it, `a` to add and `x` to remove. Enter accepts. Check the [trace limit](assets/onboarding/limit.png) and [order](assets/onboarding/review.png) before saving. Screenshots show sample settings.

![OpenCode followed by Codex](assets/onboarding/routes.png)

For unattended setup, repeat `--route` on `init` or `models set`. Substitute IDs available to your accounts.

```sh
python af.py models set --route opencode=opencode/big-pickle --route codex=gpt-6.2-sol
python af.py models list
python af.py models test
```

Each list replaces the previous order. Use one to eight unique CLI and model pairs. A CLI can appear several times. `python af.py models set --fallback none` keeps only the primary. `python af.py models configure` edits the first two choices. AF remembers the highest-priority model per CLI and per explicit backend in local config. Older primary and fallback settings still work.

Daily capture uses no generation model. Triage and weekly analysis start with the primary and advance on availability failures. The working route stays active for the run. A malformed reply stops replay. Each selected fallback can receive the same session evidence. Check CLI plugins, history, credential settings and provider retention first. A probe verifies the command and answer. Internal rerouting by a CLI may be invisible to AF. Raven uses its own OpenRouter configuration.

| CLI | Configuration |
| --- | --- |
| [OpenCode](https://opencode.ai/docs/cli/commands) | Use `opencode=provider/model`. Requires standalone model listing and JSON run commands. Tested with 2.6.0. AF requests [deny-all permissions](https://opencode.ai/docs/permissions/) and archives sessions. Local history may persist. |
| [Grok Build](https://docs.grok.com/build/cli/headless-scripting) | Use `grok=model-id`. AF uses a temporary prompt file, JSON output and disabled tools. Sign in separately. |
| [Hermes Agent](https://github.com/NousResearch/hermes-agent/blob/main/hermes_cli/_parser.py) | Use `hermes=provider/model`. IDs such as `openrouter/org/model` keep everything after the first slash. Requires safe mode, query-file input and disabled toolsets. Verify credentials for a built-in provider in safe mode before using private data. |
| Codex, Claude Code, Gemini CLI | Use `codex`, `claude` or `gemini` with a model ID supported by that CLI. Claude is optional. |

If a task cannot find an executable, set its command under `[extract]` in local config, for example `opencode_command = ["/usr/local/bin/opencode"]`. Verification with OpenCode, Grok, Hermes and Gemini uses bounded excerpts.

## Import one exported session

Model selection never enables history scanning. After AF initialization, export a session as UTF-8 JSON outside Git. For OpenCode, use `opencode session export` with the session ID.

```sh
python af.py import-trace opencode session.json
python af.py skill-traces
python af.py raven review --sample 5 --json
```

The normalized snapshot stays in `AF_HOME/raw`. Metadata enters the machine ledger, making the session eligible for future weekly analysis. Both input and snapshot must fit the trace limit. Import time is used for the date. Unchanged reimports are skipped. Without a session ID, changed content creates a new identity. Raven preview samples eligible indexed sessions locally. Sending requires `--send`.

OpenCode supports message exports with text, tool states and parts. For `import-trace grok` and `import-trace hermes`, supply one JSON message array, a `messages` envelope or JSON Lines. Supported forms include assistant `tool_calls` with matching `tool_call_id` results and paired `tool_use` and `tool_result` blocks. Unknown fields are omitted. Text alone cannot prove tool success. There is no automatic collection or database reader for these three CLIs.

## Share approved guidance

Enable both paths under the existing local `[render]` table. For remote sync, also add the name to `[sync]` targets, retaining existing destinations. This example uses [OpenCode instructions](https://opencode.ai/docs/instructions) and [skills](https://opencode.ai/docs/skills/).

```toml
[render]
opencode_md = "~/.config/opencode/AGENTS.md"
opencode_skills = "~/.config/opencode/skills"

[sync]
targets = ["claude", "codex", "gemini", "opencode"]
```

Use `grok_md` and `grok_skills` for [Grok rules](https://docs.grok.com/build/features/project-rules) and [skills](https://docs.grok.com/build/features/skills-plugins-marketplaces), or `hermes_md` and `hermes_skills` for [Hermes context files](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/context-files.md) and skills. Give each destination a distinct file and skills folder read by the active profile. Preview with `python af.py render` before `python af.py render --apply`. AF manages the marked block and `af-` skills. The new destinations receive approved skills and rules shared by Claude, Codex and Gemini. Native hooks remain unchanged.
