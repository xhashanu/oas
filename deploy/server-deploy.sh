#!/usr/bin/env bash
# Pull-based bare-metal CD script using GitHub CLI (`gh`) for OAS v2.0.
# Polls (or runs via webhook/manual) the latest CI-verified GitHub Release,
# verifies SHA-256 checksums & manifest, backs up SQLite + static bundle,
# updates checkout + locked Python deps + Alembic migrations, restarts systemd,
# verifies /health/live + /health/ready, and rolls back automatically on failure.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [ -f "$REPO_ROOT/.deploy.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$REPO_ROOT/.deploy.env"
  set +a
fi

DEPLOY_DIR="${OAS_DEPLOY_DIR:-$REPO_ROOT}"
cd "$DEPLOY_DIR"

STATE_DIR="${OAS_DEPLOY_STATE_DIR:-$DEPLOY_DIR/data/deploy}"
BACKUP_DIR="${OAS_DEPLOY_BACKUP_DIR:-$DEPLOY_DIR/backups/deploy}"
LOG_DIR="${OAS_DEPLOY_LOG_DIR:-$DEPLOY_DIR/logs}"
LOCK_FILE="${OAS_DEPLOY_LOCK_FILE:-$DEPLOY_DIR/.deploy.lock}"
VENV_DIR="${VENV_DIR:-$DEPLOY_DIR/.venv}"
VENV_PY="$VENV_DIR/bin/python"
VENV_OAS="$VENV_DIR/bin/oas"
DEPLOY_MODE="${OAS_DEPLOY_MODE:-release}"
DEPLOY_BRANCH="${OAS_DEPLOY_BRANCH:-production}"
HEALTH_TIMEOUT="${OAS_DEPLOY_HEALTH_TIMEOUT:-45}"
NOTIFY_TELEGRAM="${OAS_DEPLOY_TELEGRAM_NOTIFY:-0}"
INSTALL_PLAYWRIGHT_ON_CHANGE="${OAS_DEPLOY_PLAYWRIGHT_ON_CHANGE:-1}"

TARGET_TAG=""
FORCE_DEPLOY=0
DO_ROLLBACK=0

usage() {
  cat <<'EOF'
Usage: deploy/server-deploy.sh [options]
  --tag <release-tag>   Deploy a specific GitHub Release tag
  --rollback            Roll back to the previous release recorded in data/deploy/current_release.json
  --force               Re-deploy even if target release/SHA is already active
  -h, --help            Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --tag)
      TARGET_TAG="${2:-}"
      [ -n "$TARGET_TAG" ] || { echo "ERROR: --tag requires a value" >&2; exit 2; }
      shift 2
      ;;
    --rollback)
      DO_ROLLBACK=1
      shift
      ;;
    --force)
      FORCE_DEPLOY=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

mkdir -p "$STATE_DIR" "$BACKUP_DIR" "$LOG_DIR"

