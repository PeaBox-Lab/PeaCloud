# Technical Guide — v0.21.0

## Components

| Component | Technology | Entry point |
|---|---|---|
| API | FastAPI, Pydantic v2, Uvicorn | `uvicorn app.main:app` |
| Queue | Redis sorted sets (or in-memory fallback) | `app/jobs.py` |
| Worker | Python `ThreadPoolExecutor` | `python -m app.workers.worker` |
| Frontend | React + Vite + TypeScript | `npm run dev` in `frontend/` |
| Metrics | `prometheus-client` | `GET /api/metrics` |
| Audit | Tenant-scoped append-oriented list | `GET /api/audit` |
| Rate limit | Per-tenant sliding window | `app/ratelimit.py` |
| Handlers | Registry + external plugin modules | `app/handlers/`, `app/plugins.py` |
| Inventory | Lazy read-only AWS/Azure/GCP/Kubernetes SDKs | `app/providers/`, `app/inventory.py` |
| Policy | Offline rules and proposed actions | `app/policy/` |
| Query | Tenant-scoped read-only SQLite | `app/query.py` |
| Cost | FOCUS ingestion, allocation, anomalies | `app/cost.py` |
| Budgets | Limits, approvals, job cost ledger | `app/budgets.py` |
| Estimates | Infracost-style and resource estimates | `app/estimates.py` |
| Rightsizing | Offline savings recommendations | `app/rightsizing.py` |

## Configuration

All settings are environment-driven; see `.env.example`.

- `PEACLOUD_DEV_MODE`: when `true`, explicit `X-Role`/`X-Tenant` headers are accepted. Never enable on a public endpoint.
- `PEACLOUD_JWT_SECRET` / `PEACLOUD_JWT_ALGORITHM`: required in production mode.
- `PEACLOUD_REDIS_URL`: shared queue between API and workers. In-memory fallback is single-process only.
- `PEACLOUD_RATE_LIMIT_PER_MINUTE`: default 100.
- `WORKER_COUNT`: worker thread pool size.
- `PEACLOUD_PLUGINS_DIR`: directory of external handler modules (default `plugins/`).
- `PEACLOUD_DRY_RUN`: preview handler output without executing it.
- `PEACLOUD_INVENTORY_SOURCES`: JSON array of read-only provider specs; empty uses demo inventory. Optional SDKs are in `requirements-cloud.txt`.
- `PEACLOUD_COST_FILE`: JSON/JSONL FOCUS export; empty uses deterministic demo billing rows.
- `PEACLOUD_BUDGETS`: JSON array of monthly budgets; `PEACLOUD_COST_APPROVAL_THRESHOLD` sets the USD approval gate (default 10).

## Queue semantics

Jobs move through `queued → running → succeeded`, with transient failures returning to `queued` after an exponential backoff (`available_at`) and permanent failures reaching `dead_letter`. Priority is `high > normal > low`. Idempotency keys return the same active job. Cancellation is cooperative for running jobs.

In Redis mode, ready jobs live in `ready:high`, `ready:normal`, `ready:low` sorted sets scored by `available_at`; a Lua script performs an atomic priority-ordered claim.

## Local verification

```bash
PYTHONPATH=. pytest -q
cd frontend && npm ci && npm run typecheck && npm run build
docker compose config --quiet
```
