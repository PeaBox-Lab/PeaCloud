# Security Model — v0.31.0

## Trust boundaries

- **Client → API:** developer-preview mode uses explicit `X-Role`/`X-Tenant` headers and is intended only for local/private use. Production mode requires a signed JWT (`sub`, `role`, `tenant`, `exp`) verified with `PEACLOUD_JWT_SECRET`.
- **API → queue:** jobs carry their tenant in the payload; list/get/cancel/retry paths compare against the authenticated principal's tenant.
- **API → audit:** audit entries include user, tenant, action, resource, details and IP; reads are tenant-filtered and require `audit:read`.
- **API → workers:** workers claim jobs through a single shared queue; Redis mode uses an atomic Lua claim to prevent double processing.
- **API → cloud providers:** inventory adapters are strictly read-only and use ambient SDK credentials; source specs may not carry secrets and `sources()` returns an allowlisted subset only. Phase 13 adds separately gated `provider-*` apply adapters that may make narrow real writes only under the full gate chain; their transport is ungated and all authorization lives in `app/provider_apply.py` plus the existing apply pipeline.
- **API → SQL:** `POST /api/query` builds a throwaway in-memory SQLite table populated exclusively with the caller's tenant, rejects writes/comments/multiple statements, and caps rows at 1000.
- **API → cost/budgets:** FOCUS rows, budgets, ledger entries and recommendations are tenant-scoped. `POST /api/costs/estimate` is read-only; expensive jobs need `cost_approved` metadata before enqueue. Rightsizing proposals always require approval and are never executed.
- **API → workflows/catalog:** workflow and quota stores are tenant-scoped; `POST /api/catalog/request` renders an offline plan and can create a workflow but never provisions resources.
- **API → audit export:** `GET /api/audit/export` (JSON or CSV) uses the same tenant filter and `audit:read` permission as the audit trail.
- **Webhook → API:** signatures are checked against `PEACLOUD_WEBHOOK_SECRET` in constant time before the body is parsed; the secret is never logged.
- **Client → MCP approval tokens:** tokens issued by `POST /api/mcp/approvals` are HMAC-signed with `PEACLOUD_APPROVAL_SECRET` and bound to tool, canonical arguments, tenant, subject and expiry. A token cannot be replayed with different arguments or by another principal.
- **Client → apply plans:** plans are tenant-scoped and SHA-256 fingerprinted; approval tokens reuse the MCP HMAC machinery and are bound to `apply_plan`, exact plan id + fingerprint, tenant, subject and expiry. High/critical steps require `admin` and execution requires `confirm=true`; adapter choice is enforced server-side.
- **Audit events → hash chain:** events append to a tenant-scoped SHA-256 chain with optional atomic file persistence. Verification detects tampering, secret-like fields are rejected, and chain reads/export require `audit:read` with tenant filtering.
- **Client → marketplace/SBOM:** plugin manifests are validated and checksum-verified in constant time; install plans are offline proposals and never import entrypoints. The SBOM is generated deterministically from dependency manifests and contains no secrets.
- **API → snapshot store:** snapshots are immutable, tenant-scoped copies of normalized resource data, optionally persisted as JSON via `PEACLOUD_SNAPSHOT_FILE` (in-memory when unset). Diffs compare snapshots only; they never read or write a provider.
- **Client → saved views:** views are tenant-scoped records with allowlisted filters (`provider`, `type`, `region`, `state`, `owner`, `source`). Reading and running views require `resources:read`; saving and deleting require `job:create`.
- **Client → drift rules:** rules are tenant-scoped and read-only; an explicit `POST /api/drift/check` compares local snapshots and never stores findings, queues jobs or contacts providers. Custom specs come from `PEACLOUD_DRIFT_RULES` or explicit registration; checks remain manual by default and any background execution is opt-in only (Phase 10).
- **Client → policy bundles:** specs are validated against allowlisted fields and operators, carry a SHA-256 checksum and community trust metadata, and are tenant-scoped. Evaluation reads tenant inventory only and returns read-only findings. Exports are deterministic; no embedded OPA/Cedar execution, global rule registration or finding-store write.
- **Client → bundle attestation:** `POST /api/policy-bundles/{name}/attest` (`job:create`) issues a deployment-local HMAC token over the bundle's canonical content hash, issuer, issue/expiry and tier `attested`; `apply-attestation` (`job:create`, `{"token": "..."}`) records a verified token and upgrades bundle trust, rejecting invalid tokens; `verify-attestation` (`resources:read`) checks the token without raising on malformed input. Enforcement is off unless `PEACLOUD_REQUIRE_ATTESTED_BUNDLES` is truthy.
- **Local state → evidence packs:** `GET /api/evidence/pack` (`resources:read`) assembles a tenant-scoped, point-in-time pack from existing local governance state; `POST /api/evidence/verify` checks format, hash and signature without fetching live state or writing anything. Packs contain no secrets or environment values.
- **Client → schedules:** schedules and runs are tenant-scoped; create/delete/enable/tick/start/stop require `job:create` and read paths require `job:read`. Nothing starts at import: the daemon loop runs only when `PEACLOUD_SCHEDULER_ENABLED` is truthy and `start()` is invoked. Runners reuse read-only checks and never write to a provider; replay reads recorded runs only.
- **Scheduler → alert sinks:** findings pass a severity threshold and SHA-256 dedupe with a suppression window. Secret fields are stripped from payloads and the recent-alert buffer is capped at 500. The file sink writes JSONL to `PEACLOUD_ALERT_FILE`; the webhook sink posts HMAC-SHA256 signatures built with `PEACLOUD_APPROVAL_SECRET` only to URLs allowlisted in `PEACLOUD_ALERT_WEBHOOKS`, and refuses delivery when no URL is configured. Webhook HMAC is deployment-local and is not a public-key signature or signed release.
- **Inventory metadata → relationship graph:** tenant-scoped, stateless and derived on demand from `tags`/`extra` and Kubernetes owner references. Inference is heuristic (`depends_on`, `parent`, owner-ref markers), not authoritative topology; no derived edge is executed on and no provider is contacted.
- **Client → discovery source config/plan:** `PEACLOUD_DISCOVERY_SOURCES` is an explicit registry; definitions and plans are tenant-scoped. Plans describe scopes that would be queried and installed lazy-loaded read-adapter support only — no automatic refresh, no invented credentials, no granted access and no provider writes or network calls from the module.
- **Client → saved-view sharing:** views carry `owner`, `visibility` (`private`/`tenant`/`shared`) and a role-gated `shared_with` list. Reads require `resources:read` and are limited to the owner, tenant-visible views or explicitly shared roles; share/claim mutations require `job:create`. No public links or cross-tenant visibility.
- **Key custody → bundle signatures:** Ed25519 keypair generation (`app/trust.py`) returns the private key to the caller only; PeaCloud stores no private key. Only public key records are registered (`PEACLOUD_TRUST_KEYS`) and verified keys are published by kid/fingerprint. Rotate by registering a new key before revoking the old one; revocation immediately invalidates verification.
- **Signature → bundle content:** the signature binds to the existing `attestation.content_hash` (canonical name/version/checksum/rules), so any bundle edit invalidates it. Offline verification returns structured checks without fetching or mutating state; a verification failure blocks applying a signature and blocks evaluation when `PEACLOUD_REQUIRE_BUNDLE_TIER` raises the gate above `community`. Effective tiers are `community` (default), `attested` (deployment-local HMAC) and `signed` (Ed25519), with stale signatures downgrading to `community`.
- **Trust authority → fetch plan:** `PEACLOUD_TRUST_AUTHORITY_URL` (https or localhost http) is used only to build an offline plan with pinned checksums. No fetch, identity assertion, certificate/CA or third-party endorsement is performed.
- **Client → external engines:** `PEACLOUD_POLICY_ENGINES` entries are explicitly registered and disabled unless `enabled` is explicit. Endpoints are allowlisted (https any host, http only localhost/127.0.0.1), responses are size-bounded and findings are normalized deterministically. No engine binary is embedded; only an explicit evaluate call contacts the configured service API.
- **Phase 12 → providers:** all 12 endpoints are read-only with no provider writes; verification and authority planning are offline and no automatic policy monitoring runs.
- **Ambient credentials → provider apply:** SDK env/shared config/workload identity/managed identity/kubeconfig credentials are supplied by the deployment. PeaCloud never reads, stores, exports or invents credentials; no secret belongs in `PEACLOUD_INVENTORY_SOURCES`, plan payloads, logs or exports, and redaction strips token/secret/password/key/credential keys. Revoke credentials in provider IAM; removing a source from `PEACLOUD_PROVIDER_APPLY_SOURCES` stops further actions, but instantaneous IAM revocation detection is not claimed.
- **Credential plan → provider state:** `GET /api/provider-apply/credential-plan` expands safe source metadata plus Phase 11 discovery sources, checks adapter availability locally via `build_provider` only, imports no SDK, makes no network call and isolates per-source errors. It grants no access and is not credential discovery.
- **Client → guarded real apply:** all gates must hold — existing HMAC approval token (`PEACLOUD_APPROVAL_SECRET`), `confirm=true`, risk/role gate, `PEACLOUD_ALLOW_APPLY=true`, `PEACLOUD_ALLOW_PROVIDER_APPLY=true` and a non-empty source allowlist. Capabilities are narrow (AWS: `tag_resource`/`start`/`stop`; Azure/GCP: `start`/`stop`; Kubernetes: none; resize/delete unsupported everywhere), and adapters are registered only by explicit call. Every apply enters the existing hash-chained audit trail; `provider_apply` also keeps redacted local records.

