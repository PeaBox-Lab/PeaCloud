# Deployment Guide — v0.30.0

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

- Snapshots are explicit, point-in-time copies of the current read-only inventory: call `POST /api/snapshots` (or `pea snapshot-create`) then `POST /api/snapshots/diff` / `GET /api/snapshots/diff-latest`. There is no provider polling; snapshots and drift checks are explicit by default. Phase 10 adds opt-in schedules for `drift_check`, `inventory_refresh` and `cost_scan` (see below), not continuous detection.
- `PEACLOUD_SNAPSHOT_FILE` is optional. When unset, snapshots are in-memory only; when set, place the JSON file on persistent storage with restrictive permissions, include it in backups alongside the audit chain file and document a restore test. Snapshot files contain normalized resource data only and no credentials.
- Drift diffs, ownership maps (`owner`, `team`, `cost_center`, `environment` tags) and saved views are read-only. Views execute as allowlisted inventory filters only; saving/deleting a view requires `job:create`. This is not continuous compliance monitoring or a certification.

## Drift checks and policy bundles (Phase 8 core preview)

- Drift checks are explicit: create at least two snapshots (`pea snapshot-create`), then run `pea drift-check` (or `POST /api/drift/check`). Checks are manual by default; periodic comparisons can use an opt-in schedule plus a manual tick or the explicitly enabled daemon loop (see below). Findings are read-only and proposed actions are never executed.
- `PEACLOUD_DRIFT_RULES` optionally supplies custom rule specs as a JSON list; unset means built-in rules only. Rules are deterministic and tenant-scoped; checks never write findings, queue jobs or call providers.
- Review bundles before registration: validate the spec, verify its SHA-256 checksum and assess community trust metadata. Register with `pea bundle-register --spec ...` (or `POST /api/policy-bundles`, which requires `job:create`), evaluate offline with `pea bundle-evaluate NAME` (`resources:read`), and export with `pea bundle-export NAME` (`format: peacloud-policy-bundle-v1`). Keep secrets and credentials out of bundles and exports.
- Bundles are declarative and offline: allowlisted fields/operators only, no embedded OPA/Cedar-compatible engine execution, no global rule registration and no finding-store writes; Phase 12 external engines are opt-in service adapters. Bundle registration/deletion requires `job:create`; evaluation and export require `resources:read`.

## Bundle attestation and evidence packs (Phase 9 core preview)

- Protect `PEACLOUD_APPROVAL_SECRET` as the shared HMAC secret used for MCP/apply approvals, bundle attestations and evidence-pack attestation: set the same stable value on every API worker/process that issues or verifies attestations, restrict access, and never log it or place it in job payloads. Rotating it invalidates all previously issued bundle tokens and attested packs, so plan reissuance and re-export after rotation. Empty values generate per-process random secrets.
- `PEACLOUD_REQUIRE_ATTESTED_BUNDLES` is an optional enforcement gate (default `false`). Enable it only if attestations are issued in this deployment; otherwise bundle trust remains advisory. Attestation is HMAC over a canonical bundle content hash, issuer and expiry — deployment-local, not a public-key/third-party signature and not a signed software release.
- Evidence packs are tenant-scoped, point-in-time `peacloud-evidence-pack-v1` JSON assembled on demand from already-shipped local audit-chain, bundle, drift-rule, snapshot, drift-check and ownership state (`GET /api/evidence/pack` or `pea evidence-pack`, optionally `include`). `generated_at` is excluded from the SHA-256 content hash, so identical state hashes identically. With the secret configured the pack is `attested`; without it, `unattested` with no signature. Packs contain no secrets or credentials, but store exports with restrictive permissions and a defined backup/retention period; a pack is a snapshot, not continuous evidence collection.
- Verify in CI after export or restore: `python -m pea --role auditor --tenant demo evidence-verify --pack "$(cat evidence-pack.json)"` (or `POST /api/evidence/verify` with the pack body), apply a verified token with `python -m pea --role operator --tenant demo bundle-apply-attestation baseline-v1 '{"token":"TOKEN"}'` (or `POST /api/policy-bundles/{name}/apply-attestation`, `job:create`, rejects invalid tokens), and check it with `python -m pea --role operator --tenant demo bundle-verify-attestation baseline-v1 TOKEN` (or `POST /api/policy-bundles/{name}/verify-attestation`). Verification is read-only and offline: it rechecks format, hash and signature, makes no network/provider calls and cannot detect drift after assembly.
- This is not SOC2 or any certification, not a signed release and not a production-readiness claim. No external trust authority or real provider adapter is provided; Phase 10 scheduling and alert sinks are opt-in surfaces, not automatic monitoring/alerting in the default product.

## Opt-in scheduling and alerts (Phase 10 core preview)

