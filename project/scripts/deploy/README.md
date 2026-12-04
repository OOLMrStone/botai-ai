# Deployment helpers

The deployed unit is the task-checking microservice: `api/` and `pipeline/`.
It contains no user-account service, product frontend or test application.

Build a runtime export outside the repository:

```sh
python3 scripts/build_runtime.py /absolute/path/to/new-runtime-directory
```

The export contains `Dockerfile` and `deploy/docker-compose.prod.yml`. Run Compose
from that exported directory, using its private `.env`:

```sh
docker compose -f deploy/docker-compose.prod.yml up -d --build
```

`INTERNAL_GRADING_ENABLED=true` enables the current `/internal/v3/grading`
service API, including in production. `INTERNAL_GRADING_TOKEN` is mandatory;
callers send `Authorization: Bearer <service token>`. The local test-stand flag
`LOCAL_DEMO_AI_ENABLED` alone never enables the production API.

The Compose service binds **127.0.0.1:8080** only. Public routing and caller-network
access are configured by the deployment owner. This repository migration does
not publish v3 through Caddy, change an existing host proxy or deploy anything.
The old product-wide Caddy reference and old test-page index are preserved in
`legacy/scripts/deploy/`; they are not configurations for the current service.

`gateway/gateway.py` is an optional outgoing model-provider gateway.
Its `/v1/chat/completions` path is the OpenAI-compatible **provider protocol**,
not a retired BotAI grading endpoint. Its service and firewall scripts retain
their existing deployment-specific paths and require an explicitly configured
host. They are not automatically applied by `run_testing.py` or runtime export.

The local cabinets are documented in [testing/app/Запуск.md](../../testing/app/Запуск.md).
