from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from ag_phone_bridge.lan_drop import LanDropError, LanDropService, load_or_create_identity
from ag_phone_bridge.mcp_plugin.server import create_mcp_server
from ag_phone_bridge.remote.antigravity_bridge import AntigravityClient, RemoteAntigravityBridge
from ag_phone_bridge.remote.server import create_remote_app


def test_identity_rsa_cert_and_uppercase_sha256_fingerprint(tmp_path: Path) -> None:
    id1 = load_or_create_identity(tmp_path)
    assert len(id1.fingerprint) == 64
    assert id1.fingerprint == id1.fingerprint.upper()
    assert id1.cert_path.exists() and id1.key_path.exists()

    # Reload returns exact same persistent identity
    id2 = load_or_create_identity(tmp_path)
    assert id2.fingerprint == id1.fingerprint


@pytest.mark.asyncio
async def test_lan_drop_https_loopback_files_folder_text_pin_manual_and_websend(tmp_path: Path) -> None:
    rx_ws = tmp_path / "rx_ws"
    rx_sb = tmp_path / "rx_sb"
    tx_ws = tmp_path / "tx_ws"
    tx_sb = tmp_path / "tx_sb"
    rx_ws.mkdir()
    tx_ws.mkdir()

    receiver = LanDropService(
        workspace_root=rx_ws,
        sandbox_root=rx_sb,
        alias="接收端 Mac",
        port=0,
        protocol="https",
        enable_multicast=False,
    )
    sender = LanDropService(
        workspace_root=tx_ws,
        sandbox_root=tx_sb,
        alias="发送端 手机",
        port=0,
        protocol="https",
        enable_multicast=False,
    )

    st_rx = await receiver.start()
    assert st_rx["running"] is True
    rx_port = int(st_rx["port"])
    assert rx_port > 0

    try:
        # 1. Peer discovery via POST /api/localsend/v2/register (mTLS HTTPS!)
        peer = await sender.probe_peer("127.0.0.1", port=rx_port, protocol="https")
        assert peer is not None
        assert peer.alias == "接收端 Mac"
        assert peer.fingerprint == receiver.identity.fingerprint

        # 2. Instant text / clipboard drop (HTTP 204 No Content per LocalSend v2.2 spec)
        res_txt = await sender.send_to_peer(target="接收端 Mac", text="你好，局域网直传测试！")
        assert res_txt["ok"] is True
        assert res_txt["status"] == "delivered_instant"
        rx_hist = receiver.status()["history"]
        assert any(h["is_text"] and "局域网直传测试" in h["text_preview"] for h in rx_hist)

        # 3. Binary file + nested folder transfer with SHA-256 verification
        src_dir = tmp_path / "project_bundle"
        (src_dir / "nested").mkdir(parents=True)
        f1 = tmp_path / "photo.bin"
        f1_bytes = b"\x89PNG\r\n" + (b"ABCD1234" * 4096)
        f1.write_bytes(f1_bytes)
        f2 = src_dir / "nested" / "report.md"
        f2.write_text("# 季度总结\n全部绿灯\n", encoding="utf-8")

        res_files = await sender.send_to_peer(target="接收端 Mac", file_paths=[str(f1), str(src_dir)])
        assert res_files["ok"] is True
        assert res_files["sent_count"] == 2

        rx_hist2 = receiver.status()["history"]
        photo_rec = next(h for h in rx_hist2 if h["file_name"] == "photo.bin")
        assert photo_rec["sha256"] == hashlib.sha256(f1_bytes).hexdigest()
        assert Path(photo_rec["local_path"]).read_bytes() == f1_bytes
        assert str(rx_sb.resolve()) in photo_rec["local_path"]

        nested_rec = next(h for h in rx_hist2 if h["file_name"].endswith("nested/report.md"))
        assert "全部绿灯" in Path(nested_rec["local_path"]).read_text(encoding="utf-8")

        # 4. PIN protection: 401 on wrong PIN, succeeds with correct PIN
        receiver.update_settings(pin="8848")
        with pytest.raises(LanDropError, match="PIN"):
            await sender.send_to_peer(target="接收端 Mac", text="bad pin", pin="0000")
        res_pin_ok = await sender.send_to_peer(target="接收端 Mac", text="good pin", pin="8848")
        assert res_pin_ok["ok"] is True
        receiver.update_settings(pin="")

        # 5. Manual accept / decline gate (quick_save=False)
        receiver.update_settings(quick_save=False)

        async def _decline_soon() -> None:
            for _ in range(80):
                pend = receiver.list_pending_incoming()
                if pend:
                    receiver.decide_incoming_session(pend[0]["session_id"], accept=False)
                    return
                await asyncio.sleep(0.02)

        t_dec = asyncio.create_task(_decline_soon())
        with pytest.raises(LanDropError, match="拒绝"):
            await sender.send_to_peer(target="接收端 Mac", text="please reject")
        await t_dec
        receiver.update_settings(quick_save=True)

        # 6. Reverse transfer / Share via Link (LocalSend v2.2 Download API + WebSend page)
        share = receiver.start_share_session(file_paths=[str(f1)], text="共享文本")
        assert share["active"] is True
        assert len(share["files"]) == 2
        async with sender._make_httpx_client(timeout=10.0) as hc:
            r_web = await hc.get(f"https://127.0.0.1:{rx_port}/")
            assert r_web.status_code == 200 and "局域网快传" in r_web.text

            r_pd = await hc.post(f"https://127.0.0.1:{rx_port}/api/localsend/v2/prepare-download")
            assert r_pd.status_code == 200
            pd = r_pd.json()
            sid = pd["sessionId"]
            photo_fid = next(fid for fid, fdto in pd["files"].items() if fdto["fileName"] == "photo.bin")
            r_dl = await hc.get(f"https://127.0.0.1:{rx_port}/api/localsend/v2/download?sessionId={sid}&fileId={photo_fid}")
            assert r_dl.status_code == 200 and r_dl.content == f1_bytes
    finally:
        await receiver.stop()


