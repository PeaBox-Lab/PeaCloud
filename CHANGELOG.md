# Changelog

## v0.18.0 — Phase 0: Foundation (in progress)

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
