# Deployment Guide — v0.23.0

> The Word document `PeaCloud_v0.16_Production_Deployment_Guide.docx` is a historical design document. It references modules (`migrations/`, `deploy/helm/`, `app/secrets/`, `PEACLOUD_*` settings) that were removed in v0.16 and are not present in this tree. This file is the current guide.

## Developer preview (local/private)

```bash
cp .env.example .env
docker compose up --build
```

Compose starts Redis, API, workers and the Vite GUI. `PEACLOUD_DEV_MODE=true` is set for preview only.

## Hardened single-host deployment

1. Set `PEACLOUD_DEV_MODE=false` and a strong `PEACLOUD_JWT_SECRET`.
2. Provide signed JWTs with `sub`, `role`, `tenant`, `exp` to clients.
3. Run Redis with persistence enabled; point API and workers at the same `PEACLOUD_REDIS_URL`.
4. Terminate TLS at a reverse proxy; restrict `/api/metrics` and `/api/audit` at the network edge in addition to role checks.
5. Build the frontend for production: `cd frontend && npm ci && npm run build`, then serve `frontend/dist` with any static server proxying `/api` to the API.
6. Run `PYTHONPATH=. pytest -q`, `npm run typecheck`, `npm run build`, and `docker compose config --quiet` in CI before release. Generate the dependency inventory in CI with `python scripts/generate_sbom.py --output sbom.json` (also exposed as `GET /api/sbom`).
7. Set `PEACLOUD_APPROVAL_SECRET` to one stable value for every API worker that verifies MCP approval tokens. If left empty, each process generates its own random secret and tokens will not verify across workers. The secret is never logged.

## Self-service configuration (Phase 4)

- Set `PEACLOUD_WEBHOOK_SECRET` to a strong shared secret before accepting `POST /api/webhooks/{provider}?tenant=...`; the endpoint returns HTTP 503 until it is configured. GitHub sends `X-Hub-Signature-256` (HMAC-SHA256 over the raw body), GitLab sends `X-Gitlab-Token`; verification is constant-time and the secret is never logged. Terminate TLS and restrict webhook ingress at the proxy.
- Set `PEACLOUD_QUOTAS` to a JSON array of tenant limits, for example `[{"tenant":"demo","max_environments":5,"max_monthly_usd":200}]`. Requests that exceed the quota are rejected without creating a workflow.
- Catalog templates and workflow approvals are offline/dry-run: plan → approve → execute (dry-run default), with `approved`/`--live` accepted only from `admin`. Generated CI files queue reviewed work and generated Argo CD specs keep automated sync disabled. PeaCloud does not execute provider mutations; an explicit, approved apply path is future work. Do not treat these surfaces as production writes.

## Governed agent surface (Phase 5 core preview)

The MCP tools, ask, runbook and marketplace endpoints are deterministic and offline — no LLM/RAG, no network calls and no provider writes. All MCP tools are read-only except allowlisted `create_workflow`, which needs `job:create` plus a valid approval token; missing/invalid approval returns HTTP 428. Runbook and plugin install proposals are unexecuted plans. Only the `local` deployment mode is `deployment_ready`; `byoc`, `hosted` and `msp` are roadmap/template-only with documented gaps. This is a preview, not a production-readiness claim.

## Known gaps before internet exposure

- Audit is in-memory; JSON/CSV export (`GET /api/audit/export`) is tenant-scoped but not durable, and hash-chained export remains pending.
- Rate-limit counters are process-local; use shared Redis counters for multi-replica deployments.
- No SSO/SAML/SCIM or external secret manager integration yet. Quota policies are config-only (`PEACLOUD_QUOTAS`).
- No destructive cloud operations are enabled; self-service execution cannot apply to a provider.
- No hosted BYOC tier or MSP operations; those deployment modes are templates only. No high-availability (HA) topology is defined.
- No real LLM/RAG over org documents; agent answers and proposals are deterministic/offline.
- No signed releases, SBOM signing or SOC2-ready controls/certification.
- No three design partners running PeaCloud in production.

Track these in [`docs/product/ROADMAP.md`](../product/ROADMAP.md).
