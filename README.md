# CLOSURE

A local-first workbench for planning, running and independently checking reproducible tasks.
The M0/M1 implementation uses PostgreSQL and deterministic local tools. External model
calls and live actions remain disabled. This is an engineering preview.

## Architecture

| Module | Design |
|---|---|
| Goal | [Specification](docs/subsystems/01-Goal.md) |
| Cognition | [Specification](docs/subsystems/02-Cognition.md) |
| Decision | [Specification](docs/subsystems/03-Decision.md) |
| Composition | [Specification](docs/subsystems/04-Composition.md) |
| Execution | [Specification](docs/subsystems/05-Execution.md) |
| Knowledge | [Specification](docs/subsystems/06-Knowledge.md) |
| Verification | [Specification](docs/subsystems/07-Verification.md) |
| Kernel | [Specification](docs/subsystems/08-Kernel.md) |

See the [implementation plan](docs/05-Implementation-Plan.md), [acceptance matrix](docs/06-Acceptance.md)
and [progress ledger](IMPLEMENTATION_STATUS.md). Source is released under the [MIT license](LICENSE).
