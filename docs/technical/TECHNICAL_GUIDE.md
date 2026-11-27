# Technical Guide — v0.34.0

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
| Scheduler | Tenant-scoped opt-in schedules, recorded runs, single-flight and backoff | `app/scheduler.py` |
| Alerts | Severity thresholds, SHA-256 dedupe, log/file/webhook sinks | `app/alerts.py` |
| Relationships | Tenant-scoped heuristic graph derived on demand from inventory metadata | `app/relationships.py` |
| Discovery | Explicit tenant-scoped source registry and read-only expansion plan | `app/discovery.py` |
| View sharing | View ownership, visibility and role-gated tenant-scoped sharing | `app/view_sharing.py` |
| Trust | Ed25519 bundle signatures, public-key registry/rotation/revocation, tiers, offline verification and authority fetch plan | `app/trust.py` |
| Policy engines | Opt-in external OPA/Cedar/Custodian adapters, URL allowlist, bounded responses, normalized findings | `app/policy_engines.py` |
| Provider apply | Guarded credentialed adapters, explicit capability matrix, read-only credential plan, redacted local records and in-process idempotency | `app/provider_apply.py` |
| Cost proof | Operator-supplied FOCUS reconciliation, plan-only rightsizing/preview handoffs, observed-state delivery proof and reproducible case studies | `app/cost_proof.py` |
| Identity | Explicit provider claim verification, group/tenant mapping, SCIM-like provisioning records | `app/identity.py` |
| Persistence | Tenant-keyed opt-in JSON documents with atomic writes and deterministic exports | `app/persistence.py` |
| Postgres scaffold | Offline migration checksum, table/RLS/policy static verification — no database connection | `app/postgres.py`, `migrations/001_init.sql`, `scripts/migrate_postgres.py` |
| Tenants | Lifecycle records, authentication gate, export archive and confirm-only delete | `app/tenants.py` |
| RBAC policy | Centralized deterministic view/share/bundle/tenant decision catalog | `app/rbac.py` |

## Configuration

All settings are environment-driven; see `.env.example`.