## Authorization

Permissions are enforced server-side through `require_permission(...)`:

| Role | Permissions |
|---|---|
| viewer | `resources:read`, `job:read`, `metrics:read` |
| operator | viewer + `job:create`, `job:cancel`, `job:retry`, `worker:status` |
| auditor | `resources:read`, `job:read`, `metrics:read`, `audit:read` |
| admin | all, including `worker:control`, `tenant:read` |

## Self-service security

- **PeaCloud does not execute provider mutations.** Workflow steps dispatch to offline handlers; catalog requests only render plans; IaC generators emit commands/files for external execution. Phase 6 guarded apply adapters perform dry-run or in-memory local operations only; `provider-stub` refuses every plan.
- The workflow store is tenant-scoped: list/get/status/approve/execute cannot observe or act on another tenant's workflows (404 on mismatch).
- Approval gates block `approval_required` steps until `approve_step` records an approver; execution resumes from the gate. Workflow execution defaults to dry-run, and `approved: true` / `--apply` is honoured only when `principal.role == 'admin'` (`--live` only disables dry-run).
- Failed steps trigger reverse-topological compensation from `rollback_kind`/`rollback_payload`; compensation uses the same offline executor.
- Generated Argo CD specs set `syncPolicy.automated` off, so generated configuration never auto-syncs. Generated GitHub Actions/GitLab CI files quote spec inputs and never print secrets.
- Webhooks require `PEACLOUD_WEBHOOK_SECRET`: GitHub `X-Hub-Signature-256` HMAC-SHA256 and GitLab `X-Gitlab-Token` are compared in constant time; the shared secret is never logged or stored in event details. Bad signatures return 401 and an unconfigured secret returns 503.
- Audit export remains tenant-scoped and requires `audit:read`; CSV output JSON-encodes nested `details`. The trail store is still in-memory; Phase 6 adds a separate hash-chained export with optional file persistence (see below).

