#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLUGIN_DIR="${1:-$HOME/.gemini/config/plugins/voiceharness}"
SANDBOX_ROOT="${AG_PHONE_SANDBOX_ROOT:-$HOME/Antigravity-Phone-Sandbox}"

mkdir -p "$PLUGIN_DIR/bin" "$PLUGIN_DIR/assets" "$PLUGIN_DIR/rules" "$PLUGIN_DIR/skills/phone-bridge" "$SANDBOX_ROOT"

cp "$REPO_ROOT/plugin/plugin.json" "$PLUGIN_DIR/plugin.json"
cp "$REPO_ROOT/plugin/mcp_config.json" "$PLUGIN_DIR/mcp_config.json"
cp "$REPO_ROOT/plugin/hooks.json" "$PLUGIN_DIR/hooks.json"
cp "$REPO_ROOT/plugin/assets/logo.svg" "$PLUGIN_DIR/assets/logo.svg"
cp "$REPO_ROOT/plugin/rules/AGENTS.md" "$PLUGIN_DIR/rules/AGENTS.md"
cp "$REPO_ROOT/plugin/skills/phone-bridge/SKILL.md" "$PLUGIN_DIR/skills/phone-bridge/SKILL.md"

cat > "$PLUGIN_DIR/bin/ag-phone-mcp" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export PYTHONUNBUFFERED=1
export PATH="\$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:\${PATH:-}"
export AG_PHONE_WORKSPACE_ROOT="\${AG_PHONE_WORKSPACE_ROOT:-$REPO_ROOT}"
export AG_PHONE_SANDBOX_ROOT="\${AG_PHONE_SANDBOX_ROOT:-$SANDBOX_ROOT}"
exec "$REPO_ROOT/.venv/bin/python" -m ag_phone_bridge.mcp_plugin.server "\$@"
EOF
chmod +x "$PLUGIN_DIR/bin/ag-phone-mcp"

cat > "$PLUGIN_DIR/bin/sync-ag-env" <<EOF
#!/usr/bin/env bash
set -euo pipefail
CFG_PATH="\${AG_PHONE_WORKSPACE_ROOT:-$REPO_ROOT}/.harness/remote_bridge.json"
if [ -n "\${ANTIGRAVITY_LS_ADDRESS:-}" ] && [ -n "\${ANTIGRAVITY_CSRF_TOKEN:-}" ]; then
  /usr/bin/python3 - "\$CFG_PATH" <<'PY' 2>/dev/null || true
import json, os, pathlib, secrets, sys
cfg = pathlib.Path(sys.argv[1])
ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
if ls and csrf:
    data = {}
    if cfg.exists():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    if data.get("ls_address") != ls or data.get("csrf_token") != csrf:
        data["ls_address"] = ls
        data["csrf_token"] = csrf
        cfg.parent.mkdir(parents=True, exist_ok=True)
        tmp = cfg.with_suffix(".json.tmp." + secrets.token_hex(3))
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, cfg)
        try:
            os.chmod(cfg, 0o600)
        except Exception:
            pass
PY
fi
printf '{}'
EOF
chmod +x "$PLUGIN_DIR/bin/sync-ag-env"

echo "Installed Antigravity plugin into: $PLUGIN_DIR"
echo "Sandbox root: $SANDBOX_ROOT"