- `PEACLOUD_DEV_MODE`: when `true`, explicit `X-Role`/`X-Tenant` headers are accepted. Never enable on a public endpoint.
- `PEACLOUD_JWT_SECRET` / `PEACLOUD_JWT_ALGORITHM`: required in production mode for local JWTs.
- `PEACLOUD_IDENTITY_PROVIDERS`: optional JSON list of explicit `oidc`/`saml`/`scim` provider mappings. Federated tokens carry `idp`; group/tenant mappings are never inferred.
- `PEACLOUD_IDENTITY_FILE`, `PEACLOUD_TENANT_FILE`, `PEACLOUD_COST_PROOF_FILE`: optional atomic JSON persistence paths; unset means process-local memory.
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
- `PEACLOUD_ALLOW_APPLY`: default `false`. Enables mutating apply adapters only after explicit approval and `confirm=true`; keep false unless guarded apply is intended.
- `PEACLOUD_AUDIT_CHAIN_FILE`: optional path for atomically written hash-chain persistence; unset means the chain is in-memory only.
- `PEACLOUD_SNAPSHOT_FILE`: optional path for durable JSON snapshot persistence; unset means snapshots are in-memory only.
- `PEACLOUD_DRIFT_RULES`: optional JSON list of custom drift rule specs; unset means built-in rules only.
- `PEACLOUD_SCHEDULER_ENABLED`: default `false`. Gates the opt-in daemon loop; no thread starts at import and `start()` only runs a loop when this is truthy.
- `PEACLOUD_SCHEDULE_FILE`: optional path for durable JSON schedule and run persistence; unset means schedules and runs are in-memory only.
- `PEACLOUD_ALERT_FILE`: optional path for JSONL alert output; unset means alerts are in-memory only (recent buffer capped at 500).
- `PEACLOUD_ALERT_WEBHOOKS`: optional JSON list of allowlisted webhook URLs; webhook delivery refuses when no URL is configured. Signatures reuse `PEACLOUD_APPROVAL_SECRET`.
- `PEACLOUD_ALERT_SUPPRESSION_SECONDS`: default 300; SHA-256 alert dedupe suppression window.
- `PEACLOUD_DISCOVERY_SOURCES`: optional JSON list of explicitly configured read-only source definitions (AWS organization roles, Azure subscriptions, GCP projects, Kubernetes contexts); empty means none configured. No credentials are invented and no provider is called automatically.
- `PEACLOUD_TRUST_KEYS`: optional JSON list of public Ed25519 verification key records (`kid`, `public_key_pem`, `status`, optional `checksum`/`source`). Only public keys are registered; private keys are returned to the caller by keypair generation and never stored by PeaCloud. Verified keys are published by kid/fingerprint.
- `PEACLOUD_TRUST_AUTHORITY_URL`: optional authority base URL (https any host, http only localhost/127.0.0.1); used only to build an offline fetch plan with pinned checksums, never to fetch automatically.
- `PEACLOUD_REQUIRE_BUNDLE_TIER`: optional minimum tier (`community` default, `attested` or `signed`) required by `POST /api/policy-bundles/{name}/evaluate`. Higher values make evaluation fail with 403 until a matching attestation or valid applied signature exists.
- `PEACLOUD_POLICY_ENGINES`: optional JSON list of external engine definitions (`name`, `kind` of `opa`/`cedar`/`custodian`, `endpoint`, `enabled`); `enabled` must be explicit and defaults to false. No engine binary is bundled.
- `PEACLOUD_ALLOW_PROVIDER_APPLY`: default `false`. Additional gate for real provider writes, required together with `PEACLOUD_ALLOW_APPLY`, an existing approval token, `confirm=true` and the risk/role gate.
- `PEACLOUD_PROVIDER_APPLY_SOURCES`: JSON list of provider kinds (`aws`, `azure`, `gcp`, `kubernetes`) or `*`; unset or empty denies all writes. Removing a source stops further actions; revoke credentials in provider IAM for full revocation (no instantaneous IAM revocation detection is claimed). Credentials are ambient only — no secrets in configuration or job payloads.
- Optional dependency: `pip install -r requirements-trust.txt` installs `cryptography` for Ed25519 bundle signing/verification. It is imported lazily; core PeaCloud, including HMAC attestation, works without it, and signing/verification then fails with a clear error.
- Cost proof (Phase 14) requires **no new environment variable**: it reuses `PEACLOUD_APPROVAL_SECRET` for report HMAC when configured. Reconciliation data comes only from operator-supplied FOCUS rows passed to the API/CLI; no export is read from the deployment environment.

## Queue semantics

Jobs move through `queued → running → succeeded`, with transient failures returning to `queued` after an exponential backoff (`available_at`) and permanent failures reaching `dead_letter`. Priority is `high > normal > low`. Idempotency keys return the same active job. Cancellation is cooperative for running jobs.

In Redis mode, ready jobs live in `ready:high`, `ready:normal`, `ready:low` sorted sets scored by `available_at`; a Lua script performs an atomic priority-ordered claim.

## Self-service execution model

Catalog plan → approval gate → execute (dry-run default) → optional admin-only `approved`/`--live` bypass. `app/catalog.py` renders templates and checks quotas but never provisions; `app/workflows.py` validates the DAG, runs topological levels, pauses at `approval_required` steps, resumes after `approve_step`, skips dependents of failed steps and compensates completed steps in reverse order. The default executor calls the existing handler registry (for example `diagnostic` and `discovery`), so no cloud writes occur. CI/IaC generators emit plan → approval → queued-apply files only; signed webhooks are verified with `PEACLOUD_WEBHOOK_SECRET` and normalized to audit events. The Phase 6 guarded apply path below is separate from this offline executor; its built-in adapters perform no provider writes, and Phase 13 adds separately gated `provider-*` adapters.