## Governed agent security (Phase 5 core preview)

- Endpoint permissions are checked server-side, and each MCP tool enforces its own permission: seven built-ins are read-only, while `create_workflow` requires `job:create` and an approval token. Custom tools require explicit registration.
- Approval tokens are verified in constant time against `PEACLOUD_APPROVAL_SECRET`; they are bound to tool + canonical arguments + tenant + subject + expiry. Missing/invalid approval returns HTTP 428 with `detail` plus `requirements`; tool permission failures return 403.
- `PEACLOUD_APPROVAL_SECRET` and `PEACLOUD_WEBHOOK_SECRET` are never logged, returned or stored in audit details. Empty approval secrets fall back to a random per-process value; multi-worker deployments must set a stable value.
- `POST /api/ask` is deterministic and tenant-scoped; SQL, comments and semicolons are rejected. There is no LLM prompt injection surface and no network use.
- Runbook and marketplace proposals are unexecuted (`approval_required: true`, `executed: false`), carry rollback metadata/cost previews and cannot apply changes. Plugin entrypoints are never imported or executed.
- The SBOM is deterministic and contains only dependency metadata — no secrets, credentials or environment values.
- There is no real LLM/RAG over org documents, no hosted BYOC tier, no signed releases and no SOC2 certification. This is not a production-readiness claim.

