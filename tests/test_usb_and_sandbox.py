from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import List, Optional

import pytest

from ag_phone_bridge.phone import USBPhoneBridge, USBPhoneError
from ag_phone_bridge.sandbox import TaskFolderError, TaskFolderManager


def test_sandbox_folder_lifecycle_and_path_jail(tmp_path: Path) -> None:
    mgr = TaskFolderManager(tmp_path, tasks_dir_name="")
    info = mgr.open_task_folder(task_name="整理周报", requirement="整理手机传来的资料")
    folder = Path(info.folder_path)
    assert folder.exists()
    assert (folder / "inbound").is_dir()
    assert (folder / "output").is_dir()
    assert (folder / "TASK.md").exists()

    mgr.record_imported_file(folder, {"remote_path": "/sdcard/Download/a.pdf", "sha256": "abc"})
    assert len(mgr.list_task_folders()) == 1

    with pytest.raises(TaskFolderError):
        mgr.finalize_task_folder(tmp_path, action="discard")

    (folder / "output" / "report.md").write_text("# Report\n", encoding="utf-8")
    res = mgr.finalize_task_folder(folder, action="commit", final_name="weekly-report", summary="Done")
    assert res["ok"] is True
    final_dir = Path(res["receipt"]["final_path"])
    assert final_dir.name == "weekly-report"
    assert (final_dir / "RECEIPT.json").exists()

    info2 = mgr.open_task_folder(task_name="temp", requirement="drop")
    assert mgr.finalize_task_folder(Path(info2.folder_path), action="discard")["ok"] is True
    assert not Path(info2.folder_path).exists()


class _MockAndroidBridge(USBPhoneBridge):
    def __init__(self, connected: bool = True) -> None:
        super().__init__(adb_path="adb")
        self.connected = connected
        self.adb_calls: List[List[str]] = []

    async def _detect_ios(self):
        return []

    async def _run_adb(self, args: List[str], serial: Optional[str] = None, timeout: float = 15.0):
        self.adb_calls.append(list(args))
        if not self.connected:
            return 0, b"List of devices attached\n\n", b""
        if args[:2] == ["devices", "-l"]:
            return 0, b"List of devices attached\nPIXEL9USB device usb:1-1 model:Pixel_9\n", b""
        if args == ["shell", "getprop", "ro.build.version.release"]:
            return 0, b"15\n", b""
        if args == ["shell", "pm", "list", "packages", "-3"]:
            return 0, b"package:tv.danmaku.bili\npackage:com.miHoYo.Yuanshen\n", b""
        if args[0] == "shell" and "find" in args[1]:
            cmd = args[1]
            if "tv.danmaku.bili" in cmd:
                return (
                    0,
                    b"1765170100|300|/sdcard/Android/data/tv.danmaku.bili/download/1/c_1/entry.json\n"
                    b"1765170099|4096|/sdcard/Android/data/tv.danmaku.bili/download/1/c_1/80/video.m4s\n",
                    b"",
                )
            if "/sdcard/Books" in cmd:
                return 0, "1765170200|10240|/sdcard/Books/三体.epub\n1765170190|512|/sdcard/Download/x.apk\n".encode("utf-8"), b""
            return 0, b"1765170300|2048|/sdcard/Download/WeiXin/budget.xlsx\n", b""
        if args[:2] == ["shell", "cat"] and "entry.json" in args[2]:
            return 0, json.dumps({"title": "架构精讲", "bvid": "BV1xx411c7mD"}, ensure_ascii=False).encode("utf-8"), b""
        if args[0] == "pull":
            Path(args[2]).write_bytes(b"PAYLOAD")
            return 0, b"1 file pulled.\n", b""
        return 0, b"", b""