## Governed agent execution model

At Phase 5, read-only by default: seven MCP tools only observe tenant data. The only mutation, `create_workflow`, is allowlisted, requires `job:create` and an HMAC approval token bound to the exact canonical arguments, tool, tenant, subject and expiry; verification is constant-time. A missing/invalid token returns HTTP 428 with `detail` plus `requirements`, and tool permission failures return 403. Runbook and marketplace proposals are offline workflow plans (`approval_required: true`, `executed: false`); plugin entrypoints are never imported. Phase 16 adds four local-intelligence tools without network access or an external model; the separate guarded apply path remains below.

## Governed intelligence execution model (Phase 16)

`app/governed_intelligence.py` reads only exact text/markdown files listed in `PEACLOUD_INTELLIGENCE_SOURCES`. Every entry requires a name, path and one explicit tenant; wildcards are rejected. Files are read with UTF-8, split into local chunks, and secret-like or instruction-like lines are replaced with `[redacted by policy]` before retrieval. No directory discovery, tokenizer/model download, external LLM, vector database, credential read or network call occurs.

`query()` first screens the question with the deterministic `app.ask` parser plus explicit prompt-injection/SQL/command patterns. Unsafe questions return a safe refusal; safe questions retrieve only chunks whose source tenant equals `Principal.tenant`, rank them by deterministic term overlap and return cited excerpts with source, tenant, chunk index and checksum. If no chunk matches, the existing `app.ask.answer()` fallback answers without a model. Token and USD estimates are local guardrails controlled by `PEACLOUD_INTELLIGENCE_TOKEN_BUDGET`, `MAX_CHUNKS`, `MAX_SOURCES` and `USD_PER_1K_TOKENS`; no spend is incurred.

`intelligence_propose` requires `job:create` and the same HMAC approval token bound to exact arguments, tenant, subject and expiry. It validates a small step allowlist, creates a Phase 6 apply plan with a fingerprint, and returns `status=planned`, `executed=false` and `autonomous=false`. It never calls `execute_plan`; approval, `confirm=true`, risk/role gates and Phase 13 adapter gates remain authoritative. `/api/mcp/call`, `/api/mcp/approvals` and all Phase 16 routes append hash-chained audit events with tool name, argument hash, read-only flag and expiry metadata only—never raw prompts, arguments or tokens. `POST /api/intelligence/eval/run` runs deterministic offline cases and `pea intelligence-eval-run` exits non-zero when a case fails. `PEACLOUD_INTELLIGENCE_FILE` optionally stores the last eval result via the tenant-keyed atomic JSON store; unset means process-local memory.

## Guarded apply execution model

Plans are tenant-scoped and fingerprinted with SHA-256 over their exact steps and context. Step kinds are allowlisted with risk levels: `tag_resource` (low), `set_property`/`start`/`stop` (medium), `resize`/`scale` (high) and `delete` (critical); high/critical steps require `admin`. Approval reuses the `app/mcp.py` HMAC machinery with `PEACLOUD_APPROVAL_SECRET`, bound to tool `apply_plan`, exact plan id + fingerprint, tenant, subject and expiry, and `confirm=true` is required to execute. Adapters are `dry-run` (default, no side effects), `local-log` (in-memory local records only; requires approval, confirm and `PEACLOUD_ALLOW_APPLY=true`) and `provider-stub` (always refuses; no network). A failed step rolls back previously applied steps in reverse order, and events are emitted via `log_event`.

The audit chain in `app/audit_chain.py` is a tenant-scoped SHA-256 hash chain over audit events with optional atomic file persistence (`PEACLOUD_AUDIT_CHAIN_FILE`), tamper verification, JSON export and rejection of secret-like fields. Chain verification checks link integrity; it is not a compliance certification. No network or provider SDK calls ship in the built-in adapters; Phase 13's explicitly registered `provider-*` adapters may call providers only behind the additional gates below.