log() {
  printf '[%s] [oas-deploy] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

die() {
  log "ERROR: $*" >&2
  exit 1
}

for cmd in gh git python3 tar sha256sum curl flock; do
  command -v "$cmd" >/dev/null 2>&1 || die "Required command '$cmd' not found on PATH"
done

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  log "Another deployment is already in progress ($LOCK_FILE); exiting cleanly."
  exit 0
fi

resolve_repo_slug() {
  if [ -n "${OAS_DEPLOY_REPO:-}" ]; then
    printf '%s\n' "$OAS_DEPLOY_REPO"
    return
  fi
  local remote_url
  remote_url="$(git remote get-url origin 2>/dev/null || true)"
  if [ -z "$remote_url" ]; then
    die "OAS_DEPLOY_REPO is unset and git origin remote is missing"
  fi
  python3 - "$remote_url" <<'PY'
import re, sys
url = sys.argv[1].strip()
m = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?$", url)
if not m:
    raise SystemExit(1)
print(m.group(1))
PY
}

read_env_setting() {
  local key="$1"
  local default_val="${2:-}"
  python3 - "$DEPLOY_DIR/.env" "$key" "$default_val" <<'PY'
import sys
from pathlib import Path

env_path, key, default_val = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
val = default_val
if env_path.is_file():
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == key:
            v = v.strip()
            if (len(v) >= 2) and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
                v = v[1:-1]
            val = v
print(val)
PY
}

notify_telegram() {
  local msg="$1"
  local force_send="${2:-0}"
  if [ "$force_send" != "1" ] && [ "$NOTIFY_TELEGRAM" != "1" ]; then
    return 0
  fi
  local bot_token chat_ids
  bot_token="$(read_env_setting "OAS_TELEGRAM_BOT_TOKEN" "")"
  chat_ids="$(read_env_setting "OAS_TELEGRAM_ADMIN_CHAT_IDS" "[]")"
  [ -n "$bot_token" ] || return 0
  python3 - "$bot_token" "$chat_ids" "$msg" <<'PY' || true
import json, sys, urllib.request

token, raw_ids, text = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    ids = json.loads(raw_ids) if raw_ids.strip().startswith("[") else [int(x.strip()) for x in raw_ids.split(",") if x.strip()]
except Exception:
    ids = []
for cid in ids:
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": cid, "text": text}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    urllib.request.urlopen(req, timeout=8).read()
PY
}

run_systemctl() {
  if [ "$(id -u)" -eq 0 ]; then
    systemctl "$@"
  else
    sudo -n systemctl "$@"
  fi
}

discover_services() {
  if [ -n "${OAS_DEPLOY_SERVICES:-}" ]; then
    # shellcheck disable=SC2086
    printf '%s\n' $OAS_DEPLOY_SERVICES
    return
  fi
  local found=()
  local svc
  for svc in oas-api.service oas-mcp.service oas-telegram.service oas-scheduler.service; do
    if systemctl list-unit-files "$svc" --no-legend 2>/dev/null | grep -q "^${svc}"; then
      if systemctl is-enabled --quiet "$svc" 2>/dev/null || systemctl is-active --quiet "$svc" 2>/dev/null; then
        found+=("$svc")
      fi
    fi
  done
  while IFS= read -r unit; do
    [ -n "$unit" ] && found+=("$unit")
  done < <(systemctl list-units --all 'oas-worker@*.service' --no-legend --plain 2>/dev/null | awk '{print $1}' | sort -u)

  local i
  for i in 1 2 3 4 5 6 7 8; do
    if systemctl is-enabled --quiet "oas-worker@${i}.service" 2>/dev/null || systemctl is-active --quiet "oas-worker@${i}.service" 2>/dev/null; then
      found+=("oas-worker@${i}.service")
    fi
  done
  printf '%s\n' "${found[@]}" | awk '!seen[$0]++'
}

stop_services() {
  local -a services=()
  local s
  while IFS= read -r s; do
    [ -n "$s" ] && services+=("$s")
  done < <(discover_services)
  for s in "${services[@]}"; do
    run_systemctl stop "$s" >/dev/null 2>&1 || true
  done
}

restart_services() {
  local -a services=()
  local s
  while IFS= read -r s; do
    [ -n "$s" ] && services+=("$s")
  done < <(discover_services)

  if [ "${#services[@]}" -eq 0 ]; then
    log "No enabled OAS systemd services detected; skipping service restart."
    return 0
  fi

  log "Restarting systemd services: ${services[*]}"
  for s in "${services[@]}"; do
    run_systemctl restart "$s"
    if ! run_systemctl is-active --quiet "$s"; then
      log "Service failed to remain active: $s"
      return 1
    fi
  done
}

verify_health() {
  local api_host api_port check_host live_url ready_url deadline
  api_host="$(read_env_setting "OAS_API_HOST" "127.0.0.1")"
  api_port="$(read_env_setting "OAS_API_PORT" "8766")"
  check_host="$api_host"
  if [ "$check_host" = "0.0.0.0" ] || [ "$check_host" = "::" ]; then
    check_host="127.0.0.1"
  fi
  live_url="${OAS_LIVE_URL:-http://${check_host}:${api_port}/health/live}"
  ready_url="${OAS_HEALTH_URL:-http://${check_host}:${api_port}/health/ready}"

  if ! systemctl is-enabled --quiet oas-api.service 2>/dev/null && ! systemctl is-active --quiet oas-api.service 2>/dev/null; then
    log "oas-api.service is not enabled/active; skipping HTTP health probe."
    return 0
  fi

  deadline=$(( $(date +%s) + HEALTH_TIMEOUT ))
  while [ "$(date +%s)" -le "$deadline" ]; do
    if curl -fsS --max-time 3 "$live_url" >/dev/null 2>&1; then
      if curl -fsS --max-time 5 "$ready_url" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("status")=="ready" else 1)' >/dev/null 2>&1; then
        log "Health check passed ($ready_url)."
        return 0
      fi
    fi
    sleep 2
  done
  log "Health check timed out after ${HEALTH_TIMEOUT}s ($ready_url)."
  return 1
}

