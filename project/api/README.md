# HTTP interface

`api/` authenticates callers, validates uploads and metadata, calls `pipeline/`, and returns its checked result. It does not manage product users, accounts, billing or a database.

`main.py` exposes the app created by `application.py`. `config.py` reads environment settings; `contracts.py` checks metadata; `middleware.py` enforces authentication, upload limits, deadlines and tracing; `routes.py` connects requests to the pipeline.

## Enablement

`INTERNAL_GRADING_ENABLED=true` enables v3 in every environment, including production. A nonempty `INTERNAL_GRADING_TOKEN` is mandatory. Every checking route requires `Authorization: Bearer <service token>` before reading the body.

Outside production, `LOCAL_DEMO_AI_ENABLED=true` also enables v3 for the test stand. Live calls there additionally require `LOCAL_DEMO_AI_ALLOW_LIVE=true`, unless the internal service flag already enables them. Production ignores local enablement. Preserve private configuration when rebuilding.

## Routes

| Method and path | Purpose |
| --- | --- |
| `GET /health` | Liveness |
| `GET /health/ready` | Configuration readiness; no model call |
| `GET /internal/v3/grading/capabilities` | Available task packages, limits and contract |
| `POST /internal/v3/grading` | Prepared task metadata and solution photos |
| `POST /internal/v3/grading/from-images` | Task-photo preparation followed by checking |
| `POST /internal/v3/grading/grade-analysis` | Regrade expert-reviewed analysis |
| `GET /internal/v3/grading/runs/{run_id}/events` | Run diagnostics |
| `GET /internal/v3/grading/runs/{run_id}/artifacts/{artifact_id}` | Run-scoped artifacts, if present |
| `DELETE /internal/v3/grading/runs/{run_id}` | Acknowledge a run and revoke retained artifacts |

Prepared and from-images requests use multipart `metadata` and `solution_images`; from-images also requires `task_image`. Current version: `photo-grade.v3`. Exact input fields: [contracts.py](contracts.py); executable examples: [tests/support.py](tests/support.py). Duplicate JSON keys and multipart fields are rejected.

The transport accepts up to four solution images, each at most 8 MiB; manual input adds one task image. Metadata is at most 512 KiB. Total body caps, concurrency and deadlines are enforced independently of Content-Length. The deadline is capped at 360 seconds. Authentication failures, invalid payloads and busy requests do not start a model operation.

Only a final result identical to the pipeline's accepted result is returned. There is no v2 response conversion or score correction. Old v1/v2, UI and debug handlers are not mounted.

Tests cover auth-before-body, streamed limits, cancellation/deadline cleanup, production enablement, immutable results and run isolation. See [deployment](../scripts/deploy/README.md).

## Optional photo navigation

A successful live grade can include the response header `X-Navigation-Artifact-Id`. Fetch it with service authentication at `GET /internal/v3/grading/runs/{run_id}/artifacts/{artifact_id}` before acknowledging the run. The JSON contains the ordered `solution_image_ids` and a `navigation` array aligned with OCR steps. Each entry is an array of regions with `page` (1-based), `bbox` (left, top, right, bottom from 0 to 1000) and `kind` (text or figure). An empty entry means no reliable location. The v3 grading body is unchanged and usable without this artifact.