## Guarded apply security (Phase 6 core preview)

- Step kinds are allowlisted with risk levels: `tag_resource` (low), `set_property`/`start`/`stop` (medium), `resize`/`scale` (high), `delete` (critical). Plans are tenant-scoped and carry a SHA-256 fingerprint.
- A risk-based gate requires `admin` for high/critical steps; permission failures return HTTP 403, as in Phase 5.
- Approval tokens reuse the MCP HMAC machinery (`PEACLOUD_APPROVAL_SECRET`) and are bound to `apply_plan`, the exact plan id + fingerprint, tenant, subject and expiry, so neither the plan nor the principal can be swapped. Missing/invalid approval or a missing `confirm=true` follows Phase 5 HTTP 428 with `detail` plus `requirements`.
- `confirm=true` is mandatory for every apply plan, and mutating adapters are additionally gated by `PEACLOUD_ALLOW_APPLY` (default `false`).
- `dry-run` is the default and has no side effects; `local-log` writes in-memory local records only; `provider-stub` always refuses. No network or provider SDK calls ship and no real provider mutations are performed.
- A failed step rolls back previously applied steps in reverse order; apply events are emitted via `log_event`, and the audit chain rejects secret-like fields.
- The tenant-scoped SHA-256 chain is optionally written atomically to `PEACLOUD_AUDIT_CHAIN_FILE`; verification detects tampering. This is not SOC2 certification or any other compliance certification, and it does not make the deployment production-ready.
- There is still no real LLM/RAG, no hosted BYOC tier and no real provider apply adapter with credentials.

## Snapshot and view security (Phase 7 core preview)

- Snapshots and views are tenant-scoped: list/get/diff/run/delete paths cannot observe or act on another tenant's snapshots or saved views.
- Snapshots contain normalized resource data only (`id`, `name`, `provider`, `type`, `region`, `state`, `tenant`, `tags`, `extra`, `source`); no secrets, credentials or environment values are stored. Optional file persistence via `PEACLOUD_SNAPSHOT_FILE` should use restrictive permissions and backups.
- Snapshots are immutable point-in-time copies built from the existing read-only inventory. Resource state is never changed by creating, reading or diffing a snapshot.
- Diffs are deterministic and read-only: they compare two snapshots from the same tenant and produce added/removed/changed entries, field-level changes, severity and counts. They make no provider calls and do not poll, so this is not continuous drift monitoring.
- Ownership is derived from case-insensitive `owner`, `team`, `cost_center` and `environment` tags (`unassigned` when absent); cost correlation uses the caller's existing tenant costs. No tag or resource is mutated.
- Saved views accept only allowlisted filters (`provider`, `type`, `region`, `state`, `owner`, `source`). Running a view is a read-only inventory filter requiring `resources:read`; saving and deleting views require `job:create`.
- This is not continuous compliance monitoring, SOC2 certification or any other certification; there is still no real LLM/RAG, no hosted BYOC tier and no real provider write path.

## Drift rule and policy bundle security (Phase 8 core preview)

- Rules, bundles and their findings are tenant-scoped: list/get/register/evaluate/export/delete paths cannot observe or act on another tenant's rules or bundles.
- Rule conditions only use `resource_added`, `resource_removed`, `state_changed`, `field_changed` and `tag_removed` with optional `provider`/`from`/`to` filters. Bundle conditions are restricted to allowlisted fields (`name`, `provider`, `type`, `region`, `state`, `source`, `tags.owner`, `tags.team`, `tags.cost_center`, `tags.environment`) and operators (`eq`, `ne`, `in`, `not_in`, `contains`, `exists`); invalid specs are not registered.
- Bundle validation computes a SHA-256 checksum over the spec; verify it before registration and compare it after export. Community trust metadata is advisory — not a signature or certification.
- Bundles and exports contain no secrets, credentials or environment values; export emits only `format: peacloud-policy-bundle-v1` data.
- Drift checks and bundle evaluations are explicit, deterministic and read-only: findings are returned to the caller, never written to a store or queue, and proposed actions are never executed. No provider is called and no cloud state is changed.
- Drift checks remain manual by default; Phase 10 scheduling is opt-in only (explicit tick or enabled loop), not continuous automatic drift monitoring, and there is no OPA/Cedar-compatible execution.
- This is not continuous compliance monitoring, SOC2 certification or any other certification; there is still no real LLM/RAG, no hosted BYOC tier and no provider write path.