- **Deliberate enablement:** `PEACLOUD_SCHEDULER_ENABLED` defaults to `false` and no thread starts at import. The daemon loop starts only when the flag is truthy **and** `start()` is explicitly invoked (`POST /api/scheduler/start` or `pea scheduler-start`); `POST /api/scheduler/stop` ends it. `POST /api/scheduler/tick` / `pea scheduler-tick` processes due schedules manually without starting the loop. Checks remain manual by default; this is not continuous compliance monitoring or automatic drift detection.
- **Configuration:** create tenant-scoped `drift_check`, `inventory_refresh` or `cost_scan` schedules with `POST /api/schedules` or `pea schedule-create KIND --interval SECONDS [--sinks ...] [--threshold LEVEL] [--description TEXT]`, then use `schedule-enable`/`schedule-disable`, `scheduler-status`, `GET /api/schedules/{schedule_id}/runs` and `GET /api/alerts`. Runners reuse existing read-only functions; there are no provider writes and replay is recorded-only.
- **Durable files:** `PEACLOUD_SCHEDULE_FILE` persists schedules and runs as JSON and `PEACLOUD_ALERT_FILE` appends alerts as JSONL; both are in-memory when unset. Place them on persistent storage with restrictive permissions, include them in backups and document a restore test. `PEACLOUD_ALERT_SUPPRESSION_SECONDS` (default 300) controls SHA-256 dedupe and the in-memory alert buffer is capped at 500.
- **Webhook allowlisting and rotation:** set `PEACLOUD_ALERT_WEBHOOKS` to a JSON list of approved URLs; delivery refuses when no URL is configured. Payloads are signed with HMAC-SHA256 using the existing `PEACLOUD_APPROVAL_SECRET` and secret fields are stripped. Terminate TLS and restrict egress at the proxy. Rotating `PEACLOUD_APPROVAL_SECRET` also invalidates webhook signatures until receivers are updated, in addition to its effect on MCP/apply tokens and attestations.
- **Single-flight caveat:** single-flight and backoff are per tenant/schedule within one process. With multiple API workers running the loop, each worker can fire the same due schedule; keep the daemon loop on one worker until multi-worker HA-safe scheduling exists, or coordinate ticks externally.
- **Scope:** opt-in automation of read-only checks only — not production readiness, SOC2, signed releases, hosted BYOC, real LLM/RAG, external policy engines or provider writes.

## Resource context and view sharing (Phase 11 core preview)

- **Configure sources explicitly:** set `PEACLOUD_DISCOVERY_SOURCES` to a reviewed JSON list of source definitions (AWS organization roles, Azure subscriptions, GCP projects, Kubernetes contexts), or leave it empty for none. The registry validates and stores tenant-scoped definitions; it invents no credentials, grants no access and calls no provider automatically.
- **Source placement and backup:** keep the registry in deployment configuration (`.env`/Compose/secret manager), restrict access to it, and include it in config backups and restore tests. Definitions added through `POST /api/discovery/sources` are tenant-scoped application state; re-create them from a reviewed source-of-truth list after a restart. No new secret is required.
- **Validate plans before enabling anything:** generate `POST /api/discovery/plan` (`pea discovery-plan`) and review which accounts/projects/contexts would be queried and whether an installed lazy-loaded read adapter supports each. The plan performs no refresh, no provider call and no write; any later inventory refresh reuses the existing read-only refresh path. Phase 10 scheduling stays opt-in (`PEACLOUD_SCHEDULER_ENABLED` plus explicit `start()`) and manual checks remain the default.
- **Treat relationships as hints:** `GET /api/relationships`, neighbors, bounded paths and cycles are derived on demand from current inventory `tags`/`extra` and Kubernetes owner references (`depends_on`, `parent`, owner-ref markers). They are heuristic, stateless and not authoritative topology; do not use them as an authorization or change-trigger source.
- **Map sharing roles deliberately:** saved views have `owner`, `visibility` (`private`/`tenant`/`shared`) and a role allowlist in `shared_with`. Reads are limited to the owner, tenant-visible views or explicitly shared roles; `share`/`claim` mutations require `job:create`. Review `GET /api/views/{name}/access` (`pea view-access NAME`) after changes and never expose a public link or hosted collaboration surface.

## Signed bundles and external engines (Phase 12 core preview)

