# Changelog

## v0.29.0 — Phase 11 core preview: resource context and view sharing

- Added `app/relationships.py`: tenant-scoped heuristic graph derived on demand from current inventory `tags`/`extra` and Kubernetes owner references using `depends_on`, `parent` and owner-ref markers, with cycle detection and read-only queries for the full graph, neighbors, bounded paths and cycles. Stateless and not persisted; no provider calls and no authoritative topology claim.
- Added `app/discovery.py`: explicitly configured, validated tenant-scoped source registry via `PEACLOUD_DISCOVERY_SOURCES` (AWS organization roles, Azure subscriptions, GCP projects and Kubernetes contexts). `discovery_plan()` describes which accounts/projects/contexts would be queried and whether an installed lazy-loaded read adapter supports each; no automatic refresh, no invented credentials, no granted access and no provider writes. A later refresh reuses the existing read-only inventory refresh.
- Added `app/view_sharing.py`: saved-view `owner`, `visibility` (`private`/`tenant`/`shared`) and role-gated `shared_with` with tenant isolation. Reads are limited to the owner, tenant-visible views or explicitly shared roles; mutations require `job:create`. No public links or hosted collaboration service.
- Added 11 API endpoints (`GET /api/relationships`, `GET /api/relationships/neighbors/{resource_id}`, `GET /api/relationships/paths` with `source`/`target` and optional `max_depth`, `GET /api/relationships/cycles`, `GET`/`POST /api/discovery/sources`, `DELETE /api/discovery/sources/{name}`, `POST /api/discovery/plan`, `GET /api/views/{name}/access`, `POST /api/views/{name}/share`, `POST /api/views/{name}/claim`), Python SDK methods (`relationship_graph`, `relationship_neighbors`, `relationship_paths`, `relationship_cycles`, `discovery_sources`, `create_discovery_source`, `delete_discovery_source`, `discovery_plan`, `view_access`, `share_view`, `claim_view`) and CLI commands (`relationships`, `rel-neighbors ID`, `rel-paths SOURCE TARGET`, `rel-cycles`, `discovery-sources`, `discovery-source-create NAME KIND --account/--subscription/--project/--context`, `discovery-source-delete NAME`, `discovery-plan`, `view-access NAME`, `view-share NAME --visibility LEVEL --roles a,b`, `view-claim NAME`). App version is now 0.29.0.
- Config: documented optional `PEACLOUD_DISCOVERY_SOURCES` (JSON list of source configs; empty means none configured) with no new secret. Existing `PEACLOUD_*` settings are unchanged.
- Added a frontend Context page and TypeScript SDK methods for the Phase 11 surfaces.
- Refreshed README, API reference, technical guide, security model, deployment guide and roadmap for Phase 11; inference is documented as heuristic, discovery as explicit and plan-only, and sharing as tenant-scoped and role-gated. Phase 10 scheduling stays opt-in only with manual checks as the default; no continuous compliance monitoring, autonomous operations, real LLM/RAG, hosted BYOC, signed releases/public-key signatures, SOC2, production readiness or cross-tenant visibility is claimed.
- Verification: 1020 backend tests passed (1 pre-existing Starlette/httpx warning); frontend typecheck and production build passed; OpenAPI v0.29.0 regenerated with all relationship/discovery/view-sharing paths; Compose config validated; SBOM regenerated. Heuristic relationship inference, explicit plan-only discovery and role-gated view sharing remain read-only; public-key signed bundles, external trust authorities, OPA/Cedar engines, multi-worker HA-safe scheduling, real credentialed provider adapters, SSO/SAML/SCIM, signed releases, SOC2 controls and production design partners remain future work.

## v0.28.0 — Phase 10 core preview: opt-in scheduling and severity-filtered alerts

