#!/usr/bin/env bash
# Start the PeaCloud developer preview on Linux/macOS.
#
# Default: Docker Compose (API, worker, Redis, GUI).
# Local:   API + worker + Vite from this shell, without Docker.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

usage() {
  cat <<'EOF'
Usage: ./start.sh [docker|local] [args...]

  docker  Start the Docker Compose preview stack (default).
  local   Run the API, worker, and Vite GUI directly from this shell.
  -h      Show this help.

Extra arguments are passed to `docker compose up` in docker mode.
If Docker is unavailable, local mode is used automatically.

Examples:
  ./start.sh
  ./start.sh -d
  ./start.sh local
EOF
}

MODE="docker"
case "${1:-}" in
  -h|--help) usage; exit 0 ;;
  --local|local) MODE="local"; shift ;;
  docker) shift ;;
  # Anything else is treated as a Docker Compose argument (for example -d).
esac

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi

if [[ "$MODE" == "docker" ]]; then
  if ! command -v docker >/dev/null 2>&1 \
    || ! docker compose version >/dev/null 2>&1 \
    || ! docker info >/dev/null 2>&1; then
    echo "Docker/Compose is unavailable or the daemon is not running; falling back to local mode."
    echo "Start your Docker daemon and run ./start.sh again to use Docker Compose."
    MODE="local"
  fi
fi

if [[ "$MODE" == "docker" ]]; then
  echo "Starting PeaCloud with Docker Compose..."
  echo "  GUI:  http://localhost:5173"
  echo "  API:  http://localhost:8000/api/health"
  echo "  Docs: http://localhost:8000/docs"
  exec docker compose up --build "$@"
fi

# ---------------------------------------------------------------------------
# Local mode: one shell owns the API, worker, and GUI and cleans them up.
# ---------------------------------------------------------------------------
if command -v python3 >/dev/null 2>&1; then
  PYTHON=python3
elif command -v python >/dev/null 2>&1; then
  PYTHON=python
else
  echo "Python 3.10+ is required for local mode." >&2
  exit 1
fi

if ! command -v npm >/dev/null 2>&1; then
  echo "Node.js/npm is required for local mode." >&2
  exit 1
fi

if [[ ! -f .venv/bin/activate ]]; then
  echo "Creating Python virtual environment..."
  "$PYTHON" -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install -r requirements.txt

# PeaCloud reads process environment variables; it does not load .env itself.
set -a
# shellcheck disable=SC1091
source .env
set +a

if [[ ! -d frontend/node_modules ]]; then
  echo "Installing frontend dependencies..."
  (cd frontend && npm ci)
fi

PIDS=()
cleanup() {
  trap - EXIT INT TERM
  for pid in "${PIDS[@]}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "Starting PeaCloud locally (dev-header mode)..."
uvicorn app.main:app --reload --port 8000 &
PIDS+=("$!")
python -m app.workers.worker &
PIDS+=("$!")

echo "  GUI:  http://localhost:5173"
echo "  API:  http://localhost:8000/api/health"
echo "  Docs: http://localhost:8000/docs"
echo "Press Ctrl+C to stop all three processes."

cd frontend
npm run dev
