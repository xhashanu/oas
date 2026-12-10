#!/usr/bin/env bash
# Native Linux/macOS bare-metal deployment setup (no Docker required)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
VENV_DIR="${VENV_DIR:-$REPO_ROOT/.venv}"
VENV_PY="$VENV_DIR/bin/python"

if [ ! -x "$VENV_PY" ]; then
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

"$VENV_PY" -m pip install --upgrade pip
LOCK_FILE="requirements.lock"
if [ "${WITH_DEV:-0}" = "1" ]; then
  LOCK_FILE="requirements-dev.lock"
fi
"$VENV_PY" -m pip install -r "$LOCK_FILE"
"$VENV_PY" -m pip install --no-deps -e .

if [ "${SKIP_BROWSER_DOWNLOAD:-0}" != "1" ]; then
  export PLAYWRIGHT_BROWSERS_PATH="$REPO_ROOT/vendor/ms-playwright"
  mkdir -p "$PLAYWRIGHT_BROWSERS_PATH"
  "$VENV_PY" -m playwright install chromium
fi

if [ "${SKIP_FRONTEND:-0}" != "1" ] && command -v npm >/dev/null 2>&1; then
  npm --prefix "$REPO_ROOT/frontend" ci
  npm --prefix "$REPO_ROOT/frontend" run build
fi

mkdir -p "$REPO_ROOT/data" "$REPO_ROOT/logs" "$REPO_ROOT/backups"

if [ ! -f "$REPO_ROOT/.env" ]; then
  cp "$REPO_ROOT/.env.example" "$REPO_ROOT/.env"
  echo "Created .env from .env.example. Generate keys with: $VENV_DIR/bin/oas db keygen"
fi

"$VENV_DIR/bin/oas" db upgrade
echo "OAS bare-metal setup complete. Start with: $VENV_DIR/bin/oas dev"
