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
