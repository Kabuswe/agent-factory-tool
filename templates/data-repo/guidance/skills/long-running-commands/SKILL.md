---
name: long-running-commands
description: "Load when a command may stall, needs a retry or leaves temporary resources behind."
---

## Verification

Record the owned process, working directory, intended outcome, deadline and log location. Before retrying, inspect the last completed step and check if the first run is still active. Keep retries of one operation together. A successful unrelated command cannot close an earlier failure.

Stop only a process you started after confirming its identity. For cleanup, verify the exact owned paths are absent after the process exits. If a path is locked, report the outstanding target. When AF is available, use the verification wrapper with an explicit existence or absence check.
