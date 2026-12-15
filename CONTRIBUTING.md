# Contributing

## Architecture rules

The code follows a **hexagonal** layout: command handlers (`cli/`) are thin adapters that
parse options and call **services**; services depend on abstractions (`CommandRunner`,
`Paths`, `Console`, `Settings`) injected through `core.context.AppContext`, never on global
state. Design patterns are used where they remove a real conditional or coupling, not for
their own sake:

| Pattern | Where | Why |
|---|---|---|
| Dependency injection | `AppContext` | Services run against fakes in tests |
| Strategy | `distributions.packages`, `runtimes`, `clients`, GPU probes | One class per distro / runtime / client / vendor instead of `if` chains |
| Factory | `package_manager_for`, runtime and client registries | Select a strategy from detected facts |
| Command | `core.transaction.Action` | Each change knows how to undo itself → rollback |
| Repository | model store, `models.lock` | Persistence behind one interface |
| Observer (light) | progress callbacks of downloads/probes | UI decoupled from work |

## Code rules (enforced by CI)

- Python ≥ 3.11, `from __future__ import annotations`, full type hints, `mypy --strict` clean,
  `ruff check` clean, line length 100.
- External commands: `ctx.cmd.run([...argv...])` only. Never `shell=True`, never string
  concatenation into a command, never `os.system`.
- Mutating actions go through `ctx.transaction(name)` (`write_file`, `mkdir`, `run(..., undo=)`),
  so they are backed up, journaled and rolled back on failure or SIGINT/SIGTERM.
- Never `except Exception: pass`. Catch specific exceptions; convert expected failures into a
  `LocalAIError` subclass with an actionable `hint`.
- Every user-visible line goes through `Console` (status marker + optional color; NO_COLOR;
  `--json` result via `console.result(...)`). Never print secrets; tokens are redacted.
- Root-only host changes call `ctx.require_root(...)`. Read-only commands never need root.
- Facts that change over time (versions, ports, URLs, metric names) carry a comment with the
  verification date and the research file that supports them (`docs/research/*.md`).
- Every module ships unit tests under `tests/unit/` using the fixtures in `tests/conftest.py`
  (`fake_root`, `FakeRunner`, `app_ctx`). Tests never touch the host, never use the network
  (mock `httpx` with `httpx.MockTransport`) and never need root.

## Commands

```bash
make dev        # create .venv with uv and install dev dependencies
make lint       # ruff + mypy --strict
make test       # unit tests with coverage
```
