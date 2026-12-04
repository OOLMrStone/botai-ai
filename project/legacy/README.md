# Archive

Retired implementations, prompts, tests and historical documentation are preserved here. Active `api/` and `pipeline/` do not import or load this directory. Runtime export excludes it; an integration test runs with it physically absent.

| Location | Preserved material |
| --- | --- |
| `pipeline/runtime/` | Previous mixed `app/grading` implementation |
| `pipeline/two_score/`, `pipeline/v1/` | Older flow and prompts |
| `pipeline/{number}/`, `pipeline/common/` | Retired task/shared materials and before-move copies |
| `api/` | Old app and v1/v2/debug/photo routes |
| `native/` | BotAI-Local and old static UI |
| `tests/` | Original tests before active coverage was ported |
| `docs/` | Historical documentation |
| `scripts/` | Retired builders, eval runners and product deployment references |

Original root instructions: `before-layout-README.md`, `before-layout-AGENTS.md`. Their paths and policies describe the historical layout. Archived modules are not promised to run independently; active code has no compatibility imports back here.

[Source migration ledger](source-migration-20261026.json) and [material migration ledger](material-migration-20261026.json) record paths and hashes. Subsequent active edits do not change archived originals. Server descriptions and the retired crop instruction from `main.md` are preserved in `pipeline/common/prompts-before-model-boundary/main.md`.

Root `spec.md` was removed at the user's request. Current behavior is defined by contracts, code and tests; start with [pipeline/README.md](../pipeline/README.md).