## Bundle attestation and evidence pack security (Phase 9 core preview)

- Attestation and pack signatures are HMACs with the existing `PEACLOUD_APPROVAL_SECRET` shared secret. Anyone able to read that secret can issue attestations, so protect it like the MCP/apply approval secret and never log it. This is not a public-key signature, a third-party signature or a signed software release; rotating the secret invalidates all earlier attestations and attested packs.
- Bundle tokens are bound to the canonical content hash (name/version/checksum/rules), issuer, issue/expiry and tier `attested`; changed bundles and expired tokens do not verify. `require_attested(name)` enforces attestation only when `PEACLOUD_REQUIRE_ATTESTED_BUNDLES` is truthy (default `false`); otherwise trust is advisory. Verification failures are returned as valid/tier/reason rather than raised.
- Evidence packs are point-in-time and tenant-scoped: assembly and verification apply to the caller's tenant and use only existing local state. `generated_at` is excluded from the content hash, so identical state hashes identically; verification cannot detect drift after assembly and is not continuous monitoring.
- Packs and exports contain no secrets, credentials or environment values; the shared secret and HMAC input are never embedded as retrievable secret data. Reads and verification require `resources:read`, are scoped to the caller's tenant and make no provider writes, network calls or external policy-engine calls.
- This is not SOC2 or any certification, not a production-readiness claim and not a compliance assurance. There is still no real LLM/RAG, no hosted BYOC tier, no high-availability topology and no real provider write path.

## Scheduling and alert security (Phase 10 core preview)

- **Opt-in gating:** no thread starts at import. `process_due()` runs due schedules only when called explicitly, and the daemon loop starts only when `PEACLOUD_SCHEDULER_ENABLED` is truthy **and** `start()` is invoked (`POST /api/scheduler/start` or `pea scheduler-start`); `stop()` ends the loop. Checks remain manual by default and this is not continuous compliance monitoring or automatic drift detection in the default product.
- **Tenant isolation:** schedules, runs and alerts are tenant-scoped across list/get/create/delete/enable/tick/runs/alerts paths; mutations require `job:create` and reads require `job:read`.
- **Read-only execution:** runners reuse existing read-only functions; there are no provider writes, approval bypasses or autonomous remediation. Single-flight is per tenant/schedule within a process with failure backoff; recorded-run replay performs no re-execution. Multi-worker HA-safe scheduling is not implemented, so multiple workers with the loop enabled may each fire the same due schedule.
- **Alert content:** severity thresholds and SHA-256 dedupe (suppression window `PEACLOUD_ALERT_SUPPRESSION_SECONDS`, default 300) limit volume. Secret fields are stripped from payloads and the in-memory recent-alert buffer is capped at 500; file and webhook exports should use restrictive permissions.
- **Webhook limits:** URLs must appear in `PEACLOUD_ALERT_WEBHOOKS` and delivery refuses when the list is empty. Signatures use the deployment-local shared `PEACLOUD_APPROVAL_SECRET` (HMAC-SHA256): anyone with the secret can produce a valid signature, rotation invalidates receivers until they are updated, and this is not a public-key signature, signed software release or third-party attestation. Terminate TLS and restrict egress at the network edge.
- **Persistence:** `PEACLOUD_SCHEDULE_FILE` stores schedules and recorded runs as JSON; `PEACLOUD_ALERT_FILE` appends JSONL. Both should use restrictive permissions and a tested backup/restore path.
- This is not SOC2 or any certification, not a production-readiness claim and not compliance assurance. There is still no real LLM/RAG, no hosted BYOC tier, no high-availability topology and no real provider write path.

## Resource context and view sharing security (Phase 11 core preview)

