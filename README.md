# BotAI — checking photographed mathematics solutions

BotAI is an AI checking microservice for project tasks **14–20** (ФИПИ-2026 №13–19). It reads a solution, analyses its steps and assigns one task-specific score. It contains no product account or user database logic.

| Directory | Responsibility |
| --- | --- |
| [pipeline/](pipeline/README.md) | Checking flow, prompts, contracts, helpers and pipeline tests |
| [api/](api/README.md) | HTTP input, authentication, request limits and checked responses |
| [testing/](testing/README.md) | Standalone test cabinets, evals and offline research tools |
| [scripts/](scripts/README.md) | Runtime export and deployment utilities |
| [legacy/](legacy/README.md) | Archived implementations and documents; never a runtime dependency |

The numbered folders in `pipeline/` contain task materials. Shared prompts, contracts and helpers live in `pipeline/common/`. The runtime export contains only `api/`, `pipeline/` and build inputs. Tests run a complete mock check without `legacy/` or `testing/` present.

## Start the three testing sites

Save editor files, then run from this repository:

```sh
python3 run_testing.py
```

This builds from current saved files, including uncommitted changes, and starts:

- <http://student.localhost:13004/school>
- <http://expert.localhost:13004/grade>
- <http://dev.localhost:13004/grade/dev>

Local accounts, data and the configured provider mode are preserved. Starting the sites does not call a model. Frontend builds use a temporary source copy so Next.js cannot rewrite the editor's `tsconfig.json`. Logs are in `.testing-local/`.

For first-clone prerequisites, configuration and credentials, follow [testing/app/prompt.md](testing/app/prompt.md). The stand is independent of the deployable microservice.

## Run the microservice only

Python 3.14 and Node.js 22+ with npm are required. The local TeX validator uses
Node and KaTeX, including when the model provider is mock:

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
npm --prefix pipeline/common/helpers/validation/katex_runtime ci --ignore-scripts --omit=dev --no-audit --no-fund
cp .env.example .env
```

For a local mock run, set `LLM_PROVIDER=mock`, `LLM_VISION_PROVIDER=mock`, `INTERNAL_GRADING_ENABLED=true` and a private nonempty `INTERNAL_GRADING_TOKEN` in `.env`, then:

```sh
.venv/bin/python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

`GET /health` and `GET /health/ready` do not call a model. The checking API is `/internal/v3/grading`; it requires the service token. Production uses `INTERNAL_GRADING_ENABLED` to enable v3. Old v1/v2, `/ui` and debug routes are not mounted. See [API documentation](api/README.md).

## Verify and export

```sh
LLM_PROVIDER=mock LLM_VISION_PROVIDER=mock .venv/bin/python -m pytest
python3 scripts/build_runtime.py /absolute/path/to/new-runtime-directory
```

Default tests cover `pipeline/tests`, `api/tests` and `testing/tests`, without paid model calls. Archived tests are not collected. See [deployment instructions](scripts/deploy/README.md). Credentials, runtime data and student uploads stay outside Git. Only `main` and `develop` branches are used.