def test_gateway_landrop_api_mcp_tools_and_panel_ui(tmp_path: Path) -> None:
    ws = tmp_path / "gw_ws"
    sb = tmp_path / "gw_sb"
    ws.mkdir()
    bridge = RemoteAntigravityBridge(
        workspace_root=ws,
        ag_client=AntigravityClient(ls_address="", csrf_token=""),
        pairing_token="tok_ld_123",
        sandbox_root=sb,
    )
    ld = LanDropService(workspace_root=ws, sandbox_root=sb, port=0, enable_multicast=False)
    app = create_remote_app(bridge=bridge, workspace_root=ws, lan_drop_service=ld)
    client = TestClient(app)
    hdrs = {"X-VH-Token": "tok_ld_123"}

    # Plain-HTTP /landrop WebSend page + management API
    assert client.get("/landrop").status_code == 200
    st = client.get("/api/remote/landrop/status", headers=hdrs).json()
    assert st["ok"] is True and st["quick_save"] is True

    # Direct LocalSend v2 text drop over HTTP gateway
    prep = client.post(
        "/api/localsend/v2/prepare-upload",
        json={
            "info": {"alias": "iPhone Safari", "version": "2.1", "deviceType": "web", "fingerprint": "web_1", "port": 0, "protocol": "http"},
            "files": {"m1": {"id": "m1", "fileName": "clip.txt", "size": 12, "fileType": "text/plain", "preview": "hello drop!"}},
        },
    )
    assert prep.status_code == 204
    st2 = client.get("/api/remote/landrop/status", headers=hdrs).json()
    assert any("hello drop!" in h["text_preview"] for h in st2["history"])

    # MCP tools registered
    mcp = create_mcp_server(default_workspace_root=ws)
    tool_names = {t.name for t in mcp._tool_manager.list_tools()}
    for name in ("lan_drop_discover", "lan_drop_send", "lan_drop_inbox", "lan_drop_share_link", "app_landrop_action"):
        assert name in tool_names

    # Direct LocalSend v2 binary upload using `fileToken` (avoids `?token=` collision with relay auth)
    prep_bin = client.post(
        "/api/localsend/v2/prepare-upload",
        headers=hdrs,
        json={
            "info": {"alias": "Relay Phone", "version": "2.1", "deviceType": "web", "fingerprint": "web_2", "port": 0, "protocol": "http"},
            "files": {"f0": {"id": "f0", "fileName": "photo.bin", "size": 9, "fileType": "application/octet-stream"}},
        },
    )
    assert prep_bin.status_code == 200
    pd_bin = prep_bin.json()
    up_bin = client.post(
        f"/api/localsend/v2/upload?sessionId={pd_bin['sessionId']}&fileId=f0&fileToken={pd_bin['files']['f0']}",
        headers=hdrs,
        content=b"123456789",
    )
    assert up_bin.status_code == 200

    # Relay token extractor prefers X-VH-Token header over query `?token=`
    from ag_phone_bridge.remote.relay import _extract_token

    assert _extract_token({"x-vh-token": "relay_secret"}, "token=localsend_file_tok") == "relay_secret"
    assert _extract_token({}, "token=url_tok") == "url_tok"

    # Desktop panel.html contains new LAN Drop tab & controls
    panel_html = (Path(__file__).resolve().parents[1] / "src/ag_phone_bridge/mcp_plugin/panel.html").read_text(encoding="utf-8")
    assert 'data-tab="landrop"' in panel_html
    assert "局域网快传" in panel_html
    assert "btn-ld-scan" in panel_html
    assert "btn-ld-qr-toggle" in panel_html
    assert "ld-recv-path" in panel_html
    assert "btn-ld-share-pick" in panel_html

    # Mobile web `快传` button MUST propagate `?token=` so HTTPS relay routes cleanly (no 401!)
    mobile_html = (Path(__file__).resolve().parents[1] / "src/ag_phone_bridge/remote/mobile.html").read_text(encoding="utf-8")
    assert "ld.href = activeBase + '/landrop' + q;" in mobile_html
    ld_page = client.get("/landrop?token=tok_ld_123").text
    assert "resolveVhToken" in ld_page
    assert "back-mobile-link" in ld_page
    assert "btn-turbo-lan" in ld_page
    assert "sendToAi" in ld_page
    assert "loadMacFiles" in ld_page
    assert "/api/remote/landrop/fast-upload" in ld_page


