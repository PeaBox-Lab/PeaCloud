# Security Model — v0.22.0

## Trust boundaries

- **Client → API:** developer-preview mode uses explicit `X-Role`/`X-Tenant` headers and is intended only for local/private use. Production mode requires a signed JWT (`sub`, `role`, `tenant`, `exp`) verified with `PEACLOUD_JWT_SECRET`.
- **API → queue:** jobs carry their tenant in the payload; list/get/cancel/retry paths compare against the authenticated principal's tenant.
- **API → audit:** audit entries include user, tenant, action, resource, details and IP; reads are tenant-filtered and require `audit:read`.
- **API → workers:** workers claim jobs through a single shared queue; Redis mode uses an atomic Lua claim to prevent double processing.
- **API → cloud providers:** all adapters are strictly read-only and use ambient SDK credentials. Source specs may not carry secrets; `sources()` returns an allowlisted subset only.
- **API → SQL:** `POST /api/query` builds a throwaway in-memory SQLite table populated exclusively with the caller's tenant, rejects writes/comments/multiple statements, and caps rows at 1000.
- **API → cost/budgets:** FOCUS rows, budgets, ledger entries and recommendations are tenant-scoped. `POST /api/costs/estimate` is read-only; expensive jobs need `cost_approved` metadata before enqueue. Rightsizing proposals always require approval and are never executed.
- **API → workflows/catalog:** workflow and quota stores are tenant-scoped; `POST /api/catalog/request` renders an offline plan and can create a workflow but never provisions resources.
- **API → audit export:** `GET /api/audit/export` (JSON or CSV) uses the same tenant filter and `audit:read` permission as the audit trail.
- **Webhook → API:** signatures are checked against `PEACLOUD_WEBHOOK_SECRET` in constant time before the body is parsed; the secret is never logged.

## Authorization

Permissions are enforced server-side through `require_permission(...)`:

| Role | Permissions |
|---|---|
| viewer | `resources:read`, `job:read`, `metrics:read` |
| operator | viewer + `job:create`, `job:cancel`, `job:retry`, `worker:status` |
| auditor | `resources:read`, `job:read`, `metrics:read`, `audit:read` |
| admin | all, including `worker:control`, `tenant:read` |

## Self-service security

- **PeaCloud does not execute provider mutations.** Workflow steps dispatch to offline handlers; catalog requests only render plans; IaC generators emit commands/files for external execution.
- The workflow store is tenant-scoped: list/get/status/approve/execute cannot observe or act on another tenant's workflows (404 on mismatch).
- Approval gates block `approval_required` steps until `approve_step` records an approver; execution resumes from the gate. Workflow execution defaults to dry-run, and `approved: true` / `--apply` is honoured only when `principal.role == 'admin'` (`--live` only disables dry-run).
- Failed steps trigger reverse-topological compensation from `rollback_kind`/`rollback_payload`; compensation uses the same offline executor.
- Generated Argo CD specs set `syncPolicy.automated` off, so generated configuration never auto-syncs. Generated GitHub Actions/GitLab CI files quote spec inputs and never print secrets.
- Webhooks require `PEACLOUD_WEBHOOK_SECRET`: GitHub `X-Hub-Signature-256` HMAC-SHA256 and GitLab `X-Gitlab-Token` are compared in constant time; the shared secret is never logged or stored in event details. Bad signatures return 401 and an unconfigured secret returns 503.
- Audit export remains tenant-scoped and requires `audit:read`; CSV output JSON-encodes nested `details`. The store is still in-memory, so a durable, hash-chained export is not yet available.

## Current limitations

- The audit store is in-memory; durability and hash-chain verification are Phase 0 follow-ups.
- No destructive cloud handlers are enabled. Any future write handler must provide provider operation IDs, idempotency, rollback and compensation.
- Rate limiting is per-tenant and process-local; multi-replica enforcement requires shared Redis counters (Phase 0 follow-up).
- Secrets must never appear in job payloads, metadata, errors or audit details.

## Production checklist

1. `PEACLOUD_DEV_MODE=false` (or unset).
2. Strong `PEACLOUD_JWT_SECRET`; short-lived tokens.
3. Redis reachable from API and all workers.
4. `/api/metrics` and `/api/audit` restricted at the network edge as well as by permission.
5. `PEACLOUD_WEBHOOK_SECRET` set and webhook ingress restricted; `PEACLOUD_QUOTAS` reviewed per tenant.
6. Durable, hash-chained audit configured once it lands (JSON/CSV export today is from in-memory storage).
