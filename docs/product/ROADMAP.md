# PeaCloud Roadmap (canonical)

This is the single source of truth. `PRODUCT_AND_ROADMAP.md` and `ROADMAP_2026.md` are historical drafts.

## Product thesis

PeaCloud is the **lightweight, self-hostable control plane for cloud operations**: inventory, jobs, cost, policy and AI assistance in one auditable workflow. It integrates with Terraform, Pulumi, Kubernetes and FinOps tooling rather than replacing them.

## Phase 0 — Foundation (v0.18.0, weeks 1–4, in progress)

**Goal:** safe to demo, safe to install, honest documentation.

- [x] Explicit auth: dev headers are opt-in; production JWT with `sub`/`role`/`tenant`/`exp`.
- [x] Permission matrix on every endpoint; no implicit `admin`.
- [x] Tenant-scoped audit with `tenant` field.
- [x] Queue: enforced `available_at` backoff, atomic Redis claim, working idempotency, correct metrics.
- [x] Rate limiter returns JSON 429 and keys by tenant.
- [x] GUI: token mode, retry button, worker status, auditor role, working metrics pane.
- [x] Redis in Compose, `.env.example`, pinned frontend deps, lockfile, TypeScript config.
- [x] CI runs frontend typecheck/build and validates Compose.
- [x] Docs reconciled; one roadmap; stale guides marked historical.
- [x] Hash-chained audit export with optional file persistence (Phase 6); the base audit trail remains in-memory.
- [ ] Recognition/restore of deleted Postgres/RLS scaffolding from `fd1cd9e^`.

**Exit criteria:** fresh clone → `docker compose up --build` → select a role → enqueue a job → see retries/dead-letter → export tenant-scoped audit; all tests and builds green.

## Phase 1 — Developer surface & extensibility (v0.19.0, weeks 5–10, in progress)

- [x] `pea` CLI (11 commands) and Python SDK; generated OpenAPI schema and reference.
- [x] Plugin/handler SDK with `register_handlers()`, explicit loader and dry-run/simulation mode.
- [x] 10 starter handlers: JSON validate/diff, JWT decode, hash, UUID, cron parse, tag audit, idle check, cost estimate, log redaction.
- [x] Registry wired into the HTTP API (`GET /api/handlers`), CLI and GUI dropdown.
- [x] Handler metadata parsed into job payload so arguments reach the handler.
- [ ] TypeScript SDK.
- [ ] Cron schedules and signed webhooks (safe actions first).
- [ ] Thin AI slice: natural language → query or dry-run plan; read-only MCP preview.

**Exit:** third-party plugin works without core changes; CLI/GUI parity for top 10 actions.

## Phase 2 — Real multi-cloud inventory & policy (v0.20.0, weeks 11–18, core shipped)

- [x] Read-only AWS (EC2/RDS/S3), Azure (VMs), GCP (Compute) and Kubernetes (pods/namespaces) adapters with lazy SDK imports.
- [x] Normalized resource model with tags, extra metadata, source attribution, tenant filtering and per-provider error isolation.
- [x] Tenant-scoped findings with six built-in rules and approval-requiring proposed actions; no executions.
- [x] Strict read-only SQL query interface with `tag()`/`extra()` helpers, CLI command and GUI console.
- [ ] Multi-account/project discovery expansion; resource relationships and drift snapshots.
- [ ] Saved views and ownership maps.
- [ ] OPA/Cedar or Cloud Custodian-compatible external policy bundles.

**Exit:** connect real read-only credentials, scan three clouds, produce an actionable waste/risk report; no writes without approval.

## Phase 3 — Cost-aware operations (v0.21.0, weeks 19–28, core shipped)

- [x] FOCUS-style JSON/JSONL billing ingestion with tenant-scoped allocation by team, tag and resource, plus unit costs.
- [x] Budgets with warning/breach thresholds, anomaly detection, rightsizing recommendations and Infracost-style plan estimates.
- [x] Job cost previews, approval thresholds on enqueue and a worker cost ledger for offline jobs.
- [ ] Provider-console reconciliation with a real FOCUS export.
- [ ] CI cost-gate integration (GitHub/GitLab pipeline example).
- [ ] Published savings case study.

**Exit:** costs reconcile with provider consoles; budget alert and CI cost gate; one published savings case study.

## Phase 4 — Self-service platform (v0.22.0, weeks 29–40, core shipped)

