#!/usr/bin/env bash
# pairtab/mcp/install.sh [--url URL] [--token TOKEN]
# --token is PAIRTAB_API_TOKEN, sent as X-Pairtab-Token.
# Restart Claude Code after changing --url.
# PAIRTAB_MCP_PYTHON (default python3), PAIRTAB_MCP_VENV (default ~/.local/share/pairtab-mcp/venv).

set -euo pipefail

MCP_DIR="$(cd "$(dirname "$0")" && pwd)"
URL="${PAIRTAB_URL:-http://127.0.0.1:9100}"
TOKEN="${PAIRTAB_TOKEN:-}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --url) URL="$2"; shift 2 ;;
    --token) TOKEN="$2"; shift 2 ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
URL="${URL%/}"
PY="${PAIRTAB_MCP_PYTHON:-python3}"
VENV="${PAIRTAB_MCP_VENV:-$HOME/.local/share/pairtab-mcp/venv}"
SKILL_DIR="$HOME/.claude/skills/pairtab"

step() { printf '\n==> %s\n' "$*"; }
command -v claude >/dev/null || { echo "claude CLI not found on PATH" >&2; exit 1; }

step "Installing the MCP into $VENV"
if [[ ! -x "$VENV/bin/python" ]] && ! "$PY" -m venv "$VENV"; then
  echo "ERROR: $PY -m venv failed. On Debian/Ubuntu: sudo apt install python3-venv" >&2
  exit 1
fi
"$VENV/bin/python" -m pip install -q --upgrade pip
# Pre-0.4.0 package name.
"$VENV/bin/python" -m pip uninstall -q -y pairtab >/dev/null 2>&1 || true
"$VENV/bin/python" -m pip install -q -e "$MCP_DIR"
"$VENV/bin/python" -c "import importlib.metadata as m; print('    pairtab-mcp', m.version('pairtab-mcp'))"

step "Registering MCP server 'pairtab' -> $URL"
claude mcp remove pairtab -s user >/dev/null 2>&1 || true
args=(-e "PAIRTAB_URL=$URL")
[[ -n "$TOKEN" ]] && args+=(-e "PAIRTAB_TOKEN=$TOKEN")
claude mcp add pairtab -s user "${args[@]}" -- "$VENV/bin/python" -m pairtab

step "Installing skill at $SKILL_DIR"
mkdir -p "$SKILL_DIR"
ln -sfn "$MCP_DIR/SKILL.md" "$SKILL_DIR/SKILL.md"
echo "    $SKILL_DIR/SKILL.md -> $MCP_DIR/SKILL.md"

step "Checking $URL/ready"
if curl -fsS --max-time 5 "$URL/ready" >/dev/null 2>&1; then
  echo "    Pairtab API is up"
else
  echo "    WARN: $URL/ready did not answer; start the stack (./build_and_run.sh) or check --url" >&2
fi

echo
echo "Done. Restart Claude Code to load the pairtab tools."
