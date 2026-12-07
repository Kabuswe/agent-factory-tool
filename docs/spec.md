# agent-factory: spec (draft 2)

Status: design notes from 2026-11-24. Parts have changed since; README.md and docs/setup.md describe current behaviour.

**Principle:** concise and compact. One registry of small items is the single source; every harness file is generated from it. Nothing enters the registry without an overlap check against what already exists.

## 1. Pipeline

```
capture ──► triage ──► extract ──► dedupe ──► registry ──► render
claudex     one facet   candidate   against      items/      CLAUDE.md, AGENTS.md,
index +     per session items from  registry +   (git)       skill dirs, hooks
ledger                  facets and  live install             on each machine
                        reports     inventory
```

Each stage reads only the previous stage's output, records progress per item, and can resume from its snapshot.

## 2. Repo layout

```
agent-factory/
  af.py              single entry point, Python 3.11 standard library only
  af.ps1, af         thin shims
  guidance/          what tunes the agents: core rules, skills, hook specs, practices, a generated README; reviewed in the approval PR
  registry/items/<id>.md  the evidence registry: atomic items with counts; decisions and rejections beside it
  prompts/           frozen prompts: facet extraction, item extraction, overlap judge, compose
  machines/<id>/
    ledger.jsonl     one line per session version: id, provider, project label, dates, hash
    facets.jsonl     one triage line per session, no code
    state.json       stage, watermark, pending queue, current item, attempts
    log.jsonl        one line per step: time, stage, item, outcome, tokens, cost
  STATUS.md          generated; replaces the manual handoff
  tests/
```

Local only, never committed: `~/.agent-factory/` (raw exports, locks, machine config). Generated harness files are not committed either; `af render` rebuilds them on each machine.

## 3. Item schema

One file per item. The front matter is the contract; the body is the exact text that gets rendered.

```yaml
id: verify-ui-three-widths
kind: rule | skill | hook | agent | practice
capability: Verify UI changes with screenshots at phone, small and desktop widths
trigger: task touches UI files (globs: "**/*.html", "**/*.scss")
scope: global | harness:codex | harness:claude | project:<label>
renders_to: [claude-md, agents-md]         # where it is written
status: candidate | active | retired
supersedes: []                              # ids this item replaced
evidence: {sessions: 4, projects: 2, refs: [<session-id>#<record>, ...]}
validation: unproven | validated:<run-id>
```

**Choosing the kind: the smallest one that works.**

| Kind | Use when | Example |
|---|---|---|
| `rule` | One always-on sentence is enough | "Report branch and build state on the first line." |
| `skill` | A procedure is needed only on a trigger | Contract-regression procedure for RxJS service/consumer pairs |
| `hook` | It must be enforced, not just advised | Block commits that touch files outside the requested scope |
| `agent` | It needs its own role, context or tools | A verifier that only reads diffs and runs tests |
| `practice` | Advice for the human, not agent config | "Ask for the one-liner first." Rendered to `STATUS.md` only. |

A capability lives in exactly one item, of one kind, at one scope. Harness differences (Claude vs Codex) are rendering targets of that one item, not separate items.

## 4. Breaking reports into items

`/insights` sections and our own facets map to the pipeline like this:

| Report section | Becomes |
|---|---|
| Suggested CLAUDE.md additions | `rule` candidates |
| Custom skills / Hooks / Headless mode | `skill` / `hook` / `agent` candidates |
| New ways to use Claude Code | `practice` candidates |
| On the horizon | `agent` or `skill` candidates, marked large |
| Where things go wrong (friction) | evidence attached to items, never items |
| Impressive things | positive controls: evidence that an existing item works |
| At a glance, charts | metrics in `STATUS.md`, never items |

Reports and facets are model-estimated and subjective, so everything they produce starts as `candidate`. An item becomes `active` only with evidence from at least 2 independent parent sessions (at least 2 projects for `global` scope), plus your approval. `validation` stays `unproven` until a matched with/without replay shows an improvement.

## 5. Overlap check at ingestion

Runs for every candidate before it is written.

1. **Pool:** all registry items plus the live inventory (`af inventory`): installed skills, plugins, hooks, commands, agents and rule files across `~/.claude`, `~/.codex`, `~/.agents` and the current project.
2. **Shortlist, deterministic and free:** same or similar name; overlapping trigger (same event, overlapping globs); capability text similarity above a threshold (word overlap, no embeddings needed).
3. **Judge, on the shortlist only:** a frozen prompt returns one verdict per pair: `duplicate`, `subsumed`, `subsumes`, `conflicts` or `distinct`.
4. **Outcome:**
   - `duplicate` or `subsumed`: no new item; the candidate's evidence is added to the existing one.
   - `subsumes`: proposed replacement; the old item is marked `retired` with `supersedes` set.
   - `conflicts`: held for your decision, listed in `STATUS.md`.
   - `distinct`: written as a new `candidate`.