def test_landrop_fast_upload_send_to_ai_and_mac_browse_download(tmp_path: Path) -> None:
    ws = tmp_path / "fast_ws"
    sb = tmp_path / "fast_sb"
    ws.mkdir()
    bridge = RemoteAntigravityBridge(
        workspace_root=ws,
        ag_client=AntigravityClient(ls_address="", csrf_token=""),
        pairing_token="tok_fast_999",
        sandbox_root=sb,
    )
    ld = LanDropService(workspace_root=ws, sandbox_root=sb, port=0, enable_multicast=False)
    app = create_remote_app(bridge=bridge, workspace_root=ws, lan_drop_service=ld)
    client = TestClient(app)
    hdrs = {"X-VH-Token": "tok_fast_999"}

    # 1. Single-RTT fast streaming upload
    photo_bytes = b"\xff\xd8\xff\xe0" + (b"IMGDATA" * 8000)
    r_up = client.post(
        "/api/remote/landrop/fast-upload?name=vacation.jpg&batch=test_batch",
        headers={**hdrs, "Content-Type": "application/octet-stream", "X-File-Type": "image/jpeg"},
        content=photo_bytes,
    )
    assert r_up.status_code == 200
    d_up = r_up.json()
    assert d_up["ok"] is True
    assert d_up["file_name"] == "vacation.jpg"
    assert d_up["is_image"] is True
    assert d_up["size_bytes"] == len(photo_bytes)
    assert Path(d_up["saved_path"]).read_bytes() == photo_bytes
    assert d_up["speed_mbps"] > 0

    # 2. Browse Mac inbox & sandbox files and download back to phone
    r_list = client.get("/api/remote/landrop/mac-files?scope=inbox", headers=hdrs)
    assert r_list.status_code == 200
    d_list = r_list.json()
    assert d_list["ok"] is True
    assert any(it["is_dir"] and it["name"] == "test_batch" for it in d_list["items"])

    r_sub = client.get("/api/remote/landrop/mac-files?scope=inbox&subpath=test_batch", headers=hdrs)
    assert r_sub.status_code == 200
    sub_items = r_sub.json()["items"]
    assert any(it["name"] == "vacation.jpg" and it["is_image"] for it in sub_items)

    r_dl = client.get(
        "/api/remote/landrop/mac-download?scope=inbox&path=test_batch/vacation.jpg",
        headers=hdrs,
    )
    assert r_dl.status_code == 200
    assert r_dl.content == photo_bytes

    # Path traversal & dotfile access MUST be blocked
    assert client.get("/api/remote/landrop/mac-files?scope=inbox&subpath=../..", headers=hdrs).status_code == 400
    assert client.get("/api/remote/landrop/mac-download?scope=inbox&path=../../etc/passwd", headers=hdrs).status_code == 400
    assert client.get("/api/remote/landrop/mac-files?scope=root", headers=hdrs).status_code == 400
    assert client.get("/api/remote/landrop/mac-files?scope=inbox").status_code == 401

    # 3. Direct multipart send-to-ai (dispatches cleanly even without live Antigravity LS -> falls back to job)
    r_ai = client.post(
        "/api/remote/landrop/send-to-ai",
        headers=hdrs,
        data={"instruction": "识别这张图片里的数字", "conv_id": "__new__", "send_mode": "auto"},
        files={"files": ("receipt.jpg", b"\xff\xd8\xff\xe0TESTIMG", "image/jpeg")},
    )
    assert r_ai.status_code == 200
    d_ai = r_ai.json()
    assert d_ai["mode"] == "dispatch"
    assert len(d_ai["saved_files"]) == 1
    assert Path(d_ai["saved_files"][0]["saved_path"]).exists()

    # 4. Hand-off already-saved file to AI via JSON local_paths (zero re-upload)
    r_ai2 = client.post(
        "/api/remote/landrop/send-to-ai",
        headers=hdrs,
        json={"local_paths": [d_up["saved_path"]], "instruction": "整理这张图", "conv_id": "__new__"},
    )
    assert r_ai2.status_code == 200
    assert len(r_ai2.json()["saved_files"]) == 1

    # 5. Selectable destination folder (`dest` + `dest_sub`) & custom default receive_root persistence
    sub_dir = tmp_path / "custom_save_dir"
    r_cfg = client.post("/api/remote/landrop/settings", headers=hdrs, json={"receive_root": str(sub_dir)})
    assert r_cfg.status_code == 200
    assert Path(r_cfg.json()["receive_root"]).resolve() == sub_dir.resolve()
    assert any(d["id"] == "custom" and d["is_default"] for d in r_cfg.json()["save_destinations"])

    r_up_custom = client.post(
        "/api/remote/landrop/fast-upload?name=exact_name.jpg&dest=custom&dest_sub=trip_photos",
        headers={**hdrs, "Content-Type": "application/octet-stream", "X-File-Type": "image/jpeg"},
        content=b"CUSTOM_PHOTO",
    )
    assert r_up_custom.status_code == 200
    dc = r_up_custom.json()
    assert Path(dc["saved_path"]).resolve() == (sub_dir / "trip_photos" / "exact_name.jpg").resolve()
    assert Path(dc["saved_path"]).read_bytes() == b"CUSTOM_PHOTO"
    assert "trip_photos" in dc["dest_label"]

    # Reject traversal in dest_sub & invalid dest scope
    assert client.post(
        "/api/remote/landrop/fast-upload?name=x.bin&dest=inbox&dest_sub=../../tmp",
        headers=hdrs,
        content=b"bad",
    ).status_code == 400
    assert client.post(
        "/api/remote/landrop/fast-upload?name=x.bin&dest=invalid_scope",
        headers=hdrs,
        content=b"bad",
    ).status_code == 400

    # Reloading LanDropService restores persisted custom receive_root
    ld_reloaded = LanDropService(workspace_root=ws, sandbox_root=sb, port=0, enable_multicast=False)
    assert ld_reloaded.receive_root.resolve() == sub_dir.resolve()

    # 6. Status includes lan_auth_url, save_destinations & receive_root_display
    st = client.get("/api/remote/landrop/status", headers=hdrs).json()
    assert "tok_fast_999" in st["lan_auth_url"]
    assert st["lan_auth_qr_svg"].startswith("<svg")
    assert len(st["save_destinations"]) >= 4

    # 7. Phone /landrop page includes unified AI vs Folder destination picker
    ld_html = client.get("/landrop?token=tok_fast_999").text
    assert "dest-card-ai" in ld_html
    assert "dest-card-mac" in ld_html
    assert "dest-folder-grid" in ld_html
    assert "dest-preview-path" in ld_html
    assert "toggleSubfolderPicker" in ld_html


