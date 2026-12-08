from __future__ import annotations

import sys
from pathlib import Path

import pytest


@pytest.mark.asyncio
async def test_mcp_plugin_server_two_tab_ui_and_no_mic_tools(tmp_path: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    panel_path = Path(__file__).resolve().parents[1] / "src" / "ag_phone_bridge" / "mcp_plugin" / "panel.html"
    assert panel_path.exists()
    html = panel_path.read_text(encoding="utf-8")
    assert "Type-C 手机" in html
    assert "沙盘任务" in html
    assert "开始说话" not in html  # Module 1 removed as requested

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "ag_phone_bridge.mcp_plugin.server", f"--workspace={tmp_path}"],
    )
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert "open_phone_bridge_panel" in tools
            assert "phone_detect_usb" in tools
            assert "phone_list_files" in tools
            assert "phone_list_apps" in tools
            assert "phone_read_context" in tools
            assert "phone_pull_file" in tools
            assert "sandbox_open_task_folder" in tools
            assert "sandbox_list_task_folders" in tools
            assert "sandbox_finalize_task_folder" in tools
            # Ensure old Mac voice module tools are NOT exposed
            assert "voice_listen" not in tools
            assert "app_mic_start" not in tools

            meta = tools["open_phone_bridge_panel"].meta or {}
            assert meta["ui"]["resourceUri"] == "ui://phone-bridge/panel.html"
            assert {e["type"] for e in meta["com.google.antigravity/ui"]["entrypoints"]} == {"aux_pane", "global"}

            res = await session.read_resource("ui://phone-bridge/panel.html")
            assert "手机协同" in res.contents[0].text

            created = await session.call_tool(
                "sandbox_open_task_folder",
                {"task_name": "demo", "requirement": "test sandbox", "workspace_root": str(tmp_path)},
            )
            assert created.is_error is not True
            assert Path(created.structured_content["folder_path"]).exists()
