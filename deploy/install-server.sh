#!/usr/bin/env bash
# Bare-metal Linux VPS installer for OAS v2.0 + pull-based GitHub CD (`gh` CLI + systemd).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

DEPLOY_DIR="$DEFAULT_DIR"
DEPLOY_USER="$(stat -c '%U' "$DEFAULT_DIR" 2>/dev/null || id -un)"
DEPLOY_GROUP=""
LOG_DIR=""
WORKERS=2
POLL_INTERVAL="2min"
ENABLE_TELEGRAM=0
ENABLE_SCHEDULER=1
ENABLE_WEBHOOK=0
SKIP_SETUP=0
SKIP_FRONTEND=0
SKIP_BROWSER_DOWNLOAD=0

usage() {
  cat <<'EOF'
Usage: sudo bash deploy/install-server.sh [options]
  --dir <path>              OAS repository root on server (default: parent of deploy/)
  --user <username>         Linux service user owning repo & gh auth (default: owner of --dir)
  --group <group>           Linux service group (default: primary group of --user)
  --log-dir <path>          Log directory (default: <dir>/logs)
  --workers <count>         Number of oas-worker@N instances (default: 2)
  --poll-interval <dur>     systemd timer interval for gh release polling (default: 2min)
  --enable-telegram         Enable and start oas-telegram.service
  --disable-scheduler       Do not enable oas-scheduler.service
  --enable-webhook          Enable and start oas-deploy-webhook.service (requires secret in .deploy.env)
  --skip-setup              Skip running deploy/setup.sh (venv/deps/migrations)
  --skip-frontend           Skip building frontend locally (use when deploying prebuilt release)
  --skip-browser-download   Skip downloading Playwright Chromium in deploy/setup.sh
  -h, --help                Show help
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dir) DEPLOY_DIR="${2:-}"; shift 2 ;;
    --user) DEPLOY_USER="${2:-}"; shift 2 ;;
    --group) DEPLOY_GROUP="${2:-}"; shift 2 ;;
    --log-dir) LOG_DIR="${2:-}"; shift 2 ;;
    --workers) WORKERS="${2:-2}"; shift 2 ;;
    --poll-interval) POLL_INTERVAL="${2:-2min}"; shift 2 ;;
    --enable-telegram) ENABLE_TELEGRAM=1; shift ;;
    --disable-scheduler) ENABLE_SCHEDULER=0; shift ;;
    --enable-webhook) ENABLE_WEBHOOK=1; shift ;;
    --skip-setup) SKIP_SETUP=1; shift ;;
    --skip-frontend) SKIP_FRONTEND=1; shift ;;
    --skip-browser-download) SKIP_BROWSER_DOWNLOAD=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: Please run install-server.sh as root or with sudo." >&2
  exit 1
fi

DEPLOY_DIR="$(cd "$DEPLOY_DIR" && pwd)"
id "$DEPLOY_USER" >/dev/null 2>&1 || { echo "ERROR: User '$DEPLOY_USER' does not exist." >&2; exit 1; }
if [ -z "$DEPLOY_GROUP" ]; then
  DEPLOY_GROUP="$(id -gn "$DEPLOY_USER")"
fi
if [ -z "$LOG_DIR" ]; then
  LOG_DIR="$DEPLOY_DIR/logs"
fi

for cmd in git gh python3 systemctl curl tar sha256sum flock visudo; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "ERROR: Missing required command '$cmd'." >&2; exit 1; }
done

run_as_user() {
  if [ "$DEPLOY_USER" = "root" ]; then
    "$@"
  else
    sudo -u "$DEPLOY_USER" -H "$@"
  fi
}

echo "==> Verifying GitHub CLI auth for user '$DEPLOY_USER'..."
if ! run_as_user gh auth status >/dev/null 2>&1; then
  echo "ERROR: gh CLI is not authenticated for '$DEPLOY_USER'." >&2
  echo "Run: sudo -u $DEPLOY_USER -H gh auth login" >&2
  exit 1
fi
run_as_user gh auth setup-git

echo "==> Preparing directories and config files under $DEPLOY_DIR..."
mkdir -p "$DEPLOY_DIR/data" "$DEPLOY_DIR/backups" "$LOG_DIR"
chown -R "$DEPLOY_USER:$DEPLOY_GROUP" "$DEPLOY_DIR/data" "$DEPLOY_DIR/backups" "$LOG_DIR"

if [ ! -f "$DEPLOY_DIR/.deploy.env" ]; then
  cp "$DEPLOY_DIR/deploy/deploy.env.example" "$DEPLOY_DIR/.deploy.env"
  chown "$DEPLOY_USER:$DEPLOY_GROUP" "$DEPLOY_DIR/.deploy.env"
  chmod 0600 "$DEPLOY_DIR/.deploy.env"
fi

if [ ! -f "$DEPLOY_DIR/.env" ]; then
  cp "$DEPLOY_DIR/.env.example" "$DEPLOY_DIR/.env"
  chown "$DEPLOY_USER:$DEPLOY_GROUP" "$DEPLOY_DIR/.env"
  chmod 0600 "$DEPLOY_DIR/.env"
  echo "NOTICE: Created $DEPLOY_DIR/.env from .env.example. Populate secrets with:"
  echo "  sudo -u $DEPLOY_USER -H $DEPLOY_DIR/.venv/bin/oas db keygen"
fi

chmod +x "$DEPLOY_DIR/deploy/setup.sh" "$DEPLOY_DIR/deploy/server-deploy.sh" "$DEPLOY_DIR/deploy/webhook-listener.py"