@pytest.mark.asyncio
async def test_usb_bridge_categories_bilibili_novels_and_sha256_pull(tmp_path: Path) -> None:
    b = _MockAndroidBridge(connected=True)
    devs = await b.detect_devices()
    assert len(devs) == 1 and devs[0].state == "ready"

    apps = await b.list_apps(query="bili")
    assert apps["count"] == 1

    _, bili = await b.list_files(category="bilibili")
    v = next(x for x in bili if x.name == "video.m4s")
    assert v.metadata["title"] == "架构精讲"

    _, novels = await b.list_files(category="novels")
    assert [x.name for x in novels] == ["三体.epub"]

    inbound = tmp_path / "inbound"
    p1 = await b.pull_file("/sdcard/Download/WeiXin/budget.xlsx", inbound)
    p2 = await b.pull_file("/sdcard/Download/WeiXin/budget.xlsx", inbound)
    assert p1.sha256 == hashlib.sha256(b"PAYLOAD").hexdigest()
    assert Path(p1.local_path).name == "budget.xlsx"
    assert Path(p2.local_path).name == "budget_1.xlsx"

    b.connected = False
    with pytest.raises(USBPhoneError):
        await b.list_files()


def test_ios_system_junk_filter() -> None:
    from ag_phone_bridge.phone.usb_bridge import _is_ios_system_junk

    assert _is_ios_system_junk("downloads.28.sqlitedb", "/Downloads/downloads.28.sqlitedb") is True
    assert _is_ios_system_junk("downloads.28.sqlitedb-wal", "/Downloads/downloads.28.sqlitedb-wal") is True
    assert _is_ios_system_junk("meta.plist", "/PhotoData/meta.plist") is True
    assert _is_ios_system_junk("IMG_9663.HEIC", "/DCIM/109APPLE/IMG_9663.HEIC") is False
    assert _is_ios_system_junk("合同扫描件.pdf", "/Documents/合同扫描件.pdf") is False


@pytest.mark.asyncio
async def test_push_android_bundle_via_adb() -> None:
    from ag_phone_bridge.remote import push_android_bundle_via_adb

    b = _MockAndroidBridge(connected=True)
    res = await push_android_bundle_via_adb(
        bridge=b,
        base_url="http://192.168.1.9:8787",
        token="tok_android_1",
        open_browser=True,
    )
    assert res["ok"] is True
    assert res["remote_dir"] == "/sdcard/Download/Antigravity"
    assert len(res["pushed_files"]) == 2
    assert res["opened_url"] == "http://192.168.1.9:8787/android?token=tok_android_1"
    push_cmds = [c for c in b.adb_calls if c and c[0] == "push"]
    assert len(push_cmds) == 2
    assert any(c[:3] == ["shell", "am", "start"] for c in b.adb_calls)


