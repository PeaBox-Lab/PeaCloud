# PeaCloud Roadmap (canonical)

This is the single source of truth. `PRODUCT_AND_ROADMAP.md` and `ROADMAP_2026.md` are historical drafts.

## Product thesis

PeaCloud is the **lightweight, self-hostable control plane for cloud operations**: inventory, jobs, cost, policy and AI assistance in one auditable workflow. It integrates with Terraform, Pulumi, Kubernetes and FinOps tooling rather than replacing them.

## Current status (v0.35.0)

Phases 0-16 below are **shipped core previews**, each committed on its own branch; they are not yet merged into `main`. Verification for v0.34.0: 1282 backend tests passed (1 pre-existing Starlette/httpx warning); frontend typecheck/build, OpenAPI v0.34.0 regeneration, Compose validation and SBOM generation passed.

## Phase 17 — Release assurance and v1.0 (v0.35.0, core shipped)

**Goal:** earn the right to call PeaCloud production-ready.

**Features we want to build**
- [x] Local release-assurance checks: deterministic component inventory, build metadata and offline SBOM generation; root-level `start.sh`/`start.bat` OS-specific launchers with Docker Compose default and automatic local fallback; documented startup/verification commands.
- [ ] Reproducible builds, signed software releases and signed SBOMs.
- [ ] High-availability deployment: multiple workers, durable queue/state, health checks and documented failover.
- [ ] SOC2-ready control evidence, a third-party audit, and three design partners running in production.

**Expectations / exit:** v0.35.0 ships the developer-preview release-assurance surface only; v1.0 is declared only when every unchecked gate above passes. Until then all phases remain "core preview", and no production-readiness, certification or autonomous-operations claim is made.

---

# Phase list — phases 0–16 (continued)

| Phase | Version | Shipped core |
| --- | --- | --- |
| 0 | v0.18.0 | Auth/RBAC, tenant audit, queue backoff and idempotency, rate limits, GUI, Compose/CI |
| 1 | v0.19.0 | `pea` CLI, Python SDK, handler registry, plugins, generated OpenAPI |
| 2 | v0.20.0 | Read-only AWS/Azure/GCP/Kubernetes inventory, policy findings, read-only SQL |
| 3 | v0.21.0 | FOCUS cost ingestion, budgets, anomalies, rightsizing, estimates |
| 4 | v0.22.0 | Workflow DAGs, service catalog, CI generators, signed webhooks |
| 5 | v0.23.0 | Governed MCP tools, deterministic ask, runbooks, marketplace, SBOM |
| 6 | v0.24.0 | Guarded apply plans, approval tokens, hash-chained audit export |
| 7 | v0.25.0 | Inventory snapshots, drift diffs, ownership maps, saved views |
| 8 | v0.26.0 | Manual drift checks, declarative policy bundles |
| 9 | v0.27.0 | Bundle HMAC attestation, verifiable offline evidence packs |
| 10 | v0.28.0 | Opt-in schedules and recorded runs, severity-filtered alerts, APIs/SDK/CLI, GUI Schedule page, TypeScript SDK and docs |
| 11 | v0.29.0 | Heuristic relationship graph/cycles/paths, explicit discovery source registry and read-only plan, tenant-scoped role-gated view sharing, APIs/SDK/CLI, GUI Context page, TypeScript SDK and docs |
| 12 | v0.30.0 | Opt-in Ed25519-signed policy bundles with trust tiers and public-key registry, offline trust-authority fetch plan, opt-in external policy-engine adapters, APIs/SDK/CLI, GUI trust controls and engine panel, TypeScript SDK and docs |
| 13 | v0.31.0 | Credentialed provider adapters with guarded real apply, explicit capability matrix, read-only credential plan, both allow flags plus source allowlist, redacted records, APIs/SDK/CLI, GUI capability/gate panel, TypeScript SDK and docs |
| 14 | v0.32.0 | Operator-supplied FOCUS reconciliation and variance gate, plan-only rightsizing tag handoff, preview delivery proof from observed states, reproducible case-study publishing, 7 endpoints/SDK/CLI/GUI panels, CI gate examples, case-study template and docs |
| 15 | v0.33.0 | Explicit federated claim/group-to-role mapping and SCIM-like records, opt-in tenant-keyed JSON persistence, offline Postgres/RLS migration scaffold, cost-proof export/retention, tenant lifecycle export, centralized RBAC decisions, 16 endpoints/SDK/CLI/Identity page and docs |
| 16 | v0.34.0 | Tenant-scoped extractive retrieval over operator-allowlisted local documents, citations, prompt-injection screening, deterministic fallback, approval-gated plan-only proposals, chained tool-call auditing, offline eval/red-team gate, token/cost guardrails, 7 endpoints/SDK/CLI/Agent panel and docs |