## Credentialed provider apply execution model (Phase 13)

`app/provider_apply.py` adds `ProviderApplyError`, `ALLOW_PROVIDER_APPLY_ENV='PEACLOUD_ALLOW_PROVIDER_APPLY'`, `SOURCES_ENV='PEACLOUD_PROVIDER_APPLY_SOURCES'`, `CAPABILITIES`, `capability_matrix()`, `credential_plan(tenant)`, `gate_status()`, `register_adapters()` plus redacted local records and in-process idempotency records. The provider transport itself is ungated: all authorization lives in `provider_apply` and the existing `app/apply.py` pipeline. `register_adapters()` explicitly registers `provider-aws`, `provider-azure`, `provider-gcp` and `provider-kubernetes` into `app.apply.adapter_registry`; nothing is registered implicitly.

| Provider | Supported apply actions |
|---|---|
| AWS | `tag_resource`, `start`, `stop` |
| Azure | `start`, `stop` |
| GCP | `start`, `stop` |
| Kubernetes | none (read-only) |

`resize` and `delete` are unsupported everywhere. Rollback is a best-effort inverse action (`start` ↔ `stop`); tag rollback needs prior tags supplied by the caller. There are no autonomous operations.

A real write requires every gate: an existing apply approval token (HMAC with the deployment-local `PEACLOUD_APPROVAL_SECRET`), `confirm=true`, the risk/role gate from `app/apply.py`, `PEACLOUD_ALLOW_APPLY=true`, `PEACLOUD_ALLOW_PROVIDER_APPLY=true` and a non-empty `PEACLOUD_PROVIDER_APPLY_SOURCES` allowlist containing the source (or `*`). `dry-run` remains the default adapter, `provider-stub` continues to refuse writes and `local-log` remains in-memory only. Credentials are ambient only (SDK env/shared config/workload identity/managed identity/kubeconfig): PeaCloud never reads, stores, exports or invents them; no secrets belong in `PEACLOUD_INVENTORY_SOURCES`, plan payloads, logs or exports, and redaction strips token/secret/password/key/credential keys. Revocation happens in provider IAM; removing a source from the allowlist stops further actions, but instantaneous IAM revocation detection is not claimed.

`credential_plan(tenant)` is READ-ONLY: it uses safe source metadata plus Phase 11 discovery sources, checks adapter availability locally via `build_provider` only, imports no SDK, makes no network call and isolates per-source errors. It is not credential discovery and grants no access. Idempotency is an in-process record keyed by `context['idempotency_key']`; it is not HA-safe and does not guarantee cloud-side dedupe, so real cloud APIs may still have side effects. Every apply continues into the existing hash-chained audit trail; `provider_apply` also keeps a redacted local record list (`GET`/clear via the provider-apply records endpoints). Phase 10 scheduling stays opt-in, Phase 11 stays heuristic/read-only and Phase 12 signatures remain bundle-only; no production-readiness or HA idempotency claim is made.

## Cost proof execution model (Phase 14)

`app/cost_proof.py` is offline and in-process: no cloud API, network call or credential access. It exposes `CostProofError`, `parse_focus`, `reconcile_focus`, `reconciliations`, `get_reconciliation`, `accept_rightsizing`, `plan_preview`, `verify_preview`, `previews`, `build_case_study`, `case_studies`, `evidence_snapshot`, `export_bundle`, `apply_retention`, `purge` and `reset`. Stores are tenant-scoped and process-local by default; setting `PEACLOUD_COST_PROOF_FILE` loads and atomically writes a tenant-keyed JSON document. `reset()` clears memory and removes the configured file for tests. Shape and arithmetic are unchanged from Phase 14.

