from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from ag_phone_bridge.mcp_plugin.server import create_mcp_server
from ag_phone_bridge.remote.antigravity_bridge import AntigravityClient, RemoteAntigravityBridge
from ag_phone_bridge.remote.server import create_remote_app


def test_server_mode_switching_and_zero_data_privacy_api(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    sb = tmp_path / "sb"
    sb.mkdir()

    bridge = RemoteAntigravityBridge(
        workspace_root=ws,
        ag_client=AntigravityClient(ls_address="", csrf_token=""),
        pairing_token="tok_srv_test",
        sandbox_root=sb,
    )
    app = create_remote_app(bridge=bridge, workspace_root=ws)
    client = TestClient(app)
    hdrs = {"X-VH-Token": "tok_srv_test"}

    # 1. Public privacy policy endpoint (zero-data-collection guarantee)
    priv = client.get("/api/remote/privacy")
    assert priv.status_code == 200
    pdata = priv.json()
    assert pdata["ok"] is True
    assert pdata["privacy"]["zero_data_collection"] is True
    assert "不会拿取" in pdata["privacy"]["summary"]

    # 2. Default mode is LAN direct (zero external server traffic)
    cfg0 = client.get("/api/remote/config/server", headers=hdrs).json()["server_config"]
    assert cfg0["mode"] == "lan"
    assert cfg0["zero_external_server"] is True
    assert cfg0["uses_our_server"] is False
    assert bridge.get_active_relay_url() == ""

    # 3. Switch to user's own self-hosted server
    r_own = client.post(
        "/api/remote/config/server",
        headers=hdrs,
        json={"mode": "custom_server", "custom_server_url": "https://my-own-vps.example.com/ag-phone/mobile"},
    )
    assert r_own.status_code == 200
    cfg_own = r_own.json()["server_config"]
    assert cfg_own["mode"] == "custom_server"
    assert cfg_own["active_base_url"] == "https://my-own-vps.example.com/ag-phone"
    assert cfg_own["uses_our_server"] is False
    assert bridge.get_active_relay_url() == "https://my-own-vps.example.com/ag-phone"

    # 4. Switch to hosted/official relay server
    r_off = client.post(
        "/api/remote/config/server",
        headers=hdrs,
        json={"mode": "official_relay", "official_relay_url": "https://relay.example.org/ag-phone"},
    )
    assert r_off.status_code == 200
    cfg_off = r_off.json()["server_config"]
    assert cfg_off["mode"] == "official_relay"
    assert cfg_off["active_base_url"] == "https://relay.example.org/ag-phone"
    assert cfg_off["uses_our_server"] is True
    assert bridge.get_active_relay_url() == "https://relay.example.org/ag-phone"

    # 5. Switch back to LAN direct -> stops external relay polling completely!
    r_lan = client.post("/api/remote/config/server", headers=hdrs, json={"mode": "lan"})
    assert r_lan.status_code == 200
    cfg_lan = r_lan.json()["server_config"]
    assert cfg_lan["mode"] == "lan"
    assert cfg_lan["zero_external_server"] is True
    assert bridge.get_active_relay_url() == ""
    saved = json.loads((ws / ".harness" / "remote_bridge.json").read_text(encoding="utf-8"))
    assert saved["server_mode"] == "lan"
    assert "public_base_url" not in saved
    # Previous custom/official URLs are remembered for convenient switching back
    assert saved["custom_server_url"] == "https://my-own-vps.example.com/ag-phone"
    assert saved["official_relay_url"] == "https://relay.example.org/ag-phone"

    # 6. Validation: invalid mode rejected
    assert client.post("/api/remote/config/server", headers=hdrs, json={"mode": "unknown_xyz"}).status_code == 400

    # 7. Cross-process hot reload when desktop MCP panel edits remote_bridge.json
    saved["server_mode"] = "custom_server"
    saved["custom_server_url"] = "https://hotreload.example.net/ag"
    saved["public_base_url"] = "https://hotreload.example.net/ag"
    (ws / ".harness" / "remote_bridge.json").write_text(json.dumps(saved), encoding="utf-8")
    bridge._cfg_mtime_ns = 0  # simulate mtime advance
    assert bridge.get_active_relay_url() == "https://hotreload.example.net/ag"
    assert bridge.get_server_config()["mode"] == "custom_server"

    # 8. Both mobile HTML and desktop panel HTML contain the 3-mode server switcher (clean UI without prose clutter)
    mob_html = client.get("/mobile").text
    assert "server-drawer" in mob_html
    assert "自有服务器" in mob_html

    panel_html = (Path(__file__).resolve().parents[1] / "src/ag_phone_bridge/mcp_plugin/panel.html").read_text(encoding="utf-8")
    assert "data-srv-mode" in panel_html
    assert "使用我自己的服务器" in panel_html

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    assert "不会收集" in readme and "自己的服务器" in readme

    # 9. MCP server exposes `app_set_server_config`
    mcp = create_mcp_server(default_workspace_root=ws)
    assert "app_set_server_config" in {t.name for t in mcp._tool_manager.list_tools()}


def test_antigravity_stale_port_falls_back_to_snapshot_with_warning(tmp_path: Path) -> None:
    import asyncio

    ws = tmp_path / "ws"
    ws.mkdir()
    sb = tmp_path / "sb"
    sb.mkdir()

    class _FlakyAG(AntigravityClient):
        def __init__(self) -> None:
            super().__init__(ls_address="localhost:59999", csrf_token="tok")
            self.fail = False

        async def list_conversations(self, **kwargs):  # type: ignore[override]
            if self.fail:
                raise ConnectionRefusedError("stale port")
            return [
                {
                    "id": "conv_snap_1",
                    "metadata": {"projectId": "outside-of-project"},
                    "annotations": {"title": "关键架构对话"},
                    "state": {"runState": "RUN_STATE_RUNNING", "updateTime": "2026-12-09T12:00:00Z"},
                }
            ]

    ag = _FlakyAG()
    bridge = RemoteAntigravityBridge(workspace_root=ws, ag_client=ag, pairing_token="tok_snap", sandbox_root=sb)

    # First call succeeds and persists snapshot
    res1 = asyncio.run(bridge.list_live_conversations(fresh=True))
    assert res1["total"] == 1
    assert res1["antigravity_reachable"] is True
    assert res1["antigravity_error"] == ""

    # Antigravity restarts on a new port -> old port refuses connection -> snapshot keeps list intact + emits clear warning!
    ag.fail = True
    res2 = asyncio.run(bridge.list_live_conversations(fresh=True))
    assert res2["total"] == 1
    assert res2["conversations"][0]["title"] == "关键架构对话"
    assert res2["conversations"][0]["stale"] is True
    assert res2["antigravity_reachable"] is False
    assert "端口" in res2["antigravity_error"]