**Standing constraints for every phase:** read-only by default; cloud credentials optional and SDKs lazy-loaded; no provider writes unless an explicitly gated phase ships them; no hosted BYOC, SOC2, signed-release, external LLM/RAG service or production-readiness claim; Phase 16 ships local extractive retrieval only, with no external model or network call; checks stay manual by default — Phase 10 automation is opt-in only (flag plus explicit `start()`) and is not continuous compliance monitoring. Phase 11 inference is heuristic rather than authoritative topology, discovery is explicit config plus a read-only plan with no automatic provider calls or granted access, and view sharing is role-gated/tenant-scoped, not a public link. Phase 12 signatures cover policy bundles only (locally managed Ed25519 keys, not signed software releases, certificates/CAs, third-party endorsements or SOC2); cryptographic operations use optional lazily imported `cryptography`, external engines are opt-in/disabled by default and contacted only on explicit evaluation, and no automatic policy monitoring or provider write is performed. Phase 13 permits narrow real provider writes only when every gate holds (approval token with deployment-local secret, `confirm=true`, risk/role, `PEACLOUD_ALLOW_APPLY`, `PEACLOUD_ALLOW_PROVIDER_APPLY` and a non-empty source allowlist); credentials are ambient only, idempotency is in-process/HA-unsafe, rollback is best-effort and there are no autonomous operations. Phase 14 uses only operator-supplied FOCUS rows with required ISO period dates and a documented 30-day proration basis; mixed currencies are rejected, the local rate card is illustrative and not a cloud price list, and the gate fails on variance above threshold or unmatched resources. Rightsizing acceptance is a plan-only AWS tag handoff, preview verification uses operator-supplied observed states (teardown is stopped/absent, not proven destruction), savings stay `unclaimed` without a separately verified operator figure, and reports are in-memory with deployment-local HMAC as an integrity hint — not a signed release, SOC2 evidence or production readiness. Phase 15 maps claims already verified by an operator's IdP/gateway; it is not an IdP, parses no raw SAML XML and contacts no SCIM endpoint. Optional JSON persistence is self-hosted and single-process, not a database; cost-proof retention is explicit and audited. The Postgres/RLS SQL is statically verified scaffolding with no runtime connection: database isolation is not claimed until an operator deploys and tests it on a copy of live data.

## Forward roadmap — phases 10–17

The unchecked items repeated in the historical phase sections below are consolidated here. Each forward phase lists the features we intend to build and the expectations that must be met before it can be called shipped. Versions are targets, not promises.

### Phase 10 — Scheduled operations and alerting (v0.28.0, core shipped)

**Goal:** opt-in automation of checks that are currently manual, without turning PeaCloud into a compliance monitor.

**Shipped core**
- [x] Opt-in in-process scheduler (default off) for `drift_check`, `inventory_refresh` and `cost_scan`: tenant-scoped schedules, optional `PEACLOUD_SCHEDULE_FILE` persistence, single-flight and backoff per tenant/schedule, and recorded runs with status, duration, summary and error. Replay reads records only; `process_due()` is a manual tick and the daemon loop starts only with `PEACLOUD_SCHEDULER_ENABLED` plus an explicit `start()`.
- [x] Alert sinks for `log`, `file` (JSONL) and `webhook` (allowlisted URLs, HMAC-SHA256 with `PEACLOUD_APPROVAL_SECRET`), with severity thresholds, SHA-256 dedupe and suppression windows.
- [x] 11 API endpoints, Python SDK methods, `schedule-*` CLI commands, a GUI Schedule page, a TypeScript SDK and refreshed docs. Checks remain manual by default; automation is opt-in only.

**Still open**
- [ ] Multi-worker HA-safe scheduling (in-process single-flight is per process).
- [ ] Automatic scheduled drift detection and continuous compliance monitoring.
- [x] Real credentialed provider adapters (Phase 13; guarded and narrowly scoped).
- [ ] SSO/SAML/SCIM.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Expectations / exit:** criteria remain open — nothing runs unless explicitly enabled, the loop needs the flag plus `start()`, replay is recorded-only, tenant isolation and no provider writes hold; this is opt-in automation, **not** continuous compliance monitoring or automatic drift detection in the default product. All unchecked items above are required before exit.

### Phase 11 — Resource context and view sharing (v0.29.0, core shipped)

**Goal:** make inventory easier to navigate and share, still read-only.

**Shipped core**
- [x] Heuristic relationship graph from tags/metadata (`depends_on`, `parent`, Kubernetes owner refs) with cycle detection and read-only graph/neighbors/bounded-paths/cycles queries.
- [x] Explicit `PEACLOUD_DISCOVERY_SOURCES` registry plus read-only discovery plan for AWS organization roles, Azure subscriptions, GCP projects and Kubernetes contexts; no automatic refresh, invented credentials or granted access.
- [x] Saved-view ownership, visibility (`private`/`tenant`/`shared`) and role-gated `shared_with`, with tenant isolation.
- [x] 11 API endpoints, Python SDK methods, CLI commands, a GUI Context page, a TypeScript SDK and refreshed docs.

**Still open**
- [ ] Multi-worker HA-safe scheduling.
- [x] Guarded credentialed provider adapters (Phase 13; no automatic multi-account expansion).
- [ ] SSO/SAML/SCIM.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Expectations / exit:** criteria remain open — the shipped core is read-only, tenant-scoped, heuristic/documented as non-authoritative and explicit about discovery; no cross-tenant visibility, public links, provider writes or automatic refresh exists. All unchecked items above and in later phases remain required before exit.

### Phase 12 — External policy engines and trust tiers (v0.30.0, core shipped)

**Goal:** connect to external policy tooling and strengthen bundle trust without executing untrusted code by default.

