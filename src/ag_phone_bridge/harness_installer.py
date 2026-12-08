from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SERVER_NAME = "phone_bridge"


def _skill_markdown() -> str:
    repo_skill = Path(__file__).resolve().parents[2] / "plugin" / "skills" / "phone-bridge" / "SKILL.md"
    if repo_skill.exists():
        return repo_skill.read_text(encoding="utf-8")
    return (
        "---\n"
        "name: phone-bridge\n"
        "description: >-\n"
        "  Bridge USB Type-C phones (Android ADB & iPhone usbmux/AFC) and remote mobile control\n"
        "  into isolated sandbox folders for any MCP-compatible Agent Harness.\n"
        "---\n\n"
        "# Phone Bridge MCP Skill\n\n"
        "- Call `phone_detect_usb` to check USB Type-C Android/iPhone devices.\n"
        "- Call `phone_read_context(mode=\"screen\")` for live phone screen capture + offline OCR.\n"
        "- Call `phone_list_files(category=...)` and `phone_pull_file` into `sandbox_open_task_folder`.\n"
    )


def ensure_mcp_launcher(workspace_root: Path, sandbox_root: Path) -> Path:
    """Create a portable, self-contained stdio MCP launcher script executable by any Agent Harness."""
    ws = workspace_root.expanduser().resolve()
    sb = sandbox_root.expanduser().resolve()
    sb.mkdir(parents=True, exist_ok=True)
    launcher = ws / ".harness" / "bin" / "ag-phone-mcp"
    launcher.parent.mkdir(parents=True, exist_ok=True)

    py_bin = ws / ".venv" / "bin" / "python"
    if not py_bin.exists():
        py_bin = Path(sys.executable).resolve()

    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "export PYTHONUNBUFFERED=1\n"
        'export PATH="$HOME/.local/node/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:${PATH:-}"\n'
        f'export AG_PHONE_WORKSPACE_ROOT="${{AG_PHONE_WORKSPACE_ROOT:-{ws}}}"\n'
        f'export AG_PHONE_SANDBOX_ROOT="${{AG_PHONE_SANDBOX_ROOT:-{sb}}}"\n'
        f'exec "{py_bin}" -m ag_phone_bridge.mcp_plugin.server "$@"\n'
    )
    launcher.write_text(script, encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


def _backup_once(path: Path) -> None:
    if path.exists():
        bak = path.with_suffix(path.suffix + ".ag-phone.bak")
        if not bak.exists():
            try:
                shutil.copy2(path, bak)
            except Exception:
                pass


def _write_skill(skill_dir: Path, dry_run: bool = False) -> str:
    target = skill_dir / "phone-bridge" / "SKILL.md"
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_skill_markdown(), encoding="utf-8")
    return str(target)


def _merge_json_mcp(
    cfg_path: Path,
    launcher: Path,
    workspace_root: Path,
    sandbox_root: Path,
    *,
    include_disabled: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception as exc:
            return {"ok": False, "path": str(cfg_path), "error": f"JSON 解析失败，已跳过避免破坏原配置：{exc}"}

    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers

    entry: Dict[str, Any] = {
        "command": str(launcher),
        "args": [],
        "env": {
            "AG_PHONE_WORKSPACE_ROOT": str(workspace_root),
            "AG_PHONE_SANDBOX_ROOT": str(sandbox_root),
        },
    }
    if include_disabled:
        entry["disabled"] = False
    servers[SERVER_NAME] = entry

    if not dry_run:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        _backup_once(cfg_path)
        cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "path": str(cfg_path), "server_name": SERVER_NAME, "dry_run": dry_run}