REPO_SLUG="$(resolve_repo_slug)"
gh auth status >/dev/null 2>&1 || die "gh CLI is not authenticated for this user. Run: gh auth login"

if ! git diff --quiet || ! git diff --cached --quiet; then
  die "Tracked local modifications detected in $DEPLOY_DIR. Commit, stash, or clean before deploying."
fi

STATE_FILE="$STATE_DIR/current_release.json"
HISTORY_FILE="$STATE_DIR/release_history.jsonl"
PREV_SHA="$(git rev-parse HEAD)"
PREV_TAG=""
if [ -f "$STATE_FILE" ]; then
  PREV_TAG="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("tag") or "")' "$STATE_FILE" 2>/dev/null || true)"
fi

if [ "$DO_ROLLBACK" -eq 1 ]; then
  [ -f "$STATE_FILE" ] || die "Cannot rollback: no previous state recorded at $STATE_FILE"
  TARGET_TAG="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("prev_tag") or "")' "$STATE_FILE")"
  [ -n "$TARGET_TAG" ] || die "Cannot rollback: prev_tag is empty in $STATE_FILE"
  FORCE_DEPLOY=1
  log "Rolling back to previous release tag: $TARGET_TAG"
fi

TARGET_SHA=""
if [ "$DEPLOY_MODE" = "release" ]; then
  RELEASE_JSON=""
  if [ -n "$TARGET_TAG" ]; then
    RELEASE_JSON="$(gh release view "$TARGET_TAG" --repo "$REPO_SLUG" --json tagName,targetCommitish,isDraft,isPrerelease,publishedAt)"
  else
    if ! RELEASE_JSON="$(gh release view --repo "$REPO_SLUG" --json tagName,targetCommitish,isDraft,isPrerelease,publishedAt 2>/dev/null)"; then
      log "No published GitHub Release found for $REPO_SLUG yet; nothing to deploy."
      exit 0
    fi
  fi

  readarray -t REL_META < <(python3 - "$RELEASE_JSON" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
print(d.get("tagName") or "")
print(d.get("targetCommitish") or "")
print("1" if d.get("isDraft") else "0")
PY
  )
  TARGET_TAG="${REL_META[0]}"
  TARGET_SHA="${REL_META[1]}"
  IS_DRAFT="${REL_META[2]}"
  [ "$IS_DRAFT" = "0" ] || die "Release $TARGET_TAG is a draft"
  [ -n "$TARGET_TAG" ] || die "Empty release tag from gh release view"
else
  TARGET_SHA="$(gh api "repos/${REPO_SLUG}/commits/${DEPLOY_BRANCH}" --jq .sha)"
  TARGET_TAG="branch-${DEPLOY_BRANCH}-${TARGET_SHA:0:7}"
fi

CURRENT_DEPLOYED_TAG=""
CURRENT_DEPLOYED_SHA=""
if [ -f "$STATE_FILE" ]; then
  CURRENT_DEPLOYED_TAG="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("tag") or "")' "$STATE_FILE" 2>/dev/null || true)"
  CURRENT_DEPLOYED_SHA="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("commit_sha") or "")' "$STATE_FILE" 2>/dev/null || true)"
fi

if [ "$FORCE_DEPLOY" -eq 0 ] && [ "$CURRENT_DEPLOYED_TAG" = "$TARGET_TAG" ] && [ "$PREV_SHA" = "$CURRENT_DEPLOYED_SHA" ] && [ -f "$DEPLOY_DIR/src/oas/transport/api/static/index.html" ]; then
  exit 0
fi

TMP_DIR="$(mktemp -d)"
STATIC_BACKUP=""
DB_BACKUP=""
DB_FILE_PATH=""
DEPS_CHANGED=0
ROLLBACK_NEEDED=0

cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