**Shipped core**
- [x] `app/trust.py`: opt-in Ed25519 signatures bound to the existing bundle content hash, public-key registry with rotation/revocation, offline structured verification, explicit apply, effective tiers (`community`, `attested`, `signed`) with stale-signature downgrade and a tier gate, plus an offline trust-authority fetch plan with pinned checksums. Private keys are returned to the caller only and never stored; verified public keys are published by kid/fingerprint.
- [x] `app/policy_engines.py`: opt-in `opa`/`cedar`/`custodian` external service adapters, disabled by default with explicit `enabled`, URL allowlist, injectable adapter interface, bounded responses and deterministic normalized findings. No engine binary is bundled; evaluation is an explicit call to an external API, with no automatic policy monitoring.
- [x] 12 API endpoints, Python SDK methods, CLI commands, GUI trust/key controls on the Evidence page and an engine panel on the Policy page, a TypeScript SDK and refreshed docs. All new code is read-only with no provider writes; verification and fetch planning are offline.
- [x] Optional `requirements-trust.txt` (`cryptography`, lazily imported), `PEACLOUD_TRUST_KEYS`, `PEACLOUD_TRUST_AUTHORITY_URL` and `PEACLOUD_POLICY_ENGINES` configuration; core PeaCloud and HMAC attestation work without the optional dependency.

**Still open**
- [x] Guarded credentialed provider adapters (Phase 13).
- [ ] Multi-worker HA-safe scheduling.
- [ ] SSO/SAML/SCIM.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.
- [ ] Hosted trust authority/third-party endorsement and embedded engine execution; none is implied by this phase.

**Expectations / exit:** criteria remain open — no bundled external engine binary, no automatic monitoring and no provider writes; failed signature verification blocks applying a signature and, when `PEACLOUD_REQUIRE_BUNDLE_TIER` raises the gate above `community`, blocks bundle evaluation, offline verification and fetch planning exist, and docs separate **bundle signatures** from **signed software releases**. All unchecked items above and in later phases remain required before exit.

### Phase 13 — Credentialed provider adapters and guarded real apply (v0.31.0, core shipped)

**Goal:** make the apply path real, but only under explicit, revocable gates.

**Shipped core**
- [x] Read-only credential expansion from safe source metadata plus Phase 11 discovery sources: local adapter availability checks via `build_provider` only, no SDK import, no network call and per-source error isolation; it is not credential discovery and grants no access.
- [x] Guarded `provider-aws`/`provider-azure`/`provider-gcp`/`provider-kubernetes` adapters registered explicitly into the existing apply registry; every real write needs the HMAC approval token (deployment-local secret), `confirm=true`, the risk/role gate, `PEACLOUD_ALLOW_APPLY=true`, `PEACLOUD_ALLOW_PROVIDER_APPLY=true` and a non-empty `PEACLOUD_PROVIDER_APPLY_SOURCES` allowlist. `dry-run` stays the default and `provider-stub` continues to refuse.
- [x] Narrow capability matrix (AWS `tag_resource`/`start`/`stop`, Azure/GCP `start`/`stop`, Kubernetes none, no resize/delete), best-effort inverse rollback with caller-supplied prior tags, redaction of credential-like fields, redacted local records and every apply in the existing hash-chained audit trail.
- [x] 5 API endpoints, Python SDK methods, CLI commands, a guarded-apply capability/gate panel on the Apply page, TypeScript SDK methods and refreshed docs. Idempotency is an in-process record by `context.idempotency_key`, not HA-safe and without cloud-side dedupe.

**Still open**
- [ ] Credentialed multi-account/project expansion into live scopes.
- [ ] Multi-worker HA-safe idempotency (and HA-safe scheduling).
- [ ] SSO/SAML/SCIM.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Expectations / exit:** criteria remain open — real provider writes occur only when every gate is satisfied; `dry-run` stays the default; `provider-stub` continues to refuse; credentials are ambient only and revocation is performed in provider IAM (removing a source from the allowlist stops further actions, with no claim of instantaneous IAM revocation detection); real APIs may still have side effects because in-process idempotency is not cloud-side dedupe; rollback is best-effort; every apply is captured in the audit chain. No autonomous operations, hosted BYOC, signed releases, SOC2, external LLM/RAG service, SSO/SAML/SCIM, production readiness or design-partner claim is made. All unchecked items above and in later phases remain required before exit.

### Phase 14 — Cost reconciliation and delivery proof (v0.32.0, core shipped)

**Goal:** prove cost numbers and self-service claims with reproducible evidence from operator-supplied inputs.

**Shipped core**
- [x] `app/cost_proof.py` with 7 endpoints, Python SDK methods, CLI commands, TypeScript SDK methods, Cost-page panels, CI examples under `examples/ci-cost-gate/`, a case-study template and refreshed docs; every action enters the hash-chained audit trail and evidence packs include a `cost_proof` section.
- [x] Reconciliation of operator-supplied FOCUS rows with required ISO period dates, a documented 30-day proration basis, currency checks, labeled expected-value sources and a gate on total variance above threshold or unmatched resources. No export, savings figure or provider-console proof is bundled.
- [x] Plan-only rightsizing acceptance: an AWS `peacloud:rightsizing=accepted` tag handoff that never approves, executes, stops, resizes or deletes.
- [x] Preview plans limited to Phase 13-supported actions with required tags, a positive monthly cap and `ttl_seconds <= 600`; verification uses operator-supplied observed states where teardown means stopped/terminated/deleted/absent, not proven destruction. `delivered_in_time` is wall-clock time since plan creation, not measured provider delivery time; no real environment is provisioned or destroyed.
- [x] Reproducible case-study publishing from an existing real reconciliation plus at least one assumption; savings are `unclaimed` unless a separately verified operator figure is supplied. Reports carry content hashes and deployment-local HMAC when the approval secret is configured.

