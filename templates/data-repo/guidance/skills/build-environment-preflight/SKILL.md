---
name: build-environment-preflight
description: "Load before the first build, dependency probe, preview or verification run."
---

## Verification

Confirm the project root, manifest and locked runtime, then check that the required runner loads its tests. Verify the requested checkout and working directory before installing dependencies. For previews, check the launch configuration and confirm both server startup and the expected page response. If a required tool is missing, record what the alternative actually verifies.
