# PeaCloud API reference — v0.34.0

The machine-readable schema is [`openapi.json`](openapi.json). Regenerate it with:

```bash
python scripts/export_openapi.py
```

FastAPI also serves it live at `/openapi.json` and `/docs` when the app is running.

Generate the CycloneDX-like SBOM (from `requirements*.txt` and `frontend/package-lock.json`):

```bash
python scripts/generate_sbom.py --output sbom.json
```

## Authentication

Every endpoint except `/api/health` requires a permission. Two modes:

| Mode | Header |
|---|---|
| Developer preview (`PEACLOUD_DEV_MODE=true`) | `X-Role: operator` and `X-Tenant: demo` — both headers are required, there are no defaults |
| Production (local JWT) | `Authorization: Bearer <jwt>` with claims `sub`, `role`, `tenant`, `exp` |
| Production (federated) | `Authorization: Bearer <jwt>` with an `idp` claim; the named provider verifies the signature/issuer/audience and maps explicit tenant and group claims |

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
| GET | `/api/resources` | `resources:read` | Tenant-filtered normalized inventory |
| GET | `/api/inventory/sources` | `resources:read` | Sanitized configured source list |
| POST | `/api/inventory/refresh` | `job:create` | Re-read sources and re-evaluate policies |
| GET | `/api/findings` | `resources:read` | Tenant-filtered policy findings |
| GET | `/api/policies` | `resources:read` | Registered policy rules |
| GET | `/api/query/examples` | `resources:read` | Example SQL queries |
| POST | `/api/query` | `resources:read` | Read-only SQL over the tenant inventory |
| GET | `/api/costs/summary` | `resources:read` | Tenant cost totals, breakdown and unit costs |
| GET | `/api/costs/allocation` | `resources:read` | Cost by tenant, team, owner and resource |
| GET | `/api/costs/anomalies` | `resources:read` | Resource-day cost anomalies |
| GET | `/api/costs/ledger` | `resources:read` | Estimated vs actual job costs |
| GET | `/api/budgets` | `resources:read` | Budget status for the tenant |
| POST | `/api/costs/estimate` | `resources:read` | Infracost/resource/job estimates and approval decision |
| GET | `/api/rightsizing` | `resources:read` | Latest tenant savings recommendations |
| POST | `/api/rightsizing/refresh` | `job:create` | Re-evaluate rightsizing rules |
| GET | `/api/jobs` | `job:read` | Tenant-filtered jobs |
| GET | `/api/jobs/{jid}` | `job:read` | Single job (403 on tenant mismatch) |
| POST | `/api/jobs/{kind}` | `job:create` | Enqueue a job |
| POST | `/api/jobs/{jid}/cancel` | `job:cancel` | Cancel a queued/running job |
| POST | `/api/jobs/{jid}/retry` | `job:retry` | Requeue a dead-letter job |
| GET | `/api/worker/status` | `worker:status` | Job counts by state and worker count |
| POST | `/api/worker/run-one` | `worker:control` | Process one job in the API process |
| GET | `/api/metrics` | `metrics:read` | Prometheus text exposition |
| GET | `/api/audit` | `audit:read` | Tenant-filtered audit trail |
| GET | `/api/audit/export` | `audit:read` | Tenant audit as JSON (default) or CSV (`text/csv`) |
| GET | `/api/catalog/templates` | `resources:read` | Built-in self-service templates |
| POST | `/api/catalog/request` | `job:create` | Render a template, check quota, optionally plan a workflow |
| GET | `/api/workflows` | `job:read` | Tenant-filtered workflows |
| POST | `/api/workflows` | `job:create` | Create a validated workflow DAG |
| GET | `/api/workflows/{wid}` | `job:read` | One workflow (404 on tenant mismatch) |
| GET | `/api/workflows/{wid}/status` | `job:read` | Step/status summary and pending approvals |
| POST | `/api/workflows/{wid}/approve` | `job:create` | Record a step approval |
| POST | `/api/workflows/{wid}/execute` | `job:create` | Execute pending steps; dry-run by default |
| GET | `/api/integrations` | `resources:read` | CI/IaC/webhook adapter catalog |
| POST | `/api/integrations/generate` | `resources:read` | Generate CI/IaC configuration or command |
| POST | `/api/webhooks/{provider}` | signed webhook | Verify and normalize a GitHub/GitLab event |
| GET | `/api/mcp/tools` | `resources:read` | List governed MCP-style tools available to the caller |
| POST | `/api/mcp/approvals` | `job:create` | Issue an HMAC approval token for `{tool, arguments, ttl_seconds=300}` |
| POST | `/api/mcp/call` | `resources:read` | Call `{tool, arguments, approval_token?}`; tool permission enforced server-side |
| POST | `/api/ask` | `resources:read` | Deterministic tenant-scoped answer to `{question}` |
| GET | `/api/runbooks` | `resources:read` | Four offline runbooks with approval steps and rollback metadata |
| POST | `/api/runbooks/propose` | `job:create` | Return an unexecuted, costed workflow plan from `{evidence}` |
| GET | `/api/marketplace` | `resources:read` | Validated plugin manifests |
| POST | `/api/marketplace/install-plan` | `job:create` | Offline, approval-gated install plan from `{name}` |
| GET | `/api/deployment-modes` | `resources:read` | local/byoc/hosted/msp configuration templates |
| GET | `/api/deployment-modes/{name}` | `resources:read` | One mode template with readiness gaps |
| GET | `/api/sbom` | `resources:read` | Deterministic CycloneDX-like SBOM |
| POST | `/api/apply/plans` | `job:create` | Create a tenant-scoped change plan with a SHA-256 fingerprint |
| POST | `/api/apply/approvals` | `job:create` | Issue an HMAC approval token for `{plan_id, ttl_seconds}` |
| POST | `/api/apply/plans/{plan_id}/approve` | `job:create` | Approve a plan with `{approval_token, confirm}` |
| POST | `/api/apply/plans/{plan_id}/execute` | `job:create` | Execute an approved plan with `{adapter}` |
| GET | `/api/apply/plans/{plan_id}` | `job:read` | One apply plan |
| GET | `/api/apply/plans` | `job:read` | Tenant-filtered apply plans |
| GET | `/api/apply/adapters` | `job:read` | Available apply adapters and safety notes |
| GET | `/api/audit/chain` | `audit:read` | Tenant-scoped hash chain and events |
| POST | `/api/audit/chain/verify` | `audit:read` | Verify chain integrity and detect tampering |
| GET | `/api/audit/chain/export` | `audit:read` | Export the verified chain as JSON |
| POST | `/api/snapshots` | `resources:read` | Create a tenant-scoped snapshot from `{name}` |
| GET | `/api/snapshots` | `resources:read` | List tenant snapshots |
| GET | `/api/snapshots/latest` | `resources:read` | Latest tenant snapshot |
| GET | `/api/snapshots/{snapshot_id}` | `resources:read` | One tenant snapshot |
| POST | `/api/snapshots/diff` | `resources:read` | Compare `{from_id, to_id}` snapshots |
| GET | `/api/snapshots/diff-latest` | `resources:read` | Diff the latest two tenant snapshots |
| GET | `/api/ownership` | `resources:read` | Ownership groups from normalized tags |
| GET | `/api/ownership/costs` | `resources:read` | Ownership groups correlated with tenant costs |
| GET | `/api/views` | `resources:read` | List saved tenant views |
| POST | `/api/views` | `job:create` | Save a view from `{name, filters, description}` |
| GET | `/api/views/{name}/run` | `resources:read` | Run a saved view as a read-only inventory filter |
| DELETE | `/api/views/{name}` | `job:create` | Delete a saved view |
| GET | `/api/drift-rules` | `resources:read` | Tenant-scoped drift rule registry |
| POST | `/api/drift/check` | `resources:read` | Run rules over the latest two snapshots; read-only findings |
| GET | `/api/policy-bundles` | `resources:read` | Tenant-scoped declarative policy bundles |
| POST | `/api/policy-bundles` | `job:create` | Validate and register a JSON bundle spec |
| GET | `/api/policy-bundles/{name}` | `resources:read` | One bundle spec with checksum and trust metadata |
| POST | `/api/policy-bundles/{name}/evaluate` | `resources:read` | Evaluate a bundle offline against tenant inventory |
| GET | `/api/policy-bundles/{name}/export` | `resources:read` | Export a bundle as `peacloud-policy-bundle-v1` |
| DELETE | `/api/policy-bundles/{name}` | `job:create` | Delete a tenant bundle |
| POST | `/api/policy-bundles/{name}/attest` | `job:create` | Issue a deployment-local HMAC bundle attestation token |
| POST | `/api/policy-bundles/{name}/apply-attestation` | `job:create` | Record a verified `{token}` and upgrade bundle trust to `attested` |
| POST | `/api/policy-bundles/{name}/verify-attestation` | `resources:read` | Verify `{token}` and return valid/tier/reason |
| GET | `/api/evidence/pack` | `resources:read` | Assemble a point-in-time `peacloud-evidence-pack-v1` JSON pack |
| POST | `/api/evidence/verify` | `resources:read` | Verify a pack body and return checks/reason |
| GET | `/api/schedules` | `job:read` | List tenant schedules |
| POST | `/api/schedules` | `job:create` | Create a tenant schedule from `{kind, interval, sinks, threshold, description}` |
| GET | `/api/schedules/{schedule_id}` | `job:read` | One tenant schedule |
| DELETE | `/api/schedules/{schedule_id}` | `job:create` | Delete a tenant schedule |
| POST | `/api/schedules/{schedule_id}/enable` | `job:create` | Set `{"enabled": true|false}` on a tenant schedule |
| GET | `/api/schedules/{schedule_id}/runs` | `job:read` | Recorded runs (status/duration/summary/error); no re-execution |
| GET | `/api/scheduler/status` | `job:read` | Scheduler enablement and daemon loop state |
| POST | `/api/scheduler/tick` | `job:create` | Process due schedules manually |
| POST | `/api/scheduler/start` | `job:create` | Start the daemon loop (requires `PEACLOUD_SCHEDULER_ENABLED`) |
| POST | `/api/scheduler/stop` | `job:create` | Stop the daemon loop |
| GET | `/api/alerts` | `job:read` | Recent tenant alerts filtered by severity threshold |
| GET | `/api/relationships` | `resources:read` | Heuristic tenant graph derived on demand from current inventory metadata |
| GET | `/api/relationships/neighbors/{resource_id}` | `resources:read` | Neighbors of one resource in the derived graph |
| GET | `/api/relationships/paths` | `resources:read` | Bounded paths between `source` and `target` (optional `max_depth`) |
| GET | `/api/relationships/cycles` | `resources:read` | Cycles detected in the derived graph |
| GET | `/api/discovery/sources` | `resources:read` | Tenant-scoped explicitly configured source definitions |
| POST | `/api/discovery/sources` | `job:create` | Validate and store a source definition from `{name, kind, ...fields}` |
| DELETE | `/api/discovery/sources/{name}` | `job:create` | Delete a tenant source definition |
| POST | `/api/discovery/plan` | `resources:read` | Read-only plan of which scopes would be queried and adapter support |
| GET | `/api/views/{name}/access` | `resources:read` | Effective owner/visibility/shared-role access for the caller |
| POST | `/api/views/{name}/share` | `job:create` | Set `{visibility, shared_with, owner?}` on a tenant view |
| POST | `/api/views/{name}/claim` | `job:create` | Claim ownership of a tenant view for the caller |
| GET | `/api/trust/keys` | `resources:read` | List public verification keys by kid/fingerprint (never private keys) |
| POST | `/api/trust/keys` | `job:create` | Register a public Ed25519 key from `{kid, public_key_pem, status?, checksum?}` |
| POST | `/api/trust/keys/{kid}/revoke` | `job:create` | Revoke a verification key; verification then fails |
| POST | `/api/trust/bundles/{name}/sign` | `job:create` | Sign the bundle content hash with `{kid, private_key_pem}` |
| POST | `/api/trust/bundles/{name}/verify` | `resources:read` | Verify `{token}` offline and return structured checks |
| POST | `/api/trust/bundles/{name}/apply` | `job:create` | Apply a verified `{token}` and record `signed` trust |
| GET | `/api/trust/bundles/{name}/status` | `resources:read` | Effective trust tier, signature state and stale-signature downgrade |
| POST | `/api/trust/authority/fetch-plan` | `resources:read` | Offline fetch plan with pinned checksums; no network fetch |
| GET | `/api/policy-engines` | `resources:read` | List registered opt-in external engines (disabled by default) |
| POST | `/api/policy-engines` | `job:create` | Register `{name, kind, endpoint, enabled}` with explicit `enabled` |
| DELETE | `/api/policy-engines/{name}` | `job:create` | Remove an external engine definition |
| POST | `/api/policy-engines/{name}/evaluate` | `job:create` | Explicitly evaluate resources via the external service; no provider writes |
| GET | `/api/provider-apply/capabilities` | `resources:read` | Capability matrix plus gate flags for guarded real apply |
| GET | `/api/provider-apply/credential-plan` | `resources:read` | Read-only source expansion via safe metadata and Phase 11 discovery sources |
| POST | `/api/provider-apply/adapters/register` | `job:create` | Explicitly register guarded `provider-*` adapters in the existing apply registry |
| GET | `/api/provider-apply/records` | `job:read` | Redacted local `provider_apply` record list |
| POST | `/api/provider-apply/records/clear` | `job:create` | Clear local records and in-process idempotency entries (test/ops helper) |
| POST | `/api/cost-proof/reconcile` | `resources:read` | Reconcile operator-supplied FOCUS rows and store a variance report |
| GET | `/api/cost-proof/reconciliations` | `resources:read` | List tenant reconciliation reports |
| POST | `/api/cost-proof/rightsizing/accept` | `job:create` | Create a plan-only AWS rightsizing acceptance tag handoff |
| POST | `/api/cost-proof/preview/plan` | `job:create` | Create a guarded, time-bounded preview plan |
| POST | `/api/cost-proof/preview/verify` | `job:create` | Verify preview timing and operator-observed teardown states |
| POST | `/api/cost-proof/case-study` | `job:create` | Publish a case study from a real reconciliation plus assumptions |
| GET | `/api/cost-proof/case-studies` | `resources:read` | List tenant case studies |
| POST | `/api/cost-proof/export` | `resources:read` | Export and hash all tenant cost-proof records |
| POST | `/api/cost-proof/retention` | `job:create` | Apply explicit age-based retention to tenant cost-proof records |
| GET | `/api/identity/providers` | `resources:read` | Redacted view of operator-configured identity providers |
| POST | `/api/identity/verify` | `resources:read` | Verify a federated token and return the mapped identity |
| POST | `/api/identity/scim/provision` | `tenant:read` | Provision an operator-supplied SCIM-like user record |
| GET | `/api/identity/users` | `resources:read` | List provisioned users for the authenticated tenant |
| GET | `/api/postgres/migration-plan` | `resources:read` | Offline migration plan, checksum and static verification result |
| POST | `/api/postgres/migration/verify` | `resources:read` | Statically verify tenant columns, RLS and policies |
| GET | `/api/persistence/status` | `resources:read` | Report configured optional persistence paths (no secret values) |
| GET | `/api/tenants` | `tenant:read` | List tenant lifecycle records |
| POST | `/api/tenants` | `tenant:read` | Create a tenant lifecycle record |
| POST | `/api/tenants/{name}/state` | `tenant:read` | Enable or disable a tenant (disabled tenants are rejected at authentication) |
| GET | `/api/tenants/{name}/export` | `tenant:read` | Build and archive a deterministic tenant export |
| DELETE | `/api/tenants/{name}` | `tenant:read` | Delete a tenant with `confirm=true` after archiving an export |
| GET | `/api/rbac/policies` | `resources:read` | Centralized view/share/bundle decision policy catalog |
| POST | `/api/rbac/decisions` | `resources:read` | Evaluate a deterministic allow/deny decision for the current principal |