@pytest.mark.asyncio
async def test_relay_streaming_upload_passthrough(tmp_path: Path) -> None:
    from ag_phone_bridge.remote.relay import StandbyRelayServer

    received = bytearray()

    async def _upstream_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        cl = 0
        for ln in head.decode("latin1").split("\r\n")[1:]:
            if ln.lower().startswith("content-length:"):
                cl = int(ln.split(":", 1)[1].strip())
        if cl > 0:
            received.extend(await reader.readexactly(cl))
        body = b'{"ok":true,"streamed":true}'
        resp = (
            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        ).encode("latin1") + body
        writer.write(resp)
        await writer.drain()
        writer.close()

    up_srv = await asyncio.start_server(_upstream_handler, "127.0.0.1", 0)
    up_port = up_srv.sockets[0].getsockname()[1]

    relay = StandbyRelayServer(
        listen_host="127.0.0.1",
        listen_port=0,
        upstream_host="127.0.0.1",
        upstream_port=up_port,
        data_dir=tmp_path / "relay_stream",
        token="tok_stream_1",
    )
    await relay.start()
    relay_port = relay._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    try:
        payload = b"Z" * 180_000
        async with httpx.AsyncClient(trust_env=False, timeout=10.0) as hc:
            r = await hc.post(
                f"http://127.0.0.1:{relay_port}/api/remote/landrop/fast-upload?name=big.bin",
                headers={"X-VH-Token": "tok_stream_1", "Content-Type": "application/octet-stream"},
                content=payload,
            )
        assert r.status_code == 200
        assert r.json()["streamed"] is True
        assert bytes(received) == payload
    finally:
        await relay.stop()
        up_srv.close()
        await up_srv.wait_closed()
