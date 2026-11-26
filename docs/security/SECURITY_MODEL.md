# Security Model — v0.21.0

## Trust boundaries

- **Client → API:** developer-preview mode uses explicit `X-Role`/`X-Tenant` headers and is intended only for local/private use. Production mode requires a signed JWT (`sub`, `role`, `tenant`, `exp`) verified with `PEACLOUD_JWT_SECRET`.
- **API → queue:** jobs carry their tenant in the payload; list/get/cancel/retry paths compare against the authenticated principal's tenant.
- **API → audit:** audit entries include user, tenant, action, resource, details and IP; reads are tenant-filtered and require `audit:read`.
- **API → workers:** workers claim jobs through a single shared queue; Redis mode uses an atomic Lua claim to prevent double processing.
- **API → cloud providers:** all adapters are strictly read-only and use ambient SDK credentials. Source specs may not carry secrets; `sources()` returns an allowlisted subset only.
- **API → SQL:** `POST /api/query` builds a throwaway in-memory SQLite table populated exclusively with the caller's tenant, rejects writes/comments/multiple statements, and caps rows at 1000.
- **API → cost/budgets:** FOCUS rows, budgets, ledger entries and recommendations are tenant-scoped. `POST /api/costs/estimate` is read-only; expensive jobs need `cost_approved` metadata before enqueue. Rightsizing proposals always require approval and are never executed.

## Authorization

Permissions are enforced server-side through `require_permission(...)`:

| Role | Permissions |
|---|---|
| viewer | `resources:read`, `job:read`, `metrics:read` |
| operator | viewer + `job:create`, `job:cancel`, `job:retry`, `worker:status` |
| auditor | `resources:read`, `job:read`, `metrics:read`, `audit:read` |
| admin | all, including `worker:control`, `tenant:read` |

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
5. Audit export configured once durable storage lands.
