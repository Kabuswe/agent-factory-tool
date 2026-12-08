# Security and privacy

## What goes where

![Code is public, raw transcripts and the salt stay on your machine, and only metadata reaches your private data repo.](docs/assets/diagrams/what-goes-where.svg)

| Data | Where it goes |
|---|---|
| Raw transcripts, session records, paths, command output | Stay on each machine under `~/.agent-factory/`. Never in git |
| Session IDs, dates, counts, models, salted project hashes | Your private data repo |
| Short evidence summaries and drafted rules | Your private data repo, after a privacy check |
| Session text sent for triage, tagging and drafting | Your own Claude Code and Codex, under your account and plan |

- Keep your data repo **private**.
- Never commit `~/.agent-factory/config.toml`: it holds your salt.
- agent-factory's own model calls are never captured or analysed.
- Drafting reads transcripts with read-only file tools. A transcript could contain text written to steer a model, so review every approval PR before merging.

## Report a problem

If you find a way that private data could reach git, a model you didn't choose, or anyone else, don't open a public issue. Use GitHub's private vulnerability reporting on this repo (Security tab, then "Report a vulnerability").