@pytest.mark.asyncio
async def test_zero_config_usb_mtp_parsers_and_bridge_integration(tmp_path: Path) -> None:
    import struct
    from ag_phone_bridge.phone.usb_bridge import PhoneDeviceInfo
    from ag_phone_bridge.phone.mtp_bridge import (
        FMT_ASSOCIATION,
        MTPDeviceDescriptor,
        _encode_ptp_string,
        parse_device_info_payload,
        parse_object_info_payload,
        parse_storage_info_payload,
    )

    # 1. Verify binary MTP DeviceInfo, StorageInfo, and ObjectInfo parsers
    dev_payload = (
        struct.pack("<HIH", 100, 6, 100)
        + _encode_ptp_string("microsoft.com: 1.0; android.com: 1.0;")
        + struct.pack("<H", 0)
        + struct.pack("<IHH", 2, 0x1001, 0x1002)  # ops
        + struct.pack("<I", 0)  # events
        + struct.pack("<IH", 1, 0x5001)  # props
        + struct.pack("<I", 0)  # capture_fmts
        + struct.pack("<I", 0)  # playback_fmts
        + _encode_ptp_string("Xiaomi")
        + _encode_ptp_string("REDMI K90 Max")
        + _encode_ptp_string("1.0")
        + _encode_ptp_string("SER_MTP_01")
    )
    di = parse_device_info_payload(dev_payload)
    assert di["manufacturer"] == "Xiaomi"
    assert di["model"] == "REDMI K90 Max"
    assert 0x5001 in di["properties"]

    sto_payload = (
        struct.pack("<HHHQQI", 3, 2, 0, 256 * 1024**3, 128 * 1024**3, 9999)
        + _encode_ptp_string("Internal shared storage")
        + _encode_ptp_string("")
    )
    si = parse_storage_info_payload(0x00010001, sto_payload)
    assert si["total_gb"] == 256.0
    assert si["available_gb"] == 128.0
    assert si["used_percent"] == 50.0

    obj_hdr = bytearray(52)
    struct.pack_into("<I", obj_hdr, 0, 0x00010001)
    struct.pack_into("<H", obj_hdr, 4, FMT_ASSOCIATION)
    struct.pack_into("<I", obj_hdr, 8, 0)
    struct.pack_into("<I", obj_hdr, 38, 0xFFFFFFFF)
    oi = parse_object_info_payload(42, bytes(obj_hdr) + _encode_ptp_string("Download") + _encode_ptp_string("") + _encode_ptp_string("20261210T194000"))
    assert oi.is_dir is True
    assert oi.filename == "Download"
    assert oi.modification_date == "2026-12-10 19:40:00"

    # 2. Verify USBPhoneBridge seamlessly dispatches list_files / pull_file / inspect / browse via MTP when connection=='usb_mtp'
    class _FakeMTPBridge:
        def is_available(self) -> bool:
            return True

        async def detect_devices(self):
            return [
                MTPDeviceDescriptor(
                    serial="SER_MTP_01",
                    usb_serial="SER_MTP_01",
                    vendor_id=0x2717,
                    product_id=0xFF40,
                    manufacturer="Xiaomi",
                    model="Xiaomi REDMI K90 Max",
                    device_version="1.0",
                    friendly_name="REDMI K90 Max",
                    battery_percent=67,
                    storage_ids=[0x00010001],
                    storages=[si],
                )
            ]

        async def list_category_files(self, **kwargs):
            return [
                {
                    "remote_path": "mtp://101/Download/WeiXin/spec.pdf",
                    "name": "spec.pdf",
                    "size_bytes": 12,
                    "modified_hint": "2026-12-10 19:40:00",
                    "source": "android_mtp",
                    "category": "wechat",
                    "metadata": {"handle": 101, "display_path": "/Download/WeiXin/spec.pdf"},
                }
            ]

        async def pull_file(self, *, serial=None, remote_path: str, dest_dir: Path):
            dest = dest_dir / "spec.pdf"
            dest.write_bytes(b"hello_mtp_12")
            return {
                "remote_path": remote_path,
                "local_path": str(dest.resolve()),
                "size_bytes": 12,
                "sha256": hashlib.sha256(b"hello_mtp_12").hexdigest(),
                "pulled_at": "2026-12-10T11:40:00+00:00",
            }

        async def inspect_system(self, *, serial=None):
            return {"mode": "usb_mtp_zero_config", "battery": {"level_percent": 67}, "storage": si}

        async def browse_storage(self, **kwargs):
            return {"path": "/", "count": 1, "entries": [{"name": "Download", "path": "/Download", "is_dir": True, "size_bytes": 0}]}

    ub = USBPhoneBridge()
    ub.mtp = _FakeMTPBridge()  # type: ignore[assignment]

    async def _fake_detect():
        return [
            PhoneDeviceInfo(
                serial="SER_MTP_01",
                platform="android",
                state="ready",
                model="Xiaomi REDMI K90 Max",
                os_version="Android · 即插即用(MTP) · 电量 67%",
                connection="usb_mtp",
            )
        ]

    ub.detect_devices = _fake_detect  # type: ignore[method-assign]
    dev, files = await ub.list_files(category="wechat")
    assert dev.connection == "usb_mtp"
    assert len(files) == 1 and files[0].name == "spec.pdf" and files[0].source == "微信"

    pulled = await ub.pull_file(files[0].remote_path, tmp_path / "inbound")
    assert Path(pulled.local_path).read_bytes() == b"hello_mtp_12"

    insp = await ub.inspect_device_data()
    assert insp["battery"]["level_percent"] == 67
    assert insp["storage"]["total_gb"] == 256.0

    br = await ub.browse_storage()
    assert br["connection"] == "usb_mtp" and br["entries"][0]["name"] == "Download"