### Credentialed guarded apply flow (Phase 13 core preview)

Real provider writes are possible only under **every** gate: an existing apply approval token (HMAC with the deployment-local `PEACLOUD_APPROVAL_SECRET`), `confirm=true`, the risk/role gate, `PEACLOUD_ALLOW_APPLY=true`, `PEACLOUD_ALLOW_PROVIDER_APPLY=true` and a non-empty `PEACLOUD_PROVIDER_APPLY_SOURCES` allowlist (JSON list of provider kinds or `*`; unset or empty denies all). `dry-run` remains the default adapter; `provider-stub` refuses writes; `local-log` stays in-memory only.

1. **Read capabilities:** `GET /api/provider-apply/capabilities` returns the capability matrix plus gate flags. AWS supports `tag_resource`, `start` and `stop`; Azure and GCP support `start`/`stop`; Kubernetes has no writes; resize and delete are unsupported everywhere.
2. **Read-only credential plan:** `GET /api/provider-apply/credential-plan` expands safe source metadata plus Phase 11 discovery sources, checks adapter availability locally via `build_provider` only, imports no SDK, makes no network call and isolates per-source errors. It is not credential discovery and grants no access.
3. **Register adapters explicitly:** `POST /api/provider-apply/adapters/register` registers `provider-aws`, `provider-azure`, `provider-gcp` and `provider-kubernetes` in the existing `app.apply.adapter_registry`; no adapter is registered implicitly.
4. **Create a plan and issue approval:** use the existing apply API — `POST /api/apply/plans` with a `context.idempotency_key`, then `POST /api/apply/approvals` to issue the HMAC token. `POST /api/apply/plans/{plan_id}/approve` requires that token and `confirm=true` (plus `admin` for high/critical steps).
5. **Execute:** `POST /api/apply/plans/{plan_id}/execute` with `{"adapter": "provider-aws|provider-azure|provider-gcp|provider-kubernetes"}` and both `PEACLOUD_ALLOW_APPLY=true` and `PEACLOUD_ALLOW_PROVIDER_APPLY=true`, with the source in `PEACLOUD_PROVIDER_APPLY_SOURCES`. Any missing gate refuses the write.
6. **Inspect and audit:** `GET /api/provider-apply/records` returns redacted local records; `POST /api/provider-apply/records/clear` clears records and in-process idempotency entries. Every apply is also captured in the existing hash-chained audit trail (`GET /api/audit/chain`). Idempotency is keyed by `context['idempotency_key']` in-process only — not HA-safe, no cloud-side dedupe, and real APIs may still have side effects. Rollback is best-effort inverse actions (`start` ↔ `stop`) with prior tags supplied by the caller for tag rollback.

