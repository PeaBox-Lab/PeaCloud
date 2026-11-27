# PeaCloud v0.18 User Guide for All Roles

> This is a legacy role reference. For v0.34.0 startup, configuration, GUI/CLI/API workflows, and troubleshooting, use [`USER_GUIDE.md`](USER_GUIDE.md).

## Authentication

In developer preview, the GUI sends explicit `X-Role` and `X-Tenant` headers. In production, every request must carry `Authorization: Bearer <JWT>` with claims `sub`, `role`, `tenant` and `exp`. Missing or invalid credentials are rejected; there are no default roles or tenants.

## Viewer / Customer

- Can read the dashboard, inventory, job list and metrics.
- Cannot enqueue, cancel, retry or run jobs; cannot read the audit trail.

## Operator / NOC

- Can enqueue `discovery`, `inventory-refresh`, `diagnostic` and `test-fail` jobs with priority, metadata and idempotency keys.
- Can cancel queued jobs and retry dead-lettered jobs.
- Can view worker status. Uses the returned job ID for support tickets.

## Auditor / Security / GRC

- Can read jobs, metrics and the **tenant-filtered** audit trail.
- Cannot enqueue or modify jobs. Audit entries include user, tenant, action, resource, details and IP.

## Admin / Tenant Admin

- Has all permissions, including `worker:control` (`POST /api/worker/run-one`) and tenant usage views.
- Reviews dead letters and repeated failures. Never places secrets in job payloads.

## SRE / DevOps

- Runs API and workers as separate processes with Redis as the shared queue.
- Monitors queued, running, succeeded, cancelled and dead-letter states and the Prometheus endpoint.
- Workers drain in-flight jobs on shutdown (completion of this item is tracked in the canonical roadmap).

## Platform / Cloud Engineer

- Only safe discovery/refresh/diagnostic handlers are enabled.
- Destructive cloud handlers require provider operation IDs, idempotency, rollback and compensation design first.

## Developer / Contributor

- Adds handlers through the plugin SDK (Phase 1); handlers must be idempotent and return JSON-safe output.
- Tests must cover success, retry, dead-letter, cancellation and tenant denial.

## Support / Customer Success

- Collects job ID, kind, state, attempts, tenant, version and sanitized last error.
- Never asks for queue credentials or JWT secrets.

## Maintainer / Release Manager

- Requires backend tests, frontend typecheck/build, Compose validation, updated docs and security review before release.
