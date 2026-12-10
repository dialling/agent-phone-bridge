from __future__ import annotations

import sys
from pathlib import Path

import pytest


@pytest.mark.asyncio
async def test_mcp_plugin_server_three_tab_ui_pairing_and_no_mic_tools(tmp_path: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    panel_path = Path(__file__).resolve().parents[1] / "src" / "ag_phone_bridge" / "mcp_plugin" / "panel.html"
    assert panel_path.exists()
    html = panel_path.read_text(encoding="utf-8")
    assert "Type-C 手机" in html
    assert "实时演示视频" in html
    assert "内存与系统数据" in html
    assert "手机配对" in html
    assert "沙盘任务" in html
    assert "息屏不关机" in html
    assert "ai-cmd-dock" in html
    assert "ai-cmd-input" in html
    assert "app_dispatch_phone_command" in html
    assert "怎么用（同一 Wi-Fi 免流量直传）" in html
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
            assert "phone_live_stream" in tools
            assert "phone_watch_live_video" in tools
            assert "phone_inspect_system" in tools
            assert "phone_browse_storage" in tools
            assert "phone_push_android_plugin" in tools
            assert "app_get_pairing_info" in tools
            assert "app_export_client_bundle" in tools
            assert "app_qr_action" in tools
            assert "mac_keep_awake" in tools
            assert "app_set_keep_awake" in tools
            assert "agent_list_harnesses" in tools
            assert "agent_delegate_task" in tools
            assert "agent_handoff_conversation" in tools
            assert "agent_handoff_status" in tools
            assert "sandbox_open_task_folder" in tools
            assert "sandbox_list_task_folders" in tools
            assert "sandbox_finalize_task_folder" in tools
            assert "app_phone_detect_filters" in tools
            assert "app_dispatch_phone_command" in tools
            assert "app_poll_phone_command" in tools
            # Ensure old Mac voice module tools are NOT exposed
            assert "voice_listen" not in tools
            assert "app_mic_start" not in tools

            meta = tools["open_phone_bridge_panel"].meta or {}
            assert meta["ui"]["resourceUri"] == "ui://phone-bridge/panel.html"
            assert {e["type"] for e in meta["com.google.antigravity/ui"]["entrypoints"]} == {"aux_pane", "global"}

            res = await session.read_resource("ui://phone-bridge/panel.html")
            assert "万物协同" in res.contents[0].text

            pair = await session.call_tool(
                "app_get_pairing_info",
                {"custom_base_url": "http://100.64.0.1:8787", "workspace_root": str(tmp_path)},
            )
            assert pair.is_error is not True
            sc = pair.structured_content
            assert sc["base_url"] == "http://100.64.0.1:8787"
            assert "/shortcuts?token=" in sc["iphone_url"]
            assert "/android?token=" in sc["android_url"]
            assert "<svg" in sc["iphone_qr_svg"]
            assert "<svg" in sc["android_qr_svg"]

            qr_save = await session.call_tool(
                "app_qr_action",
                {
                    "action": "save",
                    "target": "iphone",
                    "custom_base_url": "http://100.64.0.1:8787",
                    "reveal_in_finder": False,
                    "save_dir": str(tmp_path / "qr_out"),
                    "workspace_root": str(tmp_path),
                },
            )
            assert qr_save.is_error is not True
            saved_png = Path(qr_save.structured_content["saved_path"])
            assert saved_png.exists() and saved_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

            created = await session.call_tool(
                "sandbox_open_task_folder",
                {"task_name": "demo", "requirement": "test sandbox", "workspace_root": str(tmp_path)},
            )
            assert created.is_error is not True
            assert Path(created.structured_content["folder_path"]).exists()

            local_sample = tmp_path / "note.txt"
            local_sample.write_text("sample content", encoding="utf-8")
            dispatched = await session.call_tool(
                "app_dispatch_phone_command",
                {
                    "instruction": "分析手机内存与存储并总结附带文件",
                    "local_files": [{"local_path": str(local_sample), "name": "note.txt"}],
                    "telemetry": {"storage": {"total_gb": 512, "available_gb": 24}, "battery": {"level_percent": 71}},
                    "context_text": "屏幕文本示例",
                    "context_label": "内存与系统数据",
                    "prepare_only": True,
                    "workspace_root": str(tmp_path),
                },
            )
            assert dispatched.is_error is not True
            dsc = dispatched.structured_content
            assert dsc["ok"] is True
            assert dsc["mode"] == "in_chat"
            assert "分析手机内存与存储并总结附带文件" in dsc["compiled_prompt"]
            assert "note.txt" in dsc["compiled_prompt"]
            tdir = Path(dsc["task_dir"])
            assert (tdir / "inbound" / "phone_data_snapshot.md").exists()
            assert (tdir / "inbound" / "phone_telemetry.json").exists()