Credentials are ambient only (SDK env/shared config/workload identity/managed identity/kubeconfig): PeaCloud never reads, stores, exports or invents them, and secrets stay out of `PEACLOUD_INVENTORY_SOURCES`, plan payloads, logs and exports (redaction strips token/secret/password/key/credential keys). Revoke credentials in provider IAM; removing a source from the allowlist stops further actions. Instantaneous IAM revocation detection is not claimed. No autonomous operations.

CLI equivalents: `provider-capabilities`, `provider-plan`, `provider-adapters-register`, `provider-records` and `provider-records-clear`, followed by the existing `apply-plan --context '{"idempotency_key":"..."}'`, `apply-approve`, `apply-confirm` and `apply-execute --adapter provider-aws` (or `provider-azure`/`provider-gcp`/`provider-kubernetes`). Python SDK methods: `provider_capabilities`, `provider_credential_plan`, `register_provider_adapters`, `provider_apply_records` and `clear_provider_apply_records`; TypeScript SDK methods and a guarded-apply panel on the Apply page mirror the surfaces.

### Cost proof flow (Phase 14 core preview)

Offline, tenant-scoped and based only on operator input: no FOCUS export, savings figure or provider-console proof is bundled. Costs come from the supplied rows; no costs or savings are invented.

1. **Supply real FOCUS rows with a period → reconcile.** `POST /api/cost-proof/reconcile` (`resources:read`) takes `{"rows": [...], "source": {"name": "...", "period_start": "YYYY-MM-DD", "period_end": "YYYY-MM-DD", "currency": "USD"}, "cost_basis": "billed", "threshold_pct": THRESHOLD, "expected": {...}}`. `source.period_start` and `source.period_end` are required ISO dates; monthly expected values are linearly prorated over the export period on a documented 30-day basis. Mixed currencies are rejected and a declared `source.currency` must match the detected currency. `expected` is optional: omitting it uses the local rightsizing rate card (illustrative, **not** a cloud price list), while supplying it labels the values `operator-supplied`. `cost_basis` is `billed` (default) or `effective`. The response includes `source.content_sha256`, `period`, `expected.source`, `groups`, `totals`, `gate` and `evidence`. The gate fails when total variance is above `threshold_pct` **or** export resources have no expected value (`gate.reasons`, `gate.unmatched_resources`).
2. **Inspect the gate, hash and report.** `GET /api/cost-proof/reconciliations` (`resources:read`) lists tenant reports. Each report has a SHA-256 `content_hash`; with `PEACLOUD_APPROVAL_SECRET` configured it also has a deployment-local HMAC `attestation` (integrity hint, **not** a signed software release). Reports are process-local by default; Phase 15 adds optional `PEACLOUD_COST_PROOF_FILE` persistence, `POST /api/cost-proof/export` and explicit age-based `POST /api/cost-proof/retention`. No background cleanup runs.
3. **Publish a case study with assumptions.** `POST /api/cost-proof/case-study` (`job:create`) takes `{"reconciliation_id": "...", "assumptions": ["..."], "verified_savings_usd": null}`. It requires an existing real reconciliation report and at least one assumption. Savings are `unclaimed` unless an operator supplies a separately verified figure; `GET /api/cost-proof/case-studies` lists tenant studies. See [`../product/COST_CASE_STUDY.md`](../product/COST_CASE_STUDY.md).
4. **Optional rightsizing acceptance plan.** `POST /api/cost-proof/rightsizing/accept` (`job:create`) takes `{"recommendation_id": "...", "idempotency_key": "..."}` for an AWS recommendation. It creates a change plan carrying the `peacloud:rightsizing=accepted` tag; it never approves or executes, and never stops, resizes or deletes. Resize/delete remain unsupported by the Phase 13 capability matrix. Approval and guarded apply, if wanted, are separate existing apply-API steps.
5. **Preview plan → verify.** `POST /api/cost-proof/preview/plan` (`job:create`) takes `{"name": "...", "resources": [...], "idempotency_key": "...", "max_monthly_usd": CAP, "ttl_seconds": SECONDS}` (positive budget, `ttl_seconds <= 600`). Each resource needs a Phase 13-supported action/provider and tags `peacloud:preview=true` and `peacloud:owner=<name>`. `POST /api/cost-proof/preview/verify` (`job:create`) takes `{"proof_id": "...", "observed_states": {"resource-id": "state"}}` for every planned resource. Teardown means `stopped`/`terminated`/`deleted`/`absent`, **not** proven destruction; `delivered_in_time` is elapsed wall-clock time from plan creation to verification, not measured provider delivery time. No real environment is provisioned or destroyed.
6. **Audit and evidence.** Every cost-proof action enters the existing hash-chained audit trail (`GET /api/audit/chain`) and `GET /api/evidence/pack` includes a `cost_proof` section with reconciliations, previews and case studies. HMAC attestation is deployment-local, not a certification or signed release; packs contain no secrets.

CLI equivalents: `cost-reconcile --file <real-export> --format csv|json|auto --source-name NAME --period-start YYYY-MM-DD --period-end YYYY-MM-DD --cost-basis billed|effective --max-variance THRESHOLD`, `cost-reconciliations`, `rightsizing-accept RECOMMENDATION_ID --idempotency-key KEY`, `preview-plan NAME --resources JSON --idempotency-key KEY --max-monthly-usd CAP --ttl SECONDS`, `preview-verify PROOF_ID --states JSON`, `case-study-publish RECONCILIATION_ID --assumptions JSON [--savings VALUE]` and `case-studies`. `cost-reconcile` exits `0` on a passing gate, `2` on gate failure and `1` on transport/input error. Python SDK methods: `reconcile_focus`, `reconciliations`, `accept_rightsizing`, `plan_preview`, `verify_preview`, `publish_case_study` and `case_studies`; TypeScript SDK methods `reconcileFocus`, `costReconciliations`, `acceptRightsizing`, `planPreview`, `verifyPreview`, `publishCaseStudy` and `costCaseStudies`, plus Cost-page panels, mirror them. CI examples under `examples/ci-cost-gate/` are examples only, contain no cost figures and require a real FOCUS export supplied by the runner.

