# Deployment Guide — v0.26.0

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
- Catalog templates and workflow approvals are offline/dry-run: plan → approve → execute (dry-run default), with `approved`/`--live` accepted only from `admin`. Generated CI files queue reviewed work and generated Argo CD specs keep automated sync disabled. PeaCloud does not execute provider mutations; Phase 6's guarded apply path is adapter-gated to dry-run/local records only. Do not treat these surfaces as production writes.

## Governed agent surface (Phase 5 core preview)

The MCP tools, ask, runbook and marketplace endpoints are deterministic and offline — no LLM/RAG, no network calls and no provider writes. All MCP tools are read-only except allowlisted `create_workflow`, which needs `job:create` plus a valid approval token; missing/invalid approval returns HTTP 428. Runbook and plugin install proposals are unexecuted plans. Only the `local` deployment mode is `deployment_ready`; `byoc`, `hosted` and `msp` are roadmap/template-only with documented gaps. This is a preview, not a production-readiness claim.

## Guarded apply and audit chain (Phase 6 core preview)

- Keep `PEACLOUD_ALLOW_APPLY=false` (the default) until a real, credentialed provider adapter exists. It is the gate for mutating adapters and does not replace plan approval, the `admin` requirement for `resize`/`scale`/`delete` (and other high/critical steps), or explicit `confirm=true`.
- Adapters: `dry-run` is the default and has no side effects; `local-log` records only in-memory local records and requires approval, `confirm=true` and `PEACLOUD_ALLOW_APPLY=true`; `provider-stub` always refuses and makes no network calls. No network/provider SDK calls ship, so configure no provider credentials for apply.
- Set `PEACLOUD_APPROVAL_SECRET` to the same stable value on every API worker that verifies apply approval tokens; tokens are bound to the exact plan id + fingerprint, tenant, subject and expiry. Empty values generate per-process random secrets.
- `PEACLOUD_AUDIT_CHAIN_FILE` is optional: when set, the tenant-scoped SHA-256 chain is atomically written to that path; when unset, it is in-memory only. Place the file on persistent storage with restrictive permissions and include it in backups alongside a documented restore test. Rotate/verify backups independently of the base in-memory audit trail, which is unchanged.
- Run chain verification in CI after each deployment or restore: `python -m pea --role auditor --tenant demo audit-chain-verify` (or `POST /api/audit/chain/verify`). Export with `GET /api/audit/chain/export` / `pea audit-chain`. Verification detects tampering and secret-like fields are rejected; it is not a compliance certification.
- Failed apply steps roll back previously applied steps in reverse order and emit events via `log_event`. This is still a preview with no real provider writes.

## Drift, ownership and saved views (Phase 7 core preview)

- Snapshots are explicit, point-in-time copies of the current read-only inventory: call `POST /api/snapshots` (or `pea snapshot-create`) then `POST /api/snapshots/diff` / `GET /api/snapshots/diff-latest`. There is no polling or built-in scheduler; schedule snapshot creation externally if periodic comparisons are desired.
- `PEACLOUD_SNAPSHOT_FILE` is optional. When unset, snapshots are in-memory only; when set, place the JSON file on persistent storage with restrictive permissions, include it in backups alongside the audit chain file and document a restore test. Snapshot files contain normalized resource data only and no credentials.
- Drift diffs, ownership maps (`owner`, `team`, `cost_center`, `environment` tags) and saved views are read-only. Views execute as allowlisted inventory filters only; saving/deleting a view requires `job:create`. This is not continuous compliance monitoring or a certification.

## Drift checks and policy bundles (Phase 8 core preview)

- Drift checks are explicit: create at least two snapshots (`pea snapshot-create`), then run `pea drift-check` (or `POST /api/drift/check`). There is no built-in scheduler; use an external scheduler if periodic comparisons are desired. Findings are read-only and proposed actions are never executed.
- `PEACLOUD_DRIFT_RULES` optionally supplies custom rule specs as a JSON list; unset means built-in rules only. Rules are deterministic and tenant-scoped; checks never write findings, queue jobs or call providers.
- Review bundles before registration: validate the spec, verify its SHA-256 checksum and assess community trust metadata. Register with `pea bundle-register --spec ...` (or `POST /api/policy-bundles`, which requires `job:create`), evaluate offline with `pea bundle-evaluate NAME` (`resources:read`), and export with `pea bundle-export NAME` (`format: peacloud-policy-bundle-v1`). Keep secrets and credentials out of bundles and exports.
- Bundles are declarative and offline: allowlisted fields/operators only, no OPA/Cedar-compatible engine execution, no global rule registration and no finding-store writes. Bundle registration/deletion requires `job:create`; evaluation and export require `resources:read`.

## Known gaps before internet exposure

- The base audit store is in-memory; JSON/CSV export (`GET /api/audit/export`) is tenant-scoped but not durable. Phase 6 adds a separate hash-chained export with optional file persistence, not a durable database audit store.
- Rate-limit counters are process-local; use shared Redis counters for multi-replica deployments.
- No SSO/SAML/SCIM or external secret manager integration yet. Quota policies are config-only (`PEACLOUD_QUOTAS`).
- No real provider apply adapter exists: `dry-run` has no side effects, `local-log` records locally only and `provider-stub` refuses. Self-service execution still cannot apply to a provider.
- No hosted BYOC tier or MSP operations; those deployment modes are templates only. No high-availability (HA) topology is defined.
- No real LLM/RAG over org documents; agent answers and proposals are deterministic/offline.
- No signed releases, SBOM signing or SOC2-ready controls/certification.
- No three design partners running PeaCloud in production.
- No continuous automatic drift monitoring, external OPA/Cedar-compatible engine execution or signed policy bundles; snapshots, diffs, drift checks, ownership maps, views and local declarative bundles are explicit, offline and read-only.

Track these in [`docs/product/ROADMAP.md`](../product/ROADMAP.md).