- [x] Offline tenant-scoped workflow DAG engine with approval gates, resume, dependency skips, rollback/compensation and dry-run default.
- [x] Service catalog with `preview-env`, `sandbox` and `cost-review` templates, recursive `{input.*}` rendering and `PEACLOUD_QUOTAS` checks. Plans and workflows only; nothing is provisioned.
- [x] Offline GitHub Actions, GitLab CI, Terraform/OpenTofu, Pulumi, Argo CD and Kubernetes generators, signed GitHub/GitLab webhooks and tenant-scoped JSON/CSV audit export.
- [x] Guarded plan → approve → confirm → execute path for allowlisted local operations (Phase 6); no real provider mutations.
- [ ] Preview environment delivered in under 10 minutes against a real provider with guardrails.
- [ ] SSO/SAML/SCIM.
- [x] Hash-chained, tenant-scoped JSON audit export with tamper verification (Phase 6).

**Exit:** developer self-services a preview environment in under 10 minutes with guardrails; the unchecked items above remain external, and no production-readiness claim is made.

## Phase 5 — AI-native & ecosystem (v1.0 target; v0.23.0 core preview, weeks 41–52+)

- [x] Governed MCP-style tools: read-only by default, allowlisted `create_workflow`, HMAC approval tokens bound to exact arguments/principal; no network, LLM or provider writes.
- [x] Deterministic tenant-scoped NL-style inventory/cost queries and offline runbooks with approval steps, rollback metadata and cost previews.
- [x] Plugin marketplace manifests with constant-time checksum verification and offline install plans; entrypoints are never imported.
- [x] Deployment mode templates (local/byoc/hosted/msp; only `local` is deployment-ready) and a deterministic SBOM generator.
- [ ] Real LLM/RAG over org documents.
- [ ] Hosted BYOC tier and MSP operations.
- [ ] High availability (HA).
- [ ] Signed releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [x] Guarded apply plans with explicit human approval and confirmation for local operations (Phase 6); a real apply path for agent-proposed remediation remains open.
- [ ] Three design partners in production.

**Exit:** v0.23.0 delivered a governed, deterministic offline preview with unexecuted costed plans; real LLM/RAG, hosted BYOC/MSP, HA, signed releases, SOC2-ready controls, real provider apply adapters and three design partners in production remain open. No production-readiness claim is made.

## Phase 6 — Guarded apply and durable audit (v0.24.0, core shipped)

**Goal:** a reviewable, reversible apply path for local operations plus a verifiable audit chain, with no provider writes.

- [x] Tenant-scoped change plans with SHA-256 fingerprints and allowlisted step kinds (`tag_resource` low; `set_property`/`start`/`stop` medium; `resize`/`scale` high; `delete` critical).
- [x] Approval tokens reusing the MCP HMAC machinery (`PEACLOUD_APPROVAL_SECRET`), bound to `apply_plan`, exact plan id + fingerprint, tenant, subject and expiry; high/critical steps require `admin` and `confirm=true` is mandatory.
- [x] Adapters: `dry-run` default (no side effects), `local-log` (in-memory local records only, gated by `PEACLOUD_ALLOW_APPLY=true`) and `provider-stub` (always refuses, no network). Failed steps roll back in reverse order and events are emitted via `log_event`.
- [x] Tenant-scoped SHA-256 hash chain with optional atomic file persistence (`PEACLOUD_AUDIT_CHAIN_FILE`), tamper verification, JSON export and secret-field rejection; not a compliance certification.
- [x] API endpoints, SDK methods, CLI commands and a frontend Apply page with audit-chain verification.
- [ ] Real provider apply adapters with credentials and idempotency.
- [ ] SSO/SAML/SCIM.
- [ ] High availability (HA).
- [ ] Signed releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Third-party compliance audit.
- [ ] Three design partners in production.

**Exit:** criteria remain open — the shipped core performs dry-run/in-memory local operations only, with no real provider mutations, network/provider SDK calls, compliance certification or production-readiness claim. All unchecked items above are required before exit.

## Phase 7 — Drift, ownership and saved views (v0.25.0, core shipped)

**Goal:** explicit, local and read-only inventory snapshots, drift diffs, tag-derived ownership and reusable views; no continuous monitoring or provider writes.

