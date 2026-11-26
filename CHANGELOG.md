# Changelog

## v0.20.0 — Phase 2: Inventory & policy (in progress)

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
