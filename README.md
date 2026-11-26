# PeaCloud v0.18.0 — Developer Preview

A lightweight, self-hostable multi-cloud control plane: a FastAPI job/worker backend, a React GUI, per-tenant isolation, Prometheus metrics, an audit trail, and a plugin-ready handler registry.

> **Status:** Phase 0 foundation. Local/private use only until you disable dev mode and configure JWT authentication.

## Quick start (Docker)

```bash
cp .env.example .env
docker compose up --build
```

- GUI: <http://localhost:5173>
- API: <http://localhost:8000/api/health>
- Prometheus: <http://localhost:8000/api/metrics> (requires `metrics:read`)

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

## API overview

| Method | Path | Permission |
|---|---|---|
| GET | `/api/health` | public |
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

Job kinds: `discovery`, `inventory-refresh`, `diagnostic`, `test-fail`. Jobs support `priority` (`low`/`normal`/`high`), `metadata`, `max_attempts` (1–10), idempotency keys, retry backoff, cancellation, and a dead-letter queue.

## Roadmap

The phased plan is in [`docs/product/ROADMAP.md`](docs/product/ROADMAP.md): foundation → developer surface → real inventory → cost awareness → self-service → governed AI.

## License

MIT — see [LICENSE](LICENSE).
