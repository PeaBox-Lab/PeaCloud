# Technical Guide — v0.27.0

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
| MCP | Governed tool registry, HMAC approval tokens | `app/mcp.py` |
| Ask | Deterministic tenant-scoped question intents | `app/ask.py` |
| Runbooks | Offline runbooks, unexecuted costed proposals | `app/runbooks.py` |
| Marketplace | Manifests, checksums, offline install plans | `app/marketplace.py` |
| Deployment modes | local/byoc/hosted/msp templates | `app/deployment_modes.py` |
| SBOM | Deterministic CycloneDX-like inventory | `app/sbom.py`, `scripts/generate_sbom.py` |
| Apply engine | Tenant-scoped plans, risk levels, approval, adapters, rollback | `app/apply.py` |
| Audit chain | Tenant-scoped SHA-256 chain, verification, JSON export | `app/audit_chain.py` |
| Snapshots | Tenant-scoped immutable inventory copies, deterministic drift diffs | `app/snapshots.py` |
| Ownership/views | Tag-derived ownership maps, cost correlation, saved read-only filters | `app/ownership.py` |
| Drift rules | Tenant-scoped rule registry, explicit snapshot checks, severity counts | `app/drift_rules.py` |
| Policy bundles | Validated declarative JSON specs, checksums, offline evaluation/export | `app/policy_bundles.py` |
| Bundle attestation | Stateless HMAC tokens bound to canonical bundle content hashes | `app/attestation.py` |
| Evidence packs | Deterministic point-in-time offline governance packs and verification | `app/evidence.py` |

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
- `PEACLOUD_APPROVAL_SECRET`: shared HMAC secret for MCP/apply approval tokens, bundle attestation and evidence-pack attestation; empty generates a random per-process secret. Set a stable value in multi-worker deployments so tokens and packs verify across processes (secret is never logged or written into packs). Rotation invalidates earlier attestations.
- `PEACLOUD_REQUIRE_ATTESTED_BUNDLES`: optional enforcement gate, default `false`. When truthy, `require_attested(name)` rejects bundles without a verified attestation; otherwise attestation is advisory.
- `PEACLOUD_ALLOW_APPLY`: default `false`. Enables mutating apply adapters only after explicit approval and `confirm=true`; keep false until a real adapter exists.
- `PEACLOUD_AUDIT_CHAIN_FILE`: optional path for atomically written hash-chain persistence; unset means the chain is in-memory only.
- `PEACLOUD_SNAPSHOT_FILE`: optional path for durable JSON snapshot persistence; unset means snapshots are in-memory only.
- `PEACLOUD_DRIFT_RULES`: optional JSON list of custom drift rule specs; unset means built-in rules only.

## Queue semantics

Jobs move through `queued → running → succeeded`, with transient failures returning to `queued` after an exponential backoff (`available_at`) and permanent failures reaching `dead_letter`. Priority is `high > normal > low`. Idempotency keys return the same active job. Cancellation is cooperative for running jobs.

In Redis mode, ready jobs live in `ready:high`, `ready:normal`, `ready:low` sorted sets scored by `available_at`; a Lua script performs an atomic priority-ordered claim.

## Self-service execution model

Catalog plan → approval gate → execute (dry-run default) → optional admin-only `approved`/`--live` bypass. `app/catalog.py` renders templates and checks quotas but never provisions; `app/workflows.py` validates the DAG, runs topological levels, pauses at `approval_required` steps, resumes after `approve_step`, skips dependents of failed steps and compensates completed steps in reverse order. The default executor calls the existing handler registry (for example `diagnostic` and `discovery`), so no cloud writes occur. CI/IaC generators emit plan → approval → queued-apply files only; signed webhooks are verified with `PEACLOUD_WEBHOOK_SECRET` and normalized to audit events. The Phase 6 guarded apply path below is separate from this offline executor and performs no provider writes.

## Governed agent execution model

Read-only by default: seven MCP tools only observe tenant data. The only mutation, `create_workflow`, is allowlisted, requires `job:create` and an HMAC approval token bound to the exact canonical arguments, tool, tenant, subject and expiry; verification is constant-time. A missing/invalid token returns HTTP 428 with `detail` plus `requirements`, and tool permission failures return 403. Runbook and marketplace proposals are offline workflow plans (`approval_required: true`, `executed: false`); plugin entrypoints are never imported. There is no LLM/RAG and no network access in the agent surface; Phase 6 adds the separate guarded apply path below.

## Guarded apply execution model

Plans are tenant-scoped and fingerprinted with SHA-256 over their exact steps and context. Step kinds are allowlisted with risk levels: `tag_resource` (low), `set_property`/`start`/`stop` (medium), `resize`/`scale` (high) and `delete` (critical); high/critical steps require `admin`. Approval reuses the `app/mcp.py` HMAC machinery with `PEACLOUD_APPROVAL_SECRET`, bound to tool `apply_plan`, exact plan id + fingerprint, tenant, subject and expiry, and `confirm=true` is required to execute. Adapters are `dry-run` (default, no side effects), `local-log` (in-memory local records only; requires approval, confirm and `PEACLOUD_ALLOW_APPLY=true`) and `provider-stub` (always refuses; no network). A failed step rolls back previously applied steps in reverse order, and events are emitted via `log_event`.

