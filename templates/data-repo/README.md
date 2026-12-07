# Agent guidance data

Created by [agent-factory](https://github.com/{{TOOL_REPO}}). Keep this repo **private**.

| Path | Holds |
|---|---|
| `guidance/` | What your agents load. Changed only through the weekly approval PR |
| `machines/<id>/` | Each machine's capture metadata, counts and candidates |
| `registry/` | Evidence items, decisions and rejections |
| `prompts/tags.json` | Your tag list |
| `STATUS.md` | Generated status of every machine |

No transcripts are stored here. They stay on each machine under `~/.agent-factory/`.