- Added `app/scheduler.py`: tenant-scoped opt-in schedules for `drift_check`, `inventory_refresh` and `cost_scan`, with optional durable JSON persistence (`PEACLOUD_SCHEDULE_FILE`), single-flight per tenant/schedule, failure backoff, recorded runs (status/duration/summary/error) and replay of recorded runs without re-execution. `process_due()` provides manual ticks; `start()`/`stop()` control a daemon loop that starts only when `PEACLOUD_SCHEDULER_ENABLED` is truthy and `start()` is invoked — no thread starts at import. Runners reuse existing read-only functions; no provider writes.
- Added `app/alerts.py`: severity threshold filtering, SHA-256 dedupe with a suppression window and `log`, `file` and `webhook` sinks. The file sink appends JSONL via `PEACLOUD_ALERT_FILE`; the webhook sink posts to URLs allowlisted in `PEACLOUD_ALERT_WEBHOOKS` with HMAC-SHA256 signatures reusing `PEACLOUD_APPROVAL_SECRET` (no URL means delivery refuses). Secret fields are stripped from payloads and the in-memory recent-alert buffer is capped at 500.
- Added 11 API endpoints (`GET`/`POST /api/schedules`, `GET`/`DELETE /api/schedules/{schedule_id}`, `POST /api/schedules/{schedule_id}/enable`, `GET /api/schedules/{schedule_id}/runs`, `GET /api/scheduler/status`, `POST /api/scheduler/tick`, `POST /api/scheduler/start`, `POST /api/scheduler/stop`, `GET /api/alerts`), SDK methods (`schedules`, `create_schedule`, `schedule`, `delete_schedule`, `set_schedule_enabled`, `schedule_runs`, `scheduler_status`, `scheduler_tick`, `scheduler_start`, `scheduler_stop`, `alerts`) and CLI commands (`schedules`, `schedule-create KIND --interval SECONDS [--sinks ...] [--threshold LEVEL] [--description TEXT]`, `schedule ID`, `schedule-delete ID`, `schedule-enable ID`, `schedule-disable ID`, `scheduler-status`, `scheduler-tick`, `scheduler-start`, `scheduler-stop`, `alerts`). App version is now 0.28.0.
- Config: added `PEACLOUD_SCHEDULER_ENABLED` (default `false`), optional `PEACLOUD_SCHEDULE_FILE`, `PEACLOUD_ALERT_FILE` and `PEACLOUD_ALERT_WEBHOOKS` (JSON list), and `PEACLOUD_ALERT_SUPPRESSION_SECONDS` (default 300); webhook signatures reuse `PEACLOUD_APPROVAL_SECRET` with no new secret.
- Added a frontend Schedule page and a TypeScript SDK for the Phase 10 surfaces.
- Refreshed README, API reference, technical guide, security model, deployment guide and roadmap for Phase 10; checks remain manual by default, automation is opt-in only and no continuous compliance monitoring, automatic drift detection in the default product, provider write, production-readiness, SOC2, signed-release, hosted-BYOC or real LLM/RAG claim is made.
- Verification: 900 backend tests passed (1 pre-existing Starlette/httpx warning); frontend typecheck and production build passed; OpenAPI v0.28.0 regenerated with all scheduler/alert paths; Compose config validated; SBOM regenerated. Multi-worker HA-safe scheduling, continuous compliance monitoring, public-key signed bundles, external trust authorities, OPA/Cedar engines, real provider adapters, SSO/SAML/SCIM, signed releases, SOC2 controls and production design partners remain future work.

## v0.27.0 — Phase 9 core preview: bundle attestation and offline evidence packs

