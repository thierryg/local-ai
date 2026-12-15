# Software architecture of the `local-ai` tool

The tool follows a **hexagonal** layout ([CONTRIBUTING.md](../../CONTRIBUTING.md)).
Command handlers in `cli/` are thin adapters. They parse options and call services. Services
depend on core abstractions (ports) that `core.context.AppContext` injects. Variation points
(distribution, runtime, client, GPU vendor, optimization) are **strategies** selected by
**factories and registries**.

## 1. Packages and dependencies

```mermaid
flowchart LR
    subgraph ADAPTERS["Driving adapters"]
        CLI["cli/: main, system, install, rollback, runtime, models, monitoring, tune, clients"]
        WEBUI["webadmin/app.py: FastAPI routes (in progress)"]
        ANS["ansible/ roles: call the CLI"]
    end
    subgraph SERVICES["Use cases"]
        INST["services/installer.py: Installer (Template Method)"]
        RB["services/rollback.py"]
        MS["models/service.py"]
        MON["monitoring/service.py, monitoring/stack/"]
        TUNE["tuning/engine.py"]
        CS["clients/service.py"]
        HW["hardware/inventory.py, readiness.py, recommend.py"]
        WOPS["webadmin/operations.py, services.py"]
        SEC["security/: sbom, scan, models_check (in progress)"]
        APIF["apifront/: API front (in progress)"]
    end
    subgraph PORTS["Core ports (core/)"]
        CTX["AppContext"]
        CON["Console"]
        RUN["CommandRunner"]
        TX["Transaction"]
        PATHS["Paths"]
        SET["Settings (settings/)"]
    end
    subgraph STRATS["Strategies and registries"]
        DIST["distributions: PackageManager (Apt, Dnf, Zypper, Pacman, Apk)"]
        RT["runtimes: Runtime (LlamaCpp, Vllm, Ollama), RuntimeRegistry"]
        CL["clients: ClientAdapter x 21"]
        PR["hardware.probes: AcceleratorProbe x 8"]
        GB["monitoring.gpu: GpuBackend (NVML, amdsmi)"]
        OPT["tuning: Optimization, OptimizationRegistry"]
    end
    subgraph DRIVEN["Driven side (host and network)"]
        OS["subprocess argv: systemctl, useradd, package managers, container engine"]
        FS["files under Paths.root"]
        HTTP["httpx: Hugging Face, Ollama registry, GitHub releases, runtimes"]
    end
    CLI --> SERVICES
    WEBUI --> WOPS
    ANS --> CLI
    SERVICES --> CTX
    CTX --> CON
    CTX --> RUN
    CTX --> TX
    CTX --> PATHS
    CTX --> SET
    SERVICES --> STRATS
    RUN --> OS
    TX --> FS
    TX --> RUN
    MS --> HTTP
    RT --> HTTP
```

Rules that the code applies (enforced by review, ruff and mypy `--strict`):

- External commands go through `ctx.cmd.run([...])` with an argument vector. The code
  never uses `shell=True`. In dry-run mode, mutating calls are printed and not executed.
  Read-only probes (`mutating=False`) still run, so the plan reflects the host.
- Host changes go through `ctx.transaction(name)`: `write_file`, `remove_file`, `mkdir`,
  `run(..., undo=...)`, `on_rollback(...)`.
- Every user-visible line goes through `Console` (status markers, `NO_COLOR`, `--json`
  result, token redaction, operation log mirror).
- Root-only actions call `ctx.require_root(...)`. Read-only commands never need root.

## 2. Key abstractions

```mermaid
classDiagram
    direction LR
    class AppContext {
        +Console console
        +Paths paths
        +CommandRunner runner
        +bool dry_run
        +bool assume_yes
        +bool force
        +bool rollback
        +Settings settings
        +transaction(name) Transaction
        +require_root(action)
        +confirm(question, critical)
        +start_operation_log(name)
    }
    class Console {
        +step() ok() info() skip() dry() warn() fail()
        +table() kv() progress()
        +result(payload)
        +attach_log(path)
    }
    class CommandRunner {
        +bool dry_run
        +run(argv, mutating, check, timeout, secret_env) CommandResult
        +which(program)
    }
    class Transaction {
        +str op_id
        +list~Action~ actions
        +write_file(path, data, mode) bool
        +remove_file(path) bool
        +mkdir(path, mode) bool
        +run(argv, undo)
        +on_rollback(description, undo)
        +rollback()
    }
    class Action {
        +str kind
        +str description
        +dict details
        +undo()
    }
    class Paths {
        +Path root
        +etc state models journal backups logs cache opt
        +from_env()$
    }
    class Settings {
        +ServerSettings server
        +RuntimesSettings runtimes
        +ModelsSettings models
        +MonitoringSettings monitoring
        +SecuritySettings security
        +ClientsSettings clients
    }
    class Runtime {
        <<abstract>>
        +detect(ctx) RuntimeStatus
        +plan(ctx)
        +install(ctx, tx)
        +configure(ctx, tx, models, hooks)
        +uninstall(ctx, tx)
        +start() stop() restart() status() health()
    }
    class PackageManager {
        <<abstract>>
        +is_installed(package)
        +install_argv(packages)
        +install(logical) list
    }
    class ClientAdapter {
        <<abstract>>
        +detect(runner) Detection
        +config_files()
        +render()
        +wrapper(endpoint, model, token_ref)
    }
    class AcceleratorProbe {
        <<abstract>>
        +claims(dev) bool
        +probe(data, devices) list
        +beyond_pci(data, found) list
    }
    class GpuBackend {
        <<abstract>>
        +read() list
        +close()
    }
    class Optimization {
        <<abstract>>
        +applies_when(facts) Applicability
        +plan() list
        +current_state(ctx)
        +apply(ctx, tx)
        +revert(ctx, tx, previous)
        +verify(ctx) CheckResult
    }
    class Installer {
        +run() InstallReport
        +stage_start() stage_preflight() stage_questions()
        +stage_plan() stage_apply() stage_verify() stage_summary()
    }
    AppContext *-- Console
    AppContext *-- Paths
    AppContext *-- CommandRunner
    AppContext ..> Settings : loads
    AppContext ..> Transaction : creates
    Transaction o-- Action
    Transaction --> CommandRunner
    Runtime <|-- LlamaCpp
    Runtime <|-- Vllm
    Runtime <|-- Ollama
    PackageManager <|-- Apt
    PackageManager <|-- Dnf
    PackageManager <|-- Zypper
    PackageManager <|-- Pacman
    PackageManager <|-- Apk
    GpuBackend <|-- NvmlBackend
    GpuBackend <|-- AmdSmiBackend
    Installer --> AppContext
    Installer --> Runtime
    Installer --> PackageManager
    Installer ..> Optimization : via tuning engine
```