- [x] Tenant-scoped immutable inventory snapshots with normalized, id-sorted resources; snapshots are point-in-time copies, optionally persisted to `PEACLOUD_SNAPSHOT_FILE` (in-memory when unset).
- [x] Deterministic added/removed/changed drift diffs with field-level changes, severity (`high` state; `medium` region/type/provider/tags; otherwise `low`) and counts. Diffs are explicit; no polling or scheduled detection.
- [x] Ownership maps from case-insensitive `owner`, `team`, `cost_center` and `environment` tags with grouped resource counts/providers/environments and optional tenant cost correlation.
- [x] Saved views with allowlisted filters (`provider`, `type`, `region`, `state`, `owner`, `source`), executed as read-only inventory filters; API endpoints, SDK methods, CLI commands and a frontend Drift page.
- [ ] Automatic scheduled drift detection and notifications.
- [ ] External policy bundles with OPA/Cedar compatibility.
- [ ] Resource relationship maps.
- [ ] Full saved-view sharing/ownership RBAC.
- [ ] Real provider adapters.
- [ ] SSO/SAML/SCIM.
- [ ] High availability (HA).
- [ ] Signed releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Exit:** criteria remain open — snapshots, diffs, ownership maps and views are explicit, local and read-only, with no automatic drift monitoring, provider writes, compliance certification or production-readiness claim. All unchecked items above are required before exit.

## Phase 8 — Drift checks and declarative policy bundles (v0.26.0, core shipped)

**Goal:** explicit, deterministic and read-only drift-rule checks and policy bundle evaluation over existing local snapshots and inventory; no automatic monitoring, external engines or provider writes.

- [x] Tenant-scoped drift rule registry (`app/drift_rules.py`) with built-ins `unexpected-resource-added`, `resource-removed`, `state-changed` (high), `owner-removed` and `region-changed` (medium), condition kinds `resource_added`/`resource_removed`/`state_changed`/`field_changed`/`tag_removed` with optional `provider`/`from`/`to` filters, and manual `run_drift_check` over the latest two snapshots returning findings and severity counts. No finding store, job queue or provider calls; proposed actions are never executed.
- [x] Validated declarative JSON policy bundles (`app/policy_bundles.py`) with `name`, `version`, `description`, `author`, a SHA-256 checksum, community trust metadata, allowlisted fields/operators and built-ins `baseline-v1` and `cost-hygiene-v1`.
- [x] Offline bundle evaluation against tenant inventory and `peacloud-policy-bundle-v1` export; read-only findings with no global rule registration, OPA/Cedar execution or finding-store write.
- [x] API endpoints, SDK methods, CLI commands, `PEACLOUD_DRIFT_RULES` config, a frontend Policy page and refreshed docs for Phase 8.
- [ ] Automatic scheduled drift monitoring with alerting.
- [ ] External OPA/Cedar-compatible engines.
- [ ] Bundle signing and trust tiers.
- [ ] Real provider adapters.
- [ ] SSO/SAML/SCIM.
- [ ] High availability (HA).
- [ ] Signed releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Exit:** criteria remain open — checks and bundles are explicit, deterministic and read-only, with no automatic monitoring, OPA/Cedar-compatible execution, provider writes, compliance certification or production-readiness claim. All unchecked items above are required before exit.

## Phase 9 — Bundle attestation and offline evidence packs (v0.27.0, core shipped)

**Goal:** deployment-local HMAC attestation for policy bundles plus deterministic, verifiable offline governance evidence packs; no signed releases, external trust authorities or continuous monitoring.

- [x] `app/attestation.py`: SHA-256 content hash over canonical bundle name/version/checksum/rules and stateless HMAC tokens (`PEACLOUD_APPROVAL_SECRET`) bound to hash, issuer, issue/expiry and tier `attested`; verification and application of verified tokens tolerate malformed input.
- [x] Optional `PEACLOUD_REQUIRE_ATTESTED_BUNDLES` enforcement gate (default off); attestation is advisory unless explicitly enabled.
- [x] `app/evidence.py`: deterministic point-in-time `peacloud-evidence-pack-v1` packs from existing local audit-chain, bundle, drift-rule, snapshot, drift-check and ownership state, with `generated_at` excluded from `content_hash`; HMAC attestation when the shared secret is configured, otherwise unattested.
- [x] Pack/attestation verification, 5 API endpoints (including explicit bundle-attestation application), SDK methods, CLI commands, a frontend Evidence page and refreshed docs for Phase 9.
- [ ] Public-key signed bundles.
- [ ] External trust authorities and third-party signatures.
- [ ] Automatic monitoring/alerting and continuous evidence collection.
- [ ] OPA/Cedar-compatible policy engines.
- [ ] Real provider adapters.
- [ ] SSO/SAML/SCIM.
- [ ] High availability (HA).
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Exit:** criteria remain open — attestation is deployment-local HMAC with a shared secret and evidence packs are point-in-time local state, with no public-key/third-party signature, signed release, certification, external engine, provider write, automatic monitoring or production-readiness claim. All unchecked items above are required before exit.

## Anti-goals

- Do not compete with CyberChef/DevToys on utility breadth; federate to them via plugins.
- Do not replace Terraform or Kubernetes; orchestrate and observe them.
- Do not claim production readiness or autonomous AI operations before the corresponding phase ships.