### Enterprise identity and persistence flow (Phase 15 core preview)

This phase maps identity claims into the existing RBAC model; it does not contact an IdP, parse raw SAML XML, provision through a live SCIM endpoint or claim hosted BYOC.

1. **Configure providers.** `PEACLOUD_IDENTITY_PROVIDERS` is a JSON list. `oidc`/`saml` providers verify a signed JWT supplied by your IdP/gateway; `scim` providers normalize operator-supplied User resources. Keys and secrets come from your secret manager, never from a bundled fixture. `GET /api/identity/providers` is redacted (`has_secret`/`has_public_key`, never values).
2. **Map groups and tenants explicitly.** `group_role_map` maps named groups to `viewer`/`operator`/`auditor`/`admin` (highest mapped role wins), `tenant_map` maps external tenant values to local tenants, and `default_role` is used only when no group matches. A token carries `idp`, `sub`, `exp` and the configured tenant/group claims. `POST /api/identity/verify` returns the mapped result; the same mapping is applied transparently by the auth dependency when `PEACLOUD_DEV_MODE=false`.
3. **Provision records.** `POST /api/identity/scim/provision` (`tenant:read`) accepts an operator-supplied SCIM-like User, redacts secret-like fields before storage and writes only to the mapped tenant. `GET /api/identity/users` is tenant-scoped; unknown tenants see an empty list. Dev headers remain opt-in via `PEACLOUD_DEV_MODE`.
4. **Persist explicitly.** All Phase 15 stores are process-local unless `PEACLOUD_IDENTITY_FILE`, `PEACLOUD_TENANT_FILE` or `PEACLOUD_COST_PROOF_FILE` is set. Writes are atomic JSON documents keyed by tenant; `GET /api/persistence/status` reports paths without exposing values. Cost-proof export and retention are explicit, audited actions.
5. **Lifecycle and RBAC.** Tenant disable is rejected at authentication (`403`); delete requires `confirm=true`, archives a deterministic export first, clears local identity/cost-proof state and retains the append-only audit chain. Tenant lifecycle/provisioning endpoints require `tenant:read` (admin). `GET /api/rbac/policies` and `POST /api/rbac/decisions` expose the same permission rules used for saved views, shares and bundle gates; they are decision scaffolding, not a bypass of route-level dependencies.
6. **Offline database scaffold.** `GET /api/postgres/migration-plan` and `POST /api/postgres/migration/verify` inspect `migrations/001_init.sql` statically. PeaCloud never connects to Postgres or applies the migration. `python scripts/migrate_postgres.py --plan|--sql|--verify` performs the same offline checks; an operator-supplied `--apply` requires `--dsn`, `--confirm-copy` and a local `psycopg` installation. Test on a copy of live data first; there is no silent production data migration.

CLI equivalents: `identity-providers`, `identity-verify PROVIDER --token-file PATH`, `scim-provision PROVIDER --resource JSON [--tenant NAME]`, `identity-users`, `migration-plan`, `migration-verify`, `persistence-status`, `tenants`, `tenant-create NAME [--metadata JSON]`, `tenant-state NAME --enable|--disable`, `tenant-export NAME`, `tenant-delete NAME --confirm`, `rbac-policies`, `rbac-decision RESOURCE ACTION [--metadata JSON]`, `cost-proof-export` and `cost-proof-retention --days N`. Python SDK methods: `identity_providers`, `identity_verify`, `provision_scim`, `identity_users`, `postgres_migration_plan`, `verify_postgres_migration`, `persistence_status`, `tenants`, `create_tenant`, `set_tenant_state`, `export_tenant`, `delete_tenant`, `rbac_policies`, `rbac_decision`, `export_cost_proof` and `apply_cost_proof_retention`. TypeScript SDK methods and an admin Identity page mirror these surfaces.

### Governed intelligence flow (Phase 16 core preview)

This flow is local and deterministic. PeaCloud reads only operator-allowlisted files, calls no external model and performs no autonomous action.

1. **Configure sources.** `PEACLOUD_INTELLIGENCE_SOURCES` is a JSON list of `{name, tenant, path, kind}` objects. Wildcard tenants are rejected; `GET /api/intelligence/sources` returns descriptors (status, checksum, chunk count) without file contents.
2. **Ask safely.** `POST /api/intelligence/query` (`resources:read`) screens prompt-injection and SQL/command patterns, retrieves only the caller's tenant chunks, redacts secret-like and instruction-like lines and returns cited excerpts with source, chunk and checksum. Unmatched questions use the deterministic `POST /api/ask` engine. Token and USD estimates are local guardrails; no paid model is called.
3. **Propose without executing.** Issue an MCP approval with `POST /api/mcp/approvals` for `intelligence_propose` and the exact arguments, then call `POST /api/intelligence/propose` (`job:create`). The result is a Phase 6 apply plan with a fingerprint, `status=planned` and `executed=false`; the normal approve, `confirm=true`, risk/role and Phase 13 adapter gates still apply.
4. **Audit every call.** `/api/mcp/call`, `/api/intelligence/query`, `/api/intelligence/propose` and approval issuance append hash-chained events with tool name, argument hash, read-only flag and expiry metadata. Raw prompts, arguments and tokens are never written.
5. **Gate releases offline.** `POST /api/intelligence/eval/run` (`audit:read`) runs deterministic cases for fallback, SQL/injection blocking, redaction, tenant filtering, citation shape, budgets, proposal allowlisting, plan-only contract and no-remote-model. `GET /api/intelligence/eval` reads the last result; `PEACLOUD_INTELLIGENCE_FILE` optionally persists it.

CLI equivalents: `intelligence-status`, `intelligence-sources`, `intelligence-tools`, `intelligence-query QUESTION... [--sources JSON]`, `intelligence-proposal-approval NAME --steps JSON [--context JSON] [--question-hash TEXT]`, `intelligence-propose NAME --steps JSON [--context JSON] [--question-hash TEXT] [--approval-token TOKEN]`, `intelligence-eval` and `intelligence-eval-run`. `intelligence-eval-run` exits `0` on a passing gate and `2` when any case fails. Python SDK methods: `intelligence_status`, `intelligence_sources`, `intelligence_tools`, `intelligence_query`, `intelligence_proposal`, `issue_intelligence_approval`, `intelligence_eval` and `run_intelligence_eval`; TypeScript SDK methods and an Agent-page panel mirror them.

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

### Query API

`POST /api/query` takes a JSON body `{"sql": "...", "limit": 200}`. Only a single `SELECT` or `WITH … SELECT` is accepted; writes, comments and multiple statements are rejected with HTTP 400. Each call builds a throwaway in-memory table containing only the caller's tenant, so queries cannot observe other tenants. Helpers `tag(id, key)` and `extra(id, path)` read normalized tags and metadata.

```bash
curl -X POST -H 'X-Role: operator' -H 'X-Tenant: demo' \
  -H 'Content-Type: application/json' \
  -d '{"sql":"SELECT provider, count(*) AS n FROM resources GROUP BY provider"}' \
  http://localhost:8000/api/query
```

### Cost API

`GET /api/costs/summary` reads the configured FOCUS file (`PEACLOUD_COST_FILE`) or generates deterministic demo rows from the inventory. `POST /api/costs/estimate` accepts a JSON body such as:

```json
{
  "plan": {"projects": [{"name": "prod", "breakdown": {"resources": []}}]},
  "resources": [{"id": "vm-1", "type": "Virtual machine"}],
  "kind": "diagnostic",
  "metadata": {}
}
```

Only estimates are returned; nothing is applied. Enqueue responses include `cost_preview` and `cost_approval`. If approval is required, JSON metadata must include `"cost_approved": true` or the API returns HTTP 428.

### Audit export

`GET /api/audit/export?format=json|csv` returns only entries for the caller's tenant; an unknown `format` returns HTTP 400. JSON is the default. CSV is returned as `text/csv` with columns `timestamp,user,action,resource,tenant,details,ip` (nested `details` are JSON-encoded). The store is still in-memory and not durable.