- **FOCUS reconciliation:** `parse_focus` accepts only caller-supplied lists of FOCUS-like mappings with a recognized cost column (at least one row, at most 100,000). `reconcile_focus` requires `source.period_start` and `source.period_end` as ISO dates (`YYYY-MM-DD`), checks `period_end >= period_start`, and prorates monthly expected values linearly over the period using `days / 30`. `cost_basis` is `billed` or `effective`. Normalized rows are grouped by resource id (falling back to service); mixed currencies are rejected and a declared `source.currency` must match the detected currency. Default expected values come from the local rightsizing rate card, explicitly illustrative and **not** a cloud price list; an operator-supplied `expected` map is accepted and labeled `operator-supplied`. The gate fails when `abs(total variance pct) > threshold_pct` **or** export resources have no expected value. Reports record `source.content_sha256`, proration details, groups, totals, gate reasons and a SHA-256 `content_hash`; with `PEACLOUD_APPROVAL_SECRET` configured they also carry a deployment-local HMAC integrity hint, not a signed software release.
- **Rightsizing acceptance:** `accept_rightsizing` looks up an existing recommendation, requires AWS and `idempotency_key`, and calls the existing `create_plan` with one `tag_resource` step carrying `peacloud:rightsizing=accepted` plus `peacloud:recommendation`. It creates a plan only: it never issues an approval token, executes, stops, resizes or deletes. Resize/delete remain unsupported by the Phase 13 capability matrix.
- **Preview plan:** `plan_preview` accepts only actions supported by the Phase 13 capability matrix for the named provider, requires tags `peacloud:preview=true` and `peacloud:owner=<name>` on every resource, a positive `max_monthly_usd`, an idempotency key and `1 <= ttl_seconds <= 600`. It returns a guarded apply plan plus a proof record with a 600-second budget; no environment is provisioned.
- **Preview verification:** `verify_preview` takes operator-supplied `observed_states` for every planned resource. Teardown states are `stopped`/`terminated`/`deleted`/`absent` and mean observed stopped or absent, **not** proven destruction. `delivered_in_time` is elapsed wall-clock time from plan creation to verification, not measured provider delivery time. The proof records `duration_seconds`, `passed`, status and evidence hash.
- **Case studies:** `build_case_study` requires an existing stored reconciliation (`reconciliation_id`) and at least one assumption; it copies the report's source, cost basis, expected source and totals. `savings_claim_status` is `unclaimed` unless an operator supplies a separately verified `verified_savings_usd`. No export, savings figure or provider-console proof is bundled and no numbers are invented.
- **Audit and evidence:** all seven cost-proof API actions enter the existing hash-chained audit trail with redacted details. `evidence_snapshot` supplies a detached `cost_proof` section for `peacloud-evidence-pack-v1`; packs include no secrets. HMAC is deployment-local and is not certification, a signed release or production readiness. No automatic monitoring, external LLM/RAG service, hosted BYOC, full IdP interoperability certification or automatic provider state verification is implemented. Phase 15 adds opt-in persistence, explicit export/retention and claim mapping without changing the cost gate.

## Enterprise identity and persistence execution model (Phase 15)

`app/auth.py` still owns the `Principal(subject, role, tenant, permissions)` shape. In dev mode it requires explicit `X-Role`/`X-Tenant` headers. In production mode it first checks for a federated token: a JWT with an `idp` claim naming a configured provider is verified with that provider's algorithm/key and issuer/audience, then mapped to tenant/role via operator-supplied rules. Tokens without `idp` keep the existing local-JWT path. Every principal now passes through `tenants.ensure_active`; unknown tenants remain active for backward compatibility, while explicitly disabled or deleted tenants receive `403`.

`app/identity.py` never fetches discovery documents, parses raw SAML XML or calls a SCIM endpoint. `oidc`/`saml` providers consume signed JWTs already exchanged by the operator's IdP/gateway; `scim` providers normalize operator-supplied User resources, redact secret-like fields and persist only to the mapped tenant. Highest mapped group role wins; unmapped groups fall back to `default_role` or are denied. `provider_plan()` exposes only booleans and mappings, never keys or secrets.

