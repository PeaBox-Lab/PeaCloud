# PeaCloud API reference

The machine-readable schema is [`openapi.json`](openapi.json). Regenerate it with:

```bash
python scripts/export_openapi.py
```

FastAPI also serves it live at `/openapi.json` and `/docs` when the app is running.

## Authentication

Every endpoint except `/api/health` requires a permission. Two modes:

| Mode | Header |
|---|---|
| Developer preview (`PEACLOUD_DEV_MODE=true`) | `X-Role: operator` and `X-Tenant: demo` — both headers are required, there are no defaults |
| Production | `Authorization: Bearer <jwt>` with claims `sub`, `role`, `tenant`, `exp` |

Roles: `viewer`, `operator`, `auditor`, `admin`. See [`../security/SECURITY_MODEL.md`](../security/SECURITY_MODEL.md) for the permission matrix.

```bash
# developer preview
curl -H 'X-Role: operator' -H 'X-Tenant: demo' \
  http://localhost:8000/api/resources

# production
curl -H "Authorization: Bearer $PEACLOUD_TOKEN" \
  http://localhost:8000/api/resources
```

## Endpoints

| Method | Path | Permission | Description |
|---|---|---|---|
| GET | `/api/health` | public | Liveness and version |
| GET | `/api/handlers` | `job:read` | Catalog of registered job handlers |
| GET | `/api/resources` | `resources:read` | Tenant-filtered inventory |
| GET | `/api/jobs` | `job:read` | Tenant-filtered jobs |
| GET | `/api/jobs/{jid}` | `job:read` | Single job (403 on tenant mismatch) |
| POST | `/api/jobs/{kind}` | `job:create` | Enqueue a job |
| POST | `/api/jobs/{jid}/cancel` | `job:cancel` | Cancel a queued/running job |
| POST | `/api/jobs/{jid}/retry` | `job:retry` | Requeue a dead-letter job |
| GET | `/api/worker/status` | `worker:status` | Job counts by state and worker count |
| POST | `/api/worker/run-one` | `worker:control` | Process one job in the API process |
| GET | `/api/metrics` | `metrics:read` | Prometheus text exposition |
| GET | `/api/audit` | `audit:read` | Tenant-filtered audit trail |

### Enqueue parameters

`POST /api/jobs/{kind}`

| Parameter | Type | Default | Notes |
|---|---|---|---|
| `max_attempts` | int | 3 | 1–10 |
| `idempotency_key` | str | none | Duplicate active keys return the original job |
| `priority` | str | `normal` | `high` > `normal` > `low` |
| `metadata` | JSON string | none | Handler input and job flags; include `{"dry_run": true}` for a preview-only job |

The `metadata` JSON object is parsed explicitly and merged into the job payload (where handlers read their arguments) as well as stored on job metadata. Invalid JSON returns HTTP 400.

Job kinds are provided by the handler registry. Built-ins include `discovery`, `inventory-refresh`, `diagnostic`, `test-fail`, plus the Phase 1 safe handlers (`json_validate`, `json_diff`, `jwt_decode`, `hash`, `uuid`, `cron_parse`, `tag_audit`, `log_redact`, `cost_estimate`, `idle_check`). Unknown kinds are rejected with HTTP 400; add your own via `PEACLOUD_PLUGINS_DIR`.

```bash
curl -X POST -H 'X-Role: operator' -H 'X-Tenant: demo' \
  'http://localhost:8000/api/jobs/hash?metadata=%7B%22text%22%3A%22hello%22%2C%22algorithm%22%3A%22sha256%22%7D&priority=high'
```

## CLI equivalent

Everything above is available through the `pea` CLI (Phase 1):

```bash
python -m pea --role operator --tenant demo jobs
python -m pea --role operator --tenant demo enqueue hash --metadata '{"text":"hello"}' --priority high
python -m pea --role operator --tenant demo status
python -m pea --role operator --tenant demo handlers
python -m pea --json metrics
```

See [`../../README.md`](../../README.md) for the full CLI/SDK section.