## 3. Patterns and where they are

| Pattern | Code | What it removes |
|---|---|---|
| Dependency injection | `core/context.py` `AppContext` | Global state; services run against `FakeRunner` and `fake_root` in tests |
| Strategy + factory | `package_manager_for`, `get_runtime`, `get_adapter`, `registered_probes` | `if distro == ...` chains |
| Registry | `RuntimeRegistry`, `OptimizationRegistry`, probe `@register` | Hard-coded lists |
| Command (undoable) | `core.transaction.Action` | Ad-hoc cleanup code; makes rollback generic |
| Template Method | `services/installer.py` `Installer.run` | Re-ordering of stages; each stage is timed and overridable |
| Repository | `models/catalog.py`, `models/store.py` (`ModelLock`) | Scattered JSON I/O |
| Ports (Protocol) | `webadmin/services.py` (`SystemPort`, `ModelsPort`, `RuntimesPort`...), `webadmin/security_view.py` (`SecurityPort`) | Coupling of the console to subsystems still being written |
| Lazy import | Installer imports `tuning`, `monitoring.stack`, `webadmin.setup`, `models` at stage time | A missing optional subsystem degrades to a warning instead of an import error |

## 4. Transaction lifecycle

The transaction is the safety mechanism behind every host change. The states written to
`/var/lib/local-ai/journal/<op-id>.json` are `committed`, `failed-no-rollback`,
`rolled-back` and `rollback-failed` (`core/transaction.py`). `open` and `applying` exist
only in memory. A transaction with no actions writes no journal, so an idempotent re-run
leaves no trace.

```mermaid
stateDiagram-v2
    [*] --> open: ctx.transaction(name), op-id = UTC timestamp + 6 hex
    open --> applying: SIGINT/SIGTERM handlers installed
    applying --> applying: write_file / mkdir / run / on_rollback (backup + Action recorded)
    applying --> committed: block exits without error
    applying --> rolling_back: exception, SIGINT or SIGTERM
    applying --> failed_no_rollback: exception and --no-rollback
    rolling_back --> rolled_back: every undo succeeded (exit 6, 8 or 130)
    rolling_back --> rollback_failed: at least one undo failed (exit 7)
    committed --> rolling_back: later, local-ai rollback OP-ID (new journaled transaction)
    committed --> [*]
    rolled_back --> [*]
    rollback_failed --> [*]: manual action, see journal and backups
    failed_no_rollback --> [*]: undo later with local-ai rollback OP-ID
```

File safety inside a transaction:

- Writes are atomic (temporary file, `fsync`, `rename`).
- A file that exists is copied to `/var/backups/local-ai/<op-id>/` (0600) before it changes.
- A file that local-ai did not write, or that changed since local-ai wrote it, is not
  overwritten. The transaction raises `ConflictError` (exit 13) unless `--force` is given.
  The digest registry is `/var/lib/local-ai/managed-files.json`.

## 5. Exit codes as an interface

`core/errors.py` maps each exception class to one exit code. Automation branches on the
code, never on text. The full table is in [usage.md §3](../operations/usage.md#3-exit-codes).

```mermaid
flowchart LR
    E["LocalAIError subclass raised"] --> M{"class"}
    M -->|UsageError| X2["2"]
    M -->|UnsupportedError| X3["3"]
    M -->|PrecheckError| X4["4"]
    M -->|ConfigError| X5["5"]
    M -->|"ApplyError, CommandError"| X6["6"]
    M -->|RollbackError| X7["7"]
    M -->|VerificationError| X8["8"]
    M -->|NetworkError| X9["9"]
    M -->|IntegrityError| X10["10"]
    M -->|ResourceError| X11["11"]
    M -->|PermissionDeniedError| X12["12"]
    M -->|ConflictError| X13["13"]
    M -->|AbortedError| X15["15"]
    M -->|InterruptedOperation| X130["130"]
```

## 6. Test strategy

Unit tests never touch the host or the network. They use `LOCAL_AI_ROOT` (fake root),
`FakeRunner` (asserts argument vectors) and `httpx.MockTransport`. On 2026-12-15,
`pytest --collect-only` collected the following unit tests per package (the web console
and security counts change daily while they are in progress):

```mermaid
xychart-beta
    title "Collected unit tests per package (2026-12-15)"
    x-axis ["clients", "hardware", "models", "monitoring", "webadmin", "runtimes", "tuning", "services", "core", "distributions"]
    y-axis "Tests" 0 --> 200
    bar [183, 142, 129, 113, 83, 76, 71, 49, 34, 21]
```

Integration tests (`make integration`, marker `integration`) and client smoke tests
(`make clients`, marker `client`) are deselected by default. Phase 5 (integration) has not
started.
