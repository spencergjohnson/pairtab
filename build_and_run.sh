#!/usr/bin/env bash
# ./build_and_run.sh             # build + up
# ./build_and_run.sh --no-build  # up only
# ./build_and_run.sh --no-mcp    # skip the MCP install
# docker compose build --build-arg CHROME_VERSION=<version> browser-image

set -euo pipefail
cd "$(dirname "$0")"

step() { printf '\n==> %s\n' "$*"; }

INSTALL_MCP=1
BUILD=1
for arg in "$@"; do
  case "$arg" in
    --no-mcp) INSTALL_MCP=0 ;;
    --no-build) BUILD=0 ;;
    -h|--help)
      sed -n '2,5p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg (see --help)" >&2
      exit 2
      ;;
  esac
done

for cmd in docker curl; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: $cmd is required but not installed." >&2
    exit 1
  fi
done
if ! docker compose version >/dev/null 2>&1; then
  echo "ERROR: Docker Compose v2 (docker compose) is required." >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "ERROR: cannot reach the Docker daemon. Is Docker running?" >&2
  if [[ "$(uname -s)" == Linux ]]; then
    echo "       If it is: sudo usermod -aG docker \$USER, then log out and back in." >&2
  fi
  exit 1
fi

if [[ ! -f .env && -f .env.example ]]; then
  step "Creating .env from .env.example (edit secrets as needed)"
  cp .env.example .env
fi

if [[ ! -f config.yaml ]]; then
  step "Creating config.yaml from config.example.yaml"
  cp config.example.yaml config.yaml
fi

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

# Docker daemon needs an absolute bind-mount path.
export PAIRTAB_PROFILES_ROOT_ABS="${PAIRTAB_PROFILES_ROOT_ABS:-$(pwd)/.profiles}"
export SESSION_RECORDINGS_ROOT_ABS="${SESSION_RECORDINGS_ROOT_ABS:-$(pwd)/session_recordings}"
mkdir -p "$PAIRTAB_PROFILES_ROOT_ABS" "$SESSION_RECORDINGS_ROOT_ABS"

if [[ "$BUILD" -eq 1 ]]; then
  # BuildKit's TTY bars garble pip and npm output.
  export BUILDKIT_PROGRESS=plain
  step "Building browser-image + orchestrator + dashboard"
  docker compose build browser-image orchestrator dashboard

  step "Stopping previous compose services"
  docker compose down --remove-orphans
fi

step "Starting browser-image pin + orchestrator + dashboard"
docker compose up -d

step "Waiting for orchestrator /ready (timeout 90s)"
deadline=$(( $(date +%s) + 90 ))
ready=0
while [ "$(date +%s)" -lt "$deadline" ]; do
  if curl -fsS --max-time 2 http://127.0.0.1:9100/ready >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done

if [ "$ready" -ne 1 ]; then
  echo
  echo "ERROR: orchestrator did not become ready within 90s." >&2
  echo "Last 40 lines of orchestrator logs:" >&2
  docker compose logs --tail=40 orchestrator >&2 || true
  if [[ "$(uname -s)" == Darwin ]]; then
    echo >&2
    echo "On macOS, Docker Desktop host networking must be on:" >&2
    echo "  Settings > Resources > Network > Enable host networking, then rerun." >&2
  fi
  exit 1
fi

if [[ "$INSTALL_MCP" -eq 1 ]]; then
  if command -v claude >/dev/null 2>&1; then
    step "Installing Pairtab MCP + skill for Claude Code"
    mcp_args=(--url "${PAIRTAB_URL:-http://127.0.0.1:9100}")
    if [[ -n "${PAIRTAB_API_TOKEN:-}" ]]; then
      mcp_args+=(--token "$PAIRTAB_API_TOKEN")
    fi
    ./mcp/install.sh "${mcp_args[@]}" \
      || echo "    WARN: mcp/install.sh failed (continuing)" >&2
  else
    echo "    claude CLI not found; skipping MCP install (see README)"
  fi
fi

dash_query=""
token_hdr=""
if [[ -n "${PAIRTAB_API_TOKEN:-}" ]]; then
  dash_query="?token=<PAIRTAB_API_TOKEN>"
  # shellcheck disable=SC2016
  token_hdr=' -H "X-Pairtab-Token: $PAIRTAB_API_TOKEN"'
fi

dash_ok=0
if curl -fsS --max-time 2 -o /dev/null http://127.0.0.1:9001/ 2>/dev/null; then
  dash_ok=1
fi

cat <<EOF

Pairtab is up.

  Dashboard (pool, live view / takeover, recordings)
    http://127.0.0.1:9001/${dash_query}
$(if [[ "$dash_ok" -eq 1 ]]; then echo "    status: reachable"; else echo "    status: starting; check docker compose logs dashboard"; fi)

  API
    http://127.0.0.1:9100/
    health:  http://127.0.0.1:9100/health
    ready:   http://127.0.0.1:9100/ready
    status:  http://127.0.0.1:9100/v1/status
    docs:    http://127.0.0.1:9100/docs

  Profiles on disk
    ${PAIRTAB_PROFILES_ROOT_ABS}

  Quick checks
    curl -s${token_hdr} http://127.0.0.1:9100/v1/status
    curl -s${token_hdr} http://127.0.0.1:9100/v1/profiles
    docker compose logs -f orchestrator

EOF

docker compose ps