rollback_on_failure() {
  trap - ERR
  if [ "$ROLLBACK_NEEDED" -eq 0 ]; then
    return
  fi
  ROLLBACK_NEEDED=0
  log "Deployment failed; initiating automatic rollback to $PREV_SHA..."
  set +e
  stop_services
  git checkout --detach "$PREV_SHA" >/dev/null 2>&1
  if [ -n "$STATIC_BACKUP" ] && [ -f "$STATIC_BACKUP" ]; then
    rm -rf "$DEPLOY_DIR/src/oas/transport/api/static"
    tar -C "$DEPLOY_DIR/src/oas/transport/api" -xzf "$STATIC_BACKUP"
  fi
  if [ -n "$DB_BACKUP" ] && [ -f "$DB_BACKUP" ] && [ -n "$DB_FILE_PATH" ]; then
    cp -f "$DB_BACKUP" "$DB_FILE_PATH"
    rm -f "${DB_FILE_PATH}-wal" "${DB_FILE_PATH}-shm"
  fi
  if [ "$DEPS_CHANGED" -eq 1 ] && [ -x "$VENV_PY" ]; then
    "$VENV_PY" -m pip install -r "$DEPLOY_DIR/requirements.lock" >/dev/null 2>&1
    "$VENV_PY" -m pip install --no-deps -e "$DEPLOY_DIR" >/dev/null 2>&1
  fi
  restart_services
  python3 - "$HISTORY_FILE" "$TARGET_TAG" "$TARGET_SHA" "$PREV_TAG" "$PREV_SHA" "$DEPLOY_MODE" <<'PY' || true
import json, sys
from datetime import datetime, timezone
from pathlib import Path

history_file, tag, sha, prev_tag, prev_sha, mode = sys.argv[1:]
p = Path(history_file)
p.parent.mkdir(parents=True, exist_ok=True)
entry = {
    "event": "rolled_back",
    "source": "server-deploy",
    "mode": mode,
    "tag": tag,
    "commit_sha": sha,
    "prev_tag": prev_tag,
    "prev_sha": prev_sha,
    "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
}
with p.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\n")
PY
  notify_telegram "OAS deploy FAILED for $TARGET_TAG; rolled back to $PREV_SHA (${PREV_TAG:-unknown})." 1
  set -e
}

log "Preparing deployment of $TARGET_TAG ($TARGET_SHA) from $REPO_SLUG..."

if [ "$DEPLOY_MODE" = "release" ]; then
  gh release download "$TARGET_TAG" \
    --repo "$REPO_SLUG" \
    --dir "$TMP_DIR" \
    --pattern "oas-frontend-static.tar.gz" \
    --pattern "deploy-manifest.json" \
    --pattern "SHA256SUMS.txt"

  (
    cd "$TMP_DIR"
    sha256sum -c SHA256SUMS.txt
  )

  MANIFEST_SHA="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit_sha"])' "$TMP_DIR/deploy-manifest.json")"
  if [[ "$TARGET_SHA" =~ ^[0-9a-f]{40}$ ]] && [ "$MANIFEST_SHA" != "$TARGET_SHA" ]; then
    die "Manifest commit_sha ($MANIFEST_SHA) does not match release targetCommitish ($TARGET_SHA)"
  fi
  TARGET_SHA="$MANIFEST_SHA"

  mkdir -p "$TMP_DIR/unpack"
  tar -C "$TMP_DIR/unpack" -xzf "$TMP_DIR/oas-frontend-static.tar.gz"
  [ -f "$TMP_DIR/unpack/static/index.html" ] || die "Invalid frontend archive: missing static/index.html"
fi

TS="$(date -u +%Y%m%d-%H%M%S)"
if [ -d "$DEPLOY_DIR/src/oas/transport/api/static" ]; then
  STATIC_BACKUP="$BACKUP_DIR/static-${PREV_SHA:0:7}-${TS}.tar.gz"
  tar -C "$DEPLOY_DIR/src/oas/transport/api" -czf "$STATIC_BACKUP" static
fi

