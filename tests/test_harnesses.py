from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from ag_phone_bridge.harness_installer import (
    build_generic_mcp_snippets,
    detect_installed_harnesses,
    install_harness_integration,
)
from ag_phone_bridge.remote import AntigravityClient, RemoteAntigravityBridge, create_remote_app


class _FakeAG(AntigravityClient):
    def __init__(self) -> None:
        super().__init__(ls_address="localhost:65084", csrf_token="csrf", project_id="proj_sb")
        self.prompts: List[Dict[str, Any]] = []

    async def create_conversation(
        self,
        prompt_text: str,
        title: Optional[str] = None,
        model: str = "flash",
        tags: Optional[List[str]] = None,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.prompts.append({"title": title, "model": model, "prompt": prompt_text})
        return {"id": f"conv_{len(self.prompts)}", "state": {"runState": "RUN_STATE_RUNNING", "summary": "执行中"}}


def _make_fake_script(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def test_multi_harness_dispatch_dsh_codex_workbuddy_claude_custom(tmp_path: Path, monkeypatch) -> None:
    repo_dir = tmp_path / "repo"
    sandbox_dir = tmp_path / "sandbox"
    bins = tmp_path / "bins"
    repo_dir.mkdir()
    bins.mkdir()

    # Fake DeepSeek Harness (`dsh`)
    fake_dsh = _make_fake_script(
        bins / "dsh",
        'echo "DSH_OK cwd=$PWD args=$*"',
    )
    # Fake Codex CLI (`codex exec ... -o <out_file>`)
    fake_codex = _make_fake_script(
        bins / "codex",
        """
out=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  if [[ "${args[$i]}" == "-o" ]]; then
    out="${args[$((i+1))]}"
  fi
done
msg="CODEX_OK args=$*"
if [[ -n "$out" ]]; then
  printf "%s\n" "$msg" > "$out"
else
  printf "%s\n" "$msg"
fi
""",
    )
    # Fake WorkBuddy AI / CodeBuddy CLI (`codebuddy -p ...`)
    fake_wb = _make_fake_script(
        bins / "codebuddy",
        'echo "WORKBUDDY_OK env_lite=${CODEBUDDY_FORCE_LITE_WB_BUNDLE:-0} args=$*"',
    )
    # Fake Claude Code CLI (`claude -p ...`)
    fake_claude = _make_fake_script(
        bins / "claude",
        'echo "CLAUDE_OK args=$*"',
    )
    # Fake Custom CLI (`myagent`)
    fake_custom = _make_fake_script(
        bins / "myagent",
        'echo "CUSTOM_OK args=$*"',
    )

    monkeypatch.setenv("DSH_BIN", str(fake_dsh))
    monkeypatch.setenv("CODEX_BIN", str(fake_codex))
    monkeypatch.setenv("WORKBUDDY_CLI_BIN", str(fake_wb))
    monkeypatch.setenv("CLAUDE_BIN", str(fake_claude))
    monkeypatch.setenv("AG_PHONE_CUSTOM_HARNESS_CMD", f'{fake_custom} --dir "{{workdir}}" --task "{{prompt}}"')

    bridge = RemoteAntigravityBridge(
        workspace_root=repo_dir,
        ag_client=_FakeAG(),
        pairing_token="tok_multi_123",
        sandbox_root=sandbox_dir,
    )
    app = create_remote_app(bridge=bridge, workspace_root=repo_dir)
    hdrs = {"X-VH-Token": "tok_multi_123"}

    with TestClient(app) as client:
        hs = client.get("/api/remote/harnesses", headers=hdrs).json()
        assert hs["ok"] is True
        by_id = {h["id"]: h for h in hs["harnesses"]}
        for hid in ("antigravity", "deepseek-harness", "workbuddy", "codex", "claude-code", "custom"):
            assert by_id[hid]["available"] is True, f"{hid} should be available"

        # 1. Dispatch to DeepSeek Harness (dsh)
        r_dsh = client.post(
            "/api/remote/dispatch",
            headers=hdrs,
            json={"text": "检查日志", "harness": "dsh", "model": "deepseek-reasoner"},
        )
        assert r_dsh.status_code == 200 and r_dsh.json()["ok"] is True
        j_dsh = r_dsh.json()["job"]
        assert j_dsh["harness"] == "deepseek-harness"
        assert j_dsh["antigravity_run_state"] == "RUN_STATE_IDLE"
        assert "DSH_OK" in j_dsh["summary"]
        assert (Path(j_dsh["task_folder"]) / "RESULT_SUMMARY.txt").exists()
        assert (Path(j_dsh["task_folder"]) / "output" / "HARNESS_RESPONSE.md").exists()

        # 2. Dispatch to OpenAI Codex with strict security & xhigh effort
        r_codex = client.post(
            "/api/remote/dispatch",
            headers=hdrs,
            json={
                "text": "审计安全边界",
                "harness": "codex",
                "model": "gpt-5.4",
                "thinking_effort": "xhigh",
                "security_level": "strict",
            },
        )
        assert r_codex.status_code == 200 and r_codex.json()["ok"] is True
        j_codex = r_codex.json()["job"]
        assert j_codex["harness"] == "codex"
        assert "CODEX_OK" in j_codex["summary"]
        resp_md = (Path(j_codex["task_folder"]) / "output" / "HARNESS_RESPONSE.md").read_text(encoding="utf-8")
        assert "--sandbox read-only" in resp_md
        assert "-m gpt-5.4" in resp_md
        assert "model_reasoning_effort=high" in resp_md

        # 3. Dispatch to WorkBuddy AI / CodeBuddy
        r_wb = client.post(
            "/api/remote/dispatch",
            headers=hdrs,
            json={
                "text": "整理周报",
                "harness": "workbuddy-ai",
                "model": "deep-model",
                "security_level": "proceed-in-sandbox",
            },
        )
        assert r_wb.status_code == 200 and r_wb.json()["ok"] is True
        j_wb = r_wb.json()["job"]
        assert j_wb["harness"] == "workbuddy"
        assert "WORKBUDDY_OK" in j_wb["summary"]
        wb_md = (Path(j_wb["task_folder"]) / "output" / "HARNESS_RESPONSE.md").read_text(encoding="utf-8")
        assert "--permission-mode acceptEdits" in wb_md
        assert "--model deep-model" in wb_md

        # 4. Dispatch to Claude Code
        r_cl = client.post(
            "/api/remote/dispatch",
            headers=hdrs,
            json={"text": "重构函数", "harness": "claude", "model": "sonnet", "security_level": "always-proceed"},
        )
        assert r_cl.status_code == 200 and r_cl.json()["ok"] is True
        assert "CLAUDE_OK" in r_cl.json()["job"]["summary"]

        # 5. Dispatch to Custom CLI Harness
        r_cu = client.post(
            "/api/remote/dispatch",
            headers=hdrs,
            json={"text": "自定义引擎执行", "harness": "custom"},
        )
        assert r_cu.status_code == 200 and r_cu.json()["ok"] is True
        assert "CUSTOM_OK" in r_cu.json()["job"]["summary"]

        # 6. Switch server default harness & verify shortcut uses new default
        r_cfg = client.post("/api/remote/config/harness", headers=hdrs, json={"harness": "workbuddy"})
        assert r_cfg.status_code == 200 and r_cfg.json()["default_harness"] == "workbuddy"
        r_sc = client.post("/api/remote/shortcut", headers=hdrs, json={"text": "快捷指令走 WorkBuddy"})
        assert r_sc.status_code == 200 and r_sc.json()["job"]["harness"] == "workbuddy"
        assert "WorkBuddy" in r_sc.json()["spoken_ack"]

        # 7. Reject unknown harness cleanly
        assert client.post("/api/remote/dispatch", headers=hdrs, json={"text": "hi", "harness": "unknown_xyz"}).status_code == 400


def test_harness_mcp_installer_non_destructive_and_idempotent(tmp_path: Path, monkeypatch) -> None:
    fake_home = tmp_path / "home"
    ws = tmp_path / "repo"
    sb = tmp_path / "sandbox"
    ws.mkdir()

    # Pre-populate realistic configs for Codex, dsh, WorkBuddy AI, Claude Code, Cursor
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".codex" / "config.toml").write_text(
        '[plugins."pdf@openai"]\nenabled = true\n',
        encoding="utf-8",
    )

    (fake_home / ".dsh" / "profiles" / "web").mkdir(parents=True)
    (fake_home / ".dsh" / "profiles" / "web" / "cordis.patch.yml").write_text(
        "# comment\n[]\n",
        encoding="utf-8",
    )

    (fake_home / ".workbuddy-ai").mkdir(parents=True)
    (fake_home / ".workbuddy-ai" / "mcp.json").write_text(
        json.dumps({"mcpServers": {"designkit": {"type": "http", "url": "https://example.com/mcp"}}}, indent=2),
        encoding="utf-8",
    )

    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".claude.json").write_text(json.dumps({"theme": "dark"}, indent=2), encoding="utf-8")

    (fake_home / ".cursor").mkdir(parents=True)
    (fake_home / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {}}, indent=2), encoding="utf-8")

    (fake_home / ".gemini").mkdir(parents=True)
    (fake_home / ".gemini" / "settings.json").write_text(json.dumps({"mcpServers": {}}, indent=2), encoding="utf-8")

    (fake_home / ".config" / "opencode").mkdir(parents=True)
    (fake_home / ".config" / "opencode" / "opencode.json").write_text(json.dumps({"mcp": {}}, indent=2), encoding="utf-8")

    monkeypatch.setenv("DSH_HOME", str(fake_home / ".dsh"))

    # First install
    res1 = install_harness_integration("all", workspace_root=ws, sandbox_root=sb, home=fake_home)
    assert res1["ok"] is True
    # Second install (must be idempotent!)
    res2 = install_harness_integration("all", workspace_root=ws, sandbox_root=sb, home=fake_home)
    assert res2["ok"] is True

    # Verify Codex config.toml preserved existing section & added single mcp_servers.phone_bridge
    codex_txt = (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert '[plugins."pdf@openai"]' in codex_txt
    assert codex_txt.count("[mcp_servers.phone_bridge]") == 1
    assert (fake_home / ".codex" / "skills" / "phone-bridge" / "SKILL.md").exists()

    # Verify DeepSeek Harness cordis.patch.yml & standalone patch
    dsh_web = (fake_home / ".dsh" / "profiles" / "web" / "cordis.patch.yml").read_text(encoding="utf-8")
    assert dsh_web.count("- insert:") == 1
    assert dsh_web.count("- id: mcp-phone-bridge") == 1
    assert "@deepseek-ai/dsh-mcp-client" in dsh_web
    assert (fake_home / ".dsh" / "phone-bridge.patch.yml").exists()
    assert (fake_home / ".dsh" / "skills" / "phone-bridge" / "SKILL.md").exists()

    # Verify WorkBuddy AI preserved designkit and added phone_bridge
    wb_cfg = json.loads((fake_home / ".workbuddy-ai" / "mcp.json").read_text(encoding="utf-8"))
    assert "designkit" in wb_cfg["mcpServers"]
    assert "phone_bridge" in wb_cfg["mcpServers"]
    assert (fake_home / ".workbuddy-ai" / "skills" / "phone-bridge" / "SKILL.md").exists()

    # Verify Claude Code preserved top-level keys and added mcpServers.phone_bridge
    cl_cfg = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
    assert cl_cfg["theme"] == "dark"
    assert "phone_bridge" in cl_cfg["mcpServers"]

    # Verify Cursor mcp.json
    cu_cfg = json.loads((fake_home / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
    assert "phone_bridge" in cu_cfg["mcpServers"]

    # Verify detector reports all installed
    det = {d["id"]: d for d in detect_installed_harnesses(home=fake_home)}
    for hid in ("codex", "deepseek-harness", "workbuddy-ai", "claude-code", "cursor", "gemini-cli", "opencode"):
        assert det[hid]["mcp_installed"] is True

    # Verify Antigravity hot-reload detection on a brand-new machine when credentials arrive after startup
    fresh_repo = tmp_path / "fresh_repo"
    fresh_sb = tmp_path / "fresh_sb"
    fresh_repo.mkdir()
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)
    fresh_bridge = RemoteAntigravityBridge(workspace_root=fresh_repo, sandbox_root=fresh_sb)
    ag_adapter = fresh_bridge.harness_registry.get("antigravity")
    assert ag_adapter is not None and ag_adapter.detect()[0] is False
    cfg_data = json.loads(fresh_bridge.cfg_path.read_text(encoding="utf-8"))
    cfg_data["ls_address"] = "localhost:65123"
    cfg_data["csrf_token"] = "fresh_csrf"
    fresh_bridge.cfg_path.write_text(json.dumps(cfg_data), encoding="utf-8")
    assert ag_adapter.detect()[0] is True

    # Generic snippets
    snips = build_generic_mcp_snippets(ws, sb)
    assert "phone_bridge" in snips["json"]
    assert "[mcp_servers.phone_bridge]" in snips["codex_toml"]
    assert "@deepseek-ai/dsh-mcp-client" in snips["dsh_yaml"]


@pytest.mark.asyncio
async def test_workbuddy_desktop_dispatch_jsonl_and_cli_auth_stderr_rejection(tmp_path: Path, monkeypatch) -> None:
    """Verify (1) WorkBuddy desktop dispatch reads real JSONL reply & (2) CLI exit-0 stderr auth failure never fakes OK."""
    import asyncio
    from ag_phone_bridge.remote.harnesses import HarnessRunRequest, WorkBuddyHarnessAdapter

    proj_dir = tmp_path / "wb_projects" / "Users-test-proj"
    proj_dir.mkdir(parents=True)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    inb_dir = work_dir / "inbound"
    inb_dir.mkdir()

    dispatched: dict = {}

    async def _fake_desktop_dispatch(*, prompt: str, new_chat: bool = True, title: str = "") -> dict:
        dispatched["prompt"] = prompt
        dispatched["new_chat"] = new_chat
        # Simulate WorkBuddy AI desktop app writing a real JSONL conversation + terminal state
        jsonl = proj_dir / "sess-wb-1234.jsonl"
        entries = [
            {"type": "message", "role": "user", "sessionId": "sess-wb-1234", "content": [{"type": "input_text", "text": prompt}]},
            {"type": "message", "role": "assistant", "sessionId": "sess-wb-1234", "content": [{"type": "output_text", "text": "已收到交接，这是 WorkBuddy AI 桌面端的真实回复！"}]},
            {"type": "acp-terminal-state", "stopReason": "end_turn", "sessionId": "sess-wb-1234"},
        ]
        jsonl.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")
        return {"ok": True, "method": "workbuddy_ax_btn"}

    wb = WorkBuddyHarnessAdapter(desktop_dispatch=_fake_desktop_dispatch, projects_dirs=[tmp_path / "wb_projects"])
    req = HarnessRunRequest(
        prompt="请帮我分析这份代码并修复 bug",
        short_title="WorkBuddy 桌面测试",
        folder_path=work_dir,
        folder_rel_path="work",
        inbound_dir=inb_dir,
        is_existing_project=True,
        model="default",
        thinking_effort="medium",
        security_level="proceed-in-sandbox",
        source="test",
    )
    res = await wb.execute(req)
    assert res.ok is True
    assert res.conversation_id == "wb:sess-wb-1234"
    assert "WorkBuddy AI 桌面端的真实回复" in res.summary
    assert dispatched["new_chat"] is True

    # 2. Verify CLI fallback printing "Authentication required" on stderr with exit code 0 FAILS cleanly (never fakes exit 0!)
    fake_cli = tmp_path / "fake_codebuddy"
    fake_cli.write_text(
        "#!/bin/sh\necho 'Authentication required. Please use /login command to sign in to your account' >&2\nexit 0\n",
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)
    monkeypatch.setenv("WORKBUDDY_CLI_BIN", str(fake_cli))

    async def _unavailable_desktop(*, prompt: str, new_chat: bool = True, title: str = "") -> dict:
        return {"ok": False, "error": "workbuddy_desktop_bridge_not_ready"}

    wb_cli = WorkBuddyHarnessAdapter(desktop_dispatch=_unavailable_desktop, projects_dirs=[tmp_path / "empty_projects"])
    res_cli = await wb_cli.execute(req)
    assert res_cli.ok is False
    assert res_cli.run_state == "DISPATCH_FAILED"
    assert "未" in res_cli.error or "登录" in res_cli.error

    # 3. Verify Factory Droid adapter & Cursor Agent exit-0 auth stderr rejection
    from ag_phone_bridge.remote.harnesses import CursorAgentHarnessAdapter, FactoryDroidHarnessAdapter, normalize_harness_id

    assert normalize_harness_id("factory") == "droid"
    assert normalize_harness_id("cursor") == "cursor-agent"

    droid_dir = tmp_path / "work_droid"
    droid_inb = droid_dir / "inbound"
    droid_inb.mkdir(parents=True)
    req_dr = HarnessRunRequest(
        prompt="测试 Droid",
        short_title="Droid 测试",
        folder_path=droid_dir,
        folder_rel_path="work_droid",
        inbound_dir=droid_inb,
        is_existing_project=True,
        model="default",
        thinking_effort="medium",
        security_level="proceed-in-sandbox",
        source="test",
    )
    fake_droid = tmp_path / "fake_droid"
    fake_droid.write_text("#!/bin/sh\necho 'DROID_REAL_OK'\n", encoding="utf-8")
    fake_droid.chmod(0o755)
    monkeypatch.setenv("DROID_BIN", str(fake_droid))
    res_dr = await FactoryDroidHarnessAdapter().execute(req_dr)
    assert res_dr.ok is True and "DROID_REAL_OK" in res_dr.summary

    fake_cursor = tmp_path / "fake_cursor_agent"
    fake_cursor.write_text("#!/bin/sh\necho \"Error: Authentication required. Please run 'agent login' first.\" >&2\nexit 0\n", encoding="utf-8")
    fake_cursor.chmod(0o755)
    monkeypatch.setenv("CURSOR_AGENT_BIN", str(fake_cursor))
    res_cu = await CursorAgentHarnessAdapter().execute(req_dr)
    assert res_cu.ok is False and "cursor-agent login" in res_cu.error
    await asyncio.sleep(0)