### Catalog and workflows

`GET /api/catalog/templates` lists `preview-env`, `sandbox` and `cost-review`. `POST /api/catalog/request` takes `{"template_name":"preview-env","inputs":{"service":"api"},"active_environments":2,"create_workflow":true}`. Inputs are coerced and `{input.*}` references rendered recursively, tenant quota (`PEACLOUD_QUOTAS`) is checked, and an allowed request can create a planned workflow (`workflow_id` in the response). Nothing is provisioned.

`POST /api/workflows` takes `{"name":"...","steps":[{"id":"validate","kind":"discovery","depends_on":[],"approval_required":false}],"context":{}}`. Steps are validated for unique ids and known dependencies; execution proceeds in topological levels, stops at approval-gated steps and resumes after `POST /api/workflows/{wid}/approve` with `{"step_id":"validate","approver":"alice"}`. Failed steps trigger reverse-topological compensation using `rollback_kind`/`rollback_payload`. `POST /api/workflows/{wid}/execute` takes `{"dry_run":true,"approved":false}`: dry-run is the default and `approved` is ignored unless the principal's role is `admin`. The default executor dispatches to the offline handler registry; there are no provider writes.

### Integrations and webhooks

`GET /api/integrations` lists adapters. `POST /api/integrations/generate` takes `{"kind":"github_actions","spec":{}}` and returns `{"kind":"github_actions","result":...}`; other kinds are `gitlab_ci`, `terraform`, `opentofu`, `pulumi`, `argocd` and `kubernetes`. CI generators emit plan → approval → queued-apply configuration, IaC commands are allow-listed (`plan`/`show`, validated `pulumi preview`), Argo CD specs disable automated sync and the Kubernetes output is a minimal Deployment. Generation is offline; no apply is performed.

`POST /api/webhooks/{provider}?tenant=demo` requires `PEACLOUD_WEBHOOK_SECRET`. GitHub uses `X-Hub-Signature-256` (HMAC-SHA256 over the raw body); GitLab uses `X-Gitlab-Token`. Verification is constant-time and the shared secret is never logged. Accepted payloads are normalized to a small event summary and audited. A missing secret returns HTTP 503 and a bad signature returns HTTP 401.

### Governed agent surface (Phase 5 core preview)

Deterministic and offline throughout at Phase 5; Phase 16 adds local extractive retrieval but still no external model, network call or provider write.

- **MCP approval flow:** `GET /api/mcp/tools` lists tools (ten read-only; `create_workflow` and `intelligence_propose` are approval-gated and need `job:create`). Issue a token with `POST /api/mcp/approvals` using the exact arguments you will call with; the HMAC token is bound to tool + canonical arguments + tenant + subject + expiry and verified in constant time with `PEACLOUD_APPROVAL_SECRET`. Pass it as `approval_token` to `POST /api/mcp/call`. A missing or invalid token returns HTTP 428 with `detail` plus `requirements`; a tool permission failure returns 403. Custom tools require explicit registration.
- **Ask:** `POST /api/ask` takes `{"question": "..."}` and returns a deterministic answer for one tenant-scoped intent (`inventory_count`, `inventory_idle`, `cost_summary`, `cost_allocation`, `cost_anomalies`, `budget_status`, `rightsizing`, `unknown`). SQL, comments and semicolons are rejected with HTTP 400. `SUGGESTED_QUESTIONS` is available.
- **Unexecuted proposals:** `POST /api/runbooks/propose` and `POST /api/marketplace/install-plan` return plans with `approval_required: true` and `executed: false`; runbook plans carry a deterministic cost preview and rollback metadata. Plugin entrypoints are never imported or executed.
- **Deployment templates:** only `local` is `deployment_ready`; `byoc`, `hosted` and `msp` are roadmap/template-only with explicit gaps.

### Guarded apply and audit chain (Phase 6 core preview)

A tenant-scoped plan/approve/confirm/execute flow; no network or provider SDK calls ship and no real provider mutations are performed.

1. **Plan:** `POST /api/apply/plans` takes `{"name":"...","steps":[{"kind":"tag_resource"}],"context":{}}`. Step kinds are allowlisted with risk levels: `tag_resource` (low), `set_property`/`start`/`stop` (medium), `resize`/`scale` (high), `delete` (critical). The response includes a SHA-256 fingerprint of the exact plan. `GET /api/apply/plans/{plan_id}` and `GET /api/apply/plans` read tenant-scoped plans; `GET /api/apply/adapters` lists adapters.
2. **Approve:** `POST /api/apply/approvals` takes `{"plan_id":"...","ttl_seconds":300}` and returns approval-token metadata. The HMAC token uses `PEACLOUD_APPROVAL_SECRET` and is bound to tool `apply_plan`, the exact plan id + fingerprint, tenant, subject and expiry. `POST /api/apply/plans/{plan_id}/approve` takes `{"approval_token":"...","confirm":true}`; `confirm=true` is mandatory and high/critical steps also require the `admin` role. As in Phase 5, a missing/invalid or mismatched token and a missing `confirm` follow HTTP 428 with `detail` plus `requirements`; permission failures (including a non-admin on high/critical steps) return HTTP 403.
3. **Execute:** `POST /api/apply/plans/{plan_id}/execute` takes `{"adapter":"dry-run"}`. `dry-run` is the default and has no side effects. `local-log` writes in-memory local records only and requires approval, `confirm=true` and `PEACLOUD_ALLOW_APPLY=true` (default `false`); otherwise it is refused. `provider-stub` always refuses and makes no network calls. If a step fails, already-applied steps are rolled back in reverse order; events are emitted through `log_event`.
4. **Audit chain:** `GET /api/audit/chain` returns the tenant's SHA-256 hash chain; `POST /api/audit/chain/verify` checks links and detects tampering; `GET /api/audit/chain/export` returns a JSON export. The chain is optionally persisted to `PEACLOUD_AUDIT_CHAIN_FILE` (atomically written; in-memory when unset) and rejects secret-like fields. Verification is an integrity check, not a compliance certification.

### Snapshots, drift, ownership and views (Phase 7 core preview)

Everything here is explicit, local and read-only. There is no provider polling; drift checks remain manual by default and optional scheduled checks are opt-in only (Phase 10).

1. **Snapshots and diffs:** `POST /api/snapshots` takes `{"name":"..."}` and captures an immutable, normalized and id-sorted copy of the caller's current inventory. `GET /api/snapshots`, `GET /api/snapshots/latest` and `GET /api/snapshots/{snapshot_id}` read tenant snapshots. `POST /api/snapshots/diff` takes `{"from_id":"...","to_id":"..."}`; `GET /api/snapshots/diff-latest` diffs the two most recent snapshots. Diffs list added/removed/changed resources with field-level changes, counts and severity (`high` state; `medium` region/type/provider/tags; otherwise `low`). Snapshots read only the existing inventory; no provider SDK calls are added. `PEACLOUD_SNAPSHOT_FILE` optionally persists snapshots to a JSON file; unset means in-memory only.
2. **Ownership:** `GET /api/ownership` groups resources by owner derived from case-insensitive `owner`, `team`, `cost_center` and `environment` tags; missing values become `unassigned`. Responses include counts by group, providers and environments. `GET /api/ownership/costs` optionally correlates groups with the caller's existing tenant costs. No tag or resource is modified.
3. **Saved views:** `GET /api/views` lists tenant views; `POST /api/views` takes `{"name":"...","filters":{},"description":"..."}` and requires `job:create`. Only `provider`, `type`, `region`, `state`, `owner` and `source` filters are allowlisted; other keys are rejected. `GET /api/views/{name}/run` executes a saved view as a read-only inventory filter (`resources:read`), and `DELETE /api/views/{name}` requires `job:create`. All read paths are tenant-scoped.

CLI equivalents: `snapshot-create`, `snapshots`, `snapshot-latest`, `snapshot ID`, `snapshot-diff --from ID --to ID`, `diff-latest`, `ownership`, `ownership-costs`, `views`, `view-save NAME --filters JSON [--description TEXT]`, `view-run NAME` and `view-delete NAME` (see below). SDK methods: `create_snapshot`, `snapshots`, `latest_snapshot`, `snapshot`, `diff_snapshots`, `diff_latest`, `ownership_map`, `ownership_costs`, `views`, `save_view`, `run_view` and `delete_view`.

