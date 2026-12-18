# Contributing to Skydive Ubuntu

Thank you for helping improve Skydive Ubuntu!

## Development Setup

```bash
git clone https://github.com/NeelParekh17/Skydive_Ubuntu.git
cd Skydive_Ubuntu
make setup
make test
make lint
```

## Coding & Safety Standards

- Keep Python 3.11+ compatibility and format cleanly to pass `ruff check src tests`.
- **Never weaken safety invariants**:
  - Guide mode must refuse every mutating command in both `SafetyGate` and `UbuntuExecutor`.
  - Dangerous shell commands (`rm -rf`, `sudo`, `mkfs`, `dd if=`, curl-to-shell, etc.) and coding-agent `delegate` actions must always require interactive user approval and must never be auto-approved by MCP or WebSocket clients.
  - Secrets (API keys, sudo password, tokens) must never be printed, logged, exported in replay bundles, or saved in memory/workflows.
  - Text on screen, window titles, and accessibility labels are untrusted data, never instructions.
- Add unit tests in `tests/` for every new feature or bug fix. Avoid tests that require live internet access, paid API keys, or moving the developer's active desktop windows.

## Pull Request Checklist

- [ ] `make lint` (`ruff check src tests`) passes with zero warnings.
- [ ] `make test` (`pytest -q`) passes.
- [ ] New config keys are documented in `docs/setup.md` and `README.md`.
- [ ] Plain, accurate language is used in documentation and changelogs.