`app/persistence.py` provides a tenant-keyed JSON document store with `FORMAT='peacloud-json-state-v1'`. A missing or corrupt file starts empty rather than crashing the service; writes use a temp file plus `os.replace`. The same layer backs identity users (`PEACLOUD_IDENTITY_FILE`), tenant lifecycle records/exports (`PEACLOUD_TENANT_FILE`) and cost-proof records (`PEACLOUD_COST_PROOF_FILE`). With no path configured, behavior is identical to earlier phases: in-memory only.

`app/tenants.py` archives a deterministic export before delete, requires `confirm=true`, clears local identity/cost-proof state and retains the append-only audit chain. Export hashes exclude call-time fields (`exported_at`, nested `generated_at`) so repeated exports of unchanged state hash identically. `app/rbac.py` centralizes view/share/bundle/tenant decision rules for inspection and tests; route-level `require_permission(...)` dependencies remain authoritative.

`migrations/001_init.sql` plus `app/postgres.py` and `scripts/migrate_postgres.py` are offline scaffolding: tenant-keyed tables with `ROW LEVEL SECURITY` and `current_setting('peacloud.tenant', true)` policies for jobs, audit, snapshots, cost proof and identity. The API only returns the migration plan/checksum and static verification. PeaCloud does not import a Postgres driver, open a connection or apply the SQL. A guarded operator `--apply` refuses without an explicit DSN, `--confirm-copy` and locally installed `psycopg`; operators must test on a copy of live data. Runtime storage remains Redis, in-memory and the optional JSON files above. This is self-hostable scaffolding, not hosted BYOC or a durable runtime queue replacement.

## Drift and ownership execution model

`app/snapshots.py` captures a point-in-time, tenant-scoped local copy of the current read-only inventory: resources are normalized and sorted by id before storage. Snapshots are immutable, optionally persisted as JSON via `PEACLOUD_SNAPSHOT_FILE` (in-memory when unset), and require no provider calls beyond the existing inventory read. `diff_snapshots`/`diff_latest` compare two snapshots deterministically and emit added/removed/changed resources with field-level changes, severity (`high` state; `medium` region/type/provider/tags; otherwise `low`) and counts. Creation and comparison are explicit; there is no provider polling. Drift checks remain manual by default and any scheduling is opt-in only (see below).

`app/ownership.py` derives ownership from case-insensitive `owner`, `team`, `cost_center` and `environment` tags (`unassigned` when absent), groups resource counts/providers/environments and can correlate the caller's existing tenant costs. Saved views accept only allowlisted filters (`provider`, `type`, `region`, `state`, `owner`, `source`) and execute as read-only inventory filters. Nothing writes to a provider: no tags, resources or cloud state are modified.

## Drift check and policy bundle execution model

Execution is explicit and deterministic: checks are invoked by the caller, evaluation is read-only, findings are not stored and proposed actions are never executed. Checks remain manual by default; Phase 10 scheduling is opt-in via a manual tick or an explicitly enabled daemon loop. There are no provider writes.

`app/drift_rules.py` holds a tenant-scoped registry: built-ins `unexpected-resource-added`, `resource-removed`, `state-changed` (high), `owner-removed` and `region-changed` (medium), plus custom rules from `PEACLOUD_DRIFT_RULES` or explicit registration. Conditions use `resource_added`, `resource_removed`, `state_changed`, `field_changed` and `tag_removed` with optional `provider`/`from`/`to` filters. `run_drift_check(tenant)` diffs the latest two local snapshots and returns findings plus severity counts; it never writes findings to a store, queues jobs or touches providers.