@pytest.mark.asyncio
async def test_dynamic_app_filter_discovery_and_strict_category_isolation() -> None:
    from ag_phone_bridge.phone.app_catalog import build_android_dynamic_filters
    from ag_phone_bridge.phone.mtp_bridge import MTP_CATEGORY_FOLDERS

    # 1. Verify legacy MTP_CATEGORY_FOLDERS no longer pollute app categories with generic Download / DCIM/Camera
    assert "Download" not in MTP_CATEGORY_FOLDERS["bilibili"]
    assert "Download" not in MTP_CATEGORY_FOLDERS["douyin"]
    assert "DCIM/Camera" not in MTP_CATEGORY_FOLDERS["douyin"]
    assert "Download" not in MTP_CATEGORY_FOLDERS["novels"]
    assert "Download" not in MTP_CATEGORY_FOLDERS["games"]

    # 2. Verify dynamic app filter generation only emits apps actually present on the phone + custom folders
    chips = build_android_dynamic_filters(
        installed_packages=["com.tencent.mm", "tv.danmaku.bili", "com.quark.browser", "com.deepseek.chat"],
        existing_dirs=[
            "Download",
            "Download/WeiXin",
            "Download/QuarkDownloads",
            "Download/MyCustomApp",
            "Pictures/bili",
            "DCIM/bili",
            "DCIM/Camera",
            "Documents",
            ".thumbnails",
        ],
        prefix="",
    )
    by_label = {c.label: c for c in chips}
    assert "微信" in by_label and by_label["微信"].paths == ["Download/WeiXin"]
    assert "哔哩哔哩" in by_label and by_label["哔哩哔哩"].paths == ["Pictures/bili", "DCIM/bili"]
    assert "夸克" in by_label and by_label["夸克"].paths == ["Download/QuarkDownloads"]
    assert "MyCustomApp" in by_label and by_label["MyCustomApp"].paths == ["Download/MyCustomApp"]
    assert "DeepSeek" in by_label and by_label["DeepSeek"].group == "installed_only"
    # Apps NOT on this phone must NOT appear
    assert "小红书" not in by_label
    assert "抖音" not in by_label

    # 3. Verify built panel.html uses dynamic phone-chip-bar instead of fixed hardcoded chips
    panel_html = (Path(__file__).resolve().parents[1] / "src/ag_phone_bridge/mcp_plugin/panel.html").read_text(encoding="utf-8")
    assert "phone-chip-bar" in panel_html
    assert "app_phone_detect_filters" in panel_html
    assert "app_phone_fetch_previews" in panel_html

    # 4. Verify WeChat image timestamp/origin inference and chat-screenshot group header extraction
    meta = USBPhoneBridge.infer_image_origin_and_time("wx_camera_1770526360568.jpg", "mtp://10/Pictures/WeiXin/wx_camera_1770526360568.jpg")
    assert meta["origin_label"] == "微信聊天保存/拍摄"
    assert meta["friendly_time"].startswith("2026-02-08")
    grp, snip = USBPhoneBridge._extract_chat_header_from_ocr(["12:30", "项目核心研发群 (42)", "请大家今天下午看下这个需求文档"])
    assert grp == "项目核心研发群 (42)"
    assert "需求文档" in snip or "项目核心研发群" in snip


