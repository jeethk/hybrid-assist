#!/usr/bin/env bash
# Hybrid Assist installer.
# Author: Jeethendra Kumar (https://github.com/jeethk/hybrid-assist). MIT License.
#
#   ./install.sh              interactive install as a Claude Code plugin (recommended)
#   ./install.sh --yes        non-interactive: local-only, defaults everywhere
#   ./install.sh --manual     register only the MCP server (no skills) with `claude mcp add`
#   ./install.sh --check      run checks only; change nothing
#   ./install.sh --uninstall  remove the plugin/MCP registration and CLI link (keeps config and traces)
#
# Changes it makes, each one announced first:
#   - adds a local plugin marketplace and installs the hybrid-assist plugin in Claude Code (user scope)
#   - optionally stores hosted-provider options (the API key goes to Claude Code's secure storage)
#   - creates ~/.config/hybrid-assist/config.toml from the template if missing
#   - optionally links the `hybrid-assist` CLI into ~/.local/bin
# Nothing is installed with pip; the runtime needs only Python >= 3.11.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN="hybrid-assist"
MARKET="hybrid-assist-local"
PLUGIN_ID="$PLUGIN@$MARKET"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/hybrid-assist"
BIN_LINK="$HOME/.local/bin/hybrid-assist"

YES=0; MODE=plugin; ACTION=install
for arg in "$@"; do
  case "$arg" in
    --yes|-y) YES=1 ;;
    --manual) MODE=manual ;;
    --check) ACTION=check ;;
    --uninstall) ACTION=uninstall ;;
    -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$*"; }