`app/policy_bundles.py` validates declarative JSON bundles (`name`, `version`, `description`, `author`, a SHA-256 checksum and community trust metadata), restricting conditions to allowlisted fields (`name`, `provider`, `type`, `region`, `state`, `source`, `tags.owner`, `tags.team`, `tags.cost_center`, `tags.environment`) and operators (`eq`, `ne`, `in`, `not_in`, `contains`, `exists`). Built-ins are `baseline-v1` and `cost-hygiene-v1`. `evaluate_bundle` reads tenant inventory only and returns read-only findings; `export_bundle` emits `format: peacloud-policy-bundle-v1`. There is no global policy rule registration, embedded OPA/Cedar execution or finding-store write; Phase 12 adds opt-in external engine adapters.

## Bundle attestation and evidence execution model

`app/attestation.py` hashes a bundle's canonical name/version/checksum/rules (`content_hash`) and issues stateless HMAC tokens over that hash plus issuer (`local-admin` by default), issue/expiry and tier `attested` (TTL 3600 seconds by default). `verify_bundle_attestation` returns valid/tier/reason without raising on malformed input; `apply_attestation` records a verified attestation and upgrades bundle trust; `require_attested` enforces attestation only when `PEACLOUD_REQUIRE_ATTESTED_BUNDLES` is truthy (default off). The API exposes issue, explicit apply (`POST /api/policy-bundles/{name}/apply-attestation`, `job:create`, body `{"token": "..."}`, rejects invalid tokens) and verify (`resources:read`) steps. The HMAC is deployment-local with the shared `PEACLOUD_APPROVAL_SECRET`: it is not a public-key or third-party signature, not a signed software release and not a certification.

`app/evidence.py` assembles `peacloud-evidence-pack-v1` packs on demand from already-shipped local state: `audit_chain`, `policy_bundles`, `drift_rules`, `snapshots`, `drift_check`, `ownership` and `cost_proof` (Phase 14 reconciliation, preview and case-study records). Assembly is point-in-time and tenant-scoped; `generated_at` is recorded but excluded from the SHA-256 `content_hash`, so identical state hashes identically. The pack carries `attestation.tier='attested'` with an HMAC over format + tenant + content hash when the approval secret is configured, otherwise `unattested` with no signature. `verify_evidence_pack` recomputes the hash and signature and returns checks/reason without raising; verification is read-only and uses no live state.

This surface starts no background loop and collects no continuous evidence; opt-in scheduling does not assemble packs. There is no provider write, network call or external policy engine here. Packs contain no secrets or environment values and cannot detect drift after assembly. This is not production readiness or SOC2.

## Scheduling and alerts execution model

`app/scheduler.py` holds tenant-scoped schedules for `drift_check`, `inventory_refresh` and `cost_scan`, each with an interval, severity threshold and sinks. `process_due()` handles a manual tick; `start()`/`stop()` control the in-process daemon loop. No thread starts at import and the loop runs only when `PEACLOUD_SCHEDULER_ENABLED` is truthy **and** `start()` is invoked. Schedules are enabled explicitly, single-flight is per tenant/schedule within a process, failures apply backoff, and runs are recorded with status, duration, summary and error. Replay reads recorded runs only and does not re-execute checks. `PEACLOUD_SCHEDULE_FILE` optionally persists schedules and runs as JSON.

Runners reuse the existing read-only check functions — no provider writes, no external policy engine and no autonomous remediation. This is opt-in automation of manual checks, not continuous compliance monitoring or automatic drift detection in the default product; multi-worker HA-safe scheduling is not implemented.

`app/alerts.py` filters findings by a per-schedule severity threshold and deduplicates by SHA-256 within `PEACLOUD_ALERT_SUPPRESSION_SECONDS` (default 300). The `log` sink emits structured records, the `file` sink appends JSONL to `PEACLOUD_ALERT_FILE`, and the `webhook` sink posts HMAC-SHA256-signed payloads to URLs allowlisted in `PEACLOUD_ALERT_WEBHOOKS` using `PEACLOUD_APPROVAL_SECRET`; no URL means delivery refuses. Secret fields are stripped from payloads and the in-memory recent-alert buffer is capped at 500. Webhook HMAC is deployment-local, not a public-key signature or signed release, and the app makes no other network calls.