**Still open**
- [ ] Credentialed multi-account/project expansion into live scopes.
- [ ] Multi-worker HA-safe idempotency (and HA-safe scheduling).
- [ ] Durable cost-proof persistence across restarts.
- [ ] Automatic provider state verification (observed states and delivery timing remain operator-supplied).
- [ ] Real preview environment delivered in under 10 minutes against a real provider with measured provider delivery time.
- [ ] SSO/SAML/SCIM.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Expectations / exit:** numbers come only from real operator-supplied exports; no fabricated savings; case studies are reproducible from a stored report and assumptions; observed-state teardown is not claimed as proven destruction; HMAC is an integrity hint, not a signed release; no production-readiness claim. All unchecked items above and in later phases remain required before exit.

### Phase 15 — Enterprise identity and persistence (v0.33.0, core shipped)

**Goal:** self-hostable multi-tenant operation with explicit identity mapping and opt-in durable state.

**Features we want to build**
- [x] Federated claim mapping for signed OIDC/SAML-style JWTs supplied by an IdP/gateway, explicit group-to-role and tenant rules, SCIM-like provisioning records and opt-in dev headers.
- [x] Offline Postgres/RLS migration scaffolding for tenant-keyed lifecycle, jobs, audit, snapshots, cost-proof and identity tables, with a guarded operator apply path.
- [x] Optional durable cost-proof persistence for reconciliation, preview and case-study records, with explicit export and retention.
- [x] Centralized RBAC decision catalog for existing view/share/bundle/tenant rules and tenant lifecycle with export on disable/delete.

**Expectations / exit:** API tenant isolation is enforced and tested; database isolation is scaffolded and statically verified but not claimed at runtime until an operator applies it after testing on a copy of live data. No silent production data migration, no hosted BYOC and no native IdP interoperability claim remain required before exit.

### Phase 16 — Governed intelligence (v0.34.0, core shipped)

**Goal:** add self-hosted, tenant-scoped document assistance without loosening the approval boundary.

**Features we want to build**
- [x] Local extractive retrieval over operator-allowlisted text/markdown files with explicit tenant mapping, citations, secret/injection-line redaction, prompt-injection screening and deterministic fallback. No external model, IdP, discovery or network call.
- [x] Four MCP-style tools: read-only `intelligence_sources`, `intelligence_query` and `intelligence_evaluate`, plus approval-gated `intelligence_propose`; every tool call enters the hash-chained audit trail with an argument hash, never raw prompts or tokens.
- [x] Plan-only proposals routed through Phase 6 apply plans; the existing approval token, `confirm=true`, risk gates and Phase 13 adapter gates still apply, and proposals never execute.
- [x] Offline eval/red-team suite with a release gate, token/cost guardrails, optional single-process JSON persistence and SDK/CLI/Agent panel.

**Expectations / exit:** no autonomous actions; the offline eval suite gates releases; deterministic fallback remains usable without a model; external LLM/RAG service, autonomous operations, production readiness and signed-release claims remain out of scope.

### Phase 17 — Release assurance and v1.0 (target v1.0.0)

**Goal:** earn the right to call PeaCloud production-ready.

**Features we want to build**
- [ ] Reproducible builds, signed software releases and signed SBOMs.
- [ ] High-availability deployment: multiple workers, durable queue/state, health checks and documented failover.
- [ ] SOC2-ready control evidence, a third-party audit, and three design partners running in production.

**Expectations / exit:** v1.0 is declared only when every gate above passes. Until then all phases remain "core preview", and no production-readiness, certification or autonomous-operations claim is made.

### Definition of done for every phase

- [ ] Backend tests, frontend typecheck and production build pass.
- [ ] OpenAPI and SBOM regenerated; Compose config validated.
- [ ] Docs and CHANGELOG updated with a real verification result (no placeholder).
- [ ] One commit on a dedicated phase branch; no push, PR or merge without an explicit request.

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
- [x] TypeScript SDK (Phase 10).
- [x] Signed webhooks (Phase 4); opt-in interval scheduling ships in Phase 10 (cron-expression schedules remain open).
- [ ] Thin AI slice: natural language → query or dry-run plan; read-only MCP preview.

**Exit:** third-party plugin works without core changes; CLI/GUI parity for top 10 actions.

## Phase 2 — Real multi-cloud inventory & policy (v0.20.0, weeks 11–18, core shipped)