def test_mtp_dir_handle_cache_and_zero_reflow_panel_assets() -> None:
    """Ensure MTP directory handle caching avoids repeat USB walks and panel.html has zero-reflow hooks."""
    import time
    from ag_phone_bridge.phone.mtp_bridge import FMT_ASSOCIATION, MTPObjectInfo, MTPPhoneBridge

    br = MTPPhoneBridge()
    calls = {"list_subdirs": 0}

    class _FakeClient:
        usb_serial = "SER_CACHE_01"

        def list_subdirs(self, storage_id: int, parent_handle: int = 0xFFFFFFFF, parent_path: str = "", limit: int = 350):
            calls["list_subdirs"] += 1
            if parent_handle == 0xFFFFFFFF:
                return [
                    MTPObjectInfo(10, storage_id, FMT_ASSOCIATION, 0, 0xFFFFFFFF, "Pictures", full_path="/Pictures"),
                    MTPObjectInfo(11, storage_id, FMT_ASSOCIATION, 0, 0xFFFFFFFF, "Download", full_path="/Download"),
                ]
            if parent_handle == 10:
                return [
                    MTPObjectInfo(20, storage_id, FMT_ASSOCIATION, 0, 10, "WeiXin", full_path="/Pictures/WeiXin"),
                ]
            return []

    c = _FakeClient()
    res1 = br._resolve_dir_cached(c, 65537, "Pictures/WeiXin")  # type: ignore[arg-type]
    assert res1 == (20, "/Pictures/WeiXin")
    assert calls["list_subdirs"] == 2

    # Second lookup hits RAM dir cache with ZERO USB calls!
    res2 = br._resolve_dir_cached(c, 65537, "Pictures/WeiXin")  # type: ignore[arg-type]
    assert res2 == (20, "/Pictures/WeiXin")
    assert calls["list_subdirs"] == 2

    # Simulate discover_filters index timestamp -> negative cache avoids probing nonexistent 2-level dirs
    br._dir_index_ts["SER_CACHE_01"] = time.monotonic()
    res_miss = br._resolve_dir_cached(c, 65537, "Pictures/NoSuchApp")  # type: ignore[arg-type]
    assert res_miss is None
    assert calls["list_subdirs"] == 2

    # Invalidate clears cache cleanly
    br.invalidate_cache("SER_CACHE_01")
    assert "SER_CACHE_01" not in br._dir_cache

    # Verify compiled panel.html includes CSS containment & in-place preview patching (zero-reflow UI)
    panel_html = (Path(__file__).resolve().parents[1] / "src/ag_phone_bridge/mcp_plugin/panel.html").read_text(encoding="utf-8")
    assert "content-visibility: auto" in panel_html
    assert "data-row-idx" in panel_html
    assert "data-sub-idx" in panel_html
    assert "data-tags-idx" in panel_html
    assert "btn-phone-wireless" in panel_html
    assert "app_phone_wireless_action" in panel_html


@pytest.mark.asyncio
async def test_wireless_mdns_auto_discovery_and_code_only_pairing() -> None:
    """Verify zero-cable Android mDNS discovery & 6-digit-code auto-fill pairing."""
    parsed = USBPhoneBridge.parse_adb_mdns_services(
        "List of discovered mdns services\n"
        "adb-SER123-abc\t_adb-tls-connect._tcp\t192.168.1.42:37891\n"
        "studio-PAIR1\t_adb-tls-pairing._tcp\t192.168.1.42:41234\n"
    )
    assert parsed["connect_services"][0]["address"] == "192.168.1.42:37891"
    assert parsed["pairing_services"][0]["address"] == "192.168.1.42:41234"

    ub = USBPhoneBridge()
    cmds = []

    async def _fake_adb(args, serial=None, timeout=15.0):
        cmds.append(list(args))
        if args == ["mdns", "services"]:
            return (
                0,
                b"List of discovered mdns services\n"
                b"adb-SER123\t_adb-tls-connect._tcp\t192.168.1.42:37891\n"
                b"pair-SER123\t_adb-tls-pairing._tcp\t192.168.1.42:41234\n",
                b"",
            )
        if args[:2] == ["pair", "192.168.1.42:41234"] and args[2] == "654321":
            return 0, b"Successfully paired to 192.168.1.42:41234", b""
        if args == ["connect", "192.168.1.42:37891"]:
            return 0, b"connected to 192.168.1.42:37891", b""
        if args == ["devices", "-l"]:
            return 0, b"List of devices attached\n192.168.1.42:37891 device model:REDMI_K90\n", b""
        if args[:2] == ["shell", "getprop"]:
            return 0, b"15\n", b""
        return 0, b"", b""

    async def _fake_ios():
        return []

    ub._run_adb = _fake_adb  # type: ignore[method-assign]
    ub._detect_ios = _fake_ios  # type: ignore[method-assign]

    disc = await ub.discover_wireless_devices(auto_connect=True)
    assert disc["ok"] is True
    assert "192.168.1.42:37891" in disc["auto_connected"]
    assert disc["wireless_ready_count"] == 1

    paired = await ub.pair_wireless_adb(pair_code="654 321")
    assert paired["ok"] is True
    assert paired["connected_addr"] == "192.168.1.42:37891"
    assert any(c == ["pair", "192.168.1.42:41234", "654321"] for c in cmds)


