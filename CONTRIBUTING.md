# Contributing

## Run the tests

```powershell
py -3.11 -m unittest discover -s tests
```

On Linux or macOS, use `python3`. The full suite takes about 2 minutes on Linux and about 14 minutes on Windows, where starting git and Python processes is slower. CI runs it on Linux. Tests never call a model or GitHub: they use the fakes in `tests/`.

## Rules for changes

- **Standard library only.** No dependencies. It keeps install to "clone and run".
- **No transcript content in git.** Anything written under `machines/` or `registry/` must be IDs, counts, hashes or checked summaries. Add a test when you add a field.
- **Prompts are versioned.** If you change a prompt in `prompts/`, bump its version in `config/defaults.toml` so old outputs are redone.
- **A test for every fix or behaviour change.**
- **Plain wording** in docs and messages: short sentences, commands in their own blocks.

## Pull requests

Say what changed and how you checked it. Keep one change per PR.