- [x] Read-only AWS (EC2/RDS/S3), Azure (VMs), GCP (Compute) and Kubernetes (pods/namespaces) adapters with lazy SDK imports.
- [x] Normalized resource model with tags, extra metadata, source attribution, tenant filtering and per-provider error isolation.
- [x] Tenant-scoped findings with six built-in rules and approval-requiring proposed actions; no executions.
- [x] Strict read-only SQL query interface with `tag()`/`extra()` helpers, CLI command and GUI console.
- [ ] Credentialed multi-account/project expansion and authoritative resource relationships (Phase 11 ships explicit source config/plans and heuristic maps only; drift snapshots shipped in Phase 7).
- [ ] Saved views and ownership maps.
- [ ] OPA/Cedar or Cloud Custodian-compatible external policy bundles.

**Exit:** connect real read-only credentials, scan three clouds, produce an actionable waste/risk report; no writes without approval.

## Phase 3 — Cost-aware operations (v0.21.0, weeks 19–28, core shipped)

- [x] FOCUS-style JSON/JSONL billing ingestion with tenant-scoped allocation by team, tag and resource, plus unit costs.
- [x] Budgets with warning/breach thresholds, anomaly detection, rightsizing recommendations and Infracost-style plan estimates.
- [x] Job cost previews, approval thresholds on enqueue and a worker cost ledger for offline jobs.
- [x] FOCUS-export variance reconciliation from operator-supplied rows (Phase 14; no bundled export or provider-console proof).
- [x] CI cost-gate examples for GitHub Actions and GitLab CI (Phase 14; examples only, real export required from the runner).
- [x] Reproducible case-study publishing and an unpopulated template (Phase 14; no invented savings).

**Exit:** reconciliation works from real operator-supplied FOCUS rows, CI cost-gate examples exist and case-study publishing is reproducible; a provider-console-verified savings claim and a populated case study remain open.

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

**Exit:** v0.23.0 delivered a governed, deterministic offline preview with unexecuted costed plans; external LLM/RAG service, hosted BYOC/MSP, HA, signed releases, SOC2-ready controls, real provider apply adapters and three design partners in production remain open. No production-readiness claim is made.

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

**Goal:** explicit, local and read-only inventory snapshots, drift diffs, tag-derived ownership and reusable views; no continuous monitoring by default and no provider writes (opt-in scheduling ships in Phase 10).

- [x] Tenant-scoped immutable inventory snapshots with normalized, id-sorted resources; snapshots are point-in-time copies, optionally persisted to `PEACLOUD_SNAPSHOT_FILE` (in-memory when unset).
- [x] Deterministic added/removed/changed drift diffs with field-level changes, severity (`high` state; `medium` region/type/provider/tags; otherwise `low`) and counts. Diffs are explicit; no provider polling and no default scheduled detection (opt-in scheduling ships in Phase 10).
- [x] Ownership maps from case-insensitive `owner`, `team`, `cost_center` and `environment` tags with grouped resource counts/providers/environments and optional tenant cost correlation.
- [x] Saved views with allowlisted filters (`provider`, `type`, `region`, `state`, `owner`, `source`), executed as read-only inventory filters; API endpoints, SDK methods, CLI commands and a frontend Drift page.
- [ ] Automatic scheduled drift detection and notifications.
- [ ] External policy bundles with OPA/Cedar compatibility.
- [ ] Authoritative resource relationship maps (Phase 11 maps are heuristic).
- [ ] Full identity-driven saved-view sharing/ownership RBAC beyond Phase 11 role gating (SSO/SAML/SCIM remains open).
- [ ] Real provider adapters.
- [ ] SSO/SAML/SCIM.
- [ ] High availability (HA).
- [ ] Signed releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Exit:** criteria remain open — snapshots, diffs, ownership maps and views are explicit, local and read-only, with no automatic drift monitoring in the default product, provider writes, compliance certification or production-readiness claim. All unchecked items above are required before exit.

## Phase 8 — Drift checks and declarative policy bundles (v0.26.0, core shipped)

**Goal:** explicit, deterministic and read-only drift-rule checks and policy bundle evaluation over existing local snapshots and inventory; no automatic monitoring by default (opt-in scheduling ships in Phase 10), external engines or provider writes.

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

**Exit:** criteria remain open — checks and bundles are explicit, deterministic and read-only, with no automatic monitoring in the default product, OPA/Cedar-compatible execution, provider writes, compliance certification or production-readiness claim. All unchecked items above are required before exit.

## Phase 9 — Bundle attestation and offline evidence packs (v0.27.0, core shipped)

**Goal:** deployment-local HMAC attestation for policy bundles plus deterministic, verifiable offline governance evidence packs; no signed releases, external trust authorities or continuous monitoring by default.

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

**Exit:** criteria remain open — attestation is deployment-local HMAC with a shared secret and evidence packs are point-in-time local state, with no public-key/third-party signature, signed release, certification, external engine, provider write, automatic monitoring in the default product or production-readiness claim. All unchecked items above are required before exit.

## Phase 10 — Scheduled operations and alerting (v0.28.0, core shipped)

**Goal:** opt-in automation of manual read-only checks, not continuous compliance monitoring or provider writes.