@pytest.mark.asyncio
async def test_wireless_qr_auto_pairing_and_wifi_join_auto_connect(tmp_path: Path) -> None:
    """Verify (1) Android WIFI:T:ADB QR auto-pairing watcher & (2) zero-click Wi-Fi auto-connect + Wi-Fi QR."""
    import asyncio
    # 1. Standard Wi-Fi join QR payload escaping
    wifi_qr = USBPhoneBridge.build_wifi_join_qr_payload("My:Mac;Hotspot", "pass,123")
    assert wifi_qr == r"WIFI:T:WPA;S:My\:Mac\;Hotspot;P:pass\,123;;"
    assert USBPhoneBridge.build_wifi_join_qr_payload("OpenNet", "") == "WIFI:T:nopass;S:OpenNet;P:;;"

    ub = USBPhoneBridge()
    ub._wireless_store_path = tmp_path / "wireless_devices.json"
    paired_flag = {"done": False}
    seen_cmds: List[List[str]] = []

    async def _fake_adb(args, serial=None, timeout=15.0):
        seen_cmds.append(list(args))
        if args == ["start-server"]:
            return 0, b"", b""
        if args == ["mdns", "services"]:
            svc = (ub._qr_session or {}).get("service_name", "")
            if not paired_flag["done"] and svc:
                return (
                    0,
                    f"List of discovered mdns services\n{svc}\t_adb-tls-pairing._tcp\t192.168.2.15:43210\n".encode(),
                    b"",
                )
            return (
                0,
                b"List of discovered mdns services\nadb-QR1\t_adb-tls-connect._tcp\t192.168.2.15:39876\n",
                b"",
            )
        if args[:2] == ["pair", "192.168.2.15:43210"]:
            assert args[2] == (ub._qr_session or {}).get("password")
            paired_flag["done"] = True
            return 0, b"Successfully paired to 192.168.2.15:43210", b""
        if args == ["connect", "192.168.2.15:39876"]:
            return 0, b"connected to 192.168.2.15:39876", b""
        if args == ["devices", "-l"]:
            if paired_flag["done"]:
                return 0, b"List of devices attached\n192.168.2.15:39876 device model:REDMI_K90\n", b""
            return 0, b"List of devices attached\n", b""
        if args[:2] == ["shell", "getprop"]:
            return 0, b"15\n", b""
        return 0, b"", b""

    async def _fake_ios():
        return []

    ub._run_adb = _fake_adb  # type: ignore[method-assign]
    ub._detect_ios = _fake_ios  # type: ignore[method-assign]

    # Method 1: start QR pairing -> background watcher automatically pairs & connects!
    qr = await ub.start_wireless_qr_pairing(timeout_seconds=15.0)
    assert qr["ok"] is True
    assert qr["qr_payload"].startswith("WIFI:T:ADB;S:studio-")
    assert "<svg" in qr["qr_svg"]

    for _ in range(30):
        st = await ub.get_wireless_qr_status()
        if st["status"] == "connected":
            break
        await asyncio.sleep(0.1)
    assert st["status"] == "connected"
    assert st["connected_addr"] == "192.168.2.15:39876"
    assert any(c[:2] == ["pair", "192.168.2.15:43210"] for c in seen_cmds)
    assert any(c == ["connect", "192.168.2.15:39876"] for c in seen_cmds)

    # Method 2: save Wi-Fi profile -> renders camera-scannable Wi-Fi QR & wifi_auto_connect_tick auto-connects
    w_info = ub.save_wifi_profile(ssid="MacHotspot", password="secret88")
    assert w_info["wifi_profile"]["ssid"] == "MacHotspot"
    assert "<svg" in w_info["wifi_qr_svg"]

    tick = await ub.wifi_auto_connect_tick(force=True)
    assert tick["ok"] is True
    assert tick["wireless_ready_count"] == 1

    # Verify compiled panel.html includes both wireless modes (QR + Wi-Fi auto-connect)
    panel_html = (Path(__file__).resolve().parents[1] / "src/ag_phone_bridge/mcp_plugin/panel.html").read_text(encoding="utf-8")
    for hook in ("wl-tab-qr", "wl-tab-wifi", "wl-qr-svg", "btn-wl-open-sharing", "btn-wl-wifi-save", "qr_start", "wifi_sync"):
        assert hook in panel_html





