# PeaCloud v0.19.0 — Developer Preview

A lightweight, self-hostable multi-cloud control plane: a FastAPI job/worker backend, a React GUI, per-tenant isolation, Prometheus metrics, an audit trail, a handler registry, a CLI and a Python SDK.

> **Status:** Phase 1 (developer surface). Local/private use only until you disable dev mode and configure JWT authentication.

## Quick start (Docker)

```bash
cp .env.example .env
docker compose up --build
```

- GUI: <http://localhost:5173>
- API: <http://localhost:8000/api/health>
- Prometheus: <http://localhost:8000/api/metrics> (requires `metrics:read`)
- OpenAPI: <http://localhost:8000/openapi.json>

Compose starts Redis, the API, two workers, and the Vite dev server. The bundled environment uses `PEACLOUD_DEV_MODE=true` so you can select a role/tenant from the GUI. **Do not expose this configuration to the internet.**

### Local development without Docker

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
python -m app.workers.worker
cd frontend && npm ci && npm run dev
PYTHONPATH=. pytest -q
```

If Redis is unavailable, the queue falls back to in-memory mode (single process only). Set `PEACLOUD_REDIS_URL` to use a real Redis for cross-process workers.

## Authentication

PeaCloud has two modes:

| Mode | Configuration | How requests authenticate |
|---|---|---|
| Developer preview | `PEACLOUD_DEV_MODE=true` | Explicit `X-Role` and `X-Tenant` headers (no defaults) |
| Production | `PEACLOUD_DEV_MODE=false` + `PEACLOUD_JWT_SECRET` | `Authorization: Bearer <JWT>` with claims `sub`, `role`, `tenant`, `exp` |

Roles: `viewer`, `operator`, `auditor`, `admin`. Permissions are enforced server-side (`resources:read`, `job:read`, `job:create`, `job:cancel`, `job:retry`, `metrics:read`, `worker:status`, `worker:control`, `audit:read`, `tenant:read`).

See `.env.example` for every setting and `docs/security/SECURITY_MODEL.md` for the threat model.

## CLI and Python SDK

```bash
# dev-header mode
python -m pea --role operator --tenant demo health
python -m pea --role operator --tenant demo handlers
python -m pea --role operator --tenant demo enqueue hash \
  --metadata '{"text":"hello","algorithm":"sha256"}' --priority high
python -m pea --role operator --tenant demo jobs --status queued
python -m pea --role operator --tenant demo status
python -m pea --json metrics
```

Global flags: `--url` (`PEACLOUD_URL`), `--token` (`PEACLOUD_TOKEN`), `--role` (`PEACLOUD_ROLE`), `--tenant` (`PEACLOUD_TENANT`), `--json`, `--verbose`. Add `--token` to switch to production Bearer auth; PeaCloud never invents default credentials.

```python
from pea import PeaCloudClient

with PeaCloudClient(role='operator', tenant='demo') as client:
    job = client.enqueue('json_validate', metadata={'text': '{"ok": true}'})
    print(client.job(job['id']))
```

Run `python -m pea --help` for all commands. Full API reference: [`docs/api/OPENAPI.md`](docs/api/OPENAPI.md).

## Handlers and plugins

`GET /api/handlers` (or `python -m pea handlers`) lists every registered job kind with its description, safety flag and example payload.

Built-ins: `discovery`, `inventory-refresh`, `diagnostic`, `test-fail`, `json_validate`, `json_diff`, `jwt_decode`, `hash`, `uuid`, `cron_parse`, `tag_audit`, `log_redact`, `cost_estimate`, `idle_check`. All handlers are pure/offline; no destructive cloud operations are enabled.

Metadata is both job metadata and handler input. To preview a job without executing it, set `PEACLOUD_DRY_RUN=true` on the workers or pass `{"dry_run": true}` in `--metadata`.

Add your own handler by dropping a Python module into `PEACLOUD_PLUGINS_DIR` (default `plugins/`) that exposes:

```python
from app.handlers import Handler

def register_handlers(registry):
    registry.register(Handler(
        name='my_handler',
        func=lambda payload: {'echo': payload.get('value')},
        description='Echoes a value',
    ))
```

Broken plugins are reported and skipped; they never crash a worker.

## API overview

| Method | Path | Permission |
|---|---|---|
| GET | `/api/health` | public |
| GET | `/api/handlers` | `job:read` |
| GET | `/api/resources` | `resources:read` |
| GET | `/api/jobs` | `job:read` |
| GET | `/api/jobs/{id}` | `job:read` |
| POST | `/api/jobs/{kind}` | `job:create` |
| POST | `/api/jobs/{id}/cancel` | `job:cancel` |
| POST | `/api/jobs/{id}/retry` | `job:retry` |
| GET | `/api/worker/status` | `worker:status` |
| POST | `/api/worker/run-one` | `worker:control` |
| GET | `/api/metrics` | `metrics:read` |
| GET | `/api/audit` | `audit:read` (tenant-filtered) |

Jobs support `priority` (`low`/`normal`/`high`), `metadata`, `max_attempts` (1–10), idempotency keys, retry backoff, cancellation, and a dead-letter queue.

## Roadmap

The phased plan is in [`docs/product/ROADMAP.md`](docs/product/ROADMAP.md): foundation → developer surface → real inventory → cost awareness → self-service → governed AI.

## License

MIT — see [LICENSE](LICENSE).