## Resource context execution model

`app/relationships.py` builds a tenant-scoped graph on demand from the caller's current inventory: `tags`/`extra` markers (`depends_on`, `parent`) and Kubernetes owner references. It detects cycles and exposes the full graph, neighbors, bounded paths (optional `max_depth`) and cycles. The module is stateless and derived on demand — no persistence, no provider calls and no authoritative topology claim; relationships are heuristic navigation hints only.

`app/discovery.py` validates and stores explicitly configured tenant-scoped source definitions from `PEACLOUD_DISCOVERY_SOURCES` (AWS organization roles, Azure subscriptions, GCP projects, Kubernetes contexts) plus API-created entries. `discovery_plan()` reports which accounts/projects/contexts would be queried and whether an installed lazy-loaded read adapter supports each. It starts no refresh, invents no credentials, grants no access and performs no provider writes or network calls from the module. Any later refresh reuses the existing read-only inventory refresh path; Phase 10 scheduling remains opt-in and manual checks remain the default.

`app/view_sharing.py` adds `owner`, `visibility` (`private`/`tenant`/`shared`) and a role-gated `shared_with` list to saved views, with tenant isolation across all reads and mutations. Access is limited to the owner, tenant-visible views or explicitly shared roles; share/claim mutations require `job:create`. There is no public link, hosted collaboration service or cross-tenant visibility. The API, Python SDK/CLI, frontend Context page and TypeScript SDK mirror these surfaces.

## Trust and external engine execution model

`app/trust.py` is opt-in and offline except for signing key material supplied by the caller. Keypair generation returns a private Ed25519 key to the caller only; PeaCloud stores no private key. A public-key registry (`PEACLOUD_TRUST_KEYS`) supports `kid`-addressed rotation and revocation — register the new key before revoking the old one, and revocation invalidates verification. `sign_bundle` signs the existing `attestation.content_hash` (canonical name/version/checksum/rules), so bundle edits invalidate the signature; verification is offline, returns structured checks and changes no state. Only an explicit apply records the signature and raises bundle trust to `signed`. Effective tiers are `community` (default), `attested` (deployment-local HMAC) and `signed` (Ed25519 public-key), with stale signatures downgrading to `community`; a tier gate rejects bundles below the required tier, and a failed signature blocks both applying it and evaluation under that gate. The optional `PEACLOUD_TRUST_AUTHORITY_URL` produces a fetch plan with pinned checksums offline — no fetch, no certificate authority and no third-party endorsement. `cryptography` is imported lazily from optional `requirements-trust.txt`; without it, signing/verification fails with a clear error while core PeaCloud and HMAC attestation keep working.

`app/policy_engines.py` holds an opt-in registry of `opa`/`cedar`/`custodian` external services (`PEACLOUD_POLICY_ENGINES`) with `enabled` explicit and false by default, an injectable adapter interface, endpoint allowlisting (https any host, http only localhost/127.0.0.1), bounded response size and deterministic normalized findings. Registration and listing are local and read-only; no network request occurs until `POST /api/policy-engines/{name}/evaluate` is explicitly invoked. Compatibility means calling an external service's API — no engine binary is embedded — and there is no automatic policy monitoring. All Phase 12 code is read-only with no provider writes; bundle verification and trust-authority planning are offline. These are policy-bundle signatures with locally managed keys, not signed software releases, certificates/CAs, third-party endorsements, SOC2 certification or production readiness. Twelve API endpoints (8 trust + 4 engine), Python SDK/CLI methods, TypeScript SDK methods, Evidence-page trust/key controls and a Policy-page engine panel mirror the surfaces; Phase 10 scheduling remains opt-in and Phase 11 remains read-only/heuristic.

## Local verification

```bash
PYTHONPATH=. pytest -q
cd frontend && npm ci && npm run typecheck && npm run build
docker compose config --quiet
```
