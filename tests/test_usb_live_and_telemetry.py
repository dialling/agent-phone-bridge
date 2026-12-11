from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path
from typing import List, Optional

import av
import pytest
from PIL import Image, ImageDraw

from ag_phone_bridge.phone.ios_screen_ocr import ensure_vision_helper
from ag_phone_bridge.phone.live_stream import FrameStreamRecorder, PhoneLiveStreamManager, _diff_new_lines
from ag_phone_bridge.phone.usb_bridge import PhoneDeviceInfo, USBPhoneBridge


def _make_frame(color: tuple[int, int, int], box_color: tuple[int, int, int], box_x: int = 40) -> Image.Image:
    img = Image.new("RGB", (360, 640), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([box_x, 120, box_x + 200, 320], fill=box_color)
    return img


def test_frame_stream_recorder_mp4_keyframe_diff_and_line_dedup(tmp_path: Path) -> None:
    rec = FrameStreamRecorder(
        tmp_path / "sess",
        fps=8.0,
        max_width=360,
        record_video=True,
        keyframe_threshold=0.04,
        min_keyframe_interval=0.0,
    )

    f1 = _make_frame((15, 18, 25), (240, 240, 240), box_x=20)
    f2_same = _make_frame((15, 18, 25), (240, 240, 240), box_x=20)
    f3_changed = _make_frame((230, 235, 245), (30, 80, 200), box_x=100)

    ev1 = rec.push_image(f1, ts=100.0)
    ev2 = rec.push_image(f2_same, ts=100.2)
    ev3 = rec.push_image(f3_changed, ts=101.0)
    mp4 = rec.close()

    assert ev1["keyframe"] is True and ev1["kf_index"] == 1
    assert ev2["keyframe"] is False and ev2["delta"] < 0.01
    assert ev3["keyframe"] is True and ev3["kf_index"] == 2
    assert (tmp_path / "sess" / "latest.jpg").exists()
    assert Path(ev1["kf_path"]).exists()
    assert Path(ev3["kf_path"]).exists()

    # Verify real playable MP4 video stream
    assert mp4 is not None and mp4.exists() and mp4.stat().st_size > 500
    with av.open(str(mp4)) as container:
        vstream = container.streams.video[0]
        decoded = sum(1 for _ in container.decode(vstream))
        assert decoded >= 3

    assert _diff_new_lines(["微信", "消息1", "消息2"], ["微信", "消息2", "消息3", "消息4"]) == ["消息3", "消息4"]


@pytest.mark.asyncio
async def test_live_stream_manager_continuous_android_video_session(tmp_path: Path) -> None:
    frames = [
        _make_frame((20, 20, 30), (250, 250, 250), box_x=20),
        _make_frame((20, 20, 30), (250, 250, 250), box_x=20),
        _make_frame((240, 220, 180), (40, 60, 220), box_x=90),
    ]
    png_frames: List[bytes] = []
    for im in frames:
        b = io.BytesIO()
        im.save(b, format="PNG")
        png_frames.append(b.getvalue())

    class _FakeAndroidStreamBridge(USBPhoneBridge):
        def __init__(self) -> None:
            super().__init__(adb_path="/nonexistent/adb_fake")
            self.idx = 0

        async def resolve_device(self, serial: Optional[str] = None) -> PhoneDeviceInfo:
            return PhoneDeviceInfo(serial="AND_LIVE_01", platform="android", state="ready", model="Pixel 9", os_version="Android 15")

        async def _run_adb(self, args: List[str], serial: Optional[str] = None, timeout: float = 15.0):
            if args[:2] == ["exec-out", "screencap"]:
                data = png_frames[min(self.idx, len(png_frames) - 1)]
                self.idx += 1
                return 0, data, b""
            return 1, b"", b"unsupported"

    mgr = PhoneLiveStreamManager(_FakeAndroidStreamBridge(), base_dir=tmp_path / "streams")
    sess = await mgr.start_stream(fps=12.0, max_width=360, record_video=True, ocr_timeline=False)
    assert sess.status == "streaming"

    for _ in range(40):
        await asyncio.sleep(0.05)
        st_cur = mgr.get_status(sess.session_id, include_preview_b64=False)
        if st_cur.get("frame_count", 0) >= 2:
            break
    status = mgr.get_status(sess.session_id, include_preview_b64=True)
    assert status["active"] is True
    assert status["preview_data_uri"].startswith("data:image/jpeg;base64,")

    stopped = await mgr.stop_stream()
    assert stopped is not None
    assert stopped.status == "stopped"
    assert stopped.frame_count >= 2
    assert Path(stopped.video_path).exists()
    assert Path(stopped.timeline_md_path).exists()


@pytest.mark.asyncio
async def test_android_deep_memory_storage_processes_and_browse_storage() -> None:
    class _FakeTelemetryBridge(USBPhoneBridge):
        async def resolve_device(self, serial: Optional[str] = None) -> PhoneDeviceInfo:
            return PhoneDeviceInfo(serial="AND_TEL_01", platform="android", state="ready", model="Xiaomi 15", os_version="Android 15")

        async def _run_adb(self, args: List[str], serial: Optional[str] = None, timeout: float = 15.0):
            joined = " ".join(args)
            if "/proc/meminfo" in joined:
                return (
                    0,
                    b"MemTotal:       12288000 kB\nMemFree:         1024000 kB\nMemAvailable:    4096000 kB\nCached:          2048000 kB\nSwapTotal:       4096000 kB\nSwapFree:        3072000 kB\n",
                    b"",
                )
            if "dumpsys meminfo" in joined:
                return (
                    0,
                    b"Total PSS by process:\n    412,672K: com.tencent.mm (pid 1820 / activities)\n    205,824K: tv.danmaku.bili (pid 2210 / activities)\n\nTotal RAM: 12,000,000K\n",
                    b"",
                )
            if "df -k" in joined:
                return (
                    0,
                    b"Filesystem     1K-blocks      Used Available Use% Mounted on\n/dev/block/dm  234881024 117440512 117440512  50% /data\n",
                    b"",
                )
            if "du -sk" in joined:
                return 0, b"524288\t/sdcard/DCIM\n1048576\t/sdcard/Android/data/com.tencent.mm\n", b""
            if "dumpsys battery" in joined:
                return (
                    0,
                    b"Current Battery Service state:\n  USB powered: true\n  level: 86\n  temperature: 315\n  voltage: 4210\n  status: 2\n  technology: Li-poly\n",
                    b"",
                )
            if "top -n 1" in joined:
                return (
                    0,
                    b"  PID USER         PR  NI VIRT  RES  SHR S[%CPU] %MEM     TIME+ ARGS\n 1820 u0_a211      10 -10  18G 420M 190M S 14.5  3.4   2:10.12 com.tencent.mm\n",
                    b"",
                )
            if "dumpsys window" in joined:
                return 0, b"  mCurrentFocus=Window{abc u0 com.tencent.mm/com.tencent.mm.ui.LauncherUI}\n", b""
            if "wlan0" in joined:
                return 0, b'    inet 192.168.1.66/24 brd 192.168.1.255 scope global wlan0\n mWifiInfo SSID: "Studio5G"\n', b""
            if "logcat -d" in joined:
                return 0, b"12-08 20:00:01 I WeChat: sync ok\n12-08 20:00:02 E DemoApp: timeout\n", b""
            if "getprop ro.product.model" in joined:
                return 0, b"model=Xiaomi 15\nbrand=Xiaomi\nabi=arm64-v8a\nsdk=35\nrelease=15\ncores=8\nPhysical size: 1200x2670\n", b""
            if "printf '%s\\t%s\\t%s\\t%s\\n'" in joined:
                return 0, b"D\t0\t1760000000\tDCIM\nF\t52428800\t1760000100\tdemo_video.mp4\nF\t4096\t1760000200\tnotes.txt\n", b""
            return 0, b"", b""

    bridge = _FakeTelemetryBridge()
    data = await bridge.inspect_device_data(
        sections=["hardware", "memory", "storage", "battery", "processes", "foreground", "network", "logs"],
        log_filter="WeChat",
    )
    assert data["hardware"]["model"] == "Xiaomi 15"
    assert data["memory"]["total_mb"] == 12000.0
    assert data["memory"]["used_mb"] == 8000.0
    assert data["memory"]["top_processes_by_ram"][0]["process"] == "com.tencent.mm"
    assert data["memory"]["top_processes_by_ram"][0]["pss_mb"] == 403.0
    assert data["storage"]["used_percent"] == 50.0
    assert data["storage"]["top_folders"][0]["path"] == "/sdcard/Android/data/com.tencent.mm"
    assert data["battery"]["level_percent"] == 86
    assert data["battery"]["temperature_c"] == 31.5
    assert data["battery"]["charging"] is True
    assert data["processes"][0]["name"] == "com.tencent.mm"
    assert data["foreground"]["package"] == "com.tencent.mm"
    assert data["network"]["wifi_ip"] == "192.168.1.66"
    assert data["logs"] == ["12-08 20:00:01 I WeChat: sync ok"]

    browsed = await bridge.browse_storage(path="/sdcard", sort_by="size")
    assert browsed["count"] == 3
    assert browsed["entries"][0]["is_dir"] is True and browsed["entries"][0]["name"] == "DCIM"
    assert browsed["entries"][1]["name"] == "demo_video.mp4"


def test_macos_swift_streamer_helper_compiles() -> None:
    if sys.platform != "darwin":
        pytest.skip("macOS only")
    helper = ensure_vision_helper()
    assert helper is not None and helper.exists()


@pytest.mark.asyncio
async def test_mtp_device_rejects_raw_adb_stream_and_web_cast_ingests_frames_and_video(tmp_path: Path) -> None:
    from ag_phone_bridge.phone.usb_bridge import USBPhoneError

    class _FakeMtpOnlyBridge(USBPhoneBridge):
        async def resolve_device(self, serial: Optional[str] = None, *, allow_mtp_locked: bool = False) -> PhoneDeviceInfo:
            return PhoneDeviceInfo(
                serial="MTP_REDMI_01",
                platform="android",
                state="ready",
                model="Xiaomi REDMI K90 Max",
                os_version="Android · 即插即用(MTP)",
                connection="usb_mtp",
            )

    mgr = PhoneLiveStreamManager(_FakeMtpOnlyBridge(), base_dir=tmp_path / "mtp_streams")
    with pytest.raises(USBPhoneError) as exc_info:
        await mgr.start_stream(mode="usb", ocr_timeline=False)
    assert "MTP" in str(exc_info.value)

    # Zero-ADB web_cast session accepts live JPEG frames AND uploaded screen-recording MP4
    cast_sess = await mgr.start_web_cast_session(fps=8.0, max_width=360, record_video=True, ocr_timeline=False)
    assert cast_sess.source == "web_cast"
    assert len(cast_sess.cast_key) >= 12

    buf1 = io.BytesIO()
    _make_frame((15, 20, 35), (250, 240, 230), box_x=20).save(buf1, format="JPEG")
    ev1 = await mgr.ingest_frame_bytes(buf1.getvalue(), session_id=cast_sess.session_id)
    assert ev1["seq"] == 1

    # Also build a real 3-frame MP4 and import it via ingest_video_file
    src_rec = FrameStreamRecorder(tmp_path / "src_vid", fps=6.0, max_width=320, record_video=True)
    for x in (10, 60, 110):
        src_rec.push_image(_make_frame((30, 40, 50), (220, 180, 90), box_x=x))
    src_mp4 = src_rec.close()
    assert src_mp4 is not None
    imp = await mgr.ingest_video_file(src_mp4.read_bytes(), filename="screen_rec.mp4", session_id=cast_sess.session_id)
    assert imp["frames_imported"] >= 1

    st = mgr.get_status(cast_sess.session_id, include_preview_b64=True)
    assert st["active"] is True
    assert st["preview_data_uri"].startswith("data:image/jpeg;base64,")
    assert st["session"]["frame_count"] >= 2

    stopped = await mgr.stop_stream()
    assert stopped is not None
    assert stopped.status == "stopped"
    assert Path(stopped.video_path).exists() and Path(stopped.video_path).stat().st_size > 400


@pytest.mark.asyncio
async def test_gateway_cast_fallback_and_wireless_adb_pair(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from ag_phone_bridge.remote.antigravity_bridge import RemoteAntigravityBridge
    from ag_phone_bridge.remote.server import create_remote_app

    # 1. Verify wireless ADB pairing invokes `adb pair` and `adb connect`
    calls: List[List[str]] = []

    class _FakeWifiAdbBridge(USBPhoneBridge):
        async def _run_adb(self, args: List[str], serial: Optional[str] = None, timeout: float = 15.0):
            calls.append(args)
            if args[:1] == ["pair"]:
                return 0, b"Successfully paired to 192.168.1.25:41234", b""
            if args[:1] == ["connect"]:
                return 0, b"connected to 192.168.1.25:38421", b""
            return 0, b"List of devices attached\n192.168.1.25:38421\tdevice model:REDMI_K90_Max\n", b""

        async def _detect_ios(self):
            return []

    wb = _FakeWifiAdbBridge()
    res = await wb.pair_wireless_adb(
        connect_addr="192.168.1.25:38421",
        pair_addr="192.168.1.25:41234",
        pair_code="123456",
    )
    assert res["ok"] is True
    assert any(c[:1] == ["pair"] for c in calls)
    assert any(c[:1] == ["connect"] for c in calls)

    # 2. Verify gateway `/api/usb/stream` web_cast + `/api/usb/stream/frame` + `/cast` HTML
    bridge = RemoteAntigravityBridge(workspace_root=tmp_path, sandbox_root=tmp_path / "sb")
    app = create_remote_app(bridge=bridge)
    tok = bridge.pairing_token
    with TestClient(app) as client:
        r_start = client.post(
            "/api/usb/stream",
            headers={"X-VH-Token": tok},
            json={"action": "start", "mode": "web_cast", "include_preview": True},
        )
        assert r_start.status_code == 200
        d = r_start.json()
        assert d["ok"] is True
        assert d["active"] is True
        assert "/cast?" in d["cast_url"]
        assert "<svg" in d["cast_qr_svg"]
        sid = d["session"]["session_id"]
        ckey = d["session"]["cast_key"]

        # GET /cast returns the mobile caster page with instruction controls
        r_cast = client.get(f"/cast?session={sid}&key={ckey}")
        assert r_cast.status_code == 200
        assert "手机实时画面推流" in r_cast.text
        assert "cast-cmd-input" in r_cast.text
        assert "btn-cmd-frame" in r_cast.text
        assert "token=" in d["cast_url"]

        # POST /api/usb/stream/frame with cast_key ingests frame cleanly
        jbuf = io.BytesIO()
        _make_frame((40, 90, 140), (255, 255, 255), box_x=30).save(jbuf, format="JPEG")
        r_frame = client.post(
            f"/api/usb/stream/frame?session_id={sid}&key={ckey}",
            content=jbuf.getvalue(),
            headers={"Content-Type": "image/jpeg"},
        )
        assert r_frame.status_code == 200 and r_frame.json()["seq"] == 1

        # Calling start again from desktop while phone is casting MUST reuse the active session (not destroy it!)
        r_reuse = client.post(
            "/api/usb/stream",
            headers={"X-VH-Token": tok},
            json={"action": "start", "mode": "auto", "include_preview": True},
        )
        assert r_reuse.status_code == 200
        assert r_reuse.json()["reused"] is True
        assert r_reuse.json()["session"]["session_id"] == sid
        assert r_reuse.json()["session"]["frame_count"] == 1

        # Snapshot creates an immutable JPEG while keeping the live stream running
        r_snap = client.post(
            "/api/usb/stream",
            headers={"X-VH-Token": tok},
            json={"action": "snapshot"},
        )
        assert r_snap.status_code == 200
        snap_data = r_snap.json()
        assert snap_data["ok"] is True
        assert snap_data["active"] is True
        assert Path(snap_data["snapshot_path"]).exists()

        # POST /api/usb/stream/command dispatches instruction + frame directly to AI
        captured_cmd: Dict[str, Any] = {}

        async def _fake_reply(conv_id_arg: str, text_arg: str, **kwargs: Any) -> Dict[str, Any]:
            captured_cmd["conv_id"] = conv_id_arg
            captured_cmd["text"] = text_arg
            captured_cmd["files"] = kwargs.get("uploaded_files") or []
            return {"ok": True, "delivery_mode": "desktop_direct", "conversation_id": conv_id_arg}

        bridge.reply_to_conversation = _fake_reply  # type: ignore[method-assign]
        r_cmd = client.post(
            f"/api/usb/stream/command?session_id={sid}&key={ckey}",
            json={"instruction": "帮我看看画面里的报错", "mode": "frame", "conv_id": "conv_live_1"},
        )
        assert r_cmd.status_code == 200
        cmd_d = r_cmd.json()
        assert cmd_d["ok"] is True
        assert cmd_d["conversation_id"] == "conv_live_1"
        assert Path(cmd_d["snapshot_path"]).exists()
        assert "帮我看看画面里的报错" in captured_cmd["text"]
        assert len(captured_cmd["files"]) == 1

        r_st = client.post(
            "/api/usb/stream",
            headers={"X-VH-Token": tok},
            json={"action": "status", "include_preview": True},
        )
        assert r_st.status_code == 200
        assert r_st.json()["active"] is True
        assert r_st.json()["preview_data_uri"].startswith("data:image/jpeg;base64,")
        assert r_st.json()["session"]["frame_count"] == 1

        r_stop = client.post("/api/usb/stream", headers={"X-VH-Token": tok}, json={"action": "stop"})
        assert r_stop.status_code == 200 and r_stop.json()["active"] is False
        assert r_stop.json()["session"]["status"] == "stopped"

    # Verify desktop panel.html has auto-sync live watcher + inline command bar
    panel_html = (Path(__file__).resolve().parents[1] / "src/ag_phone_bridge/mcp_plugin/panel.html").read_text(encoding="utf-8")
    assert "live-cmd-input" in panel_html
    assert "btn-live-snap" in panel_html
    assert "btn-live-cmd-go" in panel_html
    assert "已自动同步手机实时画面" in panel_html