- **Heuristic, not authoritative:** relationship graphs are derived on demand from the caller's tenant inventory tags/metadata and Kubernetes owner references. `depends_on`, `parent` and owner-ref markers are hints for navigation; they do not prove topology, permission or dependency and never trigger an action. The graph is stateless, tenant-scoped and not persisted.
- **Explicit discovery:** source definitions come from the `PEACLOUD_DISCOVERY_SOURCES` registry or explicit tenant-scoped registration. No credentials are invented, stored as secrets or returned by the plan, no account/project/context is contacted automatically, and the read-only plan only reports scopes and installed lazy-loaded read-adapter support. Plans grant no access and perform no provider writes.
- **Role-gated sharing:** saved views are readable only to the owner, tenant-visible views or roles explicitly listed in `shared_with`; sharing never creates a public link or a cross-tenant surface. `share` and `claim` require `job:create` and remain tenant-scoped; full identity-driven RBAC with SSO/SAML/SCIM remains open.
- **Read-only boundary:** all 11 endpoints are read-only with respect to providers. Discovery reuses the existing read-only inventory refresh only if a refresh is explicitly requested later; Phase 10 scheduling stays opt-in and checks remain manual by default.
- **Retained limits:** no continuous compliance monitoring, autonomous operations, real LLM/RAG, hosted BYOC tier, public-key-signed software releases, SOC2/certification or production-readiness claim is made.

## Signed bundles and external engines security (Phase 12 core preview)

- **Key custody:** Ed25519 keys are generated on demand and the private key is returned to the caller only — PeaCloud never stores, publishes or rotates a private key itself. Register only public keys, publish kid/fingerprints and checksums, and protect the caller's private key outside PeaCloud. Rotation is register-new-then-revoke-old; a revoked key can no longer verify signatures.
- **Signature scope:** signatures cover **policy bundles only**, bound to the existing bundle content hash; they cannot authenticate code, container images or a software release. There is no certificate authority/CA chain, third-party endorsement, hosted trust authority or SOC2 evidence. A failed signature blocks applying that signature and blocks evaluation when `PEACLOUD_REQUIRE_BUNDLE_TIER` raises the gate above `community`; stale signatures downgrade the effective tier to `community`.
- **Offline guarantees:** verification and trust-authority fetch planning are offline and read-only; the optional URL builds a plan with pinned checksums and performs no fetch. `cryptography` is an optional, lazily imported dependency (`requirements-trust.txt`); without it, signing/verification fails with a clear error while core PeaCloud and HMAC attestation remain usable.
- **External engine boundary:** engines are opt-in, disabled by default and registered explicitly; OPA/Cedar/Custodian compatibility means calling an external service's API, not embedding an engine or executing untrusted code. URLs allow https hosts and http only on localhost/127.0.0.1, responses are size-bounded and findings are normalized deterministically. Only an explicit evaluate call sends a request; no endpoint polls providers, writes findings or starts automatic policy monitoring.
- **Explicit non-claims:** no signed software releases or SBOM signing, no certification/CA/third-party endorsement, no embedded engine, no provider writes, no automatic monitoring, no hosted BYOC, no real LLM/RAG, no SSO/SAML/SCIM, no design-partner evidence and no production-readiness claim. Phase 10 scheduling remains opt-in and Phase 11 inference remains heuristic.

## Credentialed guarded apply security (Phase 13 core preview)

- **Explicit gates:** this is the first phase that permits real provider writes, and only when an existing apply approval token (HMAC with the deployment-local `PEACLOUD_APPROVAL_SECRET`), `confirm=true`, the apply risk/role gate, `PEACLOUD_ALLOW_APPLY=true`, `PEACLOUD_ALLOW_PROVIDER_APPLY=true` and a non-empty `PEACLOUD_PROVIDER_APPLY_SOURCES` allowlist all hold. The provider transport is ungated; enforcement lives in `app/provider_apply.py` and the existing `app/apply.py` pipeline. `dry-run` stays the default, `provider-stub` refuses writes and `local-log` remains in-memory only; `provider-*` adapters are registered into `app.apply.adapter_registry` only by explicit call.
- **Ambient credential boundary:** credentials come from SDK env/shared config/workload identity/managed identity/kubeconfig. PeaCloud never reads, stores, exports or invents them, and they never belong in `PEACLOUD_INVENTORY_SOURCES`, plan payloads, logs or exports. Redaction strips token/secret/password/key/credential keys from records and exports. Revoke credentials in provider IAM; removing a source from the allowlist stops further actions. Instantaneous IAM revocation detection is not claimed.
- **Read-only expansion:** `credential_plan(tenant)` uses safe source metadata plus Phase 11 discovery sources, checks adapter availability locally via `build_provider` only, imports no SDK, makes no network call and isolates per-source errors. It is not credential discovery, grants no access and performs no write.
- **Capability and rollback limits:** AWS supports `tag_resource`/`start`/`stop`, Azure and GCP support `start`/`stop`, and Kubernetes supports no writes; resize and delete are unsupported everywhere. Rollback is best-effort inverse actions (`start` ↔ `stop`) and tag rollback requires prior tags supplied by the caller — it is not a guaranteed restore.
- **Idempotency limit:** the record is keyed by `context['idempotency_key']` in-process only. It is not HA-safe and does not guarantee cloud-side dedupe: real cloud APIs may still have side effects.
- **Audit and records:** every apply is captured in the existing tenant-scoped hash-chained audit trail; `provider_apply` additionally keeps a redacted local record list, clearable by an ops/test helper. This is an integrity trail, not SOC2 or compliance certification.
- **Explicit non-claims:** no autonomous operations, hosted BYOC, signed software releases/SBOM signing, SOC2, real LLM/RAG, SSO/SAML/SCIM, multi-worker HA-safe idempotency, automatic monitoring, production readiness or design-partner evidence. Phase 10 scheduling stays opt-in, Phase 11 remains heuristic/read-only and Phase 12 signatures remain policy-bundle-only.