`af lint` enforces the invariants on every run:

- no two active items with overlapping trigger and scope unless judged `distinct`;
- each active item renders to exactly one location per harness;
- size budgets: rendered `CLAUDE.md` and `AGENTS.md` under a line cap, skill bodies under 500 lines, a cap on active items in total.

**Already on this machine, found 2026-11-24:** `ui-ux-pro-max` is installed twice (`~/.claude/skills` and `~/.agents/skills`), and `frontend-design` exists both as a Claude plugin and in `~/.agents/skills`. The first inventory run should flag exactly these.

## 6. Commands

All idempotent, all with `--json`, all resumable.

| Command | Does |
|---|---|
| `af init` | Creates local config and folders, runs `doctor` and previews both schedules. `--install-schedule` registers both Windows tasks. |
| `af doctor` | Pass/warn/fail per check with the exact fix: git, gh auth, push access, Python, claudex (native or WSL `-d Debian`) and its provider roots, a working Codex executable, Claude login, scheduled task, staleness of each stage, disk space. Failures raise a Windows notification. |
| `af export` | `claudex index`, then export new or changed sessions, ledger line per version, advance watermark after each item. |
| `af triage` | One facet per new session. Claude Code: copy `/insights` facets. Codex and Copilot: headless agent with the same fields plus `provider`, `parent_session_id`, `machine`. |
| `af extract` | Tally local tag evidence, then draft and verify candidate items. |
| `af inventory` | Refresh this machine's snapshot of installed guidance across harnesses. |
| `af ingest` | Judge overlap across machines, then publish the written, merged or held items. |
| `af weekly` | Settle approvals, sync, refresh inventory, catch up on triage, tag, count, extract, publish, ingest and update the approval PR and status. `--no-commit` skips git and PR operations. `--limit N` skips triage and caps pending facets sent for assignment. |
| `af lint` | Invariants and size budgets. |
| `af render` | Writes active items into harness files between markers, with a backup. Never touches content outside the markers. |
| `af sync` | Pull-based reconciliation from a verified `guidance/release.json` manifest (baseline or evaluation-gated promoted release) via a private worktree. Previews by default until `[sync] auto_apply = true`; supports `--apply`, `--repair-drift`, `--rollback` (with persistent local pin), and `--resume`. |
| `af status` | Regenerates `STATUS.md`: stage per machine, guidance sync state, failures, held conflicts, candidates awaiting approval, practices. |
| `af run` | `export` → `sync` (isolated from capture failures) → `status` for daily capture and opt-in guidance convergence. |

## 7. Recovery, scheduling, cost

- Lock per machine; `state.json` rewritten atomically after each item; `af run` continues from it automatically.
- Usage-limit errors stop the run and record the retry time.
- Capture and triage run on the machine that holds the sessions, from Task Scheduler (daily, at logon, on AC power, catch up after missed runs). No server.
- `extract`, `ingest` and `lint` read only git content, so they can also run on short-lived compute, such as a GitHub Actions job, after a terms check for subscription login there.
- Measured: `/insights` headless, 78 s, $1.56 at API rates for 17 sessions (about $0.09 per session). Codex sessions are longer: measure 10 before any backlog. A monthly cap in config stops agent stages; capture costs nothing.

## 8. Acceptance checks

- Fresh machine: `af init` lists each missing item with its fix, then passes.
- Second `af export` exports nothing; a changed session is exported once as a new version.
- Killing any stage mid-run and rerunning `af run` produces no duplicate lines.
- Ingesting the same candidate twice yields one item with doubled evidence.
- The first `af inventory` + `af lint` flags the two known duplicates.
- No raw transcript content and no denied project name appears in the committed tree.
- `af render` twice in a row produces no diff.

## 9. Open decisions

1. Repo location and private remote (suggested `C:\Users\poste\Projects\agent-factory`).
2. claudex: WSL bridge or native `cargo install`.
3. Project allowlist for names in git.
4. Line caps for rendered `CLAUDE.md` / `AGENTS.md` and the cap on active items. Settled 2026-11-26 in `docs/superpowers/specs/2026-11-26-guidance-design.md`: 12 core rules, 25 words each, about 500 tokens per agent, 8 skills of up to 120 lines.
5. Which harness locations `af render` may own: global only at first, or project `AGENTS.md` files too.