- Added `app/attestation.py`: stateless deployment-local HMAC attestation for policy bundles using the existing `PEACLOUD_APPROVAL_SECRET` shared secret. `content_hash(name)` hashes the canonical bundle name/version/checksum/rules; `attest_bundle(name, issuer='local-admin', ttl_seconds=3600)` binds issuer, issue/expiry and tier `attested` to that hash. Verification returns valid/tier/reason without raising on malformed input, applying a verified attestation upgrades bundle trust to `attested`, and `require_attested(name)` enforces attestation only when `PEACLOUD_REQUIRE_ATTESTED_BUNDLES` is truthy (default off). This is not a public-key/signed release or third-party signature.
- Added `app/evidence.py`: deterministic, point-in-time `peacloud-evidence-pack-v1` JSON packs assembled from already-shipped local state (`audit_chain`, `policy_bundles`, `drift_rules`, `snapshots`, `drift_check`, `ownership`). `generated_at` is recorded but excluded from `content_hash`, so identical state hashes identically. Attestation is `attested` with an HMAC over format + tenant + content hash when the shared secret is configured, otherwise `unattested` with no signature; verification re-checks format, hash and signature without raising. No continuous monitoring, provider writes, network calls or external policy engines.
- Added 5 API endpoints (`POST /api/policy-bundles/{name}/attest`, `POST /api/policy-bundles/{name}/apply-attestation` with `{"token": "..."}` to record a verified attestation and upgrade bundle trust, `POST /api/policy-bundles/{name}/verify-attestation`, `GET /api/evidence/pack`, `POST /api/evidence/verify`), SDK methods (`attest_policy_bundle`, `apply_policy_bundle_attestation`, `verify_policy_bundle_attestation`, `evidence_pack`, `verify_evidence_pack`) and CLI commands (`bundle-attest NAME`, `bundle-apply-attestation NAME TOKEN` where TOKEN is a JSON object, `bundle-verify-attestation NAME TOKEN`, `evidence-pack`, `evidence-verify [--pack JSON]`). App version is now 0.27.0.
- Config: documented optional `PEACLOUD_REQUIRE_ATTESTED_BUNDLES` (default `false`) and reuse of `PEACLOUD_APPROVAL_SECRET` with no new secret; rotation invalidates earlier attestations and attested packs.
- Added a frontend Evidence page for pack generation/verification and bundle attestation.
- Refreshed README, API reference, technical guide, security model, deployment guide and roadmap for Phase 9; no signed-release/certification, public-key/third-party signature, SOC2, production-readiness, hosted BYOC, real LLM/RAG, HA, design-partner or automatic drift-detection claim is made.
- Verification: 807 backend tests passed (1 pre-existing Starlette/httpx warning); frontend typecheck and production build passed; OpenAPI v0.27.0 regenerated; Compose config validated; SBOM regenerated. Public-key signed bundles/releases, external trust authorities, automatic monitoring, OPA/Cedar engines, real provider adapters, SSO/SAML/SCIM, HA, signed releases, SOC2 controls and production design partners remain future work.

## v0.26.0 — Phase 8 core preview: manual drift checks and declarative policy bundles

- Added `app/drift_rules.py`: a tenant-scoped rule registry with built-ins `unexpected-resource-added` (high), `resource-removed` (high), `state-changed` (high), `owner-removed` (medium) and `region-changed` (medium). Conditions support `resource_added`, `resource_removed`, `state_changed`, `field_changed` and `tag_removed` with optional `provider`/`from`/`to` filters. `run_drift_check(tenant)` diffs the latest two snapshots and returns findings plus severity counts; it never writes findings to a store, queues jobs or touches providers. Custom rules load from `PEACLOUD_DRIFT_RULES` (JSON list) or are registered programmatically.
- Added `app/policy_bundles.py`: validated declarative JSON policy bundles with `name`, `version`, `description`, `author`, a SHA-256 checksum and community trust metadata. Conditions use allowlisted fields (`name`, `provider`, `type`, `region`, `state`, `source`, `tags.owner`, `tags.team`, `tags.cost_center`, `tags.environment`) and operators (`eq`, `ne`, `in`, `not_in`, `contains`, `exists`); built-ins are `baseline-v1` and `cost-hygiene-v1`. `evaluate_bundle` produces read-only tenant findings and `export_bundle` emits `format: 'peacloud-policy-bundle-v1'`. There is no global policy rule registration, OPA/Cedar execution or finding-store write.
- Added 8 API endpoints (`GET /api/drift-rules`, `POST /api/drift/check`, `GET /api/policy-bundles`, `POST /api/policy-bundles`, `GET /api/policy-bundles/{name}`, `POST /api/policy-bundles/{name}/evaluate`, `GET /api/policy-bundles/{name}/export`, `DELETE /api/policy-bundles/{name}`), SDK methods (`drift_rules`, `run_drift_check`, `policy_bundles`, `register_policy_bundle`, `policy_bundle`, `evaluate_policy_bundle`, `export_policy_bundle`, `delete_policy_bundle`) and CLI commands (`drift-rules`, `drift-check`, `policy-bundles`, `policy-bundle NAME`, `bundle-evaluate NAME`, `bundle-export NAME`, `bundle-delete NAME`, `bundle-register [--spec JSON]`). App version is now 0.26.0.
- Added `PEACLOUD_DRIFT_RULES` (optional JSON list of custom drift rule specs; unset means built-ins only) to `.env.example`.
- Added a frontend Policy page for manual drift checks and bundle evaluation/export.
- Refreshed README, API reference, technical guide, security model, deployment guide and roadmap for Phase 8; no production readiness, automatic drift monitoring, OPA/Cedar-compatible execution, provider writes, hosted BYOC, signed releases, SOC2, design partners or real LLM/RAG is claimed.
- Verification: 740 backend tests passed (1 pre-existing Starlette/httpx warning); frontend typecheck and production build passed; OpenAPI v0.26.0 regenerated; Compose config validated; SBOM regenerated. Automatic scheduled monitoring, OPA/Cedar execution, bundle signing, real provider adapters, SSO/SAML/SCIM, HA, signed releases, SOC2 controls and production design partners remain future work.