if [ "$SKIP_SETUP" -eq 0 ]; then
  echo "==> Running deploy/setup.sh (venv, locked Python deps, migrations)..."
  run_as_user env \
    SKIP_FRONTEND="$SKIP_FRONTEND" \
    SKIP_BROWSER_DOWNLOAD="$SKIP_BROWSER_DOWNLOAD" \
    bash "$DEPLOY_DIR/deploy/setup.sh"
fi

echo "==> Rendering systemd unit files into /etc/systemd/system/..."
RW_PATHS="$DEPLOY_DIR"
if [ "$LOG_DIR" != "$DEPLOY_DIR/logs" ]; then
  RW_PATHS="$DEPLOY_DIR $LOG_DIR"
fi

render_unit() {
  local src_file="$1"
  local dst_file="/etc/systemd/system/$(basename "$src_file")"
  python3 - "$src_file" "$dst_file" "$DEPLOY_USER" "$DEPLOY_GROUP" "$DEPLOY_DIR" "$LOG_DIR" "$RW_PATHS" "$POLL_INTERVAL" <<'PY'
import sys
from pathlib import Path

src, dst, user, group, app_dir, log_dir, rw_paths, poll = sys.argv[1:]
text = Path(src).read_text(encoding="utf-8")
text = text.replace("User=hermes", f"User={user}")
text = text.replace("Group=hermes", f"Group={group}")
text = text.replace("/home/hermes/toolbox24-ops/outreach-agent-os", app_dir)
text = text.replace("/home/hermes/toolbox24-ops/logs", log_dir)
text = text.replace("ReadWritePaths=/home/hermes/toolbox24-ops", f"ReadWritePaths={rw_paths}")
if user == "root":
    text = text.replace("ProtectHome=read-only", "ProtectHome=false")
if Path(src).name == "oas-deploy.timer":
    text = text.replace("OnUnitActiveSec=2min", f"OnUnitActiveSec={poll}")
Path(dst).write_text(text, encoding="utf-8")
PY
  chmod 0644 "$dst_file"
}

for unit in \
  "$DEPLOY_DIR/deploy/systemd/oas-api.service" \
  "$DEPLOY_DIR/deploy/systemd/oas-mcp.service" \
  "$DEPLOY_DIR/deploy/systemd/oas-worker@.service" \
  "$DEPLOY_DIR/deploy/systemd/oas-telegram.service" \
  "$DEPLOY_DIR/deploy/systemd/oas-scheduler.service" \
  "$DEPLOY_DIR/deploy/systemd/oas-deploy.service" \
  "$DEPLOY_DIR/deploy/systemd/oas-deploy.timer" \
  "$DEPLOY_DIR/deploy/systemd/oas-deploy-webhook.service"
do
  render_unit "$unit"
done

if [ "$DEPLOY_USER" != "root" ]; then
  echo "==> Configuring least-privilege sudoers rule (/etc/sudoers.d/oas-deploy)..."
  SYSTEMCTL_BIN="$(command -v systemctl)"
  SUDOERS_TMP="$(mktemp)"
  {
    echo "# Managed by OAS install-server.sh: allow $DEPLOY_USER to manage OAS units without password"
    UNITS=(oas-api.service oas-mcp.service oas-telegram.service oas-scheduler.service)
    for i in $(seq 1 8); do
      UNITS+=("oas-worker@${i}.service")
    done
    for u in "${UNITS[@]}"; do
      echo "$DEPLOY_USER ALL=(root) NOPASSWD: $SYSTEMCTL_BIN restart $u, $SYSTEMCTL_BIN stop $u, $SYSTEMCTL_BIN start $u, $SYSTEMCTL_BIN is-active --quiet $u"
    done
    echo "$DEPLOY_USER ALL=(root) NOPASSWD: $SYSTEMCTL_BIN start --no-block oas-deploy.service"
  } > "$SUDOERS_TMP"
  chmod 0440 "$SUDOERS_TMP"
  visudo -cf "$SUDOERS_TMP"
  mv "$SUDOERS_TMP" /etc/sudoers.d/oas-deploy
fi

systemctl daemon-reload

echo "==> Enabling and starting core OAS systemd services..."
systemctl enable --now oas-api.service oas-mcp.service

for idx in $(seq 1 "$WORKERS"); do
  systemctl enable --now "oas-worker@${idx}.service"
done

if [ "$ENABLE_SCHEDULER" -eq 1 ]; then
  systemctl enable --now oas-scheduler.service
fi

if [ "$ENABLE_TELEGRAM" -eq 1 ]; then
  systemctl enable --now oas-telegram.service
fi

echo "==> Enabling pull-based GitHub Release polling timer (oas-deploy.timer)..."
systemctl enable --now oas-deploy.timer

if [ "$ENABLE_WEBHOOK" -eq 1 ]; then
  systemctl enable --now oas-deploy-webhook.service
fi

echo ""
echo "OAS bare-metal server setup complete!"
echo "  App directory : $DEPLOY_DIR"
echo "  Service user  : $DEPLOY_USER:$DEPLOY_GROUP"
echo "  Deploy timer  : oas-deploy.timer (every $POLL_INTERVAL via gh CLI)"
echo "  Manual deploy : sudo -u $DEPLOY_USER -H bash $DEPLOY_DIR/deploy/server-deploy.sh"
echo "  Rollback      : sudo -u $DEPLOY_USER -H bash $DEPLOY_DIR/deploy/server-deploy.sh --rollback"
echo "  Timer logs    : journalctl -u oas-deploy.service -f"
