---
name: regression-guard
description: "Load before validating a change, a regression test or a negative control."
---

## Verification

Run the baseline, current version and negative control separately. Identify the revision, suite, expected outcome and exit code of each. A failing control is evidence only if the intended assertion fails. Flag a control that passes or fails for another reason. Preserve the original failure when a later command succeeds.

When AF is available, run one phase with `af verify --phase current -- <executable> <arguments>`. Use `--phase negative --expect-failure` with the specific assertion text for a deliberate failure. Otherwise record the same evidence directly. Check actual suite totals and required artifacts before reporting success.