### Drift checks and policy bundles (Phase 8 core preview)

Explicit, deterministic and read-only throughout. Checks are invoked by the caller; rules and bundles never write findings, queue jobs, call providers or execute proposed actions. Checks remain manual by default; any scheduling is opt-in (Phase 10) via a manual tick or an explicitly enabled daemon loop. No OPA/Cedar engine is embedded; Phase 12 adds opt-in external service adapters.

1. **Snapshot → drift check flow:** take a point-in-time copy with `POST /api/snapshots` (repeat to create a second point in time), then call `POST /api/drift/check`. The check diffs the tenant's two most recent local snapshots, applies the tenant-scoped rules and returns findings plus severity counts. No finding store or job queue is involved. `GET /api/drift-rules` lists the registry, including built-ins `unexpected-resource-added` (high), `resource-removed` (high), `state-changed` (high), `owner-removed` (medium) and `region-changed` (medium). Rule conditions use `resource_added`, `resource_removed`, `state_changed`, `field_changed` and `tag_removed`, with optional `provider`/`from`/`to` filters. Custom rules load from `PEACLOUD_DRIFT_RULES` (JSON list) or via explicit registration.
2. **Bundle validation and evaluation:** `GET /api/policy-bundles` lists tenant bundles and `GET /api/policy-bundles/{name}` reads one spec. `POST /api/policy-bundles` takes a declarative JSON spec (`name`, `version`, `description`, `author`, conditions and community trust metadata); validation enforces allowlisted fields (`name`, `provider`, `type`, `region`, `state`, `source`, `tags.owner`, `tags.team`, `tags.cost_center`, `tags.environment`) and operators (`eq`, `ne`, `in`, `not_in`, `contains`, `exists`) and computes a SHA-256 checksum. Built-ins are `baseline-v1` and `cost-hygiene-v1`. `POST /api/policy-bundles/{name}/evaluate` evaluates the bundle entirely against the caller's tenant inventory and returns read-only findings; `GET /api/policy-bundles/{name}/export` emits `format: peacloud-policy-bundle-v1`; `DELETE /api/policy-bundles/{name}` removes a tenant bundle (`job:create`). No global policy rule registration, embedded OPA/Cedar execution or finding-store writes (Phase 12 external engines are opt-in API calls).

CLI equivalents: `drift-rules`, `drift-check`, `policy-bundles`, `policy-bundle NAME`, `bundle-evaluate NAME`, `bundle-export NAME`, `bundle-register [--spec JSON]` and `bundle-delete NAME`. SDK methods: `drift_rules`, `run_drift_check`, `policy_bundles`, `register_policy_bundle`, `policy_bundle`, `evaluate_policy_bundle`, `export_policy_bundle` and `delete_policy_bundle`.

### Bundle attestation and evidence packs (Phase 9 core preview)

Deployment-local and offline throughout: HMAC uses the existing `PEACLOUD_APPROVAL_SECRET` shared secret and is not a software-release signature, a public-key/third-party signature or a certification. No network calls, provider writes or external policy engines are involved.

1. **Token issue → apply → verify:** `POST /api/policy-bundles/{name}/attest` (`job:create`) issues a stateless HMAC token bound to `content_hash(name)` — SHA-256 over the canonical bundle `name`, `version`, `checksum` and `rules` — plus issuer (`local-admin` by default), issue/expiry and tier `attested` (TTL 3600 seconds by default). Any change to the bundle invalidates the token. `POST /api/policy-bundles/{name}/apply-attestation` (`job:create`) takes `{"token": "..."}`, verifies it and records the attestation, upgrading `bundle.trust` to `attested`; invalid tokens are rejected. It wraps the in-process `apply_attestation(name, token)` helper. `POST /api/policy-bundles/{name}/verify-attestation` (`resources:read`) takes `{"token": "..."}` and returns `valid`, `tier` and `reason`; malformed input returns a reason instead of raising. `attested_bundles()` lists attested names and `require_attested(name)` enforces attestation only when `PEACLOUD_REQUIRE_ATTESTED_BUNDLES` is truthy (default off). Attestation is advisory by default. Rotating the shared secret invalidates earlier tokens.
2. **Evidence pack:** `GET /api/evidence/pack` (`resources:read`, optional `include`) assembles a point-in-time `peacloud-evidence-pack-v1` JSON pack for the caller's tenant from existing local state: `audit_chain`, `policy_bundles`, `drift_rules`, `snapshots`, `drift_check` and `ownership`. `generated_at` is recorded but excluded from the pack's SHA-256 `content_hash`, so identical state hashes identically. With the approval secret configured, `attestation.tier` is `attested` and carries an HMAC over format + tenant + content hash; otherwise it is `unattested` with no signature. Packs contain no secrets or environment values.
3. **Pack verification:** `POST /api/evidence/verify` (`resources:read`) takes the pack object as its body, checks the format, recomputes the content hash and verifies the signature, and returns checks/reason without raising on malformed input. Verification is read-only and does not fetch live state: it cannot detect drift after the pack was assembled and is not continuous monitoring.

CLI equivalents: `bundle-attest NAME`, `bundle-apply-attestation NAME TOKEN` (TOKEN is a JSON object), `bundle-verify-attestation NAME TOKEN`, `evidence-pack` and `evidence-verify [--pack JSON]`. SDK methods: `attest_policy_bundle`, `apply_policy_bundle_attestation`, `verify_policy_bundle_attestation`, `evidence_pack` and `verify_evidence_pack`.

### Scheduling and alerts (Phase 10 core preview)

Opt-in automation of existing read-only checks — not continuous compliance monitoring or automatic drift detection in the default product. Nothing runs on a timer by default: `app/scheduler.py` starts no thread at import, and the daemon loop starts only when `PEACLOUD_SCHEDULER_ENABLED` is truthy and `start()` is invoked (`POST /api/scheduler/start` or `pea scheduler-start`).

1. **Create → tick/start → inspect:** `POST /api/schedules` (`job:create`) registers a tenant-scoped `drift_check`, `inventory_refresh` or `cost_scan` schedule with an interval, severity threshold, sinks and description. `POST /api/schedules/{schedule_id}/enable` takes `{"enabled": true|false}`. `POST /api/scheduler/tick` (`job:create`) processes due schedules on demand; `POST /api/scheduler/start` / `POST /api/scheduler/stop` control the explicitly enabled daemon loop, and `GET /api/scheduler/status` reports state. `GET /api/schedules/{schedule_id}/runs` returns recorded runs; replay reads records only and never re-executes a check.
2. **Execution model:** runners reuse the existing read-only functions; a per-tenant/schedule single-flight prevents overlapping runs in the process and failures apply backoff. There are no provider writes, no external policy engine and no autonomous remediation. `PEACLOUD_SCHEDULE_FILE` optionally persists schedules and runs as JSON (in-memory when unset); multi-worker HA-safe scheduling is not implemented.
3. **Alert delivery:** sinks are `log`, `file` (JSONL at `PEACLOUD_ALERT_FILE`) and `webhook` (HMAC-SHA256-signed payloads to URLs allowlisted in `PEACLOUD_ALERT_WEBHOOKS` using `PEACLOUD_APPROVAL_SECRET`; no URL means delivery refuses). Findings pass a per-schedule severity threshold and SHA-256 dedupe with a `PEACLOUD_ALERT_SUPPRESSION_SECONDS` (default 300) window. Secret fields are stripped, `GET /api/alerts` (`job:read`) returns recent tenant alerts and the in-memory buffer is capped at 500. Webhook HMAC is deployment-local, not a public-key signature or a signed release.

CLI equivalents: `schedules`, `schedule-create KIND --interval SECONDS [--sinks ...] [--threshold LEVEL] [--description TEXT]`, `schedule ID`, `schedule-delete ID`, `schedule-enable ID`, `schedule-disable ID`, `scheduler-status`, `scheduler-tick`, `scheduler-start`, `scheduler-stop` and `alerts`. SDK methods: `schedules`, `create_schedule`, `schedule`, `delete_schedule`, `set_schedule_enabled`, `schedule_runs`, `scheduler_status`, `scheduler_tick`, `scheduler_start`, `scheduler_stop` and `alerts`; a TypeScript SDK and a GUI Schedule page mirror these surfaces.