RAW_DB_URL="$(read_env_setting "OAS_DATABASE_URL" "sqlite+aiosqlite:///./data/oas.db")"
if [[ "$RAW_DB_URL" == sqlite+aiosqlite:///* ]]; then
  DB_REL="${RAW_DB_URL#sqlite+aiosqlite:///}"
  if [[ "$DB_REL" = /* ]]; then
    DB_FILE_PATH="$DB_REL"
  else
    DB_FILE_PATH="$DEPLOY_DIR/$DB_REL"
  fi
  if [ -f "$DB_FILE_PATH" ]; then
    DB_BACKUP="$BACKUP_DIR/oas-${PREV_SHA:0:7}-${TS}.db"
    python3 - "$DB_FILE_PATH" "$DB_BACKUP" <<'PY'
import sqlite3, sys
src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path)
dst = sqlite3.connect(dst_path)
try:
    src.backup(dst)
finally:
    dst.close()
    src.close()
PY
    log "Backed up SQLite DB to $DB_BACKUP"
  fi
fi

git fetch --tags --prune origin
if [ "$DEPLOY_MODE" = "branch" ]; then
  git fetch origin "$DEPLOY_BRANCH"
fi

ROLLBACK_NEEDED=1
trap 'rollback_on_failure; cleanup' ERR

if ! git diff --quiet "$PREV_SHA" "$TARGET_SHA" -- requirements.lock vendor/ 2>/dev/null; then
  DEPS_CHANGED=1
fi

log "Checking out verified commit $TARGET_SHA..."
git checkout --detach "$TARGET_SHA"

if [ "$DEPLOY_MODE" = "release" ]; then
  rm -rf "$DEPLOY_DIR/src/oas/transport/api/static.next" "$DEPLOY_DIR/src/oas/transport/api/static.prev"
  cp -a "$TMP_DIR/unpack/static" "$DEPLOY_DIR/src/oas/transport/api/static.next"
  if [ -d "$DEPLOY_DIR/src/oas/transport/api/static" ]; then
    mv "$DEPLOY_DIR/src/oas/transport/api/static" "$DEPLOY_DIR/src/oas/transport/api/static.prev"
  fi
  mv "$DEPLOY_DIR/src/oas/transport/api/static.next" "$DEPLOY_DIR/src/oas/transport/api/static"
  rm -rf "$DEPLOY_DIR/src/oas/transport/api/static.prev"
else
  if command -v npm >/dev/null 2>&1; then
    npm --prefix "$DEPLOY_DIR/frontend" ci
    npm --prefix "$DEPLOY_DIR/frontend" run build
  fi
fi

if [ ! -x "$VENV_PY" ] || [ "$DEPS_CHANGED" -eq 1 ] || [ "$FORCE_DEPLOY" -eq 1 ]; then
  log "Syncing Python environment from requirements.lock..."
  SKIP_FRONTEND=1 SKIP_BROWSER_DOWNLOAD=1 bash "$DEPLOY_DIR/deploy/setup.sh"
  if [ "$INSTALL_PLAYWRIGHT_ON_CHANGE" = "1" ] && { [ ! -d "$DEPLOY_DIR/vendor/ms-playwright" ] || [ -z "$(ls -A "$DEPLOY_DIR/vendor/ms-playwright" 2>/dev/null)" ] || ! git diff --quiet "$PREV_SHA" "$TARGET_SHA" -- vendor/vendor-lock.json 2>/dev/null; }; then
    PLAYWRIGHT_BROWSERS_PATH="$DEPLOY_DIR/vendor/ms-playwright" "$VENV_PY" -m playwright install chromium
  fi
fi

log "Ensuring Alembic database migrations are at head..."
"$VENV_OAS" db upgrade

restart_services
verify_health

ROLLBACK_NEEDED=0

python3 - "$STATE_FILE" "$HISTORY_FILE" "$TARGET_TAG" "$TARGET_SHA" "$PREV_TAG" "$PREV_SHA" "$DEPLOY_MODE" <<'PY'
import json, sys
from datetime import datetime, timezone
from pathlib import Path

state_file, history_file, tag, sha, prev_tag, prev_sha, mode = sys.argv[1:]
now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
payload = {
    "tag": tag,
    "commit_sha": sha,
    "prev_tag": prev_tag,
    "prev_sha": prev_sha,
    "deployed_at_utc": now_utc,
}
state_path = Path(state_file)
state_path.parent.mkdir(parents=True, exist_ok=True)
state_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

hist_path = Path(history_file)
hist_path.parent.mkdir(parents=True, exist_ok=True)
entry = {
    "event": "deployed",
    "source": "server-deploy",
    "mode": mode,
    "tag": tag,
    "commit_sha": sha,
    "prev_tag": prev_tag,
    "prev_sha": prev_sha,
    "timestamp_utc": now_utc,
}
with hist_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\n")
PY

# Keep the most recent 5 DB and static backups
ls -1t "$BACKUP_DIR"/oas-*.db 2>/dev/null | tail -n +6 | xargs -r rm -f || true
ls -1t "$BACKUP_DIR"/static-*.tar.gz 2>/dev/null | tail -n +6 | xargs -r rm -f || true

log "Successfully deployed $TARGET_TAG ($TARGET_SHA)."
notify_telegram "OAS deployed $TARGET_TAG (${TARGET_SHA:0:7}) cleanly and passed health checks." 0