The audit chain in `app/audit_chain.py` is a tenant-scoped SHA-256 hash chain over audit events with optional atomic file persistence (`PEACLOUD_AUDIT_CHAIN_FILE`), tamper verification, JSON export and rejection of secret-like fields. Chain verification checks link integrity; it is not a compliance certification. No network or provider SDK calls ship.

## Drift and ownership execution model

`app/snapshots.py` captures a point-in-time, tenant-scoped local copy of the current read-only inventory: resources are normalized and sorted by id before storage. Snapshots are immutable, optionally persisted as JSON via `PEACLOUD_SNAPSHOT_FILE` (in-memory when unset), and require no provider calls beyond the existing inventory read. `diff_snapshots`/`diff_latest` compare two snapshots deterministically and emit added/removed/changed resources with field-level changes, severity (`high` state; `medium` region/type/provider/tags; otherwise `low`) and counts. Creation and comparison are explicit; there is no polling or continuous automatic drift monitoring.

`app/ownership.py` derives ownership from case-insensitive `owner`, `team`, `cost_center` and `environment` tags (`unassigned` when absent), groups resource counts/providers/environments and can correlate the caller's existing tenant costs. Saved views accept only allowlisted filters (`provider`, `type`, `region`, `state`, `owner`, `source`) and execute as read-only inventory filters. Nothing writes to a provider: no tags, resources or cloud state are modified.

## Drift check and policy bundle execution model

Execution is explicit and deterministic: checks are invoked by the caller, evaluation is read-only, findings are not stored and proposed actions are never executed. There is no background scheduler and no provider writes.

`app/drift_rules.py` holds a tenant-scoped registry: built-ins `unexpected-resource-added`, `resource-removed`, `state-changed` (high), `owner-removed` and `region-changed` (medium), plus custom rules from `PEACLOUD_DRIFT_RULES` or explicit registration. Conditions use `resource_added`, `resource_removed`, `state_changed`, `field_changed` and `tag_removed` with optional `provider`/`from`/`to` filters. `run_drift_check(tenant)` diffs the latest two local snapshots and returns findings plus severity counts; it never writes findings to a store, queues jobs or touches providers.

`app/policy_bundles.py` validates declarative JSON bundles (`name`, `version`, `description`, `author`, a SHA-256 checksum and community trust metadata), restricting conditions to allowlisted fields (`name`, `provider`, `type`, `region`, `state`, `source`, `tags.owner`, `tags.team`, `tags.cost_center`, `tags.environment`) and operators (`eq`, `ne`, `in`, `not_in`, `contains`, `exists`). Built-ins are `baseline-v1` and `cost-hygiene-v1`. `evaluate_bundle` reads tenant inventory only and returns read-only findings; `export_bundle` emits `format: peacloud-policy-bundle-v1`. There is no global policy rule registration, OPA/Cedar execution or finding-store write.

## Bundle attestation and evidence execution model

`app/attestation.py` hashes a bundle's canonical name/version/checksum/rules (`content_hash`) and issues stateless HMAC tokens over that hash plus issuer (`local-admin` by default), issue/expiry and tier `attested` (TTL 3600 seconds by default). `verify_bundle_attestation` returns valid/tier/reason without raising on malformed input; `apply_attestation` records a verified attestation and upgrades bundle trust; `require_attested` enforces attestation only when `PEACLOUD_REQUIRE_ATTESTED_BUNDLES` is truthy (default off). The API exposes issue, explicit apply (`POST /api/policy-bundles/{name}/apply-attestation`, `job:create`, body `{"token": "..."}`, rejects invalid tokens) and verify (`resources:read`) steps. The HMAC is deployment-local with the shared `PEACLOUD_APPROVAL_SECRET`: it is not a public-key or third-party signature, not a signed software release and not a certification.

`app/evidence.py` assembles `peacloud-evidence-pack-v1` packs on demand from already-shipped local state: `audit_chain`, `policy_bundles`, `drift_rules`, `snapshots`, `drift_check` and `ownership`. Assembly is point-in-time and tenant-scoped; `generated_at` is recorded but excluded from the SHA-256 `content_hash`, so identical state hashes identically. The pack carries `attestation.tier='attested'` with an HMAC over format + tenant + content hash when the approval secret is configured, otherwise `unattested` with no signature. `verify_evidence_pack` recomputes the hash and signature and returns checks/reason without raising; verification is read-only and uses no live state.

There is no background scheduler, continuous monitoring, provider write, network call or external policy engine here. Packs contain no secrets or environment values and cannot detect drift after assembly. This is not production readiness or SOC2.

## Local verification

```bash
PYTHONPATH=. pytest -q
cd frontend && npm ci && npm run typecheck && npm run build
docker compose config --quiet
```