### Resource context and view sharing (Phase 11 core preview)

Read-only with respect to providers, tenant-scoped and explicit throughout: no provider writes, no network calls from these modules and no automatic refresh.

1. **Graph → neighbors/paths/cycles:** `GET /api/relationships` derives a stateless graph on demand from the caller's current inventory `tags`/`extra` and Kubernetes owner references using `depends_on`, `parent` and owner-ref markers; it detects cycles and is never persisted. `GET /api/relationships/neighbors/{resource_id}` returns one node's neighbors. `GET /api/relationships/paths?source=ID&target=ID&max_depth=N` returns bounded paths (`max_depth` is optional); `GET /api/relationships/cycles` returns detected cycles. Inference is heuristic: these are navigation hints, not authoritative topology, and no derived relationship triggers an action.
2. **Source config → plan:** `GET /api/discovery/sources` lists tenant definitions from the explicit `PEACLOUD_DISCOVERY_SOURCES` registry and API-created entries. `POST /api/discovery/sources` takes `{name, kind, ...fields}` (`account`, `subscription`, `project` or `context` as appropriate), validates and stores the definition; `DELETE /api/discovery/sources/{name}` removes it. `POST /api/discovery/plan` returns a read-only description of which AWS organization roles/accounts, Azure subscriptions, GCP projects and Kubernetes contexts would be queried and whether an installed lazy-loaded read adapter supports each. It makes no provider call, invents no credential, grants no access and starts no refresh; any later refresh reuses the existing read-only inventory refresh.
3. **View claim/share/access:** saved views carry `owner`, `visibility` (`private`/`tenant`/`shared`) and a role-gated `shared_with` list. `POST /api/views/{name}/claim` assigns ownership to the caller; `POST /api/views/{name}/share` takes `{visibility, shared_with, owner?}`. `GET /api/views/{name}/access` reports the caller's effective access. Reads require `resources:read` and are limited to the owner, tenant-visible views or explicitly shared roles; share and claim mutations require `job:create`. Tenant isolation applies throughout; this is not a public link or a hosted collaboration service.

CLI equivalents: `relationships`, `rel-neighbors ID`, `rel-paths SOURCE TARGET [--max-depth N]`, `rel-cycles`, `discovery-sources`, `discovery-source-create NAME KIND --account/--subscription/--project/--context`, `discovery-source-delete NAME`, `discovery-plan`, `view-access NAME`, `view-share NAME --visibility LEVEL --roles a,b` and `view-claim NAME`. SDK methods: `relationship_graph`, `relationship_neighbors`, `relationship_paths`, `relationship_cycles`, `discovery_sources`, `create_discovery_source`, `delete_discovery_source`, `discovery_plan`, `view_access`, `share_view` and `claim_view`; a Context page and TypeScript SDK mirror these surfaces.

### Signed bundles and external policy engines (Phase 12 core preview)

Opt-in and read-only throughout: no provider writes, no automatic monitoring. Ed25519 signatures cover **policy bundles only**, using locally managed keys and the existing `attestation.content_hash`; they are not signed software releases, certificates/CAs, third-party endorsements, SOC2 evidence or production readiness. `cryptography` is an optional dependency (`requirements-trust.txt`, lazy import): core PeaCloud, including HMAC attestation, works without it, and signing/verification then fails with a clear error.

1. **Register key → sign → offline verify → apply → status:** `POST /api/trust/keys` (`job:create`) registers a public key from `{kid, public_key_pem, status?, checksum?}`; only public keys are stored/published (by kid/fingerprint), and a generated private key is returned to the caller only. `GET /api/trust/keys` lists keys. Rotate by registering the new key first, then `POST /api/trust/keys/{kid}/revoke`; revocation invalidates verification. `POST /api/trust/bundles/{name}/sign` takes `{kid, private_key_pem}` and signs the bundle's content hash. `POST /api/trust/bundles/{name}/verify` takes `{"token": "..."}` and returns structured checks (validity, tier, reason) with no network or state change. `POST /api/trust/bundles/{name}/apply` takes the same token, rejects failed verification and records `signed` trust; `GET /api/trust/bundles/{name}/status` reports the effective tier. Tiers are `community` (default), `attested` (deployment-local HMAC) and `signed` (Ed25519), with stale signatures downgrading to `community`; a failed signature blocks applying it and blocks evaluation when `PEACLOUD_REQUIRE_BUNDLE_TIER` raises the gate above `community`.
2. **Offline authority plan:** `POST /api/trust/authority/fetch-plan` uses optional `PEACLOUD_TRUST_AUTHORITY_URL` (https or localhost http) to build a fetch plan with pinned checksums. It fetches nothing, verifies no identity and does not act as a trust authority service.
3. **Register engine → explicit enable → explicit evaluate:** `GET`/`POST /api/policy-engines` list/register `opa`, `cedar` or `custodian` services; `enabled` must be explicit (`false` by default) and no engine binary is bundled. `DELETE /api/policy-engines/{name}` removes a definition. `POST /api/policy-engines/{name}/evaluate` is the only path that contacts the configured endpoint: compatibility means calling an external service's API, URLs allow https any host and http only localhost/127.0.0.1, responses are size-bounded and findings are normalized deterministically. Registration and planning are read-only; no automatic policy monitoring or provider write occurs.

CLI equivalents: `trust-keys`, `trust-key-add KID PEM [--status] [--checksum]`, `trust-key-revoke KID`, `bundle-sign NAME KID PEM`, `bundle-verify-signature NAME TOKEN`, `bundle-apply-signature NAME TOKEN`, `bundle-trust NAME`, `authority-plan`, `engines`, `engine-add NAME KIND ENDPOINT [--enabled]`, `engine-delete NAME` and `engine-evaluate NAME` (TOKEN is a JSON signature object; PEM values are caller-managed). SDK methods: `trust_keys`, `register_trust_key`, `revoke_trust_key`, `sign_bundle`, `verify_bundle_signature`, `apply_bundle_signature`, `bundle_trust_status`, `trust_authority_plan`, `policy_engines`, `register_policy_engine`, `delete_policy_engine` and `evaluate_with_engine`; TypeScript SDK methods, Evidence-page trust/key controls and a Policy-page engine panel mirror these surfaces.

## CLI equivalent

Everything above is available through the `pea` CLI (Phases 1–14); the SDK mirrors these as `provider_capabilities`, `provider_credential_plan`, `register_provider_adapters`, `provider_apply_records`, `clear_provider_apply_records`, `mcp_tools`, `issue_mcp_approval`, `call_mcp_tool`, `ask`, `runbooks`, `propose_remediation`, `marketplace`, `install_plan`, `deployment_modes`, `deployment_mode`, `sbom`, `create_apply_plan`, `issue_apply_approval`, `approve_apply_plan`, `execute_apply_plan`, `apply_plan`, `apply_plans`, `apply_adapters`, `audit_chain`, `verify_audit_chain`, `export_audit_chain`, `create_snapshot`, `snapshots`, `latest_snapshot`, `snapshot`, `diff_snapshots`, `diff_latest`, `ownership_map`, `ownership_costs`, `views`, `save_view`, `run_view`, `delete_view`, `drift_rules`, `run_drift_check`, `policy_bundles`, `register_policy_bundle`, `policy_bundle`, `evaluate_policy_bundle`, `export_policy_bundle`, `delete_policy_bundle`, `attest_policy_bundle`, `apply_policy_bundle_attestation`, `verify_policy_bundle_attestation`, `evidence_pack`, `verify_evidence_pack`, `schedules`, `create_schedule`, `schedule`, `delete_schedule`, `set_schedule_enabled`, `schedule_runs`, `scheduler_status`, `scheduler_tick`, `scheduler_start`, `scheduler_stop`, `alerts`, `relationship_graph`, `relationship_neighbors`, `relationship_paths`, `relationship_cycles`, `discovery_sources`, `create_discovery_source`, `delete_discovery_source`, `discovery_plan`, `view_access`, `share_view`, `claim_view`, `trust_keys`, `register_trust_key`, `revoke_trust_key`, `sign_bundle`, `verify_bundle_signature`, `apply_bundle_signature`, `bundle_trust_status`, `trust_authority_plan`, `policy_engines`, `register_policy_engine`, `delete_policy_engine` and `evaluate_with_engine`:

