# Deployment Guide — v0.20.0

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
6. Run `PYTHONPATH=. pytest -q`, `npm run typecheck`, `npm run build`, and `docker compose config --quiet` in CI before release.

## Known gaps before internet exposure

- Audit is in-memory; durable, hash-chained audit export is pending.
- Rate-limit counters are process-local; use shared Redis counters for multi-replica deployments.
- No SSO/SAML, quotas or external secret manager integration yet.
- No destructive cloud operations are enabled.

Track these in [`docs/product/ROADMAP.md`](../product/ROADMAP.md).