## v0.25.0 — Phase 7 core preview: snapshots, drift, ownership and saved views

- Added `app/snapshots.py`: tenant-scoped immutable snapshots of the current inventory, with normalized/sorted resources and deterministic added/removed/changed diffs (field-level changes and `high`/`medium`/`low` severity plus counts). Snapshots use the existing read-only inventory only; no provider calls beyond inventory reads.
- Added `app/ownership.py`: ownership derived from case-insensitive `owner`, `team`, `cost_center` and `environment` tags (missing values become `unassigned`), grouped counts/providers/environments, optional tenant cost correlation and saved views with an allowlisted filter set (`provider`, `type`, `region`, `state`, `owner`, `source`). Views run as read-only inventory filters.
- Added 12 API endpoints (`POST`/`GET /api/snapshots`, `GET /api/snapshots/latest`, `GET /api/snapshots/{snapshot_id}`, `POST /api/snapshots/diff`, `GET /api/snapshots/diff-latest`, `GET /api/ownership`, `GET /api/ownership/costs`, `GET`/`POST /api/views`, `GET /api/views/{name}/run`, `DELETE /api/views/{name}`), matching SDK methods (`create_snapshot`, `snapshots`, `latest_snapshot`, `snapshot`, `diff_snapshots`, `diff_latest`, `ownership_map`, `ownership_costs`, `views`, `save_view`, `run_view`, `delete_view`) and CLI commands (`snapshots`, `snapshot-create`, `snapshot-latest`, `snapshot`, `snapshot-diff`, `diff-latest`, `ownership`, `ownership-costs`, `views`, `view-save`, `view-run`, `view-delete`). App version is now 0.25.0.
- Added `PEACLOUD_SNAPSHOT_FILE` (optional durable JSON path; unset means in-memory snapshots) to `.env.example`. Snapshot creation and diffs remain explicit; no polling or continuous automatic drift monitoring is performed.
- Added a frontend Drift page for snapshots, diffs, ownership and views.
- Refreshed README, API reference, technical guide, security model, deployment guide and roadmap for Phase 7; no production readiness, real provider writes, hosted BYOC, signed releases, SOC2, design partners or real LLM/RAG is claimed.
- Verification: 662 backend tests passed (1 pre-existing Starlette/httpx warning); frontend typecheck and production build passed; OpenAPI v0.25.0 regenerated; Compose config validated; SBOM regenerated. Automatic drift detection, external policy bundles, real provider adapters, SSO/SAML/SCIM, HA, signed releases, SOC2 controls and production design partners remain future work.

## v0.24.0 — Phase 6 core preview: guarded apply and hash-chained audit

- Added `app/apply.py`: tenant-scoped change plans with SHA-256 fingerprints and allowlisted step kinds (`tag_resource` low; `set_property`/`start`/`stop` medium; `resize`/`scale` high; `delete` critical). High/critical steps require `admin`; execution requires explicit `confirm=true`. Approval reuses the `app/mcp.py` HMAC token machinery (`PEACLOUD_APPROVAL_SECRET`), bound to tool `apply_plan`, exact plan id + fingerprint, tenant, subject and expiry. Failed steps roll back previously applied steps in reverse order; events are emitted via `log_event`.
- Added built-in adapters: `dry-run` (default, no side effects), `local-log` (in-memory local records only, gated by `PEACLOUD_ALLOW_APPLY=true` in addition to approval and confirm) and `provider-stub` (always refuses; no network). No network or provider SDK calls ship, and no real provider mutations are performed.
- Added `app/audit_chain.py`: tenant-scoped SHA-256 hash chain over audit events with optional atomically written file persistence, tamper verification, JSON export and rejection of secret-like fields. It is not a compliance certification.
- Added 10 API endpoints (`/api/apply/plans`, `/api/apply/approvals`, `/api/apply/plans/{plan_id}/approve`, `/api/apply/plans/{plan_id}/execute`, `/api/apply/plans/{plan_id}`, `/api/apply/plans`, `/api/apply/adapters`, `/api/audit/chain`, `/api/audit/chain/verify`, `/api/audit/chain/export`), matching SDK methods (`create_apply_plan`, `issue_apply_approval`, `approve_apply_plan`, `execute_apply_plan`, `apply_plan`, `apply_plans`, `apply_adapters`, `audit_chain`, `verify_audit_chain`, `export_audit_chain`) and CLI commands (`apply-plan`, `apply-approve`, `apply-confirm`, `apply-execute`, `apply-status`, `apply-plans`, `apply-adapters`, `audit-chain`, `audit-chain-verify`). App version is now 0.24.0.
- Added `PEACLOUD_ALLOW_APPLY` (default `false`; enables mutating adapters only after explicit approval and confirm) and `PEACLOUD_AUDIT_CHAIN_FILE` (optional path; unset means in-memory chain) to `.env.example`.
- Added a frontend Apply page for plan/approve/execute/adapter inspection and audit-chain verification.
- Refreshed README, API reference, technical guide, security model, deployment guide and roadmap for Phase 6; no production readiness, real provider mutations, hosted BYOC, signed releases, SOC2, three design partners or real LLM/RAG is claimed.
- Verification: 614 backend tests passed (1 pre-existing Starlette/httpx warning); frontend typecheck and production build passed; OpenAPI v0.24.0 regenerated; Compose config validated; SBOM regenerated. Real provider adapters, SSO/SAML/SCIM, HA, signed releases, SOC2 controls and production design partners remain future work.