def _merge_codex_toml(
    toml_path: Path,
    launcher: Path,
    workspace_root: Path,
    sandbox_root: Path,
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    existing = toml_path.read_text(encoding="utf-8") if toml_path.exists() else ""

    def _toml_str(v: str) -> str:
        return json.dumps(v, ensure_ascii=False)

    block = (
        f"[mcp_servers.{SERVER_NAME}]\n"
        f"command = {_toml_str(str(launcher))}\n"
        "args = []\n"
        f"env = {{ AG_PHONE_WORKSPACE_ROOT = {_toml_str(str(workspace_root))}, "
        f"AG_PHONE_SANDBOX_ROOT = {_toml_str(str(sandbox_root))} }}\n"
    )

    section_re = re.compile(
        rf"(?ms)^\[mcp_servers\.{re.escape(SERVER_NAME)}\]\s*\n.*?(?=^\[|\Z)"
    )
    if section_re.search(existing):
        updated = section_re.sub(block + "\n", existing, count=1)
    else:
        sep = "\n\n" if existing.strip() else ""
        updated = existing.rstrip() + sep + block

    if not dry_run:
        toml_path.parent.mkdir(parents=True, exist_ok=True)
        _backup_once(toml_path)
        toml_path.write_text(updated.rstrip() + "\n", encoding="utf-8")
    return {"ok": True, "path": str(toml_path), "server_name": SERVER_NAME, "dry_run": dry_run}


def _dsh_patch_yaml_item(launcher: Path, workspace_root: Path, sandbox_root: Path) -> str:
    return (
        "- insert:\n"
        "    - id: mcp-phone-bridge\n"
        "      name: '@deepseek-ai/dsh-mcp-client'\n"
        "      config:\n"
        f"        serverName: {SERVER_NAME}\n"
        "        transport: stdio\n"
        f"        command: {json.dumps(str(launcher))}\n"
        "        args: []\n"
        "        env:\n"
        f"          AG_PHONE_WORKSPACE_ROOT: {json.dumps(str(workspace_root))}\n"
        f"          AG_PHONE_SANDBOX_ROOT: {json.dumps(str(sandbox_root))}\n"
    )


def _merge_dsh_patch_file(
    patch_path: Path,
    launcher: Path,
    workspace_root: Path,
    sandbox_root: Path,
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    item_yaml = _dsh_patch_yaml_item(launcher, workspace_root, sandbox_root)
    existing = patch_path.read_text(encoding="utf-8") if patch_path.exists() else ""

    stripped_non_comments = "\n".join(
        ln for ln in existing.splitlines() if ln.strip() and not ln.strip().startswith("#")
    ).strip()

    # Replace either a previous `- insert:` block containing mcp-phone-bridge or legacy top-level entry
    insert_re = re.compile(r"(?ms)^- insert:\s*\n\s+- id:\s*mcp-phone-bridge\s*\n.*?(?=^- |\Z)")
    legacy_re = re.compile(r"(?ms)^- id:\s*mcp-phone-bridge\s*\n.*?(?=^- |\Z)")
    if insert_re.search(existing):
        updated = insert_re.sub(item_yaml, existing, count=1)
    elif legacy_re.search(existing):
        updated = legacy_re.sub(item_yaml, existing, count=1)
    elif stripped_non_comments in {"", "[]"}:
        header_lines = [ln for ln in existing.splitlines() if ln.strip().startswith("#")]
        header = ("\n".join(header_lines) + "\n") if header_lines else ""
        updated = header + item_yaml
    else:
        updated = existing.rstrip() + "\n\n" + item_yaml

    if not dry_run:
        patch_path.parent.mkdir(parents=True, exist_ok=True)
        _backup_once(patch_path)
        patch_path.write_text(updated.rstrip() + "\n", encoding="utf-8")
    return {"ok": True, "path": str(patch_path), "server_name": SERVER_NAME, "dry_run": dry_run}


def detect_installed_harnesses(home: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Inspect which AgentHarnesses exist on this machine and whether `phone_bridge` MCP is installed."""
    h = (home or Path.home()).expanduser().resolve()
    dsh_home = Path(os.getenv("DSH_HOME") or (h / ".dsh")).expanduser().resolve()

    def _has_json_server(p: Path) -> bool:
        if not p.exists():
            return False
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return isinstance(d, dict) and SERVER_NAME in (d.get("mcpServers") or {})
        except Exception:
            return False

    def _has_text(p: Path, needle: str) -> bool:
        return p.exists() and needle in p.read_text(encoding="utf-8", errors="replace")

    dsh_web_patch = dsh_home / "profiles" / "web" / "cordis.patch.yml"
    dsh_standalone = dsh_home / "phone-bridge.patch.yml"
    wb_ai_mcp = h / ".workbuddy-ai" / "mcp.json"
    wb_mcp = h / ".workbuddy" / "connectors" / "default" / "mcp.json"
    codex_toml = h / ".codex" / "config.toml"
    claude_json = h / ".claude.json"
    cursor_mcp = h / ".cursor" / "mcp.json"
    gemini_settings = h / ".gemini" / "settings.json"
    opencode_json = h / ".config" / "opencode" / "opencode.json"
    ag_plugin = h / ".gemini" / "config" / "plugins" / "voiceharness" / "plugin.json"

    def _has_opencode_mcp(p: Path) -> bool:
        if not p.exists():
            return False
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return isinstance(d, dict) and SERVER_NAME in (d.get("mcp") or {})
        except Exception:
            return False

    return [
        {
            "id": "antigravity",
            "name": "Antigravity",
            "detected": (h / ".gemini").exists() or Path("/Applications/Antigravity.app").exists(),
            "mcp_installed": ag_plugin.exists(),
            "config_path": str(ag_plugin),
        },
        {
            "id": "deepseek-harness",
            "name": "DeepSeek Harness (dsh)",
            "detected": dsh_home.exists() or bool(shutil.which("dsh")) or (h / ".local/node/bin/dsh").exists(),
            "mcp_installed": _has_text(dsh_web_patch, "mcp-phone-bridge") or _has_text(dsh_standalone, "mcp-phone-bridge"),
            "config_path": str(dsh_web_patch if dsh_web_patch.exists() else dsh_standalone),
        },
        {
            "id": "workbuddy-ai",
            "name": "WorkBuddy AI",
            "detected": (h / ".workbuddy-ai").exists() or Path("/Applications/WorkBuddy AI.app").exists(),
            "mcp_installed": _has_json_server(wb_ai_mcp),
            "config_path": str(wb_ai_mcp),
        },
        {
            "id": "workbuddy",
            "name": "WorkBuddy",
            "detected": (h / ".workbuddy").exists() or Path("/Applications/WorkBuddy.app").exists(),
            "mcp_installed": _has_json_server(wb_mcp),
            "config_path": str(wb_mcp),
        },
        {
            "id": "codex",
            "name": "OpenAI Codex",
            "detected": (h / ".codex").exists() or bool(shutil.which("codex")),
            "mcp_installed": _has_text(codex_toml, f"[mcp_servers.{SERVER_NAME}]"),
            "config_path": str(codex_toml),
        },
        {
            "id": "claude-code",
            "name": "Claude Code",
            "detected": (h / ".claude").exists() or claude_json.exists() or bool(shutil.which("claude")),
            "mcp_installed": _has_json_server(claude_json),
            "config_path": str(claude_json),
        },
        {
            "id": "cursor",
            "name": "Cursor",
            "detected": (h / ".cursor").exists() or bool(shutil.which("cursor")),
            "mcp_installed": _has_json_server(cursor_mcp),
            "config_path": str(cursor_mcp),
        },
        {
            "id": "gemini-cli",
            "name": "Gemini CLI",
            "detected": gemini_settings.exists() or bool(shutil.which("gemini")),
            "mcp_installed": _has_json_server(gemini_settings),
            "config_path": str(gemini_settings),
        },
        {
            "id": "opencode",
            "name": "OpenCode",
            "detected": (h / ".config" / "opencode").exists() or bool(shutil.which("opencode")),
            "mcp_installed": _has_opencode_mcp(opencode_json),
            "config_path": str(opencode_json),
        },
    ]


def build_generic_mcp_snippets(workspace_root: Path, sandbox_root: Path) -> Dict[str, str]:
    """Generate copy-pasteable MCP configuration snippets for any Agent Harness."""
    launcher = ensure_mcp_launcher(workspace_root, sandbox_root)
    ws = workspace_root.expanduser().resolve()
    sb = sandbox_root.expanduser().resolve()
    json_snippet = json.dumps(
        {
            "mcpServers": {
                SERVER_NAME: {
                    "command": str(launcher),
                    "args": [],
                    "env": {
                        "AG_PHONE_WORKSPACE_ROOT": str(ws),
                        "AG_PHONE_SANDBOX_ROOT": str(sb),
                    },
                }
            }
        },
        ensure_ascii=False,
        indent=2,
    )
    toml_snippet = (
        f"[mcp_servers.{SERVER_NAME}]\n"
        f"command = {json.dumps(str(launcher))}\n"
        "args = []\n"
        f"env = {{ AG_PHONE_WORKSPACE_ROOT = {json.dumps(str(ws))}, AG_PHONE_SANDBOX_ROOT = {json.dumps(str(sb))} }}\n"
    )
    dsh_yaml = _dsh_patch_yaml_item(launcher, ws, sb)
    return {"json": json_snippet, "codex_toml": toml_snippet, "dsh_yaml": dsh_yaml, "launcher": str(launcher)}


def install_harness_integration(
    target: str,
    workspace_root: Path,
    sandbox_root: Optional[Path] = None,
    *,
    home: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Install Phone Bridge MCP server + Skill into one or all AgentHarnesses non-destructively."""
    h = (home or Path.home()).expanduser().resolve()
    ws = workspace_root.expanduser().resolve()
    sb = (sandbox_root or Path(os.getenv("AG_PHONE_SANDBOX_ROOT") or (h / "Antigravity-Phone-Sandbox"))).expanduser().resolve()
    launcher = ensure_mcp_launcher(ws, sb)

    t = (target or "all").strip().lower()
    alias = {
        "dsh": "deepseek-harness",
        "deepseek": "deepseek-harness",
        "wb": "workbuddy-ai",
        "workbuddy_ai": "workbuddy-ai",
        "codebuddy": "workbuddy-ai",
        "claude": "claude-code",
        "claude_code": "claude-code",
        "gemini": "gemini-cli",
        "gemini_cli": "gemini-cli",
        "agy": "antigravity",
    }
    t = alias.get(t, t)

    if t == "generic":
        return {"ok": True, "target": "generic", "snippets": build_generic_mcp_snippets(ws, sb)}

    if t == "all":
        detected = detect_installed_harnesses(home=h)
        results: List[Dict[str, Any]] = []
        for item in detected:
            if item["detected"] and item["id"] != "antigravity":
                results.append(install_harness_integration(item["id"], ws, sb, home=h, dry_run=dry_run))
        return {"ok": all(r.get("ok") for r in results), "target": "all", "installed": results}

    if t == "codex":
        res = _merge_codex_toml(h / ".codex" / "config.toml", launcher, ws, sb, dry_run=dry_run)
        res["skill_path"] = _write_skill(h / ".codex" / "skills", dry_run=dry_run)
        res["target"] = "codex"
        return res

    if t == "deepseek-harness":
        dsh_home = Path(os.getenv("DSH_HOME") or (h / ".dsh")).expanduser().resolve()
        standalone = dsh_home / "phone-bridge.patch.yml"
        patched: List[Dict[str, Any]] = [
            _merge_dsh_patch_file(standalone, launcher, ws, sb, dry_run=dry_run)
        ]
        profiles_dir = dsh_home / "profiles"
        if profiles_dir.is_dir():
            for prof in sorted(profiles_dir.iterdir()):
                if not prof.is_dir() or prof.name == "node_modules":
                    continue
                pf = prof / "cordis.patch.yml"
                if pf.exists():
                    patched.append(_merge_dsh_patch_file(pf, launcher, ws, sb, dry_run=dry_run))
        skill_p = _write_skill(dsh_home / "skills", dry_run=dry_run)
        return {
            "ok": all(p.get("ok") for p in patched),
            "target": "deepseek-harness",
            "patched_files": [p["path"] for p in patched],
            "skill_path": skill_p,
            "patch_flag_example": f"dsh web --patch {standalone}",
            "dry_run": dry_run,
        }

    if t == "workbuddy-ai":
        res = _merge_json_mcp(
            h / ".workbuddy-ai" / "mcp.json",
            launcher,
            ws,
            sb,
            include_disabled=True,
            dry_run=dry_run,
        )
        res["skill_path"] = _write_skill(h / ".workbuddy-ai" / "skills", dry_run=dry_run)
        res["target"] = "workbuddy-ai"
        return res

    if t == "workbuddy":
        wb_dir = h / ".workbuddy"
        cfg = wb_dir / "connectors" / "default" / "mcp.json" if (wb_dir / "connectors" / "default").exists() else (wb_dir / "mcp.json")
        res = _merge_json_mcp(cfg, launcher, ws, sb, include_disabled=True, dry_run=dry_run)
        res["skill_path"] = _write_skill(wb_dir / "skills", dry_run=dry_run)
        res["target"] = "workbuddy"
        return res

    if t == "claude-code":
        res = _merge_json_mcp(h / ".claude.json", launcher, ws, sb, dry_run=dry_run)
        res["skill_path"] = _write_skill(h / ".claude" / "skills", dry_run=dry_run)
        res["target"] = "claude-code"
        return res

    if t == "cursor":
        res = _merge_json_mcp(h / ".cursor" / "mcp.json", launcher, ws, sb, dry_run=dry_run)
        res["target"] = "cursor"
        return res

    if t == "gemini-cli":
        res = _merge_json_mcp(h / ".gemini" / "settings.json", launcher, ws, sb, dry_run=dry_run)
        res["target"] = "gemini-cli"
        return res

    if t == "opencode":
        cfg_path = h / ".config" / "opencode" / "opencode.json"
        data: Dict[str, Any] = {}
        if cfg_path.exists():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception as exc:
                return {"ok": False, "target": "opencode", "path": str(cfg_path), "error": str(exc)}
        mcp_map = data.get("mcp")
        if not isinstance(mcp_map, dict):
            mcp_map = {}
            data["mcp"] = mcp_map
        mcp_map[SERVER_NAME] = {
            "type": "local",
            "command": [str(launcher)],
            "enabled": True,
            "environment": {
                "AG_PHONE_WORKSPACE_ROOT": str(ws),
                "AG_PHONE_SANDBOX_ROOT": str(sb),
            },
        }
        if not dry_run:
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            _backup_once(cfg_path)
            cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "target": "opencode", "path": str(cfg_path), "server_name": SERVER_NAME, "dry_run": dry_run}

    if t == "antigravity":
        return {
            "ok": True,
            "target": "antigravity",
            "command": f"{ws / 'scripts' / 'install_antigravity_plugin.sh'}",
            "note": "请运行 scripts/install_antigravity_plugin.sh 安装 Antigravity 原生 MCP App 插件包",
        }

    raise ValueError(f"Unsupported harness target: {target}")
