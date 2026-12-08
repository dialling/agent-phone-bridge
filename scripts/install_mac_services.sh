#!/usr/bin/env bash
# Install macOS launchd agents so `ag-phone remote` and an optional SSH reverse tunnel
# stay running permanently in the background across logins and Wi-Fi switches.
#
# Usage:
#   ./scripts/install_mac_services.sh \
#     --sandbox "$HOME/Antigravity-Phone-Sandbox" \
#     --ssh-host my-server \
#     --remote-port 18787 \
#     --public-url "https://example.com/ag-phone"
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SANDBOX_ROOT="${AG_PHONE_SANDBOX_ROOT:-$HOME/Antigravity-Phone-Sandbox}"
LOCAL_PORT="8787"
SSH_HOST=""
REMOTE_PORT="18787"
PUBLIC_URL=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --sandbox) SANDBOX_ROOT="$2"; shift 2 ;;
    --local-port) LOCAL_PORT="$2"; shift 2 ;;
    --ssh-host) SSH_HOST="$2"; shift 2 ;;
    --remote-port) REMOTE_PORT="$2"; shift 2 ;;
    --public-url) PUBLIC_URL="$2"; shift 2 ;;
    *) echo "Unknown arg: $1" >&2; exit 1 ;;
  esac
done

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs" "$SANDBOX_ROOT"

if [[ -n "$PUBLIC_URL" ]]; then
  "$REPO_ROOT/.venv/bin/python" - "$REPO_ROOT/.harness/remote_bridge.json" "$PUBLIC_URL" <<'PY'
import json, os, sys
from pathlib import Path

cfg = Path(sys.argv[1])
pub = sys.argv[2].strip().rstrip("/")
cfg.parent.mkdir(parents=True, exist_ok=True)
data = json.loads(cfg.read_text(encoding="utf-8")) if cfg.exists() else {}
data["public_base_url"] = pub
cfg.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
os.chmod(cfg, 0o600)
PY
fi

UID_NUM="$(id -u)"
REMOTE_PLIST="$HOME/Library/LaunchAgents/com.antigravity.phone-remote.plist"
cat > "$REMOTE_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.antigravity.phone-remote</string>
  <key>WorkingDirectory</key>
  <string>${REPO_ROOT}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${REPO_ROOT}/.venv/bin/ag-phone</string>
    <string>remote</string>
    <string>--host</string>
    <string>0.0.0.0</string>
    <string>--port</string>
    <string>${LOCAL_PORT}</string>
    <string>--sandbox</string>
    <string>${SANDBOX_ROOT}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${HOME}/.local/node/bin:${HOME}/.local/bin:${HOME}/.bun/bin:${HOME}/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>3</integer>
  <key>StandardOutPath</key>
  <string>${HOME}/Library/Logs/antigravity-phone-remote.log</string>
  <key>StandardErrorPath</key>
  <string>${HOME}/Library/Logs/antigravity-phone-remote.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/${UID_NUM}" "$REMOTE_PLIST" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "$REMOTE_PLIST"
launchctl kickstart -k "gui/${UID_NUM}/com.antigravity.phone-remote"
echo "Installed & started launchd agent: com.antigravity.phone-remote"

if [[ -n "$SSH_HOST" ]]; then
  TUNNEL_PLIST="$HOME/Library/LaunchAgents/com.antigravity.phone-tunnel.plist"
  cat > "$TUNNEL_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.antigravity.phone-tunnel</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/ssh</string>
    <string>-N</string>
    <string>-o</string>
    <string>ExitOnForwardFailure=yes</string>
    <string>-o</string>
    <string>ServerAliveInterval=15</string>
    <string>-o</string>
    <string>ServerAliveCountMax=3</string>
    <string>-o</string>
    <string>TCPKeepAlive=yes</string>
    <string>-o</string>
    <string>BatchMode=yes</string>
    <string>-o</string>
    <string>ConnectTimeout=10</string>
    <string>-R</string>
    <string>127.0.0.1:${REMOTE_PORT}:127.0.0.1:${LOCAL_PORT}</string>
    <string>${SSH_HOST}</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>5</integer>
  <key>StandardOutPath</key>
  <string>${HOME}/Library/Logs/antigravity-phone-tunnel.log</string>
  <key>StandardErrorPath</key>
  <string>${HOME}/Library/Logs/antigravity-phone-tunnel.log</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/${UID_NUM}" "$TUNNEL_PLIST" 2>/dev/null || true
  launchctl bootstrap "gui/${UID_NUM}" "$TUNNEL_PLIST"
  launchctl kickstart -k "gui/${UID_NUM}/com.antigravity.phone-tunnel"
  echo "Installed & started launchd agent: com.antigravity.phone-tunnel -> ${SSH_HOST}:${REMOTE_PORT}"
fi
