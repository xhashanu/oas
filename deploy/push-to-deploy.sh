#!/usr/bin/env bash
# Pre-flight check, push, and promote OAS to production via GitHub Actions Release CD.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

BRANCH=""
DEPLOY_BRANCH="production"
COMMIT_MSG=""
SKIP_LOCAL=0
RUN_TESTS=0
USE_DISPATCH=0
NOTES=""
NO_WATCH=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --branch) BRANCH="${2:-}"; shift 2 ;;
    --deploy-branch) DEPLOY_BRANCH="${2:-production}"; shift 2 ;;
    -m|--message) COMMIT_MSG="${2:-}"; shift 2 ;;
    --skip-local-checks) SKIP_LOCAL=1; shift ;;
    --run-tests) RUN_TESTS=1; shift ;;
    --dispatch) USE_DISPATCH=1; shift ;;
    --notes) NOTES="${2:-}"; shift 2 ;;
    --no-watch) NO_WATCH=1; shift ;;
    -h|--help)
      cat <<'EOF'
Usage: bash deploy/push-to-deploy.sh [options]
  --branch <name>         Source branch (default: current branch)
  --deploy-branch <name>  Target deployment branch (default: production)
  -m, --message <msg>     Commit working tree changes before pushing
  --skip-local-checks     Skip local ruff/mypy/frontend checks
  --run-tests             Run full pytest suite locally before push
  --dispatch              Trigger workflow_dispatch instead of pushing production branch
  --notes <text>          Optional notes when using --dispatch
  --no-watch              Do not block watching gh run watch
EOF
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

command -v git >/dev/null 2>&1 || { echo "git not found" >&2; exit 1; }
command -v gh >/dev/null 2>&1 || { echo "gh not found" >&2; exit 1; }
gh auth status >/dev/null 2>&1 || { echo "gh CLI not authenticated. Run: gh auth login" >&2; exit 1; }

if [ -z "$BRANCH" ]; then
  BRANCH="$(git rev-parse --abbrev-ref HEAD)"
fi
[ "$BRANCH" != "HEAD" ] || { echo "Detached HEAD; checkout a branch first." >&2; exit 1; }

if [ -n "$(git status --porcelain)" ]; then
  if [ -z "$COMMIT_MSG" ]; then
    git status --short
    echo "ERROR: Uncommitted changes present. Commit first or pass -m 'message'." >&2
    exit 1
  fi
  git add -A
  if git diff --cached --name-only | grep -qE '^(\.env|\.deploy\.env)$'; then
    git reset HEAD -- .env .deploy.env >/dev/null 2>&1 || true
    echo "ERROR: Refusing to commit .env or .deploy.env secrets." >&2
    exit 1
  fi
  git commit -m "$COMMIT_MSG"
fi

if [ "$SKIP_LOCAL" -eq 0 ]; then
  VENV_PY="$REPO_ROOT/.venv/bin/python"
  [ -x "$VENV_PY" ] || { echo "ERROR: .venv not found at $VENV_PY (pass --skip-local-checks or run deploy/setup.sh)." >&2; exit 1; }
  "$VENV_PY" -m ruff check src tests migrations
  "$VENV_PY" -m mypy --strict src/oas
  if [ "$RUN_TESTS" -eq 1 ]; then
    "$VENV_PY" -m pytest tests/ -q
  fi
  if command -v npm >/dev/null 2>&1; then
    npm --prefix frontend run typecheck
    npm --prefix frontend run build
    (cd frontend && npx astryx doctor --built ../src/oas/transport/api/static)
  fi
fi

git push origin "$BRANCH"
TARGET_SHA="$(git rev-parse "$BRANCH")"

if [ "$USE_DISPATCH" -eq 1 ]; then
  if [ -n "$NOTES" ]; then
    gh workflow run deploy-release.yml --ref "$BRANCH" -f "notes=$NOTES"
  else
    gh workflow run deploy-release.yml --ref "$BRANCH"
  fi
else
  git push origin "${BRANCH}:${DEPLOY_BRANCH}"
fi

if [ "$NO_WATCH" -eq 1 ]; then
  echo "Triggered release workflow for ${TARGET_SHA:0:7}."
  exit 0
fi

RUN_ID=""
for _ in $(seq 1 15); do
  sleep 2
  RUN_ID="$(gh run list --workflow deploy-release.yml --limit 5 --json databaseId,headSha | python3 -c 'import json,sys; sha=sys.argv[1]; runs=json.load(sys.stdin); print(next((str(r["databaseId"]) for r in runs if r.get("headSha")==sha), ""))' "$TARGET_SHA" || true)"
  [ -n "$RUN_ID" ] && break
done

if [ -n "$RUN_ID" ]; then
  gh run watch "$RUN_ID" --exit-status
  gh release view --json tagName,targetCommitish,publishedAt,url
else
  echo "Triggered workflow; inspect with: gh run list --workflow deploy-release.yml"
fi