warn() { printf '  \033[33mWARN\033[0m %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$*"; }
ask()  { # ask "question" default(y/n)
  local q="$1" def="$2" reply
  if [ "$YES" = 1 ]; then [ "$def" = y ]; return; fi
  read -r -p "  $q [$( [ "$def" = y ] && echo Y/n || echo y/N )] " reply || true
  reply="${reply:-$def}"; [[ "$reply" =~ ^[Yy] ]]
}

# shellcheck source=scripts/find_python.sh
source "$ROOT/scripts/find_python.sh"

# ---------------------------------------------------------------- uninstall
if [ "$ACTION" = uninstall ]; then
  bold "Uninstalling Hybrid Assist"
  if command -v claude >/dev/null 2>&1; then
    claude plugin uninstall "$PLUGIN_ID" >/dev/null 2>&1 && ok "plugin uninstalled" || warn "plugin was not installed"
    claude plugin marketplace remove "$MARKET" >/dev/null 2>&1 && ok "marketplace removed" || true
    claude mcp remove --scope user "$PLUGIN" >/dev/null 2>&1 && ok "manual MCP registration removed" || true
  fi
  if [ -L "$BIN_LINK" ]; then rm "$BIN_LINK"; ok "removed $BIN_LINK"; fi
  echo "  Kept: $CONFIG_DIR and ${XDG_STATE_HOME:-$HOME/.local/state}/hybrid-assist (delete them by hand if you want)."
  exit 0
fi

# ------------------------------------------------------------------- checks
VERSION="$(grep -o '"version": *"[^"]*"' "$ROOT/.claude-plugin/plugin.json" | head -1 | cut -d'"' -f4)"
bold "Hybrid Assist $VERSION by Jeethendra Kumar"
echo "  https://github.com/jeethk/hybrid-assist"
echo
bold "1. Checking requirements"
PY="$(find_python)" || { fail "Python 3.11+ not found. Install python3.11 or newer."; exit 1; }
ok "Python: $("$PY" --version 2>&1) ($PY)"

if "$PY" -m unittest discover -s "$ROOT/tests" -t "$ROOT/tests" >/tmp/hybrid-assist-tests.$$ 2>&1; then
  ok "self-test: $(grep -Eo 'Ran [0-9]+ tests' /tmp/hybrid-assist-tests.$$) passed"
else
  fail "self-test failed:"; tail -20 /tmp/hybrid-assist-tests.$$; rm -f /tmp/hybrid-assist-tests.$$; exit 1
fi
rm -f /tmp/hybrid-assist-tests.$$

probe_ollama() { curl -fsS --max-time 3 "$1/api/version" >/dev/null 2>&1; }
OLLAMA_URL="${HYBRID_ASSIST_OLLAMA_BASE_URL:-http://127.0.0.1:11434}"
if ! probe_ollama "$OLLAMA_URL"; then
  # WSL with Ollama on Windows: try the Windows host.
  if grep -qi microsoft /proc/version 2>/dev/null; then
    WIN_HOST="$(ip route show default 2>/dev/null | awk '{print $3; exit}')"
    if [ -n "$WIN_HOST" ] && probe_ollama "http://$WIN_HOST:11434"; then
      OLLAMA_URL="http://$WIN_HOST:11434"
    fi
  fi
fi
if probe_ollama "$OLLAMA_URL"; then
  ok "Ollama reachable at $OLLAMA_URL"
  MODELS="$(curl -fsS --max-time 5 "$OLLAMA_URL/api/tags" | "$PY" -c 'import sys,json; print(" ".join(m["name"] for m in json.load(sys.stdin).get("models",[])))')"
  if [ -n "$MODELS" ]; then ok "models: $MODELS"; else warn "no models installed; run e.g. 'ollama pull qwen3.5:9b'"; fi
else
  warn "Ollama not reachable at $OLLAMA_URL. Start it (ollama serve) or set the URL later in plugin options."
fi

HAVE_CLAUDE=0
if command -v claude >/dev/null 2>&1; then HAVE_CLAUDE=1; ok "Claude Code: $(claude --version 2>/dev/null | head -1)"; else warn "claude CLI not found; only the terminal CLI will be set up"; fi

if [ "$HAVE_CLAUDE" = 1 ]; then
  if claude plugin validate "$ROOT" >/tmp/hybrid-assist-validate.$$ 2>&1; then ok "plugin manifest valid"; else fail "plugin manifest invalid:"; cat /tmp/hybrid-assist-validate.$$; rm -f /tmp/hybrid-assist-validate.$$; exit 1; fi
  rm -f /tmp/hybrid-assist-validate.$$
fi

if [ "$ACTION" = check ]; then echo; bold "Checks finished; nothing was changed."; exit 0; fi

# -------------------------------------------------------------------- config
bold "2. User configuration"
if [ -f "$CONFIG_DIR/config.toml" ]; then
  ok "keeping existing $CONFIG_DIR/config.toml"
else
  mkdir -p "$CONFIG_DIR"
  cp "$ROOT/config/config.example.toml" "$CONFIG_DIR/config.toml"
  ok "created $CONFIG_DIR/config.toml (all settings commented out = defaults)"
fi

# --------------------------------------------------------------- Claude Code
if [ "$HAVE_CLAUDE" = 1 ]; then
  bold "3. Registering with Claude Code ($MODE mode, user scope)"
  if [ "$MODE" = plugin ]; then
    if claude plugin marketplace list 2>/dev/null | grep -q "$MARKET"; then
      claude plugin marketplace update "$MARKET" >/dev/null 2>&1 || true
      ok "marketplace '$MARKET' already added (refreshed)"
    else
      claude plugin marketplace add "$ROOT" >/dev/null && ok "added marketplace '$MARKET' from $ROOT"
    fi
    if claude plugin list 2>/dev/null | grep -q "$PLUGIN_ID"; then
      claude plugin update "$PLUGIN_ID" >/dev/null 2>&1 || true
      ok "plugin already installed (updated)"
    else
      claude plugin install "$PLUGIN_ID" --config "ollama_base_url=$OLLAMA_URL" >/dev/null && ok "installed $PLUGIN_ID"
    fi

    if ask "Configure a hosted provider for automatic escalation now? (you can do it later in /plugin)" n; then
      read -r -p "    Provider name (label, e.g. freellmapi, kilo) [default]: " H_NAME; H_NAME="${H_NAME:-default}"
      read -r -p "    API type (openai|anthropic) [openai]: " H_TYPE; H_TYPE="${H_TYPE:-openai}"
      read -r -p "    Base URL (e.g. https://host/v1): " H_URL
      read -r -p "    Model id: " H_MODEL
      read -r -s -p "    API key (hidden): " H_KEY; echo
      # The key travels on stdin to Claude Code's secure storage: never in argv, files or shell history.
      H_NAME="$H_NAME" H_TYPE="$H_TYPE" H_URL="$H_URL" H_MODEL="$H_MODEL" H_KEY="$H_KEY" OLLAMA_URL="$OLLAMA_URL" "$PY" -c '
import json, os
print(json.dumps({
  "hosted_enabled": "true", "hosted_name": os.environ["H_NAME"], "hosted_api_type": os.environ["H_TYPE"],
  "hosted_base_url": os.environ["H_URL"], "hosted_model": os.environ["H_MODEL"], "hosted_api_key": os.environ["H_KEY"],
}))' | claude plugin configure "$PLUGIN_ID" --values-stdin >/dev/null && ok "hosted provider '$H_NAME' saved (key in secure storage)"
      unset H_KEY
      echo "    Hosted use still needs a workspace policy that allows it: run 'hybrid-assist policy init' in a project."
    else
      ok "local-only (hosted escalation disabled)"
    fi
  else
    claude mcp remove --scope user "$PLUGIN" >/dev/null 2>&1 || true
    claude mcp add --scope user -e "HYBRID_ASSIST_OLLAMA_BASE_URL=$OLLAMA_URL" "$PLUGIN" -- bash "$ROOT/scripts/run_mcp.sh" >/dev/null
    ok "MCP server registered (manual mode: no skills; hosted settings via env vars or config.toml)"
  fi
fi

# ------------------------------------------------------------------- CLI link
bold "4. Terminal CLI"
chmod +x "$ROOT/scripts/hybrid-assist" "$ROOT/scripts/run_mcp.sh"
if [ -e "$BIN_LINK" ] && [ "$(readlink -f "$BIN_LINK")" = "$ROOT/scripts/hybrid-assist" ]; then
  ok "hybrid-assist already linked at $BIN_LINK"
elif ask "Link the 'hybrid-assist' command into ~/.local/bin?" y; then
  mkdir -p "$(dirname "$BIN_LINK")"
  ln -sf "$ROOT/scripts/hybrid-assist" "$BIN_LINK"
  ok "linked $BIN_LINK"
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) warn "~/.local/bin is not on your PATH";; esac
else
  ok "skipped; run it as $ROOT/scripts/hybrid-assist"
fi

# ---------------------------------------------------------------- benchmark
if [ "$YES" = 0 ] && probe_ollama "$OLLAMA_URL" && ask "Benchmark local models now to record verified capabilities? (several minutes)" n; then
  HYBRID_ASSIST_OLLAMA_BASE_URL="$OLLAMA_URL" "$ROOT/scripts/hybrid-assist" benchmark || warn "benchmark failed"
fi

echo
bold "Done. Next steps"
if [ "${HAVE_CLAUDE:-0}" = 1 ]; then
cat <<EOF
  1. Restart Claude Code (or run /mcp to reconnect) so it loads the plugin.
  2. In Claude Code:  /hybrid-assist:status
  3. Try it:          "Use hybrid-assist to write pytest tests for src/<file>.py"
  4. Per project (optional): hybrid-assist policy init   # data policy; needed for hosted escalation
  5. Terminal:        hybrid-assist status | hybrid-assist delegate "..." -t code_generation -f file.py
EOF
else
cat <<EOF
  Claude Code was not found, so only the terminal CLI is set up. It runs your local models directly:
  1. Check:           hybrid-assist status
  2. Try it:          hybrid-assist delegate "Root cause?" -t log_analysis -f logs/app.log
  3. Per project (optional): hybrid-assist policy init   # data policy; needed for hosted models
  4. Hosted models (optional): see "Use it without Claude" in README.md ([[hosted]] in ~/.config/hybrid-assist/config.toml)
  Install Claude Code later and run ./install.sh again to add the plugin.
EOF
fi
