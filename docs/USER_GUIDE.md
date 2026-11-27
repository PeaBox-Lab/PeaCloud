# PeaCloud User Guide — v0.34.0 (Developer Preview)

This guide explains how to start PeaCloud, sign in, use the GUI, and run common CLI/API workflows on your own machine or self-hosted server.

PeaCloud is a **developer preview**, not a production-ready platform. The bundled Docker setup is for local/private use. Most state is in memory unless you explicitly enable a JSON file or Redis persistence. Phase 16 intelligence is local extractive retrieval only: no external LLM, network call, autonomous action, or provider write is performed by that surface.

## Contents

1. [Prerequisites](#1-prerequisites)
2. [One-command start scripts](#2-one-command-start-scripts)
3. [Quick start with Docker](#3-quick-start-with-docker)
4. [Run locally without Docker](#4-run-locally-without-docker)
5. [Authentication and roles](#5-authentication-and-roles)
6. [GUI walkthrough](#6-gui-walkthrough)
7. [Command-line usage](#7-command-line-usage)
8. [API usage](#8-api-usage)
9. [Configuration essentials](#9-configuration-essentials)
10. [Common workflows](#10-common-workflows)
11. [Persistence and reset](#11-persistence-and-reset)
12. [Verification commands](#12-verification-commands)
13. [Troubleshooting](#13-troubleshooting)
14. [Safety boundaries](#14-safety-boundaries)
15. [Further reading](#15-further-reading)

---

## 1. Prerequisites

Recommended:

- Docker Desktop or Docker Engine with Compose v2 (`docker compose`).
- Ports `8000` and `5173` available on your machine.

For local development without Docker:

- Python 3.10+ (the Docker image uses Python 3.12).
- Node.js 20+ and npm.
- Optional: Redis. Without Redis, the queue falls back to in-memory mode, which is single-process only.
- Optional: cloud SDKs (`pip install -r requirements-cloud.txt`). PeaCloud reads credentials only from each SDK's ambient chain; never place secrets in configuration files or job payloads.

No cloud account is needed for the demo: PeaCloud ships deterministic demo inventory and cost data.

---

## 2. One-command start scripts

Root-level launchers are provided for both platforms. They create `.env` from `.env.example` if needed. If Docker is installed but its daemon is not running (or Compose is unavailable), both scripts print a message and fall back to local mode automatically. On Windows, failures keep the console window open with `Press any key to continue` so an error is never lost when the file is double-clicked.

**Linux / macOS:**

```bash
./start.sh              # Docker Compose preview (default)
./start.sh -d           # pass extra flags to `docker compose up`
./start.sh local        # API + worker + Vite, no Docker
./start.sh --help
```

Make it executable first with `chmod +x start.sh`.

**Windows (Command Prompt or PowerShell):**

```bat
start.bat               Docker Compose preview (default)
start.bat -d            pass extra flags to `docker compose up`
start.bat local         API + worker + Vite, no Docker
start.bat -h
```

In `local` mode, both scripts create a Python virtual environment, install `requirements.txt`, load the process environment from `.env`, install frontend dependencies, then start the API and worker while Vite runs in the foreground. Stop the foreground GUI with Ctrl+C; the Linux script also stops the background Python processes, while on Windows you can close the minimized API/Worker console windows (they are also terminated when `npm run dev` exits normally).

These scripts are conveniences for the developer preview. For hardened single-host settings, follow the [deployment guide](operations/PRODUCTION_DEPLOYMENT_GUIDE.md).

---

## 3. Quick start with Docker

From the repository root:

```bash
cp .env.example .env
docker compose up --build
```

Open:

| Surface | URL | Notes |
|---|---|---|
| GUI | <http://localhost:5173> | Role and tenant controls are in the top-right header |
| API health | <http://localhost:8000/api/health> | Returns `{"status":"ok","version":"0.34.0"}` |
| Interactive API docs | <http://localhost:8000/docs> | FastAPI Swagger UI |
| OpenAPI schema | <http://localhost:8000/openapi.json> | Machine-readable API contract |
| Metrics | <http://localhost:8000/api/metrics> | Requires `metrics:read` |

Compose starts Redis, the API, two workers, and the Vite GUI dev server. The first build downloads base images and dependencies, so it can take a few minutes. `.dockerignore` excludes local `node_modules`, virtual environments, and caches from the image build context; the frontend container keeps its own Linux `node_modules` in an anonymous volume so a Windows-installed `node_modules` cannot break Vite inside Docker.

Useful commands:

```bash
docker compose logs -f api worker     # follow API and worker logs
docker compose ps                     # service status
docker compose down                   # stop services, keep the Redis volume
docker compose down -v                # stop and delete the Redis volume
```

The `docker-compose.yml` file sets developer-preview variables directly in its `environment:` blocks. The copied `.env` is a reference for local/manual runs; editing `.env` does not change the Compose service environment. To change runtime settings under Compose, edit `docker-compose.yml` or run the services locally as described next.

Do not expose this default Compose setup to the internet: `PEACLOUD_DEV_MODE=true` accepts explicit `X-Role`/`X-Tenant` headers.

---

## 4. Run locally without Docker

Use separate terminals for the API, worker, and frontend.

### 4.1 Install Python dependencies

Bash:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Optional extras:

```bash
pip install -r requirements-cloud.txt   # real read-only inventory adapters
pip install -r requirements-trust.txt   # Ed25519 policy-bundle signing/verification only
```

### 4.2 Export configuration

PeaCloud reads process environment variables; it does **not** load `.env` itself. For a local preview, export the essentials:

Bash:

```bash
set -a
source .env
set +a
```

PowerShell (set only what you need):

```powershell
$env:PEACLOUD_DEV_MODE = "true"
$env:PEACLOUD_REDIS_URL = "redis://localhost:6379/0"
$env:PEACLOUD_TENANT = "demo"
```

The placeholder `PEACLOUD_JWT_SECRET` in `.env.example` is irrelevant while `PEACLOUD_DEV_MODE=true`. Replace it before switching to production mode.

### 4.3 Start the services

Terminal 1 — API:

```bash
uvicorn app.main:app --reload --port 8000
```

Terminal 2 — worker:

```bash
python -m app.workers.worker
```

Terminal 3 — GUI:

```bash
cd frontend
npm ci
npm run dev
```

Then open <http://localhost:5173>.

If Redis is unavailable, the API and worker still start with an in-memory queue, but jobs will not be shared across processes. Point both processes at the same `PEACLOUD_REDIS_URL` for multi-process work.

---

## 5. Authentication and roles

### Developer preview mode

With `PEACLOUD_DEV_MODE=true`, there is no signup screen and no user creation step. The GUI sends `X-Role` and `X-Tenant` headers on every request. Change them in the top-right header:

- **Role:** `viewer`, `operator`, `auditor`, or `admin`.
- **Tenant:** any label; `demo` is the default. Tenant data is isolated by this value.

The GUI hides controls you do not have permission to use. The API enforces permissions server-side; header changes are not merely cosmetic.

| Role | Can do |
|---|---|
| `viewer` | Read dashboard, inventory, findings, cost, query, and most read-only pages |
| `operator` | Viewer plus enqueue/cancel/retry jobs, create plans, approvals, snapshots, views, schedules |
| `auditor` | Viewer plus audit trail, audit chain, evidence packs, and intelligence eval |
| `admin` | Everything, including tenant lifecycle, identity provisioning, and worker control |

### Production mode

Set `PEACLOUD_DEV_MODE=false` and provide one of:

- A local HS256 JWT signed with `PEACLOUD_JWT_SECRET`, carrying `sub`, `role`, `tenant`, and `exp`.
- A federated JWT with an `idp` claim naming an operator-configured provider in `PEACLOUD_IDENTITY_PROVIDERS`. Tenant and role mappings must be explicit.

Paste a signed JWT into **Settings → Bearer token (production)** in the GUI, or pass `--token`/`PEACLOUD_TOKEN` to the CLI. PeaCloud never invents credentials, fetches IdP discovery documents, or parses raw SAML XML.

---

## 6. GUI walkthrough

The left navigation contains these pages. Availability depends on your role.

| Page | What it is for |
|---|---|
| **Dashboard** | Tenant overview and quick health signals |
| **Inventory** | Read-only resources and policy findings; manual refresh is operator-only |
| **Findings** | Policy and drift-style findings from local evaluation |
| **Cost** | Cost summary, budgets, cost-proof reconciliation, and case studies |
| **Self-service** | Templates, catalog requests, and offline workflow plans |
| **Agent** | Deterministic ask, MCP tools, and Phase 16 governed intelligence |
| **Apply** | Guarded apply plans, approval/confirm/execute steps, and provider-adapter records |
| **Drift** | Explicit snapshots, diffs, ownership maps, and saved views |
| **Policy** | Bundles, attestation, signatures, and opt-in external engine adapters |
| **Evidence** | Offline evidence packs and verification |
| **Context** | Heuristic relationship graph and read-only discovery plans |
| **Schedule** | Opt-in read-only checks and alert sinks |
| **Query** | Tenant-scoped read-only SQL over a throwaway local table |
| **Workers** | Job list, queue state, and worker status |
| **Analytics** | Metrics and usage views |
| **Identity** | Federated providers, SCIM-like records, tenants, and RBAC decisions |
| **Settings** | Bearer token entry and current connection/version information |

Suggested first pass as `operator` / `demo`:

1. Open **Inventory** and review the four demo resources.
2. Open **Cost** and review the deterministic demo costs and budgets.
3. Open **Agent → Governed intelligence** and run the offline eval gate.
4. Open **Apply** and create a `dry-run` plan. Notice that execution remains a separate, gated step.
5. Open **Query** and try `SELECT provider, count(*) AS n FROM resources GROUP BY provider`.

The SQL page is read-only: writes, comments, semicolons, and multiple statements are rejected.

---

## 7. Command-line usage

The CLI uses the same API and global flags:

```bash
python -m pea --url http://localhost:8000 --role operator --tenant demo health
python -m pea --role operator --tenant demo handlers
python -m pea --role operator --tenant demo enqueue diagnostic --priority high
python -m pea --role operator --tenant demo jobs --status queued
python -m pea --role operator --tenant demo status       # worker status/counts
python -m pea --role operator --tenant demo refresh
python -m pea --role operator --tenant demo findings
python -m pea --role operator --tenant demo query "SELECT provider, count(*) AS n FROM resources GROUP BY provider"
python -m pea --role operator --tenant demo cost
python -m pea --role auditor --tenant demo audit-chain-verify
```

Global flags:

| Flag | Environment variable | Purpose |
|---|---|---|
| `--url` | `PEACLOUD_URL` | API base URL, default `http://localhost:8000` |
| `--token` | `PEACLOUD_TOKEN` | Signed JWT for production Bearer auth |
| `--role` | `PEACLOUD_ROLE` | Dev-mode role |
| `--tenant` | `PEACLOUD_TENANT` | Dev-mode tenant |
| `--json` | — | Machine-readable output |
| `--verbose` | — | Extra diagnostics |

Run `python -m pea --help` for the full command list. A failing CI gate exits `2`: `cost-reconcile` when variance exceeds its threshold, and `intelligence-eval-run` when any offline case fails.

---

## 8. API usage

Health check (no auth dependency):

```bash
curl http://localhost:8000/api/health
```

Read tenant-scoped inventory in dev mode:

```bash
curl -H "X-Role: viewer" -H "X-Tenant: demo" \
  http://localhost:8000/api/resources
```

Ask the deterministic agent:

```bash
curl -X POST http://localhost:8000/api/ask \
  -H "X-Role: viewer" -H "X-Tenant: demo" \
  -H "Content-Type: application/json" \
  -d '{"question":"how many idle resources are there?"}'
```

Query governed intelligence:

```bash
curl -X POST http://localhost:8000/api/intelligence/query \
  -H "X-Role: viewer" -H "X-Tenant: demo" \
  -H "Content-Type: application/json" \
  -d '{"question":"what does the cost runbook say about tags?"}'
```

In production mode, replace the dev headers with `Authorization: Bearer <JWT>`. See [`docs/api/OPENAPI.md`](api/OPENAPI.md) and `/docs` for every endpoint.

---

## 9. Configuration essentials

All settings are documented in `.env.example`. The most useful ones are:

| Variable | Default | Purpose |
|---|---|---|
| `PEACLOUD_DEV_MODE` | `true` in the example | Enables `X-Role`/`X-Tenant` dev headers. Set `false` for shared deployments |
| `PEACLOUD_JWT_SECRET` | placeholder | Signs local JWTs when dev mode is off. Use a long random secret |
| `PEACLOUD_REDIS_URL` | `redis://localhost:6379/0` | Shared queue; falls back to in-memory when unreachable |
| `PEACLOUD_RATE_LIMIT_PER_MINUTE` | `100` | Per-tenant request limit |
| `PEACLOUD_INVENTORY_SOURCES` | empty | JSON list of read-only AWS/Azure/GCP/Kubernetes sources. Empty uses demo inventory |
| `PEACLOUD_COST_FILE` | empty | Path to a real FOCUS JSON/JSONL export. Empty uses demo costs |
| `PEACLOUD_BUDGETS` | empty | JSON list of monthly budgets |
| `PEACLOUD_APPROVAL_SECRET` | empty | HMAC secret for MCP/apply approvals and deployment-local attestations. Set one stable value across workers |
| `PEACLOUD_ALLOW_APPLY` | `false` | Gate for mutating apply adapters. Keep false unless explicitly intended |
| `PEACLOUD_AUDIT_CHAIN_FILE` | empty | Optional JSON file for the hash-chained audit trail |
| `PEACLOUD_INTELLIGENCE_SOURCES` | empty | JSON list of local text/markdown documents for Phase 16 retrieval |
| `PEACLOUD_INTELLIGENCE_FILE` | empty | Optional JSON file for the last offline eval result |
| `PEACLOUD_IDENTITY_FILE`, `PEACLOUD_TENANT_FILE`, `PEACLOUD_COST_PROOF_FILE` | empty | Optional tenant-keyed JSON persistence |

Important rules:

- Cloud credentials are **ambient only**: SDK environment/shared config/workload identity/managed identity/kubeconfig. Never put keys in `PEACLOUD_INVENTORY_SOURCES`, plan payloads, logs, or exports.
- Optional JSON files are single-process storage, not a database. Restrict permissions and test restores.
- `migrations/001_init.sql` is an offline Postgres/RLS scaffold. PeaCloud never applies it or opens a database connection.

---

## 10. Common workflows

### 10.1 Enqueue and inspect a job

```bash
python -m pea --role operator --tenant demo enqueue diagnostic --priority high
python -m pea --role operator --tenant demo jobs --status queued
python -m pea --role operator --tenant demo status <JOB_ID>
```

`diagnostic`, `discovery`, and `inventory-refresh` are safe handlers. Job IDs are useful for support and audit lookups.

### 10.2 Create a guarded apply plan (nothing is executed)

```bash
STEPS='[{"id":"s1","kind":"tag_resource","target":"vm-1","payload":{"owner":"api"}}]'
python -m pea --role operator --tenant demo apply-plan tag-idle \
  --steps "$STEPS" --context '{"reason":"weekly cleanup"}'
python -m pea --role operator --tenant demo apply-approve PLAN_ID --ttl 300
python -m pea --role operator --tenant demo apply-confirm PLAN_ID --token TOKEN
python -m pea --role operator --tenant demo apply-execute PLAN_ID --adapter dry-run
python -m pea --role operator --tenant demo apply-status PLAN_ID
```

The default adapter is `dry-run` (no side effects). `local-log` keeps records in memory and requires `PEACLOUD_ALLOW_APPLY=true`. `provider-stub` always refuses. Real `provider-*` writes require every gate, including a valid approval token, `confirm=true`, risk/role checks, both allow flags, and a non-empty source allowlist.

### 10.3 Use governed intelligence

Set explicit local sources (paths must be readable by the API process; in Docker, use paths inside the container or add a volume mount):

```bash
export PEACLOUD_INTELLIGENCE_SOURCES='[{"name":"cost-runbook","tenant":"demo","kind":"markdown","path":"/srv/peacloud/docs/cost-runbook.md"}]'
```

Then:

```bash
python -m pea --role viewer --tenant demo intelligence-sources
python -m pea --role viewer --tenant demo intelligence-query "what does the cost runbook say about tags?"
python -m pea --role auditor --tenant demo intelligence-eval-run
```

Retrieval is tenant-scoped, cited, and deterministic. Questions containing SQL, shell commands, secrets, or prompt-injection phrases are refused. If no document matches, the deterministic `ask` engine answers instead. Every tool call enters the hash-chained audit trail with an argument hash, not the raw prompt.

### 10.4 Verify real cost data

```bash
python -m pea --role operator --tenant demo cost-reconcile \
  --file focus.csv --period-start 2026-01-01 --period-end 2026-01-31 \
  --max-variance 10
python -m pea --role operator --tenant demo cost-reconciliations
```

Supply your own FOCUS export; PeaCloud does not invent cost figures. Exit code `2` means the gate failed.

### 10.5 Review the audit chain

```bash
python -m pea --role auditor --tenant demo audit-chain
python -m pea --role auditor --tenant demo audit-chain-verify
```

This detects tampering in the local hash chain. It is not a compliance certification.

---

## 11. Persistence and reset

| Data | Default | Durable option |
|---|---|---|
| Jobs, inventory, findings, budgets | Redis if configured, otherwise in memory | Redis with persistence enabled |
| Audit chain | In memory | `PEACLOUD_AUDIT_CHAIN_FILE` |
| Snapshots | In memory | `PEACLOUD_SNAPSHOT_FILE` |
| Identity/tenant/cost-proof/eval records | In memory | `PEACLOUD_IDENTITY_FILE`, `PEACLOUD_TENANT_FILE`, `PEACLOUD_COST_PROOF_FILE`, `PEACLOUD_INTELLIGENCE_FILE` |

To reset the Docker preview completely, including Redis state:

```bash
docker compose down -v
docker compose up --build
```

To reset a local run, stop both Python processes and delete the optional JSON files you configured. PeaCloud performs no silent data migration.

---

## 12. Verification commands

Run these before changing configuration or building a release:

```bash
PYTHONPATH=. pytest -q
cd frontend && npm run typecheck && npm run build && npm ci --dry-run
python -m pea --role operator --tenant demo migration-verify
python -m pea --role auditor --tenant demo intelligence-eval-run
python scripts/export_openapi.py
python scripts/generate_sbom.py
docker compose config --quiet
```

On Windows PowerShell, use `$env:PYTHONPATH='.'` before `pytest` and the Python scripts.

---

## 13. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `start.bat` window opens and vanishes | Docker Desktop was stopped, or a setup step failed | The script now prints a fallback/error message and pauses. Start Docker Desktop and retry, or watch the console output |
| Docker build fails with `invalid file request frontend/node_modules/...` | Windows `node_modules` entries entered the build context | Fixed by `.dockerignore`; run `docker compose build --no-cache` if you still see an old build |
| API container exits with `PermissionError: /app/app.log` | Container user could not write to `/app` | Fixed by the Dockerfile `chown`; rebuild with `docker compose up --build` |
| Frontend container exits with `Cannot find module @rollup/rollup-linux-x64-musl` | Host `node_modules` was mounted into Linux | Fixed by the anonymous `/app/node_modules` volume and container-side install; recreate with `docker compose up --build` |
| GUI shows `403` after changing role | The current role lacks the endpoint's permission | Switch to an allowed role in the header, e.g. `operator` or `auditor` |
| API returns `428` with approval requirements | A mutating MCP/apply tool needs a token | Issue the exact-arguments token first, then retry with it |
| Inventory/costs look synthetic | No real sources configured | Set `PEACLOUD_INVENTORY_SOURCES` and/or `PEACLOUD_COST_FILE` |
| Jobs stay queued | No worker is running, or worker uses a different queue | Start `python -m app.workers.worker` and use the same `PEACLOUD_REDIS_URL` |
| `.env` edits have no effect under Docker | Compose sets its own environment | Edit `docker-compose.yml` or run locally with exported variables |
| Intelligence query is refused | Injection/SQL/secret-like phrase detected | Rephrase as a read-only question about inventory, cost, budgets, or an allowlisted document |
| Intelligence sources list is empty | Sources are not configured or tenant does not match | Check `PEACLOUD_INTELLIGENCE_SOURCES` and the GUI tenant field |
| `intelligence-eval-run` exits `2` | An offline governance case failed | Inspect `cases` in the command output or `GET /api/intelligence/eval` |
| Ports already in use | Another service owns `8000`/`5173` | Stop that service or change the published ports in Compose |
| Approval token fails after restart | `PEACLOUD_APPROVAL_SECRET` was unset or changed | Set one stable secret on every API worker and reissue the token |

---

## 14. Safety boundaries

- This is a developer preview, not production-ready software.
- Default Compose configuration is local/private only.
- Plans, workflows, runbooks, and intelligence proposals are offline plans; they do not execute themselves.
- `dry-run` is the default apply adapter; `provider-stub` refuses writes; `local-log` is in-memory only.
- Phase 16 intelligence uses local extractive retrieval only: no external LLM/RAG service, model download, network call, autonomous operation, or vector database.
- No signed software releases, SBOM signing, SOC2 certification, hosted BYOC tier, native SSO/SAML/SCIM integration, or automatic monitoring is shipped.
- The hash chain and evidence packs are integrity aids, not compliance certificates.

---

## 15. Further reading

- [README](../README.md) — feature map and quick reference
- [API reference](api/OPENAPI.md) — endpoint and flow details
- [Technical guide](technical/TECHNICAL_GUIDE.md) — execution models and module boundaries
- [Security model](security/SECURITY_MODEL.md) — trust boundaries and non-claims
- [Deployment guide](operations/PRODUCTION_DEPLOYMENT_GUIDE.md) — hardened single-host guidance
- [Admin guide](admin/ADMIN_GUIDE.md) — operational review checklist
- [Support runbook](support/SUPPORT_RUNBOOK.md) — troubleshooting beyond local preview
- [Roadmap](product/ROADMAP.md) — shipped phases and open work
- [Legacy role reference](USER_GUIDE_ALL_ROLES.md) — original v0.18 role-oriented notes