- [x] `app/scheduler.py`: tenant-scoped schedules for `drift_check`, `inventory_refresh` and `cost_scan`, optional `PEACLOUD_SCHEDULE_FILE` persistence, single-flight/backoff, recorded runs (status/duration/summary/error) and recorded-only replay; manual `process_due()` tick and a daemon loop that starts only with `PEACLOUD_SCHEDULER_ENABLED` plus an explicit `start()`.
- [x] `app/alerts.py`: severity thresholds, SHA-256 dedupe with `PEACLOUD_ALERT_SUPPRESSION_SECONDS` and `log`/`file`/`webhook` sinks; file JSONL via `PEACLOUD_ALERT_FILE`, webhooks allowlisted via `PEACLOUD_ALERT_WEBHOOKS` and signed with `PEACLOUD_APPROVAL_SECRET`; secret fields stripped and the recent-alert buffer capped at 500.
- [x] 11 API endpoints, Python SDK methods, CLI commands, a GUI Schedule page, a TypeScript SDK and refreshed docs; checks remain manual by default.
- [ ] Multi-worker HA-safe scheduling.
- [ ] Automatic scheduled drift detection and continuous compliance monitoring.
- [ ] Public-key signed bundles.
- [ ] External trust authorities.
- [ ] OPA/Cedar-compatible policy engines.
- [ ] Real provider adapters.
- [ ] SSO/SAML/SCIM.
- [ ] Signed releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Exit:** criteria remain open — automation is opt-in only (flag plus explicit `start()`), replay is recorded-only, tenant isolation and no provider writes hold; this is not continuous compliance monitoring, a signed release, hosted BYOC, external LLM/RAG service or production readiness. All unchecked items above are required before exit.

## Phase 11 — Resource context and view sharing (v0.29.0, core shipped)

**Goal:** read-only heuristic relationship context, explicit multi-account discovery plans and tenant-scoped role-gated view sharing.

- [x] `app/relationships.py`: tenant-scoped graph derived on demand from current inventory `tags`/`extra` and Kubernetes owner references (`depends_on`, `parent`, owner-ref markers), with cycle detection and full graph/neighbors/bounded-paths/cycles queries; stateless, not persisted, no provider calls and heuristic rather than authoritative topology.
- [x] `app/discovery.py`: explicit, validated `PEACLOUD_DISCOVERY_SOURCES` registry and tenant-scoped source definitions for AWS organization roles, Azure subscriptions, GCP projects and Kubernetes contexts; read-only plan reports scopes and installed lazy-loaded read-adapter support without automatic refresh, invented credentials, granted access or provider writes.
- [x] `app/view_sharing.py`: saved-view `owner`, `visibility` (`private`/`tenant`/`shared`) and role-gated `shared_with` with tenant isolation; reads limited to owner/tenant-visible/shared roles and share/claim mutations requiring `job:create` — no public link or hosted collaboration service.
- [x] 11 API endpoints, Python SDK methods, CLI commands, a GUI Context page, a TypeScript SDK and refreshed docs; Phase 10 scheduling remains opt-in and checks remain manual by default.
- [ ] Public-key signed bundles.
- [ ] External trust authorities.
- [ ] OPA/Cedar-compatible policy engines.
- [ ] Multi-worker HA-safe scheduling.
- [x] Guarded credentialed provider adapters (Phase 13; no automatic multi-account expansion).
- [ ] SSO/SAML/SCIM.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Exit:** criteria remain open — inference is heuristic, discovery is explicit and plan-only, and sharing is tenant-scoped/role-gated with no cross-tenant visibility, provider writes, public links or automatic refresh. No continuous compliance monitoring, autonomous operations, external LLM/RAG service, hosted BYOC, signed release or production-readiness claim is made. All unchecked items above are required before exit.

## Phase 12 — Signed bundles and external policy engines (v0.30.0, core shipped)

**Goal:** optional public-key trust for policy bundles and opt-in external engine evaluation, with no embedded engine, automatic monitoring or provider writes.

- [x] `app/trust.py`: Ed25519 keypair generation (private key returned to caller only), public-key registry by kid/fingerprint with rotation/revocation, bundle signing bound to `attestation.content_hash`, offline structured verification, explicit apply, trust tiers `community`/`attested`/`signed` with stale-signature downgrade and tier gate, and an offline authority fetch plan with pinned checksums.
- [x] `app/policy_engines.py`: opt-in `opa`/`cedar`/`custodian` adapters via `PEACLOUD_POLICY_ENGINES`, explicit `enabled`, URL allowlist (https any host, http only localhost/127.0.0.1), injectable adapters, bounded responses and deterministic normalized findings; no engine binary and no automatic monitoring.
- [x] 12 API endpoints, Python SDK methods, CLI commands, GUI trust/key controls on the Evidence page and an engine panel on the Policy page, a TypeScript SDK and refreshed docs; verification/planning are offline and all new code is read-only with no provider writes.
- [x] Optional `requirements-trust.txt` with lazy `cryptography` import; core PeaCloud, including HMAC attestation, works without it and signing/verification then fails with a clear error.
- [x] Guarded credentialed provider adapters (Phase 13).
- [ ] Multi-worker HA-safe scheduling.
- [ ] SSO/SAML/SCIM.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.
- [ ] Hosted trust authority/third-party endorsement and embedded engine execution.

**Exit:** criteria remain open — signatures cover policy bundles only with locally managed keys (not signed software releases, certificates/CAs or third-party endorsements), failed verification blocks apply and trust-gated evaluation, external engines are explicit service calls only, and there is no automatic monitoring, provider write or production-readiness claim. Phase 10 scheduling remains opt-in and Phase 11 remains read-only/heuristic. All unchecked items above are required before exit.

