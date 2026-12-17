# Security and privacy

## What goes where

![Code is public, raw transcripts and the salt stay on your machine, and only metadata reaches your private data repo.](docs/assets/diagrams/what-goes-where.svg)

| Data | Where it goes |
|---|---|
| Raw transcripts, session records, paths, command output | Stay on each machine under `~/.agent-factory/`. Never in git |
| Session IDs, dates, counts, models, salted project hashes | Your private data repo |
| Short evidence summaries and drafted rules | Your private data repo, after a privacy check |
| Session text used for analysis, drafting and verification | Your [selected model providers](docs/model-routes.md), including any fallback that takes over |
| Optional [Raven-1 review](docs/setup.md#connect-raven-1-through-openrouter) | OpenRouter receives derived event labels and categories when you choose to send a review |

- Keep your data repo **private**.
- Never commit `~/.agent-factory/config.toml`: it holds your salt.
- Check the history and retention settings of each selected CLI and provider before analyzing private sessions.
- A transcript could contain text written to steer a model. Review proposed guidance and evidence summaries before merging.

## Report a problem

If you find a way that private data could reach git, a model you didn't choose, or anyone else, don't open a public issue. Use GitHub's private vulnerability reporting on this repo (Security tab, then "Report a vulnerability").