```bash
python -m pea --role operator --tenant demo jobs
python -m pea --role operator --tenant demo enqueue hash --metadata '{"text":"hello"}' --priority high
python -m pea --role operator --tenant demo status
python -m pea --role operator --tenant demo handlers
python -m pea --role operator --tenant demo refresh
python -m pea --role operator --tenant demo findings
python -m pea --role operator --tenant demo query "SELECT provider, count(*) FROM resources GROUP BY provider"
python -m pea --role operator --tenant demo cost
python -m pea --role operator --tenant demo budgets
python -m pea --role operator --tenant demo rightsizing
python -m pea --role operator --tenant demo estimate --plan infracost.json
python -m pea --role operator --tenant demo templates
python -m pea --role operator --tenant demo request-env --template preview-env --input service=api --active 2 --create
python -m pea --role operator --tenant demo workflows
python -m pea --role operator --tenant demo workflow WF_ID
python -m pea --role operator --tenant demo workflow-status WF_ID
python -m pea --role operator --tenant demo approve WF_ID validate --approver alice
python -m pea --role operator --tenant demo execute-workflow WF_ID
python -m pea --role admin --tenant demo execute-workflow WF_ID --apply --live
python -m pea --role operator --tenant demo integrations
python -m pea --role operator --tenant demo generate-integration github_actions --spec '{"name":"plan"}'
python -m pea --role auditor --tenant demo audit-export --format csv
python -m pea --role operator --tenant demo mcp-tools
python -m pea --role operator --tenant demo mcp-approve create_workflow --arguments '{"name":"review","steps":[{"id":"validate","kind":"discovery","depends_on":[]}]}' --ttl 300
python -m pea --role operator --tenant demo mcp-call create_workflow --arguments '{"name":"review","steps":[{"id":"validate","kind":"discovery","depends_on":[]}]}' --token TOKEN
python -m pea --role operator --tenant demo ask "how many idle resources are there?"
python -m pea --role operator --tenant demo runbooks
python -m pea --role operator --tenant demo propose --evidence '{"finding":"idle"}'
python -m pea --role operator --tenant demo marketplace
python -m pea --role operator --tenant demo install-plan demo-header-plugin
python -m pea --role operator --tenant demo modes
python -m pea --role operator --tenant demo mode local
python -m pea --role operator --tenant demo sbom
python -m pea --role operator --tenant demo apply-plan tag-idle --steps '[{"kind":"tag_resource"}]' --context '{"reason":"cleanup"}'
python -m pea --role operator --tenant demo apply-approve PLAN_ID --ttl 300
python -m pea --role operator --tenant demo apply-confirm PLAN_ID --token TOKEN
python -m pea --role operator --tenant demo apply-execute PLAN_ID --adapter dry-run
python -m pea --role operator --tenant demo apply-status PLAN_ID
python -m pea --role operator --tenant demo apply-plans
python -m pea --role operator --tenant demo apply-adapters
python -m pea --role auditor --tenant demo audit-chain
python -m pea --role auditor --tenant demo audit-chain-verify
python -m pea --role operator --tenant demo snapshot-create --name baseline
python -m pea --role operator --tenant demo snapshots
python -m pea --role operator --tenant demo snapshot-latest
python -m pea --role operator --tenant demo snapshot SNAPSHOT_ID
python -m pea --role operator --tenant demo snapshot-diff --from FROM_ID --to TO_ID
python -m pea --role operator --tenant demo diff-latest
python -m pea --role operator --tenant demo ownership
python -m pea --role operator --tenant demo ownership-costs
python -m pea --role operator --tenant demo views
python -m pea --role operator --tenant demo view-save prod-ownership --filters '{"provider":"aws","state":"running"}' --description "Running AWS resources"
python -m pea --role operator --tenant demo view-run prod-ownership
python -m pea --role operator --tenant demo view-delete prod-ownership
python -m pea --role operator --tenant demo drift-rules
python -m pea --role operator --tenant demo drift-check
python -m pea --role operator --tenant demo policy-bundles
python -m pea --role operator --tenant demo policy-bundle baseline-v1
python -m pea --role operator --tenant demo bundle-evaluate baseline-v1
python -m pea --role operator --tenant demo bundle-export baseline-v1
python -m pea --role operator --tenant demo bundle-register --spec "$(cat bundle.json)"
python -m pea --role operator --tenant demo bundle-delete my-bundle
python -m pea --role operator --tenant demo bundle-attest baseline-v1
python -m pea --role operator --tenant demo bundle-apply-attestation baseline-v1 '{"token":"TOKEN"}'
python -m pea --role operator --tenant demo bundle-verify-attestation baseline-v1 TOKEN
python -m pea --role auditor --tenant demo evidence-pack
python -m pea --role auditor --tenant demo evidence-verify --pack "$(cat evidence-pack.json)"
python -m pea --role operator --tenant demo schedules
python -m pea --role operator --tenant demo schedule-create drift_check --interval 3600 --sinks log file --threshold high --description "hourly drift"
python -m pea --role operator --tenant demo schedule SCHEDULE_ID
python -m pea --role operator --tenant demo schedule-enable SCHEDULE_ID
python -m pea --role operator --tenant demo schedule-disable SCHEDULE_ID
python -m pea --role operator --tenant demo scheduler-status
python -m pea --role operator --tenant demo scheduler-tick
python -m pea --role operator --tenant demo scheduler-start
python -m pea --role operator --tenant demo scheduler-stop
python -m pea --role operator --tenant demo alerts
python -m pea --role operator --tenant demo schedule-delete SCHEDULE_ID
python -m pea --role operator --tenant demo relationships
python -m pea --role operator --tenant demo rel-neighbors RESOURCE_ID
python -m pea --role operator --tenant demo rel-paths SOURCE_ID TARGET_ID --max-depth 8
python -m pea --role operator --tenant demo rel-cycles
python -m pea --role operator --tenant demo discovery-sources
python -m pea --role operator --tenant demo discovery-source-create NAME KIND --account ACCOUNT_ID
python -m pea --role operator --tenant demo discovery-source-create NAME KIND --subscription SUBSCRIPTION_ID
python -m pea --role operator --tenant demo discovery-source-create NAME KIND --project PROJECT_ID
python -m pea --role operator --tenant demo discovery-source-create NAME KIND --context CONTEXT_NAME
python -m pea --role operator --tenant demo discovery-source-delete NAME
python -m pea --role operator --tenant demo discovery-plan
python -m pea --role operator --tenant demo view-access NAME
python -m pea --role operator --tenant demo view-share NAME --visibility shared --roles operator,auditor
python -m pea --role operator --tenant demo view-claim NAME
python -m pea --role operator --tenant demo trust-keys
python -m pea --role admin --tenant demo trust-key-add KID PEM --status active --checksum SHA256
python -m pea --role admin --tenant demo trust-key-revoke KID
python -m pea --role operator --tenant demo bundle-sign NAME KID PEM
python -m pea --role operator --tenant demo bundle-verify-signature NAME TOKEN
python -m pea --role operator --tenant demo bundle-apply-signature NAME TOKEN
python -m pea --role operator --tenant demo bundle-trust NAME
python -m pea --role auditor --tenant demo authority-plan
python -m pea --role operator --tenant demo engines
python -m pea --role admin --tenant demo engine-add NAME KIND ENDPOINT --enabled
python -m pea --role admin --tenant demo engine-delete NAME
python -m pea --role operator --tenant demo engine-evaluate NAME
python -m pea --role operator --tenant demo provider-capabilities
python -m pea --role operator --tenant demo provider-plan
python -m pea --role operator --tenant demo provider-adapters-register
python -m pea --role operator --tenant demo provider-records
python -m pea --role operator --tenant demo provider-records-clear
python -m pea --json metrics
```

See [`../../README.md`](../../README.md) for the full CLI/SDK section.