## Phase 13 — Credentialed provider adapters and guarded real apply (v0.31.0, core shipped)

**Goal:** permit narrow real provider writes under explicit, revocable gates, with ambient credentials and a full audit trail.

- [x] `app/provider_apply.py`: `ProviderApplyError`, capability matrix, read-only `credential_plan(tenant)`, `gate_status()`, explicit `register_adapters()`, redacted local records and in-process idempotency records; guarded `provider-aws`/`provider-azure`/`provider-gcp`/`provider-kubernetes` adapters registered into the existing apply registry only by explicit call.
- [x] Full gate chain for real writes: existing HMAC approval token with deployment-local secret, `confirm=true`, risk/role gate, `PEACLOUD_ALLOW_APPLY=true`, `PEACLOUD_ALLOW_PROVIDER_APPLY=true` and a non-empty `PEACLOUD_PROVIDER_APPLY_SOURCES` allowlist; `dry-run` default, `provider-stub` refuses, `local-log` in-memory only.
- [x] Ambient credentials only, with redaction of token/secret/password/key/credential fields; no credentials in `PEACLOUD_INVENTORY_SOURCES`, plan payloads, logs or exports. Narrow capabilities, best-effort inverse rollback, no resize/delete, no Kubernetes writes and no autonomous operations.
- [x] 5 API endpoints, Python SDK methods, CLI commands, a guarded-apply capability/gate panel on the Apply page, a TypeScript SDK and refreshed docs; every apply also enters the hash-chained audit trail.
- [ ] Credentialed multi-account/project expansion into live scopes.
- [ ] Multi-worker HA-safe idempotency and cloud-side dedupe.
- [ ] SSO/SAML/SCIM.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Exit:** criteria remain open — idempotency is in-process only (not HA-safe, no cloud-side dedupe), real APIs may still have side effects, rollback is best-effort and revocation is performed in provider IAM without instantaneous IAM revocation detection. No hosted BYOC, signed release, SOC2, external LLM/RAG service, SSO/SAML/SCIM, automatic monitoring, production-readiness or design-partner claim is made. All unchecked items above are required before exit.

## Phase 14 — Cost reconciliation and delivery proof (v0.32.0, core shipped)

**Goal:** reproducible cost and delivery evidence from operator-supplied inputs, with no fabricated savings or live environment claims.

- [x] `app/cost_proof.py`: `CostProofError`, `parse_focus`, `reconcile_focus`, `reconciliations`, `get_reconciliation`, `accept_rightsizing`, `plan_preview`, `verify_preview`, `previews`, `build_case_study`, `case_studies`, `evidence_snapshot` and `reset`; offline, in-process and tenant-scoped with process-local in-memory stores by default. Phase 15 adds optional JSON persistence.
- [x] Reconciliation of operator-supplied FOCUS rows with required ISO period dates, linear monthly proration on a documented 30-day basis, currency rejection/matching, illustrative local rate card or labeled operator-supplied expected values, and a gate on total variance above threshold or unmatched resources. No FOCUS export, savings figure or provider-console proof is bundled; no costs are invented.
- [x] Plan-only AWS rightsizing acceptance (`peacloud:rightsizing=accepted`) that never approves or executes; preview plans restricted to Phase 13-supported actions with required tags, positive monthly cap and TTL <= 600, verified against operator-supplied observed states. Teardown means stopped/terminated/deleted/absent, not proven destruction; `delivered_in_time` is wall-clock time since plan creation; no real environment is provisioned or destroyed.
- [x] Case-study publishing from an existing reconciliation plus at least one assumption; savings `unclaimed` without a separately verified operator figure. Reports carry content hashes and deployment-local HMAC with `PEACLOUD_APPROVAL_SECRET` (integrity hint, not a signed software release); no new environment variable is required.
- [x] 7 API endpoints, Python SDK/CLI methods, TypeScript SDK methods, Cost-page panels, CI examples under `examples/ci-cost-gate/`, a case-study template and refreshed docs; every action enters the hash-chained audit trail and evidence packs include a `cost_proof` section.
- [ ] Credentialed multi-account/project expansion into live scopes.
- [ ] Multi-worker HA-safe idempotency and HA-safe scheduling.
- [x] Durable cost-proof persistence across restarts (Phase 15 opt-in `PEACLOUD_COST_PROOF_FILE`; no database).
- [ ] Automatic provider state verification and measured provider delivery time.
- [ ] SSO/SAML/SCIM.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls.
- [ ] Three design partners in production.

**Exit:** criteria remain open — evidence is limited to operator-supplied exports and observations, storage is process-local by default (Phase 15 adds optional JSON persistence), rightsizing acceptance is plan-only, and preview teardown is observed-state evidence rather than proven destruction. No automatic monitoring, external LLM/RAG service, hosted BYOC, native SSO/SAML/SCIM, signed release/SBOM signing, SOC2, production readiness or design-partner claim is made. All unchecked items above are required before exit.

## Phase 15 — Enterprise identity and persistence (v0.33.0, core shipped)

**Goal:** self-hostable multi-tenant operation with explicit identity mapping and opt-in durable state.