## v0.23.0 — Phase 5 core preview: governed agent surface

- Added `app/mcp.py`: governed MCP-style tool server with eight read-only/allowlisted built-ins (`inventory_list`, `findings_list`, `query_inventory`, `cost_summary`, `budget_status`, `rightsizing_list`, `estimate_plan`, `create_workflow`). `create_workflow` requires `job:create` and an HMAC approval token bound to tool + canonical arguments + tenant + subject + expiry (`PEACLOUD_APPROVAL_SECRET`), verified in constant time. Custom tools require explicit registration; no network/LLM/provider writes.
- Added `app/ask.py`: deterministic tenant-scoped question answering with inventory, cost, budget and rightsizing intents; SQL, comments and semicolons are rejected. No LLM and no network.
- Added `app/runbooks.py` (four offline runbooks with approval steps, rollback metadata and deterministic cost previews), `app/marketplace.py` (validated manifests, constant-time checksums, offline install plans without entrypoint imports), `app/deployment_modes.py` (local/byoc/hosted/msp templates; only `local` is deployment-ready) and `app/sbom.py` with `scripts/generate_sbom.py`.
- Added 11 API endpoints (`/api/mcp/tools`, `/api/mcp/approvals`, `/api/mcp/call`, `/api/ask`, `/api/runbooks`, `/api/runbooks/propose`, `/api/marketplace`, `/api/marketplace/install-plan`, `/api/deployment-modes`, `/api/deployment-modes/{name}`, `/api/sbom`), matching SDK methods and CLI commands. App version is now 0.23.0.
- Added `PEACLOUD_APPROVAL_SECRET` to `.env.example` (empty means random per process; set a stable value across workers). Runbook and install-plan proposals are unexecuted (`approval_required: true`, `executed: false`).
- Added a frontend Agent page and refreshed docs for the governed, deterministic and offline AI surface. No real LLM/RAG, hosted BYOC, signed releases or SOC2 certification is claimed.
- Verification: 557 backend tests passed (1 pre-existing Starlette/httpx warning); frontend typecheck and production build passed; OpenAPI v0.23.0 regenerated; Compose config validated; generated SBOM contains 132 components. Real LLM/RAG, hosted BYOC, HA, signed releases and SOC2 controls remain future work.

## v0.22.0 — Phase 4: Self-service platform

