# Technical Guide — v0.22.0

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
| Workflows | Tenant-scoped DAGs, approval gates, compensation | `app/workflows.py` |
| Catalog | Templates, `{input.*}` rendering, quota checks | `app/catalog.py` |
| Integrations | CI/IaC generators, signed webhook verification | `app/integrations.py` |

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
- `PEACLOUD_QUOTAS`: JSON array of tenant quota specs (`tenant`, `max_environments`, `max_monthly_usd`); empty uses the built-in defaults (5 environments, $200/month).
- `PEACLOUD_WEBHOOK_SECRET`: shared secret for GitHub HMAC-SHA256 / GitLab token webhooks; webhook requests return 503 until it is configured (secret is never logged).

## Queue semantics

Jobs move through `queued → running → succeeded`, with transient failures returning to `queued` after an exponential backoff (`available_at`) and permanent failures reaching `dead_letter`. Priority is `high > normal > low`. Idempotency keys return the same active job. Cancellation is cooperative for running jobs.

In Redis mode, ready jobs live in `ready:high`, `ready:normal`, `ready:low` sorted sets scored by `available_at`; a Lua script performs an atomic priority-ordered claim.

## Self-service execution model

Catalog plan → approval gate → execute (dry-run default) → optional admin-only `approved`/`--live` bypass. `app/catalog.py` renders templates and checks quotas but never provisions; `app/workflows.py` validates the DAG, runs topological levels, pauses at `approval_required` steps, resumes after `approve_step`, skips dependents of failed steps and compensates completed steps in reverse order. The default executor calls the existing handler registry (for example `diagnostic` and `discovery`), so no cloud writes occur. CI/IaC generators emit plan → approval → queued-apply files only; signed webhooks are verified with `PEACLOUD_WEBHOOK_SECRET` and normalized to audit events. An explicit, approved apply path is future work.

## Local verification

```bash
PYTHONPATH=. pytest -q
cd frontend && npm ci && npm run typecheck && npm run build
docker compose config --quiet
```