- [x] `app/identity.py` verifies signed JWTs from operator-configured `oidc`/`saml` providers (issuer/audience checked when configured) and normalizes operator-supplied SCIM-like User records. Tenant/group mappings are explicit; highest mapped role wins; no discovery fetch, raw SAML XML parsing, SCIM network call, invented credential or inferred email-domain rule. Dev headers remain opt-in.
- [x] `app/persistence.py` adds tenant-keyed atomic JSON stores for identity users, tenant lifecycle records and cost-proof records. Unset paths remain process-local; `GET /api/persistence/status` reports paths without values. Cost-proof `export_bundle`, `apply_retention` and `purge` are explicit; no background cleanup runs.
- [x] `app/tenants.py` enforces lifecycle at authentication: unknown tenants stay active, explicitly disabled/deleted tenants receive `403`. Disable/delete archives a deterministic export; delete requires `confirm=true`, clears local identity/cost-proof state and retains the append-only audit chain.
- [x] `app/rbac.py` centralizes view/share/bundle/tenant decisions and `app/auth.py` supports federated JWTs with an `idp` claim while preserving local JWT and dev-header paths. Route-level `require_permission` dependencies remain authoritative.
- [x] Offline `migrations/001_init.sql`, `app/postgres.py` and `scripts/migrate_postgres.py` provide tenant-keyed tables with RLS policies plus checksum/static verification. PeaCloud opens no database connection; `--apply` needs a DSN, `--confirm-copy` and local `psycopg`. No silent production data migration.
- [x] 16 API endpoints, Python SDK methods, CLI commands, TypeScript SDK methods, an admin Identity page and refreshed docs; all lifecycle/provisioning actions enter the hash-chained audit trail.
- [ ] Native SAML IdP interoperability certification and live SCIM endpoint integration.
- [ ] Runtime database-backed queue/audit/snapshot storage and multi-process locking.
- [ ] Credentialed multi-account/project expansion into live scopes and multi-worker HA-safe idempotency.
- [ ] Signed software releases (including SBOM signing).
- [ ] SOC2-ready controls and three design partners in production.

**Exit:** API tenant isolation and opt-in persistence are tested; database isolation remains an operator-deployed scaffold until applied and tested on a copy of live data. No hosted BYOC, native IdP integration, signed release/SBOM signing, SOC2, autonomous operation, automatic monitoring, production readiness or design-partner claim is made. All unchecked items above are required before exit.

## Phase 16 — Governed intelligence (v0.34.0, core shipped)

**Goal:** self-hosted document assistance that inherits the existing approval and audit boundaries.

- [x] `app/governed_intelligence.py` reads only exact files listed in `PEACLOUD_INTELLIGENCE_SOURCES`; each source must name one tenant (wildcards are rejected), files are chunked locally, secret-like and instruction-like lines are redacted, and citations carry source name, tenant, chunk index and checksum. No discovery, network fetch, tokenizer download or external model call occurs.
- [x] `query()` screens for prompt-injection and SQL/command patterns, retrieves only the caller's tenant documents, synthesizes deterministic cited answers and falls back to `app.ask` when no document matches. Token and USD estimates are local guardrails; no spend is incurred.
- [x] `intelligence_propose` is an MCP tool requiring `job:create` and an HMAC approval token bound to exact arguments. It creates a Phase 6 apply plan with a fingerprint and returns `status=planned`, `executed=false`, `autonomous=false`; high/critical step kinds are rejected and the normal approve/confirm/adapter gates remain authoritative.
- [x] `/api/mcp/call` and `/api/mcp/approvals` now append hash-chained audit events with tool name, argument hash, read-only flag and expiry metadata only. Raw prompts, arguments, approval tokens and secret-like keys are never written to the chain.
- [x] Offline eval/red-team suite covers fallback, SQL and injection blocking, document redaction, tenant filtering, citation shape, token budgets, proposal allowlisting, plan-only contract and no-remote-model checks. `pea intelligence-eval-run` exits non-zero when a case fails; `POST /api/intelligence/eval/run` records a pass/fail summary in the chain.
- [x] Seven API endpoints, Python SDK methods, CLI commands, TypeScript SDK methods, an Agent-page panel and refreshed docs; `PEACLOUD_INTELLIGENCE_FILE` optionally stores the last eval result with atomic tenant-keyed JSON.
- [ ] External LLM provider adapter with operator-supplied endpoint, credentials and model allowlist.
- [ ] Native vector index, embeddings and multi-process durable retrieval state.
- [ ] Provider-side autonomous remediation and measured delivery verification.
- [ ] Signed software releases, SOC2-ready controls and production-readiness evidence.

**Exit:** local retrieval, tenant isolation, approval-gated planning, chained auditing and the offline eval gate are tested. No external LLM/RAG service, hosted BYOC, autonomous operation, automatic monitoring, signed release/SBOM signing, SOC2 or production-readiness claim is made. All unchecked items above are required before external-model or v1.0 claims.

## Anti-goals

- Do not compete with CyberChef/DevToys on utility breadth; federate to them via plugins.
- Do not replace Terraform or Kubernetes; orchestrate and observe them.
- Do not claim production readiness or autonomous AI operations before the corresponding phase ships.