- Added `app/workflows.py`: tenant-scoped offline DAG engine with validated `Step`/`Workflow` specs, topological levels, approval gates and resume, dependency skips, reverse-topological compensation and status summaries. Dry-run is the default; `approved: true` is accepted only from `admin`. The default executor calls existing handlers and never writes to a provider.
- Added `app/catalog.py`: `preview-env`, `sandbox` and `cost-review` templates with recursive `{input.*}` rendering, `PEACLOUD_QUOTAS` checks and optional planned workflow creation. Nothing is provisioned.
- Added `app/integrations.py`: stdlib-only GitHub Actions / GitLab CI plan → approval → queued-apply generators, allow-listed Terraform/OpenTofu plan/show commands, validated Pulumi preview, Argo CD spec with automated sync disabled, minimal Kubernetes Deployment, constant-time GitHub HMAC-SHA256 / GitLab token webhook verification and event normalization.
- Added API endpoints for JSON/CSV audit export, catalog templates/requests, workflows, approvals/execution, integration generation and signed webhooks; matching SDK methods and CLI commands. App version is now 0.22.0.
- Added `PEACLOUD_QUOTAS` and `PEACLOUD_WEBHOOK_SECRET` to `.env.example`, plus a GUI Self-service page for templates, workflow approval/execution, integration generation and audit CSV export.
- No provider mutations are executed; a real apply path with approval, SSO/SAML/SCIM and external audit export remain future work.
- 461 backend tests pass; frontend typecheck and production build pass; `docker compose config --quiet` passes.

## v0.21.0 — Phase 3: Cost awareness

- Added FOCUS-style billing ingestion (`PEACLOUD_COST_FILE`), tenant-scoped cost summaries, allocation, unit costs and anomaly detection.
- Added monthly budgets, approval thresholds, an offline job cost ledger and Infracost-style plan estimates.
- Added rightsizing recommendations with savings summaries and approval-requiring proposed actions.
- Enqueue now returns a cost preview and blocks expensive jobs unless `cost_approved` is supplied.
- Added `pea cost`, `budgets`, `rightsizing`, `estimate` and `cost-ledger` commands and a GUI Cost page.
- 358 backend tests pass; frontend typecheck and production build pass.
- External exit criteria remain open: provider-console reconciliation with a real FOCUS export, a CI cost-gate example and a published savings case study.

## v0.20.0 — Phase 2: Inventory & policy

- Added optional read-only cloud providers (`requirements-cloud.txt`): AWS, Azure, GCP and Kubernetes, with lazy SDK imports and injectable factories.
- Replaced hardcoded inventory with normalized, tenant-scoped inventory aggregation (`app/inventory.py`) with caching, de-duplication and per-source error isolation.
- Added policy engine with six built-in rules, tenant-scoped finding store and approval-requiring proposed actions.
- Added strict read-only SQL query API, `pea query` CLI command and GUI query console.
- Added GUI Findings page, inventory refresh action and policy/source summaries.
- 244 backend tests pass; frontend typecheck and production build pass.

## v0.19.0 — Phase 1: Developer surface

- Added `app/handlers` registry, plugin loader (`PEACLOUD_PLUGINS_DIR`) and dry-run mode (`PEACLOUD_DRY_RUN` or per-job metadata).
- Added 10 offline safe handlers: `json_validate`, `json_diff`, `jwt_decode`, `hash`, `uuid`, `cron_parse`, `tag_audit`, `log_redact`, `cost_estimate`, `idle_check`.
- Worker now dispatches via the registry; unknown kinds fail the job instead of crashing a worker.
- Added `GET /api/handlers`; enqueue validates against the registry and merges JSON metadata into the job payload.
- Added `pea` CLI and `PeaCloudClient` Python SDK with explicit auth and JSON/table output.
- GUI handler dropdown is now driven by the live registry.
- Added generated OpenAPI schema (`docs/api/openapi.json`) and export script.
- Fixed rate-limit test isolation; 140 backend tests now pass.

## v0.18.0 — Phase 0: Foundation

- Replaced spoofable default-header authorization with explicit dev headers or signed JWTs and a server-side permission matrix.
- Tenant-scoped audit trail with durable-friendly schema and hash-chain ready structure.
- Queue hardening: enforced retry backoff, atomic Redis-backed claim with priority ready-sets, working idempotency, correct active-job metrics.
- Rate limiter now returns a clean JSON 429 and keys by authenticated tenant.
- React GUI: bearer-token support, permission-aware navigation, retry button, worker status panel, audit tenant column, working Prometheus metrics pane.
- Packaging: Redis service in Compose, frontend service, `.env.example`, pinned frontend dependencies with lockfile and TypeScript config.
- CI: frontend typecheck/build and Compose validation.
- Docs: single canonical roadmap; stale production guides marked historical.

## v0.17.0

- Prometheus metrics at `/api/metrics`, audit trail at `/api/audit`, job priorities and metadata, structured logging config, Analytics page.

## v0.16.0

- React Workers GUI, dedicated workers, exponential retries, bounded attempts, idempotency, cancellation, dead-letter state, tenant-scoped job access.