- **Install the optional dependency deliberately:** `pip install -r requirements-trust.txt` adds `cryptography` for Ed25519 bundle signing/verification. It is imported lazily; core PeaCloud and deployment-local HMAC attestation work without it, and signing/verification then fails with a clear error. Do not install it "just in case" if you do not use public-key bundle signatures.
- **Protect, rotate and revoke keys:** keypair generation returns the private key only to the caller — PeaCloud never stores a private key. Keep private keys in your own secret manager and out of job payloads/shell history; register only public key records via `PEACLOUD_TRUST_KEYS` or `pea trust-key-add KID PEM [--status] [--checksum]`. Publish keys by kid/fingerprint with pinned checksums, keep the registry in backed-up deployment configuration, and rotate by registering the new key before running `pea trust-key-revoke KID`; revocation invalidates verification. Signatures bind to the bundle content hash, so any bundle edit invalidates them.
- **Verify before applying:** generate a signature with `pea bundle-sign NAME KID PEM`, verify offline with `pea bundle-verify-signature NAME TOKEN`, and only then apply a verified token with `pea bundle-apply-signature NAME TOKEN`; inspect `pea bundle-trust NAME` for the effective tier (`community` default, `attested` HMAC, `signed` Ed25519). Failed verification blocks applying the signature and blocks evaluation when `PEACLOUD_REQUIRE_BUNDLE_TIER` raises the gate above `community`; stale signatures downgrade to `community`. These are policy-bundle signatures, not signed software releases.
- **Authority URL is plan-only:** optional `PEACLOUD_TRUST_AUTHORITY_URL` (https any host, http only localhost/127.0.0.1) builds an offline fetch plan with pinned checksums (`pea authority-plan`). It performs no fetch, is not a certificate authority and conveys no third-party endorsement; review pinned checksums out of band.
- **Enable engines only after review:** `PEACLOUD_POLICY_ENGINES` entries are disabled unless `enabled: true` is explicit; register with `pea engine-add NAME KIND ENDPOINT [--enabled]` (kinds `opa`, `cedar`, `custodian`), list with `pea engines`, remove with `pea engine-delete NAME`, and call `pea engine-evaluate NAME` only when an evaluation is wanted. No engine binary is bundled: compatibility means calling an external service's API. Review endpoints, terminate TLS and restrict egress at the proxy, and monitor external engine availability independently — PeaCloud has no automatic policy monitoring. Responses are size-bounded and findings are normalized deterministically; all calls are read-only with no provider writes.
- **Retained scope:** no signed release, certificate/CA, third-party endorsement, SOC2 certification, embedded engine, automatic monitoring or production-readiness claim. Core HMAC attestation remains deployment-local; Phase 10 scheduling stays opt-in and Phase 11 context/sharing stays read-only and heuristic.

## Known gaps before internet exposure

- The base audit store is in-memory; JSON/CSV export (`GET /api/audit/export`) is tenant-scoped but not durable. Phase 6 adds a separate hash-chained export with optional file persistence, not a durable database audit store.
- Rate-limit counters are process-local; use shared Redis counters for multi-replica deployments.
- No SSO/SAML/SCIM or external secret manager integration yet. Quota policies are config-only (`PEACLOUD_QUOTAS`).
- No real provider apply adapter exists: `dry-run` has no side effects, `local-log` records locally only and `provider-stub` refuses. Self-service execution still cannot apply to a provider.
- No hosted BYOC tier or MSP operations; those deployment modes are templates only. No high-availability (HA) topology is defined.
- No real LLM/RAG over org documents; agent answers and proposals are deterministic/offline.
- No signed releases, SBOM signing or SOC2-ready controls/certification.
- No three design partners running PeaCloud in production.
- No continuous automatic drift monitoring (opt-in schedules run existing read-only checks only), embedded OPA/Cedar/Custodian engine, hosted trust authority or signed software release/SBOM signing; Phase 12 adds opt-in Ed25519 signatures for policy bundles only and opt-in external engine API calls, both explicit and read-only. Deployment-local HMAC attestation remains the default; snapshots, diffs, drift checks, ownership maps, views, local declarative bundles and evidence packs stay explicit, offline and read-only by default.
- No multi-worker HA-safe scheduling: Phase 10 single-flight is per process, so do not enable the daemon loop on several workers without external coordination.
- No public-key-signed webhook or release signing; alert webhooks use deployment-local HMAC with a shared secret and allowlisted URLs.
- No compliance certification or autonomous operations: opt-in schedules do not make this a continuous monitoring or SOC2-ready system.
- No credentialed multi-account/project expansion or authoritative topology: Phase 11 ships an explicit source registry, a read-only plan and heuristic metadata-derived relationships only.
- No public or hosted view-sharing service and no external identity integration (SSO/SAML/SCIM): sharing is tenant-scoped and role-gated, with mutations requiring `job:create`.
- No continuous monitoring from discovery or relationship features: they derive or describe state on demand and make no provider calls, writes or automatic refresh.
- No third-party endorsement, certificate/CA, SOC2 certification or production-readiness evidence from bundle signatures; Ed25519 signatures cover policy bundles only and use locally managed keys, with public keys published by kid/fingerprint only.
- No automatic policy monitoring or embedded engine: external engines are opt-in, disabled by default and contacted only on explicit evaluation; the only egress is an allowlisted endpoint (https any host, http only localhost/127.0.0.1), and all Phase 12 code makes no provider writes.
- No hosted trust authority service: `PEACLOUD_TRUST_AUTHORITY_URL` produces an offline fetch plan with pinned checksums and performs no fetch or identity assertion.

Track these in [`docs/product/ROADMAP.md`](../product/ROADMAP.md).
