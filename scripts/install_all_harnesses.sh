#!/usr/bin/env bash
# Register Phone Bridge MCP server & Skill into all detected AgentHarnesses on this machine
# (Codex, DeepSeek Harness dsh, WorkBuddy AI / WorkBuddy, Claude Code, Cursor, plus Antigravity).
#
# Usage:
#   ./scripts/install_all_harnesses.sh              # auto-detect & install all
#   ./scripts/install_all_harnesses.sh codex        # install into a specific harness
#   ./scripts/install_all_harnesses.sh generic      # print generic MCP JSON/TOML/YAML snippets
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${1:-all}"
SANDBOX_ROOT="${AG_PHONE_SANDBOX_ROOT:-$HOME/Antigravity-Phone-Sandbox}"

"$REPO_ROOT/.venv/bin/ag-phone" --workspace "$REPO_ROOT" install-harness \
  --target "$TARGET" \
  --sandbox "$SANDBOX_ROOT"