## Current limitations

- The base audit store is in-memory; the Phase 6 hash chain has optional file persistence, but there is no durable database audit store.
- No destructive cloud handlers are enabled. Phase 13 guarded adapters support only the narrow capability matrix (no resize/delete), with best-effort inverse rollback and in-process idempotency that is not HA-safe or cloud-side deduplicating.
- Rate limiting is per-tenant and process-local; multi-replica enforcement requires shared Redis counters (Phase 0 follow-up).
- Agent proposals are plans only; the built-in guarded apply adapters still perform dry-run/local-log operations, while Phase 13 `provider-*` adapters may write only behind the full gate chain. Deployment modes beyond `local` are templates with documented gaps.
- Secrets must never appear in job payloads, metadata, errors or audit details, including alert payloads.
- The Phase 10 scheduler is in-process and opt-in; single-flight is per process and multi-worker HA-safe scheduling is not implemented.
- Alert webhooks use a deployment-local shared-secret HMAC with allowlisted URLs only; there is no public-key signing of webhooks or releases and no webhook UI for secret rotation (Phase 12 public-key signatures apply to policy bundles only).
- Relationship inference is heuristic and derived from current inventory metadata; there is no authoritative topology, graph persistence or graph-driven remediation.
- Discovery is an explicitly configured source registry plus a read-only plan; Phase 13 adds read-only credential planning from safe metadata and discovery sources with local availability checks only. Neither performs credentialed multi-account expansion into live scopes, automatic refresh or provider calls from the module.
- Saved-view sharing is tenant-scoped and role-gated, not a public link or hosted collaboration service; identity-driven RBAC (SSO/SAML/SCIM) remains open.
- Phase 12 signatures protect policy bundles only with locally managed Ed25519 keys; there is no signed software release/SBOM signing, certificate/CA, third-party endorsement or hosted trust authority, and public-key operations need optional `cryptography`.
- External engines are explicit opt-in service calls with no embedded engine binary, no automatic policy monitoring and no provider writes; the only egress is an allowlisted endpoint on explicit evaluation.
- No real LLM/RAG, hosted BYOC tier, multi-worker HA-safe scheduling or HA-safe provider idempotency, SSO/SAML/SCIM, signed software releases/SBOM signing, SOC2 certification or design-partner production evidence exists; IAM revocation is not detected instantaneously.

## Production checklist

1. `PEACLOUD_DEV_MODE=false` (or unset).
2. Strong `PEACLOUD_JWT_SECRET`; short-lived tokens.
3. Redis reachable from API and all workers.
4. `/api/metrics` and `/api/audit` restricted at the network edge as well as by permission.
5. `PEACLOUD_WEBHOOK_SECRET` set and webhook ingress restricted; `PEACLOUD_QUOTAS` reviewed per tenant.
6. Set `PEACLOUD_AUDIT_CHAIN_FILE` to a backed-up path if chain durability is needed, and run `POST /api/audit/chain/verify` (or `pea audit-chain-verify`) in CI; JSON/CSV export from the base in-memory store is unchanged.
7. `PEACLOUD_APPROVAL_SECRET` set to the same stable value for every API worker that may verify MCP and apply approval tokens.
8. Keep `PEACLOUD_ALLOW_APPLY=false` unless guarded apply is intended; use `dry-run` for previews and prefer `provider-stub` where no mutation is intended.
9. Set `PEACLOUD_SNAPSHOT_FILE` to a backed-up path with restrictive permissions if snapshot durability is needed; snapshots are in-memory when unset and contain normalized resource data only.
10. Review any `PEACLOUD_DRIFT_RULES` specs and policy bundles before use, including checksum verification; drift checks are explicit and read-only by default and Phase 10 scheduling is opt-in only.
11. Keep `PEACLOUD_APPROVAL_SECRET` stable across every process that issues or verifies attestations; restrict access and plan for reissuance because rotation invalidates old bundle tokens and attested evidence packs.
12. Optionally set `PEACLOUD_REQUIRE_ATTESTED_BUNDLES=true` only if you issue attestations locally; verify exported packs in CI with `POST /api/evidence/verify` or `pea evidence-verify`. HMAC attestation is deployment-local and is not a signed release or certification.
13. Leave `PEACLOUD_SCHEDULER_ENABLED=false` unless you deliberately want the opt-in loop; starting it still requires an explicit `start()` call. Manual ticks (`POST /api/scheduler/tick`) do not start the loop.
14. Put `PEACLOUD_SCHEDULE_FILE` and `PEACLOUD_ALERT_FILE` on restricted, backed-up storage if run history and alerts must survive restarts; both are in-memory when unset.
15. Allowlist every webhook destination in `PEACLOUD_ALERT_WEBHOOKS`, restrict egress/TLS at the proxy and plan receiver updates when rotating `PEACLOUD_APPROVAL_SECRET`; no URL means webhook delivery refuses.
16. Run the daemon loop on a single worker only until multi-worker HA-safe scheduling exists; scheduled checks are read-only and are not continuous compliance monitoring.
17. Review every `PEACLOUD_DISCOVERY_SOURCES` entry and keep the registry in backed-up deployment configuration; generate `POST /api/discovery/plan` (`pea discovery-plan`) for review before any explicit read-only refresh. Treat the graph as heuristic and never as an authorization or topology source.
18. Map `shared_with` roles deliberately and review `GET /api/views/{name}/access` after each `share`/`claim`; keep view sharing tenant-scoped and never expose it as a public link.
19. Only install `requirements-trust.txt` when Ed25519 bundle signing/verification is intended; register only public keys, keep private keys outside PeaCloud, publish kid/fingerprints and pinned checksums, and rotate by registering the new key before revoking the old one. Verify offline and apply only verified signature tokens; a failed verification must block a trust gate. Bundle signatures are not signed software releases.
20. Restrict `PEACLOUD_TRUST_AUTHORITY_URL` to https (or localhost http) and treat its output as an offline plan only; no fetch or third-party endorsement occurs.
21. Review every `PEACLOUD_POLICY_ENGINES` entry and endpoint before setting `enabled: true`, restrict egress/TLS at the proxy, and monitor external engine availability independently — PeaCloud does no automatic policy monitoring. No engine binary ships and all evaluations are explicit and read-only.
22. Keep `PEACLOUD_ALLOW_APPLY=false`, `PEACLOUD_ALLOW_PROVIDER_APPLY=false` and `PEACLOUD_PROVIDER_APPLY_SOURCES` unset/empty until real writes are intended; a real write needs all gates (approval token, `confirm=true`, risk/role, both allow flags and an allowlisted source).
23. Configure ambient credentials in the SDK/IAM layer only; never place secrets in `PEACLOUD_INVENTORY_SOURCES`, job payloads, logs or exports. Revoke credentials in provider IAM and remove sources from the allowlist when needed; do not assume instantaneous IAM revocation detection.
24. Review `GET /api/provider-apply/capabilities` and the read-only `GET /api/provider-apply/credential-plan` before registering adapters; register `provider-*` adapters explicitly and keep redacted local records under access control.
25. Pass `context.idempotency_key` and run one worker until HA-safe idempotency exists; treat rollback as best-effort inverse actions, verify the hash-chained audit trail, and do not treat provider writes as autonomous operations.
