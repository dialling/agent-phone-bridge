from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


from ag_phone_bridge.phone.mtp_bridge import MTPPhoneBridge, MTPProtocolError


class USBPhoneError(RuntimeError):
    pass


@dataclass
class PhoneDeviceInfo:
    serial: str
    platform: str  # "android" | "ios"
    state: str  # "ready" | "unauthorized" | "offline" | "locked"
    model: str = ""
    os_version: str = ""
    connection: str = "usb"
    hint: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PhoneFileEntry:
    remote_path: str
    name: str
    size_bytes: int
    modified_hint: str = ""
    source: str = ""
    category: str = ""
    bundle_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PulledFileResult:
    serial: str
    platform: str
    remote_path: str
    local_path: str
    size_bytes: int
    sha256: str
    pulled_at: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


ANDROID_SEARCH_ROOTS: Dict[str, List[str]] = {
    "wechat": [
        "/sdcard/Android/data/com.tencent.mm/MicroMsg/Download",
        "/sdcard/Download/WeiXin",
        "/sdcard/Pictures/WeiXin",
        "/sdcard/Tencent/MicroMsg/Download",
        "/sdcard/Documents/WeChat",
    ],
    "documents": [
        "/sdcard/Documents",
        "/sdcard/Download/金山文档",
        "/sdcard/Android/data/cn.wps.moffice_eng/files",
        "/sdcard/Books",
    ],
    "bilibili": [
        "/sdcard/Pictures/bili",
        "/sdcard/DCIM/bili",
        "/sdcard/Android/data/tv.danmaku.bili/download",
        "/sdcard/Android/data/com.bilibili.app.in/download",
        "/sdcard/Movies/bilibili",
        "/sdcard/DCIM/bilibili",
        "/sdcard/Pictures/bilibili",
    ],
    "douyin": [
        "/sdcard/Pictures/douyin",
        "/sdcard/DCIM/douyin",
        "/sdcard/Movies/Douyin",
        "/sdcard/DCIM/Douyin",
        "/sdcard/Android/data/com.ss.android.ugc.aweme/files",
        "/sdcard/Android/data/com.ss.android.ugc.aweme.lite/files",
    ],
    "games": [
        "/sdcard/DCIM/Sgame",
        "/sdcard/Pictures/Sgame",
        "/sdcard/Download/pvzHE",
        "/sdcard/Games",
        "/sdcard/RetroArch/saves",
        "/sdcard/PSP/SAVEDATA",
        "/sdcard/Android/data/com.miHoYo.Yuanshen/files",
        "/sdcard/Android/data/com.miHoYo.hkrpg/files",
        "/sdcard/Android/data/com.tencent.tmgp.sgame/files",
        "/sdcard/Android/data/com.tencent.tmgp.pubgmhd/files",
        "/sdcard/Android/data/com.mojang.minecraftpe/files",
        "/sdcard/Android/data/com.hypergryph.arknights/files",
    ],
    "novels": [
        "/sdcard/Books",
        "/sdcard/Novel",
        "/sdcard/Legado",
        "/sdcard/Yuedu",
        "/sdcard/Android/data/io.legado.app.release/files",
        "/sdcard/Android/data/com.dragon.read/files",
        "/sdcard/Android/data/com.qidian.QDReader/files",
        "/sdcard/Android/data/com.tencent.weread/files",
        "/sdcard/Android/data/com.kmxs.reader/files",
        "/sdcard/Android/data/com.chaozh.iReaderFree/files",
    ],
    "downloads": [
        "/sdcard/Download",
        "/sdcard/Documents",
    ],
    "media": [
        "/sdcard/DCIM/Camera",
        "/sdcard/Pictures/Screenshots",
        "/sdcard/Pictures/WeiXin",
        "/sdcard/Movies",
    ],
    "all": [
        "/sdcard/Android/data/com.tencent.mm/MicroMsg/Download",
        "/sdcard/Download/WeiXin",
        "/sdcard/Pictures/WeiXin",
        "/sdcard/Android/data/tv.danmaku.bili/download",
        "/sdcard/Movies/Douyin",
        "/sdcard/Games",
        "/sdcard/Books",
        "/sdcard/Documents",
        "/sdcard/Download",
        "/sdcard/Pictures/Screenshots",
    ],
}

CATEGORY_DEFAULT_EXTENSIONS: Dict[str, set[str]] = {
    "documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".md", ".txt", ".csv", ".json", ".rtf", ".html"},
    "bilibili": {".mp4", ".m4s", ".blv", ".flv", ".mkv", ".json", ".xml", ".ass"},
    "douyin": {".mp4", ".mov", ".mkv", ".webm", ".jpg", ".jpeg", ".png", ".webp"},
    "novels": {".txt", ".epub", ".mobi", ".azw3", ".pdf", ".fb2", ".umd", ".md", ".json"},
    "games": {".sav", ".dat", ".json", ".xml", ".ini", ".cfg", ".log", ".db", ".sqlite", ".png", ".jpg", ".mp4", ".zip"},
}

IOS_AFC_SEARCH_ROOTS: Dict[str, List[str]] = {
    "wechat": ["/Downloads", "/Documents"],
    "documents": ["/Documents", "/Downloads"],
    "bilibili": ["/Downloads", "/Documents"],
    "douyin": ["/DCIM"],
    "games": ["/Documents", "/Downloads"],
    "novels": ["/Books", "/Documents"],
    "downloads": ["/Downloads"],
    "media": ["/DCIM"],
    "all": ["/DCIM", "/Downloads", "/Documents", "/Books"],
}

IOS_IGNORED_DIRS = {
    "PhotoData",
    "AirFair",
    "iTunes_Control",
    "PublicStaging",
    "CloudAssets",
    "Mutations",
    "Thumbnails",
    ".MISC",
    "Purchases",
    "Radio",
    "Airlock",
    "GeneralStorage",
}

IOS_IGNORED_EXTS = {".sqlitedb", ".sqlite", ".sqlite3", ".db", ".db-wal", ".db-shm", ".plist", ".ithmb", ".log", ".tmp"}


def _is_ios_system_junk(name: str, full_path: str) -> bool:
    low = name.lower()
    if low.startswith(".") or low.startswith("downloads.") and "sqlite" in low:
        return True
    if any(low.endswith(ext) for ext in IOS_IGNORED_EXTS) or "-wal" in low or "-shm" in low:
        return True
    parts = set(Path(full_path).parts)
    if parts & IOS_IGNORED_DIRS:
        return True
    return False


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class USBPhoneBridge:
    """Function 1: Real USB Type-C phone data bridge (Android ADB + iPhone/iPad usbmux/AFC/HouseArrest).

    Supports multi-category browsing and SHA-256 verified file extraction for:
    WeChat chats/files, Documents, Bilibili caches/videos, Douyin videos, Game saves/data, and Novels/eBooks.
    """

    def __init__(self, adb_path: Optional[str] = None) -> None:
        self.adb_path = adb_path or shutil.which("adb") or os.path.expanduser("~/.local/bin/adb")
        if not Path(self.adb_path).exists():
            self.adb_path = shutil.which("adb") or "adb"
        self._android_os_cache: Dict[str, str] = {}
        self._ios_info_cache: Dict[str, tuple[PhoneDeviceInfo, float]] = {}
        self._device_cache: tuple[List[PhoneDeviceInfo], float] = ([], 0.0)
        self.mtp = MTPPhoneBridge()
        self._wireless_store_path = (Path.home() / ".config" / "ag-phone-bridge" / "wireless_devices.json").expanduser()
        self._qr_session: Optional[Dict[str, Any]] = None
        self._qr_watch_task: Optional[asyncio.Task[Any]] = None
        self._last_wifi_tick: float = 0.0
        self._iface_ip_cache: tuple[str, str, float] = ("", "", 0.0)

    def invalidate_device_cache(self) -> None:
        self._device_cache = ([], 0.0)
        self.mtp.invalidate_cache()

    async def _adb_host_query(self, service: str, timeout: float = 0.08) -> Optional[str]:
        """Query the local ADB server (127.0.0.1:5037) directly over TCP in <1ms without forking a subprocess."""
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", 5037), timeout=timeout)
        except Exception:
            return None
        try:
            payload = service.encode("ascii")
            writer.write(f"{len(payload):04x}".encode("ascii") + payload)
            await writer.drain()
            status = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
            if status != b"OKAY":
                return None
            len_hex = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
            body_len = int(len_hex.decode("ascii"), 16)
            if body_len == 0:
                return ""
            body = await asyncio.wait_for(reader.readexactly(body_len), timeout=timeout)
            return body.decode("utf-8", errors="replace")
        except Exception:
            return None
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Subprocess helper for ADB
    # ------------------------------------------------------------------
    async def _run_adb(self, args: List[str], serial: Optional[str] = None, timeout: float = 15.0) -> tuple[int, bytes, bytes]:
        cmd = [self.adb_path]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(args)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return proc.returncode or 0, stdout, stderr
        except FileNotFoundError:
            return 127, b"", b"adb binary not found"
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            return 124, b"", b"adb command timed out"

    # ------------------------------------------------------------------
    # 1. Live USB Type-C device detection (Android + iOS)
    # ------------------------------------------------------------------
    async def detect_devices(self, *, use_cache: bool = False) -> List[PhoneDeviceInfo]:
        now = time.monotonic()
        # Only serve cached devices when not mocked (tests monkeypatch `_run_adb` / `_detect_ios`)
        if (
            use_cache
            and "_run_adb" not in self.__dict__
            and type(self)._run_adb is USBPhoneBridge._run_adb
            and self._device_cache[0]
            and (now - self._device_cache[1]) < 8.0
        ):
            return list(self._device_cache[0])
        android_task = asyncio.create_task(self._detect_android())
        ios_task = asyncio.create_task(self._detect_ios())
        android_devs, ios_devs = await asyncio.gather(android_task, ios_task)
        combined = android_devs + ios_devs
        if combined:
            self._device_cache = (list(combined), time.monotonic())
        else:
            self._device_cache = ([], 0.0)
        return combined

    async def _detect_android(self) -> List[PhoneDeviceInfo]:
        raw_text: Optional[str] = None
        if "_run_adb" not in self.__dict__ and type(self)._run_adb is USBPhoneBridge._run_adb:
            raw_text = await self._adb_host_query("host:devices-l", timeout=0.08)
        if raw_text is None:
            rc, out, _ = await self._run_adb(["devices", "-l"], timeout=2.5)
            if rc != 0:
                return []
            raw_text = out.decode("utf-8", errors="replace")

        devices: List[PhoneDeviceInfo] = []
        for line in raw_text.splitlines():
            line = line.strip()
            if not line or line.startswith("List of devices") or line.startswith("*"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            serial, raw_state = parts[0], parts[1]
            meta = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
            model = meta.get("model", "").replace("_", " ")
            if raw_state == "device":
                os_ver = self._android_os_cache.get(serial)
                if not os_ver:
                    _, ver_b, _ = await self._run_adb(["shell", "getprop", "ro.build.version.release"], serial=serial, timeout=2.5)
                    os_ver = f"Android {ver_b.decode('utf-8', errors='replace').strip()}" if ver_b.strip() else "Android"
                    self._android_os_cache[serial] = os_ver
                is_wifi = (":" in serial) or ("_adb-tls-connect" in serial)
                devices.append(
                    PhoneDeviceInfo(
                        serial=serial,
                        platform="android",
                        state="ready",
                        model=model or serial,
                        os_version=f"{os_ver} · 无线调试" if is_wifi else os_ver,
                        connection="wifi_adb" if is_wifi else "usb",
                        hint=(
                            "已通过无线调试 (ADB) 连接就绪，支持 60fps 实时演示视频、内存与进程读取及文件拉取。"
                            if is_wifi
                            else "已通过 Type-C USB 授权就绪，支持实时演示视频、内存与进程读取及微信/文档/B站/抖音/游戏/小说目录拉取。"
                        ),
                    )
                )
            elif raw_state == "unauthorized":
                devices.append(
                    PhoneDeviceInfo(
                        serial=serial,
                        platform="android",
                        state="unauthorized",
                        model=model or serial,
                        os_version="Android",
                        connection="usb",
                        hint="请在手机屏幕弹窗上点击「允许 USB 调试」。",
                    )
                )
            else:
                devices.append(
                    PhoneDeviceInfo(
                        serial=serial,
                        platform="android",
                        state="offline",
                        model=model or serial,
                        os_version="Android",
                        connection="usb",
                        hint="请解锁手机并重新插拔 Type-C 数据线。",
                    )
                )
        devices = await self._append_mtp_android(devices)
        return await self._append_unenabled_usb_android(devices)

    async def _append_mtp_android(self, existing: List[PhoneDeviceInfo]) -> List[PhoneDeviceInfo]:
        """Auto-detect zero-config Plug-and-Play Android USB MTP devices (NO Developer Options / NO ADB needed!)."""
        if type(self)._run_adb is not USBPhoneBridge._run_adb or not self.mtp.is_available():
            return existing
        try:
            mtp_devs = await asyncio.wait_for(self.mtp.detect_devices(), timeout=2.5)
        except Exception:
            return existing

        ready_serials = {d.serial for d in existing if d.state == "ready"}
        out = [d for d in existing if d.state == "ready" or not any(m.serial == d.serial for m in mtp_devs)]
        seen = set(ready_serials)
        for m in mtp_devs:
            if m.serial in seen:
                continue
            seen.add(m.serial)
            batt_tag = f"电量 {m.battery_percent}%" if m.battery_percent is not None else ""
            if m.storage_ids:
                sto = m.storages[0] if m.storages else {}
                cap_tag = f"剩余 {sto.get('available_gb', '?')} GB" if sto.get("total_gb") else ""
                meta_txt = " · ".join(x for x in (batt_tag, cap_tag) if x) or "Android"
                out.append(
                    PhoneDeviceInfo(
                        serial=m.serial,
                        platform="android",
                        state="ready",
                        model=m.model,
                        os_version=meta_txt,
                        connection="usb_mtp",
                        hint="",
                    )
                )
            else:
                out.append(
                    PhoneDeviceInfo(
                        serial=m.serial,
                        platform="android",
                        state="mtp_locked",
                        model=m.model,
                        os_version=batt_tag or "Android",
                        connection="usb_mtp",
                        hint="请在手机上解锁，并在弹窗中点一下「传输文件」",
                    )
                )
        return out

    async def _append_unenabled_usb_android(self, existing: List[PhoneDeviceInfo]) -> List[PhoneDeviceInfo]:
        """Detect physically connected Android phones on macOS USB bus whose USB Debugging (ADB) is still OFF."""
        import platform as _platform

        if _platform.system() != "Darwin" or type(self)._run_adb is not USBPhoneBridge._run_adb:
            return existing
        # Skip expensive `ioreg` subprocess fork (~60-90ms) when ADB or MTP already identified an Android device!
        if any(d.platform == "android" for d in existing):
            return existing
        ioreg = shutil.which("ioreg") or "/usr/sbin/ioreg"
        if not Path(ioreg).exists():
            return existing
        try:
            proc = await asyncio.create_subprocess_exec(
                ioreg, "-r", "-c", "IOUSBHostDevice", "-l", "-w0",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=1.2)
            text = out_b.decode("utf-8", errors="replace")
        except Exception:
            return existing

        android_vids = {
            0x2717,  # Xiaomi / Redmi / POCO
            0x18D1,  # Google Pixel
            0x04E8,  # Samsung
            0x12D1,  # Huawei / Honor
            0x22D9,  # OPPO / Realme
            0x2D95,  # vivo / iQOO
            0x2A70,  # OnePlus
            0x2A45,  # Meizu
            0x2B4C,  # Nubia / RedMagic
            0x34B7,  # Nothing
            0x19D2,  # ZTE
            0x0FCE,  # Sony
            0x22B8,  # Motorola
        }
        seen_serials = {d.serial for d in existing}
        blocks = re.split(r"\n(?=\s*[|+ ]*\+-o [^\n]+<class IOUSBHostDevice,)", text)
        out = list(existing)
        for blk in blocks:
            if "<class IOUSBHostDevice," not in blk:
                continue
            m_vid = re.search(r'"idVendor"\s*=\s*(\d+)', blk)
            m_prod = re.search(r'"USB Product Name"\s*=\s*"([^"]+)"', blk)
            m_vend = re.search(r'"USB Vendor Name"\s*=\s*"([^"]+)"', blk)
            m_ser = re.search(r'"USB Serial Number"\s*=\s*"([^"]+)"', blk)
            vid = int(m_vid.group(1)) if m_vid else 0
            prod = (m_prod.group(1) if m_prod else "").strip()
            vend = (m_vend.group(1) if m_vend else "").strip()
            ser = (m_ser.group(1) if m_ser else "").strip()
            has_mtp = ('"kUSBString" = "MTP"' in blk) or ("+-o MTP@" in blk)
            if not (vid in android_vids or has_mtp):
                continue
            if not ser or ser in seen_serials:
                continue
            seen_serials.add(ser)
            label = prod if (prod and vend.lower() in prod.lower()) else f"{vend} {prod}".strip() or f"Android ({ser[:8]})"
            is_xiaomi = vid == 0x2717 or "xiaomi" in vend.lower() or "redmi" in prod.lower()
            hint = (
                "已检测到 USB 数据线连接（当前仅 MTP 模式，未开启 ADB 接口）。"
                "请在小米/红米手机打开「设置 → 更多设置 → 开发者选项 → 开启『USB 调试』」（等待倒计时点确定），"
                "并在弹出窗口勾选「一律允许使用这台计算机进行调试」后点刷新。"
                if is_xiaomi
                else "已检测到 USB 数据线连接（当前仅 MTP 模式，未开启 ADB 接口）。请在手机「开发者选项」内打开「USB 调试」，并在弹窗点击「允许」后刷新。"
            )
            out.append(
                PhoneDeviceInfo(
                    serial=ser,
                    platform="android",
                    state="usb_debug_off",
                    model=label,
                    os_version="Android (未开 USB 调试)",
                    connection="usb",
                    hint=hint,
                )
            )
        return out

    async def _detect_ios(self) -> List[PhoneDeviceInfo]:
        try:
            from pymobiledevice3 import usbmux
        except Exception:
            return []

        try:
            mux_devs = await asyncio.wait_for(usbmux.list_devices(), timeout=1.0)
        except Exception:
            return []

        # Support BOTH USB cable AND Wi-Fi Sync (`connection_type == "Network"`) iPhone/iPad!
        # Prefer USB over Network if the exact same device appears on both transports.
        udid_conn: Dict[str, str] = {}
        for dev in mux_devs:
            ser = str(getattr(dev, "serial", "") or "").strip()
            ctype = str(getattr(dev, "connection_type", "") or "").strip()
            if not ser or ctype not in {"USB", "Network"}:
                continue
            if ser not in udid_conn or ctype == "USB":
                udid_conn[ser] = ctype
        if not udid_conn:
            self._ios_info_cache.clear()
            return []

        now = time.monotonic()
        devices: List[PhoneDeviceInfo] = []
        missing_pairs: List[tuple[str, str]] = []
        for udid, ctype in udid_conn.items():
            cache_k = f"{udid}|{ctype}"
            cached = self._ios_info_cache.get(cache_k)
            if cached and (now - cached[1]) < 60.0:
                devices.append(cached[0])
            else:
                missing_pairs.append((udid, ctype))

        if not missing_pairs:
            return devices

        try:
            from pymobiledevice3.lockdown import create_using_usbmux
        except Exception:
            return devices

        for udid, ctype in missing_pairs:
            lockdown = None
            is_wifi = ctype == "Network"
            try:
                lockdown = await asyncio.wait_for(
                    create_using_usbmux(serial=udid, autopair=False, connection_type=ctype),
                    timeout=2.0 if is_wifi else 1.2,
                )
                info = lockdown.all_values or {}
                model = str(info.get("DeviceName") or info.get("ProductType") or "iPhone")
                ios_ver = f"iOS {info.get('ProductVersion', '')}".strip()
                dev_info = PhoneDeviceInfo(
                    serial=udid,
                    platform="ios",
                    state="ready",
                    model=model,
                    os_version=f"{ios_ver} · Wi-Fi 无线" if is_wifi else ios_ver,
                    connection="wifi_ios" if is_wifi else "usb",
                    hint=(
                        "iPhone/iPad 已通过 Wi-Fi 无线连接就绪，免插数据线即可读取相册、文件、电量与存储。"
                        if is_wifi
                        else "iPhone/iPad 已通过 Type-C 配对就绪（支持 AFC 媒体/下载/图书及文件共享 App 容器读取）。"
                    ),
                )
                self._ios_info_cache[f"{udid}|{ctype}"] = (dev_info, time.monotonic())
                devices.append(dev_info)
            except Exception as exc:
                devices.append(
                    PhoneDeviceInfo(
                        serial=udid,
                        platform="ios",
                        state="unauthorized",
                        model="iPhone/iPad",
                        os_version="iOS · Wi-Fi 无线" if is_wifi else "iOS",
                        connection="wifi_ios" if is_wifi else "usb",
                        hint=f"请解锁 iPhone 并点击「信任此电脑」({str(exc)[:80]})。",
                    )
                )
            finally:
                if lockdown is not None:
                    try:
                        await _maybe_await(lockdown.close())
                    except Exception:
                        pass
        return devices

    async def resolve_device(self, serial: Optional[str] = None, *, allow_mtp_locked: bool = False) -> PhoneDeviceInfo:
        try:
            devices = await self.detect_devices(use_cache=True)
            if not devices:
                devices = await self.detect_devices(use_cache=False)
        except TypeError:
            devices = await self.detect_devices()
        if not devices:
            raise USBPhoneError(
                "未检测到通过 Type-C 连接的手机。请确认：1) 使用支持数据传输的 Type-C 线连接手机与电脑；"
                "2) 手机已亮屏解锁；3) Android 点「传输文件」(即插即用免开发者模式) 或开 USB 调试，iPhone 点「信任此电脑」。"
            )
        ok_states = {"ready", "mtp_locked"} if allow_mtp_locked else {"ready"}
        if serial:
            for d in devices:
                if d.serial == serial:
                    if d.state not in ok_states:
                        raise USBPhoneError(f"设备 {d.model} ({d.serial}) 未就绪 ({d.state})：{d.hint}")
                    return d
            raise USBPhoneError(f"未找到指定设备 {serial}，当前已连接：{[d.serial for d in devices]}")

        ready = [d for d in devices if d.state in ok_states]
        if not ready:
            first = devices[0]
            raise USBPhoneError(f"检测到设备 {first.model} ({first.state})：{first.hint}")
        # Prefer fully ready ADB (USB / Wi-Fi) over MTP over mtp_locked
        def _rank(d: PhoneDeviceInfo) -> tuple[int, int]:
            st_rank = 0 if d.state == "ready" else 1
            if d.connection == "usb":
                conn_rank = 0
            elif d.connection in {"wifi_adb", "wifi_ios"}:
                conn_rank = 1
            else:
                conn_rank = 2
            return (st_rank, conn_rank)

        ready.sort(key=_rank)
        return ready[0]

    # ------------------------------------------------------------------
    # 2. List installed third-party apps (for games / readers / video apps)
    # ------------------------------------------------------------------
    async def list_apps(self, serial: Optional[str] = None, query: str = "") -> Dict[str, Any]:
        dev = await self.resolve_device(serial)
        q = query.strip().lower()
        if dev.platform == "android":
            if dev.connection == "usb_mtp":
                try:
                    root_data = await self.mtp.browse_storage(serial=dev.serial, path="", sort_by="name", limit=80)
                except MTPProtocolError as exc:
                    raise USBPhoneError(str(exc)) from exc
                dirs = [
                    {"package": e["path"], "name": e["name"], "data_dir": e["path"]}
                    for e in root_data.get("entries", [])
                    if e.get("is_dir") and (not q or q in e["name"].lower())
                ]
                return {
                    "device": dev.to_dict(),
                    "count": len(dirs),
                    "apps": dirs[:80],
                    "note": "当前为免开发者模式即插即用（MTP）连接，已列出手机存储顶层目录，点击即可直接浏览内部文件。",
                }
            rc, out, err = await self._run_adb(["shell", "pm", "list", "packages", "-3"], serial=dev.serial, timeout=10.0)
            if rc != 0:
                raise USBPhoneError(f"列出 Android 应用失败：{err.decode('utf-8', errors='replace').strip()}")
            pkgs = []
            for line in out.decode("utf-8", errors="replace").splitlines():
                pkg = line.strip().removeprefix("package:")
                if not pkg:
                    continue
                if q and q not in pkg.lower():
                    continue
                pkgs.append({"package": pkg, "data_dir": f"/sdcard/Android/data/{pkg}/files"})
            return {"device": dev.to_dict(), "count": len(pkgs), "apps": pkgs[:120]}

        info = await self._ios_read_info(dev)
        apps = info.get("file_sharing_apps", [])
        if q:
            apps = [a for a in apps if q in a.get("bundle_id", "").lower() or q in a.get("name", "").lower()]
        return {"device": dev.to_dict(), "count": len(apps), "apps": apps}

    async def discover_filters(self, serial: Optional[str] = None) -> Dict[str, Any]:
        """Dynamically detect installed software and real storage folders on the connected phone to generate filter chips."""
        from ag_phone_bridge.phone.app_catalog import PhoneFilterChip, build_android_dynamic_filters

        dev = await self.resolve_device(serial)
        if dev.platform == "android":
            if dev.connection == "usb_mtp":
                try:
                    res = await self.mtp.discover_filters(serial=dev.serial)
                except MTPProtocolError as exc:
                    raise USBPhoneError(str(exc)) from exc
                return {
                    "device": dev.to_dict(),
                    "installed_packages_count": res["installed_packages_count"],
                    "filters": res["filters"],
                }

            # ADB (USB or Wi-Fi): query installed 3rd-party packages + real existing directories in ONE shell call
            cmd_str = (
                "echo '===PKGS==='; pm list packages -3 2>/dev/null; "
                "echo '===DIRS==='; "
                "for p in /sdcard /sdcard/Download /sdcard/Pictures /sdcard/DCIM /sdcard/Movies /sdcard/Documents /sdcard/Tencent /sdcard/Android/data; do "
                "[ -d \"$p\" ] && find \"$p\" -mindepth 1 -maxdepth 1 -type d 2>/dev/null; "
                "done"
            )
            rc, out, _ = await self._run_adb(["shell", cmd_str], serial=dev.serial, timeout=10.0)
            pkgs: List[str] = []
            dirs: List[str] = []
            sec = ""
            if rc == 0:
                for line in out.decode("utf-8", errors="replace").splitlines():
                    s = line.strip()
                    if s == "===PKGS===":
                        sec = "pkgs"
                        continue
                    if s == "===DIRS===":
                        sec = "dirs"
                        continue
                    if not s:
                        continue
                    if sec == "pkgs":
                        pkgs.append(s.removeprefix("package:"))
                    elif sec == "dirs":
                        dirs.append(s)
            chips = build_android_dynamic_filters(installed_packages=pkgs, existing_dirs=dirs, prefix="/sdcard/")
            return {
                "device": dev.to_dict(),
                "installed_packages_count": len(pkgs),
                "filters": [c.to_dict() for c in chips],
            }

        # iOS: generate dynamic chips from real file-sharing apps (HouseArrest) + AFC folders
        info = await self._ios_read_info(dev)
        ios_apps = info.get("file_sharing_apps", []) or []
        chips_ios: List[PhoneFilterChip] = [
            PhoneFilterChip(id="all", label="全部", group="all", priority=0, has_shared_folder=True),
        ]
        for idx, app_item in enumerate(ios_apps[:30]):
            bid = str(app_item.get("bundle_id") or "")
            nm = str(app_item.get("name") or bid)
            if not bid:
                continue
            chips_ios.append(
                PhoneFilterChip(
                    id=f"ios:{bid}",
                    label=nm[:18],
                    group="app",
                    bundle_id=bid,
                    paths=["/Documents"],
                    priority=10 + idx,
                    installed=True,
                    has_shared_folder=True,
                )
            )
        chips_ios.extend(
            [
                PhoneFilterChip(id="sys:media", label="相册", group="system", paths=["/DCIM"], priority=110, has_shared_folder=True),
                PhoneFilterChip(id="sys:downloads", label="下载", group="system", paths=["/Downloads"], priority=112, has_shared_folder=True),
                PhoneFilterChip(id="sys:documents", label="文档", group="system", paths=["/Documents"], priority=114, has_shared_folder=True),
                PhoneFilterChip(id="sys:books", label="图书", group="system", paths=["/Books"], priority=116, has_shared_folder=True),
            ]
        )
        return {
            "device": dev.to_dict(),
            "installed_packages_count": len(ios_apps),
            "filters": [c.to_dict() for c in chips_ios],
        }

    # ------------------------------------------------------------------
    # 3. Multi-Category Search / List Files
    # ------------------------------------------------------------------
    async def list_files(
        self,
        serial: Optional[str] = None,
        category: str = "all",
        query: str = "",
        max_results: int = 40,
        bundle_id: Optional[str] = None,
        package_name: Optional[str] = None,
        custom_path: Optional[str] = None,
        paths: Optional[List[str]] = None,
        extensions: Optional[List[str]] = None,
    ) -> tuple[PhoneDeviceInfo, List[PhoneFileEntry]]:
        dev = await self.resolve_device(serial)
        norm_cat = (category or "all").strip().lower()
        clean_paths = [p.strip() for p in (paths or []) if p and p.strip()]
        # When explicit app paths are passed, only apply explicit extensions (don't over-filter photos/videos inside an app folder)
        ext_filter = self._normalize_extensions(extensions, "" if clean_paths else norm_cat)

        if dev.platform == "android":
            if dev.connection == "usb_mtp":
                try:
                    raw_rows = await self.mtp.list_category_files(
                        serial=dev.serial,
                        category=norm_cat,
                        query=query,
                        max_results=max_results,
                        custom_path=custom_path or (package_name if (package_name and package_name.startswith("/")) else None),
                        custom_paths=clean_paths or None,
                        extensions=ext_filter,
                    )
                except MTPProtocolError as exc:
                    raise USBPhoneError(str(exc)) from exc
                entries = [
                    PhoneFileEntry(
                        remote_path=r["remote_path"],
                        name=r["name"],
                        size_bytes=int(r["size_bytes"]),
                        modified_hint=str(r.get("modified_hint") or ""),
                        source=self._infer_source_tag(str((r.get("metadata") or {}).get("display_path") or r["remote_path"])),
                        category=norm_cat,
                        metadata=dict(r.get("metadata") or {}),
                    )
                    for r in raw_rows
                ]
                return dev, entries
            entries = await self._list_android_files(
                dev.serial,
                category=norm_cat,
                query=query,
                max_results=max_results,
                package_name=package_name,
                custom_path=custom_path,
                custom_paths=clean_paths or None,
                ext_filter=ext_filter,
            )
            if norm_cat in {"bilibili", "app:bilibili"}:
                entries = await self._enrich_bilibili_entries(dev.serial, entries)
        else:
            entries = await self._list_ios_files(
                dev.serial,
                category=norm_cat,
                query=query,
                max_results=max_results,
                bundle_id=bundle_id,
                custom_path=custom_path or (clean_paths[0] if clean_paths else None),
                ext_filter=ext_filter,
            )
        return dev, entries

    @staticmethod
    def _normalize_extensions(extensions: Optional[List[str]], category: str) -> Optional[set[str]]:
        if extensions:
            return {e.lower() if e.startswith(".") else f".{e.lower()}" for e in extensions if e.strip()}
        return CATEGORY_DEFAULT_EXTENSIONS.get(category)

    async def _list_android_files(
        self,
        serial: str,
        category: str = "all",
        query: str = "",
        max_results: int = 40,
        package_name: Optional[str] = None,
        custom_path: Optional[str] = None,
        custom_paths: Optional[List[str]] = None,
        ext_filter: Optional[set[str]] = None,
    ) -> List[PhoneFileEntry]:
        roots: List[str] = []
        if custom_paths:
            roots = [p if p.startswith("/") else f"/sdcard/{p.lstrip('/')}" for p in custom_paths]
        elif custom_path and custom_path.strip():
            roots = [custom_path.strip()]
        elif package_name and package_name.strip():
            pkg = re.sub(r"[^a-zA-Z0-9._-]", "", package_name.strip())
            roots = [f"/sdcard/Android/data/{pkg}/files", f"/sdcard/Android/data/{pkg}"]
        else:
            roots = list(ANDROID_SEARCH_ROOTS.get(category, ANDROID_SEARCH_ROOTS["all"]))

        quoted_roots = " ".join(shlex.quote(r) for r in roots)
        max_depth = 5 if category in {"bilibili", "games", "novels"} or package_name or custom_path else 3
        cmd_str = (
            f"for d in {quoted_roots}; do "
            f"[ -d \"$d\" ] && find \"$d\" -maxdepth {max_depth} -type f -exec stat -c '%Y|%s|%n' {{}} + 2>/dev/null; "
            "done | sort -rn"
        )
        rc, out, _ = await self._run_adb(["shell", cmd_str], serial=serial, timeout=15.0)
        if rc != 0:
            return []
        q_lower = query.strip().lower()
        entries: List[PhoneFileEntry] = []
        seen: set[str] = set()
        for line in out.decode("utf-8", errors="replace").splitlines():
            parts = line.split("|", 2)
            if len(parts) != 3:
                continue
            mtime_s, size_s, path_s = parts
            path_s = path_s.strip()
            if not path_s or path_s in seen:
                continue
            p = Path(path_s)
            name = p.name
            if name.startswith("."):
                continue
            if ext_filter and p.suffix.lower() not in ext_filter:
                continue
            if q_lower and q_lower not in name.lower() and q_lower not in path_s.lower():
                continue
            seen.add(path_s)
            try:
                size_bytes = int(size_s)
            except ValueError:
                size_bytes = 0
            try:
                mtime_iso = datetime.fromtimestamp(int(mtime_s), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
            except Exception:
                mtime_iso = ""
            src_tag = self._infer_source_tag(path_s)
            entries.append(
                PhoneFileEntry(
                    remote_path=path_s,
                    name=name,
                    size_bytes=size_bytes,
                    modified_hint=mtime_iso,
                    source=src_tag,
                    category=category,
                )
            )
            if len(entries) >= max_results:
                break
        return entries

    @staticmethod
    def _infer_source_tag(path_s: str) -> str:
        pl = path_s.lower()
        if "tencent.mm" in pl or "weixin" in pl or "wechat" in pl:
            return "微信"
        if "/qq" in pl or "mobileqq" in pl or "qqfile_recv" in pl:
            return "QQ"
        if "danmaku.bili" in pl or "/bili" in pl or "bilibili" in pl:
            return "哔哩哔哩"
        if "ugc.aweme" in pl or "douyin" in pl:
            return "抖音"
        if "quark" in pl:
            return "夸克"
        if "dingtalk" in pl or "alibaba.android.rimet" in pl:
            return "钉钉"
        if "wps" in pl or "金山文档" in pl:
            return "WPS/金山文档"
        if "qwen" in pl or "tongyi" in pl:
            return "通义千问"
        if "mishare" in pl or "互传" in pl:
            return "小米互传"
        if "sgame" in pl:
            return "王者荣耀"
        if "tieba" in pl:
            return "贴吧"
        if "dianping" in pl:
            return "大众点评"
        if "netease" in pl:
            return "网易云音乐"
        if "qqmusic" in pl:
            return "QQ音乐"
        if "screenshot" in pl or "screencapture" in pl or "screenrecorder" in pl:
            return "截屏/录屏"
        if "/dcim/camera" in pl:
            return "相册"
        if "/documents" in pl:
            return "文档"
        if any(k in pl for k in ("mihoyo", "tmgp", "minecraft", "arknights", "/games/", "retroarch", "psp", "pvzhe")):
            return "游戏"
        if any(k in pl for k in ("dragon.read", "qdreader", "weread", "legado", "yuedu", "/books/", "/novel/", "kmxs")):
            return "小说"
        return "存储"

    async def _enrich_bilibili_entries(self, serial: str, entries: List[PhoneFileEntry]) -> List[PhoneFileEntry]:
        """Parse Bilibili offline cache `entry.json` metadata (video title, UP owner, BVID, episode) when present."""
        entry_jsons = [e for e in entries if e.name == "entry.json"][:12]
        if not entry_jsons:
            return entries
        dir_meta: Dict[str, Dict[str, Any]] = {}
        for ej in entry_jsons:
            rc, raw, _ = await self._run_adb(["shell", "cat", shlex.quote(ej.remote_path)], serial=serial, timeout=4.0)
            if rc != 0 or not raw.strip():
                continue
            try:
                data = json.loads(raw.decode("utf-8", errors="replace"))
                meta = {
                    "title": str(data.get("title") or ""),
                    "owner_name": str(data.get("owner_name") or ""),
                    "bvid": str(data.get("bvid") or ""),
                    "part": str((data.get("page_data") or {}).get("part") or ""),
                    "type_tag": str(data.get("type_tag") or ""),
                }
                parent_dir = str(Path(ej.remote_path).parent)
                dir_meta[parent_dir] = meta
                ej.metadata = meta
            except Exception:
                continue

        for e in entries:
            for parent_dir, meta in dir_meta.items():
                if e.remote_path.startswith(parent_dir + "/"):
                    e.metadata = meta
                    break
        return entries

    async def _list_ios_files(
        self,
        serial: str,
        category: str = "all",
        query: str = "",
        max_results: int = 40,
        bundle_id: Optional[str] = None,
        custom_path: Optional[str] = None,
        ext_filter: Optional[set[str]] = None,
    ) -> List[PhoneFileEntry]:
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.afc import AfcService
        from pymobiledevice3.services.house_arrest import HouseArrestService

        lockdown = await create_using_usbmux(serial=serial, autopair=False)
        q_lower = query.strip().lower()

        async def _scan_async(
            service: Any,
            roots: List[str],
            b_id: Optional[str],
            source_label: str,
            scan_cap: int = 200,
        ) -> List[tuple[float, PhoneFileEntry]]:
            found: List[tuple[float, PhoneFileEntry]] = []
            seen: set[str] = set()
            for root in roots:
                try:
                    if not await _maybe_await(service.exists(root)):
                        continue
                except Exception:
                    continue
                queue = [(root, 0)]
                while queue and len(found) < scan_cap:
                    cur, depth = queue.pop(0)
                    if depth > 4:
                        continue
                    try:
                        names = await _maybe_await(service.listdir(cur))
                    except Exception:
                        continue
                    # Reverse sorted dir names so newer DCIM/110APPLE buckets are visited first!
                    for name in sorted(names, reverse=True):
                        if name in {".", ".."} or name.startswith(".") or name in IOS_IGNORED_DIRS:
                            continue
                        full = f"{cur.rstrip('/')}/{name}" if cur != "/" else f"/{name}"
                        if full in seen:
                            continue
                        seen.add(full)
                        try:
                            st = await _maybe_await(service.stat(full))
                        except Exception:
                            continue
                        if st.get("st_ifmt") == "S_IFDIR":
                            queue.append((full, depth + 1))
                            continue
                        if _is_ios_system_junk(name, full):
                            continue
                        if ext_filter and Path(name).suffix.lower() not in ext_filter:
                            continue
                        if q_lower and q_lower not in name.lower() and q_lower not in full.lower() and q_lower not in source_label.lower():
                            continue
                        size_bytes = int(st.get("st_size", 0))
                        mtime_val = st.get("st_mtime")
                        sort_ts = 0.0
                        mtime_str = ""
                        if hasattr(mtime_val, "timestamp"):
                            sort_ts = float(mtime_val.timestamp())
                            mtime_str = mtime_val.strftime("%Y-%m-%d %H:%M")
                        elif isinstance(mtime_val, (int, float)):
                            sort_ts = float(mtime_val) / 1e9 if mtime_val > 1e12 else float(mtime_val)
                            try:
                                mtime_str = datetime.fromtimestamp(sort_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
                            except Exception:
                                mtime_str = ""
                        elif mtime_val:
                            mtime_str = str(mtime_val)[:16]
                        friendly_src = "相册/截屏" if full.startswith("/DCIM") else source_label
                        found.append(
                            (
                                sort_ts,
                                PhoneFileEntry(
                                    remote_path=full,
                                    name=name,
                                    size_bytes=size_bytes,
                                    modified_hint=mtime_str,
                                    source=friendly_src,
                                    category=category,
                                    bundle_id=b_id,
                                ),
                            )
                        )
                        if len(found) >= scan_cap:
                            break
            return found

        if bundle_id:
            ha = await HouseArrestService.create(lockdown=lockdown, bundle_id=bundle_id, documents_only=True)
            roots = [custom_path.strip()] if custom_path and custom_path.strip() else ["/Documents", "/"]
            try:
                pairs = await _scan_async(ha, roots, bundle_id, f"App:{bundle_id}")
                pairs.sort(key=lambda x: x[0], reverse=True)
                return [p[1] for p in pairs[:max_results]]
            finally:
                try:
                    await _maybe_await(ha.close())
                except Exception:
                    pass

        all_pairs: List[tuple[float, PhoneFileEntry]] = []
        afc = AfcService(lockdown=lockdown)
        if hasattr(afc, "connect"):
            try:
                await _maybe_await(afc.connect())
            except Exception:
                pass
        roots = [custom_path.strip()] if custom_path and custom_path.strip() else IOS_AFC_SEARCH_ROOTS.get(category, IOS_AFC_SEARCH_ROOTS["all"])
        try:
            all_pairs.extend(await _scan_async(afc, roots, None, "iPhone文件", scan_cap=120))
        finally:
            try:
                await _maybe_await(afc.close())
            except Exception:
                pass

        # Automatically include files inside iOS File-Sharing apps for documents/games/all!
        if not custom_path and category in {"documents", "games", "all", "novels"}:
            try:
                info = await self._ios_read_info(
                    PhoneDeviceInfo(serial=serial, platform="ios", state="ready")
                )
                for app_item in (info.get("file_sharing_apps") or [])[:8]:
                    if app_item.get("file_sharing") != "True":
                        continue
                    bid = app_item["bundle_id"]
                    app_name = app_item.get("name") or bid
                    try:
                        ha = await HouseArrestService.create(lockdown=lockdown, bundle_id=bid, documents_only=True)
                        try:
                            all_pairs.extend(await _scan_async(ha, ["/Documents"], bid, app_name, scan_cap=30))
                        finally:
                            await _maybe_await(ha.close())
                    except Exception:
                        continue
            except Exception:
                pass

        all_pairs.sort(key=lambda x: x[0], reverse=True)
        return [p[1] for p in all_pairs[:max_results]]

    # ------------------------------------------------------------------
    # 4. Read phone context (screen UI text / notifications / screenshot)
    # ------------------------------------------------------------------
    async def read_context(
        self,
        serial: Optional[str] = None,
        mode: str = "screen",
        app_filter: str = "",
        screenshot_dest: Optional[Path] = None,
    ) -> Dict[str, Any]:
        dev = await self.resolve_device(serial)
        if dev.platform == "android":
            if dev.connection == "usb_mtp":
                if mode in {"screen", "screenshot"}:
                    return await self._android_mtp_latest_screenshot_ocr(dev, screenshot_dest=screenshot_dest)
                raise USBPhoneError("当前为免开发者模式即插即用（MTP）连接，支持浏览/拉取文件、存储电量与最新截屏 OCR；如需实时通知流，可选开启 USB 调试自动升级。")
            if mode == "screen":
                return await self._android_read_screen_text(dev)
            if mode == "notifications":
                return await self._android_read_notifications(dev, app_filter=app_filter)
            if mode == "screenshot":
                return await self._android_capture_screenshot(dev, screenshot_dest=screenshot_dest)
            raise USBPhoneError(f"Unsupported Android read_context mode: {mode}")

        # iOS live screen capture via Apple CoreMediaIO (QuickTime USB protocol) + Apple Vision Chinese OCR!
        if mode in {"screen", "screenshot"}:
            return await self._ios_capture_screen_and_ocr(dev, screenshot_dest=screenshot_dest)
        return await self._ios_read_info(dev)

    async def _ios_capture_screen_and_ocr(
        self,
        dev: PhoneDeviceInfo,
        screenshot_dest: Optional[Path] = None,
    ) -> Dict[str, Any]:
        import tempfile
        from ag_phone_bridge.phone.ios_screen_ocr import capture_ios_usb_screen_async, ocr_image_async

        out_png = screenshot_dest
        if out_png is None:
            cache_dir = Path.home() / ".cache" / "antigravity-phone-bridge" / "screens"
            cache_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_png = cache_dir / f"iphone_screen_{ts}.png"

        cap = await capture_ios_usb_screen_async(out_png)
        if not cap.get("ok") or not out_png.exists():
            # Friendly actionable fallback message pointing to Back-Tap Shortcut too
            err = cap.get("error") or "未能经 USB 获取 iPhone 实时画面"
            raise USBPhoneError(
                f"{err}\n提示：也可在 iPhone 安装「截屏发给Antigravity」快捷指令并绑定「轻点背面两下」，"
                "无论是否插数据线，看微信/小说/B站时轻敲手机背面即可自动截屏并做中文 OCR 发给电脑。"
            )

        ocr = await ocr_image_async(out_png)
        raw = out_png.read_bytes()
        lines = list(ocr.get("lines") or [])
        preview_uri = self._encode_image_preview_uri(out_png)
        return {
            "device": dev.to_dict(),
            "mode": "screen_ocr",
            "local_path": str(out_png.resolve()),
            "preview_uri": preview_uri,
            "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "is_live_capture": True,
            "notice": "已实时截取当前手机画面并完成识别",
            "width": cap.get("width"),
            "height": cap.get("height"),
            "size_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "line_count": len(lines),
            "visible_texts": lines[:250],
            "ocr_text": str(ocr.get("text") or ""),
        }

    @staticmethod
    def _encode_image_preview_uri(path: Path, max_dim: int = 380) -> str:
        import base64
        import io
        from PIL import Image

        try:
            with Image.open(path) as im:
                rgb = im.convert("RGB")
                rgb.thumbnail((max_dim, max_dim), Image.Resampling.BILINEAR)
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=76)
                return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            return ""

    async def _android_mtp_latest_screenshot_ocr(
        self,
        dev: PhoneDeviceInfo,
        screenshot_dest: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """In zero-config MTP mode, pull the TRUE newest saved screenshot across all screenshot folders and run OCR."""
        from ag_phone_bridge.phone.ios_screen_ocr import ocr_image_async

        try:
            shots = await self.mtp.list_category_files(
                serial=dev.serial,
                category="media",
                custom_paths=["DCIM/Screenshots", "Pictures/Screenshots", "Pictures/ScreenCapture"],
                max_results=8,
                extensions={".png", ".jpg", ".jpeg", ".webp"},
            )
        except MTPProtocolError as exc:
            raise USBPhoneError(str(exc)) from exc
        if not shots:
            raise USBPhoneError("手机截屏相册里暂无截屏；请先在手机上随手截一张屏，再点「截屏识别」。")

        newest = shots[0]
        out_dir = screenshot_dest.parent if screenshot_dest else (Path.home() / ".cache" / "antigravity-phone-bridge" / "screens")
        out_dir.mkdir(parents=True, exist_ok=True)
        pulled = await self.mtp.pull_file(serial=dev.serial, remote_path=newest["remote_path"], dest_dir=out_dir)
        local_p = Path(pulled["local_path"])
        ocr = await ocr_image_async(local_p)
        lines = list(ocr.get("lines") or [])
        preview_uri = self._encode_image_preview_uri(local_p)

        captured_at = str(newest.get("modified_hint") or "").strip()
        is_stale = False
        if captured_at:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    dt = datetime.strptime(captured_at[:19], fmt)
                    age_sec = abs((datetime.now() - dt).total_seconds())
                    is_stale = age_sec > 300
                    captured_at = dt.strftime("%Y-%m-%d %H:%M")
                    break
                except Exception:
                    pass
        else:
            is_stale = True

        notice = (
            f"当前连接方式无法主动触发手机截屏，以下识别的是相册里最近一张旧截屏（{captured_at or '较早时间'}）。"
            "想识别此刻的手机画面：在手机上先截一下屏再点「截屏识别」，或在手机设置里开启「USB 调试」即可电脑直接截屏。"
            if is_stale
            else f"已识别刚刚截取的手机画面（{captured_at}）"
        )
        return {
            "device": dev.to_dict(),
            "mode": "mtp_latest_screenshot_ocr",
            "local_path": str(local_p.resolve()),
            "preview_uri": preview_uri,
            "captured_at": captured_at,
            "is_live_capture": False,
            "is_stale": is_stale,
            "notice": notice,
            "source_file": newest["name"],
            "size_bytes": pulled["size_bytes"],
            "sha256": pulled["sha256"],
            "line_count": len(lines),
            "visible_texts": lines[:250],
            "ocr_text": str(ocr.get("text") or ""),
        }

    async def _android_read_screen_text(self, dev: PhoneDeviceInfo) -> Dict[str, Any]:
        tmp_remote = "/sdcard/.vh_ui_dump.xml"
        rc, _, err = await self._run_adb(["shell", "uiautomator", "dump", tmp_remote], serial=dev.serial, timeout=10.0)
        if rc != 0:
            raise USBPhoneError(f"读取 Android 屏幕界面失败：{err.decode('utf-8', errors='replace').strip()}")
        rc2, xml_bytes, _ = await self._run_adb(["shell", "cat", tmp_remote], serial=dev.serial, timeout=8.0)
        await self._run_adb(["shell", "rm", "-f", tmp_remote], serial=dev.serial, timeout=4.0)
        if rc2 != 0 or not xml_bytes.strip():
            raise USBPhoneError("未能读取屏幕 XML 内容（可能手机处于锁屏状态）。")

        texts: List[str] = []
        package_name = ""
        try:
            root = ET.fromstring(xml_bytes.decode("utf-8", errors="replace"))
            for node in root.iter("node"):
                if not package_name and node.attrib.get("package"):
                    package_name = node.attrib["package"]
                txt = (node.attrib.get("text") or "").strip()
                desc = (node.attrib.get("content-desc") or "").strip()
                val = txt or desc
                if val and (not texts or texts[-1] != val):
                    texts.append(val)
        except ET.ParseError as exc:
            raise USBPhoneError(f"解析手机屏幕层级失败：{exc}") from exc

        return {
            "device": dev.to_dict(),
            "mode": "screen",
            "foreground_package": package_name,
            "line_count": len(texts),
            "visible_texts": texts[:250],
        }

    async def _android_read_notifications(self, dev: PhoneDeviceInfo, app_filter: str = "") -> Dict[str, Any]:
        rc, out, err = await self._run_adb(["shell", "dumpsys", "notification", "--noredact"], serial=dev.serial, timeout=10.0)
        if rc != 0:
            raise USBPhoneError(f"读取手机通知失败：{err.decode('utf-8', errors='replace').strip()}")
        raw = out.decode("utf-8", errors="replace")
        items: List[Dict[str, str]] = []
        cur_pkg = ""
        cur_title = ""
        cur_text = ""
        filt = app_filter.strip().lower()

        def _flush() -> None:
            nonlocal cur_title, cur_text
            if cur_title or cur_text:
                blob = f"{cur_pkg} {cur_title} {cur_text}".lower()
                if not filt or filt in blob:
                    items.append({"package": cur_pkg, "title": cur_title, "text": cur_text})
            cur_title = ""
            cur_text = ""

        for line in raw.splitlines():
            m_pkg = re.search(r"NotificationRecord\([^)]*pkg=([^\s]+)", line)
            if m_pkg:
                _flush()
                cur_pkg = m_pkg.group(1)
                continue
            m_title = re.search(r"android\.title=String\s*\((.*)\)\s*$", line)
            if m_title:
                cur_title = m_title.group(1).strip()
                continue
            m_txt = re.search(r"android\.text=String\s*\((.*)\)\s*$", line)
            if m_txt:
                cur_text = m_txt.group(1).strip()
        _flush()
        return {
            "device": dev.to_dict(),
            "mode": "notifications",
            "count": len(items),
            "notifications": items[:80],
        }

    async def _android_capture_screenshot(
        self,
        dev: PhoneDeviceInfo,
        screenshot_dest: Optional[Path] = None,
    ) -> Dict[str, Any]:
        rc, png_bytes, err = await self._run_adb(["exec-out", "screencap", "-p"], serial=dev.serial, timeout=10.0)
        if rc != 0 or not png_bytes.startswith(b"\x89PNG"):
            raise USBPhoneError(f"手机截屏失败：{err.decode('utf-8', errors='replace').strip()}")
        if screenshot_dest is None:
            raise USBPhoneError("需要指定截屏落盘路径 screenshot_dest。")
        screenshot_dest.parent.mkdir(parents=True, exist_ok=True)
        screenshot_dest.write_bytes(png_bytes)
        return {
            "device": dev.to_dict(),
            "mode": "screenshot",
            "local_path": str(screenshot_dest.resolve()),
            "size_bytes": len(png_bytes),
            "sha256": hashlib.sha256(png_bytes).hexdigest(),
        }

    async def _ios_read_info(self, dev: PhoneDeviceInfo) -> Dict[str, Any]:
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.installation_proxy import InstallationProxyService

        lockdown = await create_using_usbmux(serial=dev.serial, autopair=False)
        info = lockdown.all_values or {}
        file_sharing_apps: List[Dict[str, str]] = []
        try:
            proxy = InstallationProxyService(lockdown=lockdown)
            if hasattr(proxy, "connect"):
                try:
                    await _maybe_await(proxy.connect())
                except Exception:
                    pass
            apps = await _maybe_await(proxy.get_apps("User"))
            for bid, meta in (apps or {}).items():
                if meta.get("UIFileSharingEnabled") or any(
                    k in bid.lower() for k in ("tencent.xin", "bilibili", "aweme", "weread", "qidian", "wps")
                ):
                    file_sharing_apps.append(
                        {
                            "bundle_id": bid,
                            "name": str(meta.get("CFBundleDisplayName") or meta.get("CFBundleName") or bid),
                            "file_sharing": str(bool(meta.get("UIFileSharingEnabled"))),
                        }
                    )
            if hasattr(proxy, "close"):
                try:
                    await _maybe_await(proxy.close())
                except Exception:
                    pass
        except Exception:
            pass
        return {
            "device": dev.to_dict(),
            "mode": "info",
            "device_name": str(info.get("DeviceName", "")),
            "product_type": str(info.get("ProductType", "")),
            "ios_version": str(info.get("ProductVersion", "")),
            "file_sharing_apps": file_sharing_apps[:40],
            "note": (
                "iOS 可经 AFC 直读相册/下载/图书及所有开启 UIFileSharingEnabled 的 App 文档容器；"
                "微信聊天记录或未开启文件共享的 App 数据可在手机导出到「文件」或通过本机 Finder 备份目录导入。"
            ),
        }

    # ------------------------------------------------------------------
    # 5. Pull specific file(s) over USB Type-C with SHA-256 & no-overwrite
    # ------------------------------------------------------------------
    async def pull_file(
        self,
        remote_path: str,
        dest_dir: Path,
        serial: Optional[str] = None,
        bundle_id: Optional[str] = None,
    ) -> PulledFileResult:
        dev = await self.resolve_device(serial)
        dest_dir.mkdir(parents=True, exist_ok=True)
        fname = Path(remote_path).name or "phone_file.bin"
        dest_path = self._unique_dest_path(dest_dir, fname)

        if dev.platform == "android":
            if dev.connection == "usb_mtp":
                try:
                    res = await self.mtp.pull_file(serial=dev.serial, remote_path=remote_path, dest_dir=dest_dir)
                except MTPProtocolError as exc:
                    raise USBPhoneError(f"经 USB MTP 拉取文件失败 ({remote_path}): {exc}") from exc
                return PulledFileResult(
                    serial=dev.serial,
                    platform=dev.platform,
                    remote_path=remote_path,
                    local_path=res["local_path"],
                    size_bytes=int(res["size_bytes"]),
                    sha256=str(res["sha256"]),
                    pulled_at=str(res["pulled_at"]),
                )
            rc, _, err = await self._run_adb(["pull", remote_path, str(dest_path)], serial=dev.serial, timeout=120.0)
            if rc != 0 or not dest_path.exists():
                raise USBPhoneError(f"拉取 Android 文件失败 ({remote_path}): {err.decode('utf-8', errors='replace').strip()}")
        else:
            from pymobiledevice3.lockdown import create_using_usbmux
            from pymobiledevice3.services.afc import AfcService
            from pymobiledevice3.services.house_arrest import HouseArrestService

            lockdown = await create_using_usbmux(serial=dev.serial, autopair=False)
            if bundle_id:
                service = await HouseArrestService.create(lockdown=lockdown, bundle_id=bundle_id, documents_only=True)
            else:
                service = AfcService(lockdown=lockdown)
                if hasattr(service, "connect"):
                    try:
                        await _maybe_await(service.connect())
                    except Exception:
                        pass
            try:
                raw_bytes = await _maybe_await(service.get_file_contents(remote_path))
                dest_path.write_bytes(raw_bytes)
            finally:
                try:
                    await _maybe_await(service.close())
                except Exception:
                    pass

        raw = dest_path.read_bytes()
        return PulledFileResult(
            serial=dev.serial,
            platform=dev.platform,
            remote_path=remote_path,
            local_path=str(dest_path.resolve()),
            size_bytes=len(raw),
            sha256=hashlib.sha256(raw).hexdigest(),
            pulled_at=datetime.now(timezone.utc).isoformat(),
        )

    @staticmethod
    def _unique_dest_path(dest_dir: Path, filename: str) -> Path:
        safe_name = re.sub(r"[\\/\x00]+", "_", filename).strip() or "phone_file"
        candidate = dest_dir / safe_name
        if not candidate.exists():
            return candidate
        stem = candidate.stem
        suffix = candidate.suffix
        for idx in range(1, 1000):
            alt = dest_dir / f"{stem}_{idx}{suffix}"
            if not alt.exists():
                return alt
        raise USBPhoneError(f"Too many conflicting files named {safe_name} in {dest_dir}")

    # ------------------------------------------------------------------
    # 6. Deep Device Telemetry: RAM Memory, Storage, Processes, Battery, Logs & Crashes
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_android_meminfo(raw_proc_meminfo: str, raw_dumpsys_mem: str = "") -> Dict[str, Any]:
        kv: Dict[str, int] = {}
        for ln in (raw_proc_meminfo or "").splitlines():
            m = re.match(r"^([A-Za-z0-9_()]+):\s+(\d+)\s*kB", ln.strip())
            if m:
                kv[m.group(1)] = int(m.group(2))
        total_kb = kv.get("MemTotal", 0)
        avail_kb = kv.get("MemAvailable", kv.get("MemFree", 0) + kv.get("Cached", 0))
        used_kb = max(0, total_kb - avail_kb) if total_kb else 0
        used_pct = round((used_kb / total_kb) * 100.0, 1) if total_kb else 0.0

        top_apps: List[Dict[str, Any]] = []
        in_pss = False
        for ln in (raw_dumpsys_mem or "").splitlines():
            s = ln.strip()
            if s.startswith("Total PSS by process"):
                in_pss = True
                continue
            if in_pss:
                if not s or s.startswith("Total PSS by") or s.startswith("Total RAM:"):
                    if top_apps:
                        break
                    continue
                m = re.match(r"^([\d,]+)K:\s+(.+?)\s+\(pid\s+(\d+)", s)
                if m:
                    pss_kb = int(m.group(1).replace(",", ""))
                    top_apps.append(
                        {
                            "process": m.group(2).strip(),
                            "pid": int(m.group(3)),
                            "pss_mb": round(pss_kb / 1024.0, 1),
                        }
                    )
                    if len(top_apps) >= 15:
                        break

        return {
            "total_mb": round(total_kb / 1024.0, 1),
            "used_mb": round(used_kb / 1024.0, 1),
            "available_mb": round(avail_kb / 1024.0, 1),
            "cached_mb": round(kv.get("Cached", 0) / 1024.0, 1),
            "swap_total_mb": round(kv.get("SwapTotal", 0) / 1024.0, 1),
            "swap_free_mb": round(kv.get("SwapFree", 0) / 1024.0, 1),
            "used_percent": used_pct,
            "top_processes_by_ram": top_apps,
        }

    @staticmethod
    def _parse_android_df(raw_df: str) -> Dict[str, Any]:
        volumes: List[Dict[str, Any]] = []
        seen_mounts: set[str] = set()
        for ln in (raw_df or "").splitlines():
            parts = ln.split()
            if len(parts) < 6 or parts[0] == "Filesystem":
                continue
            mount = parts[5]
            if mount in seen_mounts:
                continue
            try:
                total_kb = int(parts[1])
                used_kb = int(parts[2])
                avail_kb = int(parts[3])
            except ValueError:
                continue
            seen_mounts.add(mount)
            used_pct = round((used_kb / total_kb) * 100.0, 1) if total_kb else 0.0
            volumes.append(
                {
                    "mount": mount,
                    "total_gb": round(total_kb / (1024.0 * 1024.0), 2),
                    "used_gb": round(used_kb / (1024.0 * 1024.0), 2),
                    "available_gb": round(avail_kb / (1024.0 * 1024.0), 2),
                    "used_percent": used_pct,
                }
            )
        primary = volumes[0] if volumes else {}
        return {
            "total_gb": primary.get("total_gb", 0.0),
            "used_gb": primary.get("used_gb", 0.0),
            "available_gb": primary.get("available_gb", 0.0),
            "used_percent": primary.get("used_percent", 0.0),
            "volumes": volumes,
        }

    @staticmethod
    def _parse_android_battery(raw_batt: str) -> Dict[str, Any]:
        kv: Dict[str, str] = {}
        for ln in (raw_batt or "").splitlines():
            if ":" in ln:
                k, v = ln.split(":", 1)
                kv[k.strip().lower()] = v.strip()
        level = int(kv["level"]) if kv.get("level", "").isdigit() else None
        temp_raw = int(kv["temperature"]) if kv.get("temperature", "").lstrip("-").isdigit() else None
        volt = int(kv["voltage"]) if kv.get("voltage", "").isdigit() else None
        charging = any(kv.get(k, "").lower() == "true" for k in ("usb powered", "ac powered", "wireless powered"))
        return {
            "level_percent": level,
            "charging": charging,
            "temperature_c": round(temp_raw / 10.0, 1) if temp_raw is not None else None,
            "voltage_mv": volt,
            "status_code": kv.get("status", ""),
            "technology": kv.get("technology", ""),
        }

    @staticmethod
    def _parse_android_top(raw_top: str, limit: int = 15) -> List[Dict[str, Any]]:
        procs: List[Dict[str, Any]] = []
        for ln in (raw_top or "").splitlines():
            parts = ln.strip().split()
            if len(parts) < 10 or not parts[0].isdigit():
                continue
            # Standard toybox top: PID USER PR NI VIRT RES SHR S %CPU %MEM TIME+ ARGS...
            try:
                pid = int(parts[0])
                cpu = float(parts[8].rstrip("%"))
                mem = float(parts[9].rstrip("%"))
                cmd = " ".join(parts[11:]) if len(parts) > 11 else parts[-1]
            except (ValueError, IndexError):
                continue
            procs.append({"pid": pid, "user": parts[1], "cpu_percent": cpu, "mem_percent": mem, "name": cmd})
            if len(procs) >= limit:
                break
        return procs

    async def inspect_device_data(
        self,
        serial: Optional[str] = None,
        *,
        sections: Optional[List[str]] = None,
        log_lines: int = 60,
        log_filter: str = "",
    ) -> Dict[str, Any]:
        """Read deep system telemetry over USB Type-C: RAM memory, ROM storage, battery, running processes, foreground app, network, logs & crashes."""
        try:
            dev = await self.resolve_device(serial, allow_mtp_locked=True)
        except TypeError:
            dev = await self.resolve_device(serial)
        default_secs = ["hardware", "memory", "storage", "battery", "processes", "foreground", "network"]
        wanted = {s.strip().lower() for s in (sections or default_secs) if s and s.strip()}
        if "all" in wanted:
            wanted = {"hardware", "memory", "storage", "battery", "processes", "foreground", "network", "logs", "crashes"}

        if dev.platform == "android":
            if dev.connection == "usb_mtp":
                try:
                    data = await self.mtp.inspect_system(serial=dev.serial)
                except MTPProtocolError as exc:
                    raise USBPhoneError(str(exc)) from exc
                return {
                    "device": dev.to_dict(),
                    "platform": "android",
                    "collected_at": datetime.now(timezone.utc).isoformat(),
                    **data,
                }
            return await self._android_inspect_data(dev, wanted=wanted, log_lines=log_lines, log_filter=log_filter)
        return await self._ios_inspect_data(dev, wanted=wanted, log_lines=log_lines, log_filter=log_filter)

    async def _android_inspect_data(
        self,
        dev: PhoneDeviceInfo,
        *,
        wanted: set[str],
        log_lines: int,
        log_filter: str,
    ) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "device": dev.to_dict(),
            "platform": "android",
            "collected_at": datetime.now(timezone.utc).isoformat(),
        }

        async def _sh(cmd_args: List[str], timeout: float = 8.0) -> str:
            rc, stdout, _ = await self._run_adb(["shell", *cmd_args], serial=dev.serial, timeout=timeout)
            return stdout.decode("utf-8", errors="replace") if rc == 0 else ""

        if "hardware" in wanted:
            props_raw = await _sh(
                [
                    "sh",
                    "-c",
                    "echo model=$(getprop ro.product.model); "
                    "echo brand=$(getprop ro.product.brand); "
                    "echo abi=$(getprop ro.product.cpu.abi); "
                    "echo sdk=$(getprop ro.build.version.sdk); "
                    "echo release=$(getprop ro.build.version.release); "
                    "echo cores=$(nproc 2>/dev/null || echo 0); "
                    "wm size 2>/dev/null; wm density 2>/dev/null",
                ]
            )
            hw: Dict[str, Any] = {}
            for ln in props_raw.splitlines():
                if "=" in ln:
                    k, v = ln.split("=", 1)
                    hw[k.strip()] = v.strip()
                elif "Physical size:" in ln:
                    hw["screen_size"] = ln.split(":", 1)[1].strip()
                elif "Physical density:" in ln:
                    hw["screen_density"] = ln.split(":", 1)[1].strip()
            out["hardware"] = hw

        if "memory" in wanted:
            proc_mem, dump_mem = await asyncio.gather(
                _sh(["cat", "/proc/meminfo"]),
                _sh(["dumpsys", "meminfo", "--local"], timeout=10.0),
            )
            out["memory"] = self._parse_android_meminfo(proc_mem, dump_mem)

        if "storage" in wanted:
            df_raw, du_raw = await asyncio.gather(
                _sh(["df", "-k", "/data", "/sdcard"]),
                _sh(
                    [
                        "sh",
                        "-c",
                        "for d in /sdcard/DCIM /sdcard/Download /sdcard/Documents /sdcard/Pictures /sdcard/Movies /sdcard/Android/data/com.tencent.mm /sdcard/Android/data/tv.danmaku.bili; "
                        "do [ -d \"$d\" ] && du -sk \"$d\" 2>/dev/null; done",
                    ],
                    timeout=10.0,
                ),
            )
            storage = self._parse_android_df(df_raw)
            folder_sizes: List[Dict[str, Any]] = []
            for ln in du_raw.splitlines():
                parts = ln.split(None, 1)
                if len(parts) == 2 and parts[0].isdigit():
                    folder_sizes.append({"path": parts[1].strip(), "size_mb": round(int(parts[0]) / 1024.0, 1)})
            folder_sizes.sort(key=lambda x: x["size_mb"], reverse=True)
            storage["top_folders"] = folder_sizes
            out["storage"] = storage

        if "battery" in wanted:
            batt_raw = await _sh(["dumpsys", "battery"])
            out["battery"] = self._parse_android_battery(batt_raw)

        if "processes" in wanted:
            top_raw = await _sh(["top", "-n", "1", "-b", "-m", "15"], timeout=8.0)
            out["processes"] = self._parse_android_top(top_raw, limit=15)

        if "foreground" in wanted:
            win_raw = await _sh(["sh", "-c", "dumpsys window 2>/dev/null | grep -E 'mCurrentFocus|mFocusedApp|mAwake' | head -n 6"])
            m_pkg = re.search(r"([A-Za-z0-9_.]+)/([A-Za-z0-9_.$]+)", win_raw)
            out["foreground"] = {
                "package": m_pkg.group(1) if m_pkg else "",
                "activity": m_pkg.group(2) if m_pkg else "",
                "raw": win_raw.strip()[:300],
            }

        if "network" in wanted:
            net_raw = await _sh(["sh", "-c", "ip -f inet addr show wlan0 2>/dev/null; dumpsys wifi 2>/dev/null | grep -m 1 'mWifiInfo'"])
            m_ip = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", net_raw)
            m_ssid = re.search(r'SSID:\s*"?([^",]+)"?', net_raw)
            out["network"] = {
                "wifi_ip": m_ip.group(1) if m_ip else "",
                "wifi_ssid": m_ssid.group(1).strip() if m_ssid else "",
            }

        if "logs" in wanted:
            cap = max(10, min(300, int(log_lines)))
            raw_log = await _sh(["logcat", "-d", "-t", str(cap)], timeout=8.0)
            lines = raw_log.splitlines()
            if log_filter.strip():
                flt = log_filter.strip().lower()
                lines = [ln for ln in lines if flt in ln.lower()]
            out["logs"] = lines[-cap:]

        if "crashes" in wanted:
            crash_raw = await _sh(["logcat", "-b", "crash", "-d", "-t", "50"], timeout=6.0)
            out["crashes"] = [ln for ln in crash_raw.splitlines() if ln.strip()][-50:]

        return out

    async def _ios_inspect_data(
        self,
        dev: PhoneDeviceInfo,
        *,
        wanted: set[str],
        log_lines: int,
        log_filter: str,
    ) -> Dict[str, Any]:
        from pymobiledevice3.lockdown import create_using_usbmux

        out: Dict[str, Any] = {
            "device": dev.to_dict(),
            "platform": "ios",
            "collected_at": datetime.now(timezone.utc).isoformat(),
        }
        lockdown = await create_using_usbmux(serial=dev.serial, autopair=False)
        try:
            all_vals = lockdown.all_values or {}
            if "hardware" in wanted:
                out["hardware"] = {
                    "device_name": str(all_vals.get("DeviceName") or ""),
                    "product_type": str(all_vals.get("ProductType") or ""),
                    "hardware_model": str(all_vals.get("HardwareModel") or ""),
                    "cpu_architecture": str(all_vals.get("CPUArchitecture") or ""),
                    "ios_version": str(all_vals.get("ProductVersion") or ""),
                    "build_version": str(all_vals.get("BuildVersion") or ""),
                    "region": str(all_vals.get("RegionInfo") or ""),
                }

            if "storage" in wanted:
                try:
                    disk = await _maybe_await(lockdown.get_value(domain="com.apple.disk_usage")) or {}
                    total_b = int(disk.get("TotalDataCapacity") or disk.get("TotalDiskCapacity") or 0)
                    avail_b = int(disk.get("TotalDataAvailable") or disk.get("AmountDataAvailable") or 0)
                    used_b = max(0, total_b - avail_b) if total_b else 0
                    gb = 1024.0 ** 3
                    out["storage"] = {
                        "total_gb": round(total_b / gb, 2),
                        "used_gb": round(used_b / gb, 2),
                        "available_gb": round(avail_b / gb, 2),
                        "used_percent": round((used_b / total_b) * 100.0, 1) if total_b else 0.0,
                        "disk_total_gb": round(int(disk.get("TotalDiskCapacity") or total_b) / gb, 2),
                        "photos_gb": round(int(disk.get("PhotoUsage") or 0) / gb, 2),
                        "apps_gb": round(int(disk.get("MobileApplicationUsage") or 0) / gb, 2),
                        "camera_gb": round(int(disk.get("CameraUsage") or 0) / gb, 2),
                    }
                except Exception as exc:
                    out["storage"] = {"error": str(exc)}

            if "battery" in wanted or "network" in wanted:
                diag = None
                try:
                    from pymobiledevice3.services.diagnostics import DiagnosticsService

                    diag = DiagnosticsService(lockdown=lockdown)
                    if hasattr(diag, "connect"):
                        try:
                            await _maybe_await(diag.connect())
                        except Exception:
                            pass
                    if "battery" in wanted:
                        b_lock = await _maybe_await(lockdown.get_value(domain="com.apple.mobile.battery")) or {}
                        b_diag = {}
                        try:
                            b_diag = (await _maybe_await(diag.get_battery())) or {}
                        except Exception:
                            pass
                        design_cap = b_diag.get("DesignCapacity")
                        nom_cap = b_diag.get("NominalChargeCapacity") or b_diag.get("AppleRawMaxCapacity")
                        health_pct = (
                            round((float(nom_cap) / float(design_cap)) * 100.0, 1)
                            if design_cap and nom_cap and float(design_cap) > 0
                            else None
                        )
                        raw_temp = b_diag.get("Temperature")
                        temp_c = round(float(raw_temp) / 100.0, 1) if isinstance(raw_temp, (int, float)) else None
                        out["battery"] = {
                            "level_percent": b_lock.get("BatteryCurrentCapacity", b_diag.get("CurrentCapacity")),
                            "charging": bool(b_lock.get("BatteryIsCharging", b_diag.get("IsCharging", False))),
                            "external_connected": bool(b_lock.get("ExternalConnected", b_diag.get("ExternalConnected", False))),
                            "cycle_count": b_diag.get("CycleCount"),
                            "temperature_c": temp_c,
                            "voltage_mv": b_diag.get("Voltage"),
                            "design_capacity_mah": design_cap,
                            "max_capacity_mah": nom_cap,
                            "health_percent": health_pct,
                        }
                    if "network" in wanted:
                        wifi = {}
                        try:
                            wifi = (await _maybe_await(diag.get_wifi())) or {}
                        except Exception:
                            pass
                        out["network"] = {
                            "wifi_address": str(all_vals.get("WiFiAddress") or ""),
                            "wifi_status": wifi,
                        }
                except Exception as exc:
                    if "battery" in wanted and "battery" not in out:
                        out["battery"] = {"error": str(exc)}
                finally:
                    if diag is not None and hasattr(diag, "close"):
                        try:
                            await _maybe_await(diag.close())
                        except Exception:
                            pass

            if "processes" in wanted or "memory" in wanted or "logs" in wanted:
                try:
                    from pymobiledevice3.services.os_trace import OsTraceService

                    ost = OsTraceService(lockdown=lockdown)
                    if hasattr(ost, "connect"):
                        try:
                            await _maybe_await(ost.connect())
                        except Exception:
                            pass
                    try:
                        if "processes" in wanted or "memory" in wanted:
                            pid_payload = await asyncio.wait_for(_maybe_await(ost.get_pid_list()), timeout=4.0)
                            raw_map = (pid_payload or {}).get("Payload", pid_payload) if isinstance(pid_payload, dict) else {}
                            proc_list: List[Dict[str, Any]] = []
                            if isinstance(raw_map, dict):
                                for pid_k, meta in raw_map.items():
                                    pname = meta.get("ProcessName", str(meta)) if isinstance(meta, dict) else str(meta)
                                    try:
                                        pid_i = int(pid_k)
                                    except ValueError:
                                        pid_i = 0
                                    proc_list.append({"pid": pid_i, "name": str(pname)})
                            proc_list.sort(key=lambda x: x["pid"], reverse=True)
                            if "processes" in wanted:
                                out["processes"] = proc_list[:60]
                            if "memory" in wanted:
                                out["memory"] = {
                                    "running_process_count": len(proc_list),
                                    "note": "iOS 经官方 USB Lockdown/OsTrace 已读取全量运行进程表；按进程 RSS 需开发者模式 DVT 通道。",
                                    "recent_processes": proc_list[:20],
                                }
                        if "logs" in wanted:
                            cap = max(10, min(200, int(log_lines)))
                            collected: List[str] = []
                            flt = log_filter.strip().lower()
                            try:
                                async def _grab_logs() -> None:
                                    stream = ost.syslog()
                                    if hasattr(stream, "__aiter__"):
                                        async for entry in stream:
                                            line = f"[{getattr(entry, 'filename', '') or getattr(entry, 'process_name', '')}] {getattr(entry, 'message', str(entry))}"
                                            if not flt or flt in line.lower():
                                                collected.append(line[:300])
                                                if len(collected) >= cap:
                                                    break
                                    else:
                                        for entry in stream:
                                            line = f"[{getattr(entry, 'filename', '') or getattr(entry, 'process_name', '')}] {getattr(entry, 'message', str(entry))}"
                                            if not flt or flt in line.lower():
                                                collected.append(line[:300])
                                                if len(collected) >= cap:
                                                    break
                                await asyncio.wait_for(_grab_logs(), timeout=2.5)
                            except asyncio.TimeoutError:
                                pass
                            out["logs"] = collected
                    finally:
                        if hasattr(ost, "close"):
                            try:
                                await _maybe_await(ost.close())
                            except Exception:
                                pass
                except Exception as exc:
                    if "processes" in wanted:
                        out["processes"] = []
                    if "memory" in wanted and "memory" not in out:
                        out["memory"] = {"error": str(exc)}

            if "crashes" in wanted:
                try:
                    from pymobiledevice3.services.crash_reports import CrashReportsManager

                    cm = CrashReportsManager(lockdown=lockdown)
                    try:
                        entries = await asyncio.wait_for(_maybe_await(cm.ls(depth=2)), timeout=4.0)
                        out["crashes"] = [str(e) for e in (entries or [])][-30:]
                    finally:
                        if hasattr(cm, "aclose"):
                            try:
                                await _maybe_await(cm.aclose())
                            except Exception:
                                pass
                except Exception as exc:
                    out["crashes"] = [f"读取崩溃日志失败：{exc}"]
        finally:
            try:
                await _maybe_await(lockdown.close())
            except Exception:
                pass
        return out

    # ------------------------------------------------------------------
    # 7. Arbitrary Storage Directory Browser (Android /sdcard & iOS AFC / App Container)
    # ------------------------------------------------------------------
    async def browse_storage(
        self,
        path: str = "",
        *,
        serial: Optional[str] = None,
        bundle_id: Optional[str] = None,
        sort_by: str = "size",
        limit: int = 60,
    ) -> Dict[str, Any]:
        """Browse any authorized phone storage directory with sizes, timestamps, and subfolder navigation."""
        dev = await self.resolve_device(serial)
        cap = max(1, min(200, int(limit)))

        if dev.platform == "android":
            if dev.connection == "usb_mtp":
                try:
                    data = await self.mtp.browse_storage(serial=dev.serial, path=path, sort_by=sort_by, limit=cap)
                except MTPProtocolError as exc:
                    raise USBPhoneError(str(exc)) from exc
                return {
                    "device": dev.to_dict(),
                    "platform": "android",
                    "connection": "usb_mtp",
                    **data,
                }
            target = (path or "/sdcard").strip() or "/sdcard"
            q_target = shlex.quote(target)
            # Emit `D|F <size> <mtime> <name>` safely across Android toybox/busybox
            script = (
                f"if [ ! -d {q_target} ]; then echo '__NOT_DIR__'; exit 2; fi; "
                f"for f in {q_target}/* {q_target}/.*; do "
                "b=$(basename \"$f\"); [ \"$b\" = \".\" ] || [ \"$b\" = \"..\" ] || [ ! -e \"$f\" ] && continue; "
                "if [ -d \"$f\" ]; then t=D; sz=0; else t=F; sz=$(stat -c %s \"$f\" 2>/dev/null || wc -c < \"$f\" 2>/dev/null || echo 0); fi; "
                "mt=$(stat -c %Y \"$f\" 2>/dev/null || echo 0); "
                "printf '%s\\t%s\\t%s\\t%s\\n' \"$t\" \"$sz\" \"$mt\" \"$b\"; "
                "done"
            )
            rc, out_b, err_b = await self._run_adb(["shell", "sh", "-c", script], serial=dev.serial, timeout=12.0)
            txt = out_b.decode("utf-8", errors="replace")
            if "__NOT_DIR__" in txt or rc != 0:
                raise USBPhoneError(f"无法浏览目录 `{target}`：{err_b.decode('utf-8', errors='replace').strip() or '目录不存在或无权限'}")
            items: List[Dict[str, Any]] = []
            for ln in txt.splitlines():
                parts = ln.split("\t", 3)
                if len(parts) != 4:
                    continue
                kind_c, sz_s, mt_s, name = parts
                if name.startswith("."):
                    continue
                sz = int(sz_s) if sz_s.isdigit() else 0
                mt = int(mt_s) if mt_s.isdigit() else 0
                full_p = f"{target.rstrip('/')}/{name}"
                items.append(
                    {
                        "name": name,
                        "path": full_p,
                        "is_dir": kind_c == "D",
                        "size_bytes": sz,
                        "mtime": mt,
                        "modified_hint": datetime.fromtimestamp(mt, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if mt else "",
                    }
                )
        else:
            from pymobiledevice3.lockdown import create_using_usbmux
            from pymobiledevice3.services.afc import AfcService
            from pymobiledevice3.services.house_arrest import HouseArrestService

            target = (path or ("/Documents" if bundle_id else "/")).strip() or "/"
            lockdown = await create_using_usbmux(serial=dev.serial, autopair=False)
            svc = (
                await HouseArrestService.create(lockdown=lockdown, bundle_id=bundle_id, documents_only=True)
                if bundle_id
                else AfcService(lockdown=lockdown)
            )
            if not bundle_id and hasattr(svc, "connect"):
                try:
                    await _maybe_await(svc.connect())
                except Exception:
                    pass
            items = []
            try:
                names = await _maybe_await(svc.listdir(target))
                for name in names or []:
                    if name in {".", ".."} or name.startswith("."):
                        continue
                    full_p = f"{target.rstrip('/')}/{name}" if target != "/" else f"/{name}"
                    try:
                        st = await _maybe_await(svc.stat(full_p)) or {}
                    except Exception:
                        st = {}
                    is_dir = st.get("st_ifmt") == "S_IFDIR"
                    sz = int(st.get("st_size") or 0)
                    raw_mt = st.get("st_mtime")
                    mt_ts = int(raw_mt.timestamp()) if hasattr(raw_mt, "timestamp") else int(raw_mt or 0)
                    items.append(
                        {
                            "name": name,
                            "path": full_p,
                            "is_dir": is_dir,
                            "size_bytes": sz,
                            "mtime": mt_ts,
                            "modified_hint": datetime.fromtimestamp(mt_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if mt_ts else "",
                        }
                    )
            finally:
                try:
                    await _maybe_await(svc.close())
                except Exception:
                    pass
                try:
                    await _maybe_await(lockdown.close())
                except Exception:
                    pass

        if sort_by == "name":
            items.sort(key=lambda x: (0 if x["is_dir"] else 1, x["name"].lower()))
        elif sort_by == "mtime":
            items.sort(key=lambda x: (0 if x["is_dir"] else 1, -x["mtime"], x["name"].lower()))
        else:
            items.sort(key=lambda x: (0 if x["is_dir"] else 1, -x["size_bytes"], x["name"].lower()))

        return {
            "device": dev.to_dict(),
            "path": target,
            "bundle_id": bundle_id or "",
            "count": len(items),
            "entries": items[:cap],
        }

    @staticmethod
    def parse_adb_mdns_services(raw: str) -> Dict[str, List[Dict[str, str]]]:
        """Parse `adb mdns services` output into ready `_adb-tls-connect._tcp` and `_adb-tls-pairing._tcp` endpoints."""
        connect_svcs: List[Dict[str, str]] = []
        pairing_svcs: List[Dict[str, str]] = []
        for ln in (raw or "").splitlines():
            s = ln.strip()
            if not s or s.startswith("List of"):
                continue
            parts = s.split()
            if len(parts) < 3:
                continue
            name, stype, addr = parts[0], parts[1], parts[-1]
            if ":" not in addr:
                continue
            entry = {"name": name, "service_type": stype, "address": addr}
            if "pairing" in stype:
                pairing_svcs.append(entry)
            elif "connect" in stype or "adb" in stype:
                connect_svcs.append(entry)
        return {"connect_services": connect_svcs, "pairing_services": pairing_svcs}

    async def discover_wireless_devices(self, *, auto_connect: bool = True) -> Dict[str, Any]:
        """Auto-discover nearby Android (Wireless Debugging mDNS) & Wi-Fi Sync iPhone/iPad with zero cable."""
        rc, out, _ = await self._run_adb(["mdns", "services"], timeout=4.0)
        parsed = self.parse_adb_mdns_services(out.decode("utf-8", errors="replace") if rc == 0 else "")
        connect_svcs = parsed["connect_services"]
        pairing_svcs = parsed["pairing_services"]

        auto_connected: List[str] = []
        if auto_connect and connect_svcs:
            for svc in connect_svcs[:6]:
                addr = svc["address"]
                c_rc, c_out, _ = await self._run_adb(["connect", addr], timeout=4.0)
                c_msg = c_out.decode("utf-8", errors="replace").strip().lower()
                if c_rc == 0 and ("connected to" in c_msg or "already connected" in c_msg):
                    auto_connected.append(addr)

        self.invalidate_device_cache()
        devices = await self.detect_devices(use_cache=False)
        wireless_ready = [
            d.to_dict() for d in devices if d.state == "ready" and d.connection in {"wifi_adb", "wifi_ios"}
        ]
        return {
            "ok": True,
            "connect_services": connect_svcs,
            "pairing_services": pairing_svcs,
            "auto_connected": auto_connected,
            "wireless_ready_count": len(wireless_ready),
            "wireless_devices": wireless_ready,
            "devices": [d.to_dict() for d in devices],
        }

    async def enable_adb_tcpip(self, serial: Optional[str] = None, port: int = 5555) -> Dict[str, Any]:
        """Hand over an active USB ADB Android phone to Wi-Fi TCP/IP mode so the user can unplug the cable."""
        dev = await self.resolve_device(serial)
        if dev.platform != "android" or dev.connection != "usb":
            raise USBPhoneError("一键拔线转无线需要先用数据线在 USB 调试状态下连上 Android 手机。")
        rc_ip, out_ip, _ = await self._run_adb(["shell", "ip", "-f", "inet", "addr", "show", "wlan0"], serial=dev.serial, timeout=5.0)
        m_ip = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", out_ip.decode("utf-8", errors="replace") if rc_ip == 0 else "")
        if not m_ip:
            raise USBPhoneError("未读取到手机 Wi-Fi 地址，请确认手机与电脑连在同一 Wi-Fi。")
        phone_ip = m_ip.group(1)
        rc_t, out_t, err_t = await self._run_adb(["tcpip", str(port)], serial=dev.serial, timeout=8.0)
        if rc_t != 0:
            raise USBPhoneError(f"切换无线模式失败：{(out_t + err_t).decode('utf-8', errors='replace').strip()}")
        await asyncio.sleep(0.8)
        target = f"{phone_ip}:{port}"
        return await self.pair_wireless_adb(connect_addr=target)

    async def pair_wireless_adb(
        self,
        *,
        connect_addr: str = "",
        pair_addr: str = "",
        pair_code: str = "",
    ) -> Dict[str, Any]:
        """Pair and/or connect an Android 11+ device over Wireless Debugging (ADB over Wi-Fi, with mDNS auto-fill!)."""
        connect_clean = (connect_addr or "").strip()
        pair_clean = (pair_addr or "").strip()
        code_clean = re.sub(r"\s+", "", pair_code or "")

        # Auto-fill pair_addr / connect_addr via mDNS when user only typed the 6-digit pairing code!
        if (code_clean and not pair_clean) or (not connect_clean and not pair_clean):
            rc_m, out_m, _ = await self._run_adb(["mdns", "services"], timeout=3.5)
            if rc_m == 0:
                mdns = self.parse_adb_mdns_services(out_m.decode("utf-8", errors="replace"))
                if code_clean and not pair_clean and mdns["pairing_services"]:
                    pair_clean = mdns["pairing_services"][0]["address"]
                if not connect_clean and mdns["connect_services"]:
                    connect_clean = mdns["connect_services"][0]["address"]

        if not connect_clean and not pair_clean:
            raise USBPhoneError("请填写手机「无线调试」页面显示的 IP:端口（或先在手机打开「使用配对码配对设备」后再点自动发现）。")

        logs: List[str] = []
        if pair_clean and code_clean:
            rc, out, err = await self._run_adb(["pair", pair_clean, code_clean], timeout=12.0)
            msg = (out + b"\n" + err).decode("utf-8", errors="replace").strip()
            logs.append(f"pair: {msg}")
            if rc != 0 and "successfully paired" not in msg.lower():
                raise USBPhoneError(f"无线调试配对失败：{msg or '请核对配对 IP:端口 与 6 位配对码'}")
            # After successful pairing, discover the newly-announced connect port automatically if not provided
            if not connect_clean:
                await asyncio.sleep(0.6)
                rc_m2, out_m2, _ = await self._run_adb(["mdns", "services"], timeout=3.5)
                if rc_m2 == 0:
                    mdns2 = self.parse_adb_mdns_services(out_m2.decode("utf-8", errors="replace"))
                    if mdns2["connect_services"]:
                        connect_clean = mdns2["connect_services"][0]["address"]

        if connect_clean:
            rc, out, err = await self._run_adb(["connect", connect_clean], timeout=10.0)
            msg = (out + b"\n" + err).decode("utf-8", errors="replace").strip()
            logs.append(f"connect: {msg}")
            if rc != 0 or ("failed" in msg.lower() and "connected to" not in msg.lower()):
                raise USBPhoneError(f"无线调试连接失败：{msg or '请确认手机与电脑在同一 Wi-Fi 且无线调试处于开启状态'}")

        self.invalidate_device_cache()
        devices = await self.detect_devices(use_cache=False)
        adb_ready = [d.to_dict() for d in devices if d.platform == "android" and d.connection in {"usb", "wifi_adb"} and d.state == "ready"]
        if connect_clean and adb_ready:
            self._remember_wireless_device(connect_clean, model=adb_ready[0].get("model") or "")
        return {
            "ok": True,
            "logs": logs,
            "connected_addr": connect_clean,
            "adb_ready_count": len(adb_ready),
            "devices": [d.to_dict() for d in devices],
        }

    # ------------------------------------------------------------------
    # Zero-Typing Wireless QR Pairing + Zero-Click Same-Wi-Fi Auto-Connect
    # ------------------------------------------------------------------
    @staticmethod
    def build_adb_qr_payload(service_name: str, password: str) -> str:
        """Build official Android 11+ Wireless Debugging QR payload (`WIFI:T:ADB;S:<svc>;P:<pwd>;;`)."""
        return f"WIFI:T:ADB;S:{service_name};P:{password};;"

    @staticmethod
    def build_wifi_join_qr_payload(ssid: str, password: str = "", security: str = "WPA") -> str:
        """Build standard iOS/Android camera-scannable Wi-Fi join QR payload."""
        def _esc(val: str) -> str:
            return re.sub(r'([\\;,:"])', r"\\\1", val or "")

        sec = (security or "WPA").strip().upper()
        if not password:
            sec = "nopass"
        elif sec not in {"WPA", "WEP", "WPA2", "SAE"}:
            sec = "WPA"
        return f"WIFI:T:{sec};S:{_esc(ssid.strip())};P:{_esc(password)};;"

    def _load_wireless_store(self) -> Dict[str, Any]:
        try:
            if self._wireless_store_path.exists():
                raw = json.loads(self._wireless_store_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
        except Exception:
            pass
        return {"known_addrs": [], "wifi_profile": {}}

    def _save_wireless_store(self, data: Dict[str, Any]) -> None:
        try:
            self._wireless_store_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._wireless_store_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self._wireless_store_path)
        except Exception:
            pass

    def _remember_wireless_device(self, addr: str, *, model: str = "") -> None:
        clean = (addr or "").strip()
        if ":" not in clean:
            return
        ip = clean.rsplit(":", 1)[0].strip()
        if not re.match(r"^\d+\.\d+\.\d+\.\d+$", ip):
            return
        st = self._load_wireless_store()
        known = [x for x in (st.get("known_addrs") or []) if isinstance(x, dict) and x.get("addr") != clean]
        known.insert(
            0,
            {
                "addr": clean,
                "ip": ip,
                "model": model or "",
                "last_seen": datetime.now(timezone.utc).isoformat(),
            },
        )
        st["known_addrs"] = known[:8]
        self._save_wireless_store(st)

    def _public_qr_session(self) -> Dict[str, Any]:
        s = self._qr_session
        if not s:
            return {"ok": True, "active": False, "status": "idle", "message": "未生成配对二维码"}
        rem = max(0, int(round(float(s.get("expires_mono", 0.0)) - time.monotonic())))
        return {
            "ok": True,
            "active": s.get("status") in {"waiting", "pairing", "connecting"},
            "session_id": s.get("session_id", ""),
            "status": s.get("status", "idle"),
            "message": s.get("message", ""),
            "service_name": s.get("service_name", ""),
            "qr_payload": s.get("qr_payload", ""),
            "qr_svg": s.get("qr_svg", ""),
            "expires_in": rem,
            "connected_addr": s.get("connected_addr", ""),
            "devices": s.get("devices") or [],
        }

    async def stop_wireless_qr_pairing(self) -> Dict[str, Any]:
        if self._qr_watch_task is not None and not self._qr_watch_task.done():
            self._qr_watch_task.cancel()
            try:
                await self._qr_watch_task
            except BaseException:
                pass
        self._qr_watch_task = None
        if self._qr_session and self._qr_session.get("status") in {"waiting", "pairing", "connecting"}:
            self._qr_session["status"] = "cancelled"
            self._qr_session["message"] = "已取消扫码等待"
        return self._public_qr_session()

    async def start_wireless_qr_pairing(self, *, timeout_seconds: float = 120.0) -> Dict[str, Any]:
        """Generate a native Android Wireless Debugging QR code in ~2ms and watch mDNS asynchronously."""
        await self.stop_wireless_qr_pairing()

        sid = f"qr_{secrets.token_hex(4)}"
        service_name = f"studio-{secrets.token_hex(5)}"
        password = secrets.token_hex(6)
        payload = self.build_adb_qr_payload(service_name, password)
        qr_svg = ""
        try:
            from ag_phone_bridge.remote.android_builder import make_qr_svg

            qr_svg = make_qr_svg(payload)
        except Exception:
            qr_svg = ""

        sess: Dict[str, Any] = {
            "session_id": sid,
            "service_name": service_name,
            "password": password,
            "qr_payload": payload,
            "qr_svg": qr_svg,
            "status": "waiting",
            "message": "打开手机「无线调试 → 使用二维码配对设备」扫此码，扫完自动连上（无需输配对码和 IP）",
            "connected_addr": "",
            "devices": [],
            "expires_mono": time.monotonic() + max(15.0, float(timeout_seconds)),
        }
        self._qr_session = sess
        self._qr_watch_task = asyncio.create_task(self._watch_qr_pairing(sess))
        return self._public_qr_session()

    async def _watch_qr_pairing(self, sess: Dict[str, Any]) -> None:
        svc_name = str(sess["service_name"])
        pwd = str(sess["password"])
        try:
            # Wake ADB mDNS daemon asynchronously so QR code generation NEVER waits for subprocess startup!
            await self._run_adb(["start-server"], timeout=3.5)
            while time.monotonic() < float(sess["expires_mono"]):
                if self._qr_session is not sess:
                    return
                rc, out, _ = await self._run_adb(["mdns", "services"], timeout=3.0)
                if rc == 0:
                    parsed = self.parse_adb_mdns_services(out.decode("utf-8", errors="replace"))
                    hit = None
                    for p in parsed["pairing_services"]:
                        if p["name"] == svc_name or svc_name in p["name"]:
                            hit = p
                            break
                    if hit is not None:
                        pair_addr = hit["address"]
                        paired_ip = pair_addr.rsplit(":", 1)[0]
                        sess["status"] = "pairing"
                        sess["message"] = f"已扫到手机（{paired_ip}），正在自动配对…"
                        p_rc, p_out, p_err = await self._run_adb(["pair", pair_addr, pwd], timeout=12.0)
                        p_msg = (p_out + b"\n" + p_err).decode("utf-8", errors="replace").strip()
                        if p_rc != 0 and "successfully paired" not in p_msg.lower():
                            sess["status"] = "error"
                            sess["message"] = f"扫码配对未完成：{p_msg or '请刷新二维码重试'}"
                            return

                        sess["status"] = "connecting"
                        sess["message"] = "配对成功！正在自动连接手机…"
                        connect_addr = ""
                        for _ in range(14):
                            await asyncio.sleep(0.45)
                            c_rc, c_out, _ = await self._run_adb(["mdns", "services"], timeout=3.0)
                            if c_rc == 0:
                                parsed2 = self.parse_adb_mdns_services(c_out.decode("utf-8", errors="replace"))
                                same_ip = [
                                    c["address"]
                                    for c in parsed2["connect_services"]
                                    if c["address"].startswith(f"{paired_ip}:")
                                ]
                                if same_ip:
                                    connect_addr = same_ip[0]
                                    break
                                if parsed2["connect_services"]:
                                    connect_addr = parsed2["connect_services"][0]["address"]
                                    break
                        if connect_addr:
                            await self._run_adb(["connect", connect_addr], timeout=8.0)

                        self.invalidate_device_cache()
                        devs = await self.detect_devices(use_cache=False)
                        dev_dicts = [d.to_dict() for d in devs]
                        ready_wifi = [d for d in dev_dicts if d["state"] == "ready" and d["connection"] == "wifi_adb"]
                        model = (ready_wifi[0].get("model") if ready_wifi else "") or paired_ip
                        if connect_addr:
                            self._remember_wireless_device(connect_addr, model=model)
                        sess["connected_addr"] = connect_addr or paired_ip
                        sess["devices"] = dev_dicts
                        sess["status"] = "connected"
                        sess["message"] = f"已免线连上 {model}！以后连同一 Wi-Fi 会自动秒连"
                        return
                await asyncio.sleep(0.5)

            if self._qr_session is sess and sess.get("status") == "waiting":
                sess["status"] = "expired"
                sess["message"] = "二维码已过期，点「刷新二维码」重新生成"
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if self._qr_session is sess:
                sess["status"] = "error"
                sess["message"] = f"扫码监听异常：{exc}"

    async def get_wireless_qr_status(self) -> Dict[str, Any]:
        pub = self._public_qr_session()
        if pub.get("status") == "connected" and not pub.get("devices"):
            devs = await self.detect_devices(use_cache=True)
            pub["devices"] = [d.to_dict() for d in devs]
        return pub

    @staticmethod
    def _tcp_port_open(ip: str, port: int, timeout: float = 0.35) -> bool:
        try:
            with socket.create_connection((ip, int(port)), timeout=timeout):
                return True
        except OSError:
            return False

    @staticmethod
    def _read_ipv4_for_iface(iface: str) -> str:
        import subprocess

        for cmd in (["/usr/sbin/ipconfig", "getifaddr", iface], ["/sbin/ifconfig", iface]):
            if not Path(cmd[0]).exists():
                continue
            try:
                out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=1.0)
                if cmd[0].endswith("ipconfig"):
                    ip = out.strip()
                    if re.match(r"^\d+\.\d+\.\d+\.\d+$", ip) and not ip.startswith("127."):
                        return ip
                else:
                    m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", out)
                    if m and not m.group(1).startswith(("127.", "169.254.")):
                        return m.group(1)
            except Exception:
                continue
        return ""

    @staticmethod
    def _read_default_lan_ipv4() -> str:
        """Pure-Python 0.05ms active LAN IPv4 detection (zero subprocess, immune to minimal launchd PATH)."""
        for target in (("223.5.5.5", 80), ("8.8.8.8", 80), ("192.168.1.1", 80)):
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    s.connect(target)
                    ip = str(s.getsockname()[0] or "")
                    if re.match(r"^\d+\.\d+\.\d+\.\d+$", ip) and not ip.startswith(("127.", "169.254.", "0.")):
                        return ip
                finally:
                    s.close()
            except OSError:
                continue
        return ""

    def get_wifi_bridge_info(self, *, use_cache: bool = True) -> Dict[str, Any]:
        """Inspect Mac Wi-Fi / Internet Sharing hotspot / Phone Personal Hotspot state for zero-click Wi-Fi sync."""
        now = time.monotonic()
        if use_cache and (now - self._iface_ip_cache[2]) < 8.0 and self._iface_ip_cache[2] > 0:
            bridge_ip, wifi_ip = self._iface_ip_cache[0], self._iface_ip_cache[1]
        else:
            bridge_ip = self._read_ipv4_for_iface("bridge100")
            wifi_ip = ""
            for iface in ("en0", "en1", "en2", "en3"):
                wifi_ip = self._read_ipv4_for_iface(iface)
                if wifi_ip:
                    break
            if not wifi_ip:
                wifi_ip = self._read_default_lan_ipv4()
            self._iface_ip_cache = (bridge_ip, wifi_ip, now)
        local_ip = bridge_ip or wifi_ip

        mode = "offline"
        mode_label = "未连 Wi-Fi"
        peer_gateway_ip = ""
        hint = "将电脑与手机连到同一个 Wi-Fi，或用手机开个人热点让电脑连上，即可免线自动连接。"

        if bridge_ip:
            mode = "mac_hotspot"
            mode_label = "网络就绪：电脑共享 Wi-Fi"
            hint = f"手机连上本机共享 Wi-Fi（{bridge_ip.rsplit('.', 1)[0]}.x）后，已配对手机 2 秒内自动连好。"
        elif wifi_ip.startswith("172.20.10."):
            mode = "phone_hotspot"
            mode_label = "网络就绪：手机热点"
            peer_gateway_ip = "172.20.10.1"
            hint = "电脑已连上手机热点（同网零隔离）。若手机首次免线连接，点下方「立即感应连接」或先扫码完成一次配对。"
        elif wifi_ip.startswith(("192.168.43.", "192.168.137.", "192.168.42.")):
            mode = "phone_hotspot"
            mode_label = "网络就绪：手机热点"
            peer_gateway_ip = wifi_ip.rsplit(".", 1)[0] + ".1"
            hint = "电脑已连上手机热点（同网零隔离）。若手机首次免线连接，点下方「立即感应连接」或先扫码完成一次配对。"
        elif wifi_ip:
            mode = "same_wifi"
            mode_label = "网络就绪：同 Wi-Fi"
            peer_gateway_ip = wifi_ip.rsplit(".", 1)[0] + ".1"
            hint = "手机连上同一 Wi-Fi 后会自动感应连接；首次免线需先扫码配对（安卓）或开启 Wi-Fi 同步（iPhone）。"

        st = self._load_wireless_store()
        wp = st.get("wifi_profile") if isinstance(st.get("wifi_profile"), dict) else {}
        ssid = str(wp.get("ssid") or "").strip()
        pwd = str(wp.get("password") or "")
        sec = str(wp.get("security") or "WPA").strip() or "WPA"
        wifi_qr_svg = ""
        if ssid:
            try:
                from ag_phone_bridge.remote.android_builder import make_qr_svg

                wifi_qr_svg = make_qr_svg(self.build_wifi_join_qr_payload(ssid, pwd, sec))
            except Exception:
                wifi_qr_svg = ""

        known = [x for x in (st.get("known_addrs") or []) if isinstance(x, dict)]
        return {
            "ok": True,
            "mode": mode,
            "mode_label": mode_label,
            "hint": hint,
            "local_ip": local_ip,
            "wifi_ip": wifi_ip,
            "hotspot_ip": bridge_ip,
            "hotspot_active": bool(bridge_ip),
            "peer_gateway_ip": peer_gateway_ip,
            "known_count": len(known),
            "wifi_profile": {
                "ssid": ssid,
                "has_password": bool(pwd),
                "security": sec,
            },
            "wifi_qr_svg": wifi_qr_svg,
        }

    def save_wifi_profile(self, *, ssid: str, password: str = "", security: str = "WPA") -> Dict[str, Any]:
        ssid_clean = (ssid or "").strip()
        st = self._load_wireless_store()
        if not ssid_clean:
            st["wifi_profile"] = {}
        else:
            st["wifi_profile"] = {
                "ssid": ssid_clean,
                "password": password or "",
                "security": (security or "WPA").strip().upper() or "WPA",
            }
        self._save_wireless_store(st)
        return self.get_wifi_bridge_info()

    @staticmethod
    async def open_mac_internet_sharing() -> Dict[str, Any]:
        """Open macOS System Settings -> Sharing so the user can toggle Internet Sharing (Mac Wi-Fi hotspot) in 1 click."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "open",
                "x-apple.systempreferences:com.apple.Sharing-Settings.extension",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=3.0)
            return {"ok": True, "opened": True, "hint": "已打开系统「共享」设置，打开「互联网共享」并勾选 Wi-Fi 后，手机连上此 Wi-Fi 即可自动连好。"}
        except Exception as exc:
            return {"ok": False, "opened": False, "error": f"未能自动打开系统设置：{exc}"}

    @staticmethod
    def _list_arp_peer_ips(local_ip: str) -> List[str]:
        """Read live same-subnet neighbor IPv4 addresses from macOS ARP table in ~2ms."""
        if not local_ip or "." not in local_ip:
            return []
        prefix = local_ip.rsplit(".", 1)[0] + "."
        arp_bin = "/usr/sbin/arp"
        if not Path(arp_bin).exists():
            return []
        try:
            import subprocess

            out = subprocess.check_output([arp_bin, "-a"], text=True, stderr=subprocess.DEVNULL, timeout=1.5)
        except Exception:
            return []
        peers: List[str] = []
        for ln in out.splitlines():
            if "incomplete" in ln.lower() or "ff:ff:ff:ff:ff:ff" in ln.lower():
                continue
            m = re.search(r"\((\d+\.\d+\.\d+\.\d+)\)", ln)
            if not m:
                continue
            ip = m.group(1)
            if ip == local_ip or not ip.startswith(prefix):
                continue
            last_oct = int(ip.rsplit(".", 1)[1])
            if last_oct in (0, 255):
                continue
            if ip not in peers:
                peers.append(ip)
        return peers[:12]

    async def wifi_auto_connect_tick(self, *, force: bool = False) -> Dict[str, Any]:
        """Zero-click Wi-Fi auto-connector + active same-subnet phone diagnostics (ADB mDNS / TCP:5555 / iOS:62078)."""
        now = time.monotonic()
        if not force and (now - self._last_wifi_tick) < 2.5:
            devs = await self.detect_devices(use_cache=True)
            w_ready = [d.to_dict() for d in devs if d.state == "ready" and d.connection in {"wifi_adb", "wifi_ios"}]
            return {
                "ok": True,
                "throttled": True,
                "auto_connected": [],
                "wireless_ready_count": len(w_ready),
                "wireless_devices": w_ready,
                "devices": [d.to_dict() for d in devs],
                "wifi_info": self.get_wifi_bridge_info(use_cache=True),
            }
        self._last_wifi_tick = now

        wifi_info = self.get_wifi_bridge_info(use_cache=not force)
        rc, out, _ = await self._run_adb(["mdns", "services"], timeout=3.5)
        parsed = self.parse_adb_mdns_services(out.decode("utf-8", errors="replace") if rc == 0 else "")
        connect_svcs = parsed["connect_services"]
        pairing_svcs = parsed["pairing_services"]

        existing_devs = await self.detect_devices(use_cache=True)
        already_connected = {d.serial for d in existing_devs if d.state == "ready"}

        auto_connected: List[str] = []
        # 1. Auto-connect every mDNS-discovered Android Wireless Debugging service not yet connected
        for svc in connect_svcs[:6]:
            addr = svc["address"]
            if addr in already_connected:
                continue
            c_rc, c_out, _ = await self._run_adb(["connect", addr], timeout=3.5)
            c_msg = c_out.decode("utf-8", errors="replace").strip().lower()
            if c_rc == 0 and ("connected to" in c_msg or "already connected" in c_msg):
                auto_connected.append(addr)
                self._remember_wireless_device(addr)

        # 2. Fast-probe live same-subnet peers (ARP neighbors + remembered devices + hotspot gateway)
        local_ip = str(wifi_info.get("local_ip") or "")
        arp_peers = await asyncio.to_thread(self._list_arp_peer_ips, local_ip) if (force or not auto_connected) else []
        gw = str(wifi_info.get("peer_gateway_ip") or "")
        if gw and gw != local_ip and gw not in arp_peers:
            arp_peers.insert(0, gw)

        detected_peers: List[Dict[str, Any]] = []
        has_wifi_android = any(d.platform == "android" and d.connection == "wifi_adb" and d.state == "ready" for d in existing_devs) or bool(auto_connected)

        # Build candidate ADB TCP endpoints (remembered addrs + ARP neighbors on :5555)
        adb_candidates: List[str] = []
        if not has_wifi_android:
            st = self._load_wireless_store()
            local_prefix = local_ip.rsplit(".", 1)[0] + "." if local_ip else ""
            for entry in (st.get("known_addrs") or [])[:5]:
                addr = str(entry.get("addr") or "")
                ip = str(entry.get("ip") or "")
                if addr and addr not in already_connected and (not local_prefix or ip.startswith(local_prefix)):
                    adb_candidates.append(addr)
                    if not addr.endswith(":5555"):
                        adb_candidates.append(f"{ip}:5555")
            for pip in arp_peers[:8]:
                adb_candidates.append(f"{pip}:5555")

        # Run parallel lightweight TCP probes (<=350ms total!) for ADB :5555 and iOS lockdownd :62078
        seen_adb: List[str] = []
        for c in adb_candidates:
            if c not in seen_adb and c not in already_connected and ":" in c:
                seen_adb.append(c)

        async def _probe_adb_cand(cand: str) -> Optional[str]:
            cip, cport_s = cand.rsplit(":", 1)
            if not cport_s.isdigit():
                return None
            ok = await asyncio.to_thread(self._tcp_port_open, cip, int(cport_s), 0.30)
            return cand if ok else None

        async def _probe_ios_peer(pip: str) -> Optional[Dict[str, Any]]:
            ok = await asyncio.to_thread(self._tcp_port_open, pip, 62078, 0.30)
            if not ok:
                return None
            # Check if this iPhone already trusts this Mac over Wi-Fi (mobdev2)
            try:
                from pymobiledevice3 import lockdown as _pm_ld

                ld = await asyncio.wait_for(_pm_ld.create_using_mobdev2(pip, timeout=1.0), timeout=1.5)
                try:
                    name = getattr(ld, "display_name", "") or "iPhone"
                    udid = getattr(ld, "udid", "") or pip
                    return {"ip": pip, "platform": "ios", "state": "paired", "label": name, "serial": udid}
                finally:
                    await ld.close()
            except Exception:
                return {
                    "ip": pip,
                    "platform": "ios",
                    "state": "ios_needs_wifi_sync",
                    "label": f"iPhone / iPad ({pip})",
                }

        probe_tasks: List[Any] = [_probe_adb_cand(c) for c in seen_adb[:10]]
        ios_probe_ips = arp_peers[:6] if force else []
        ios_tasks: List[Any] = [_probe_ios_peer(pip) for pip in ios_probe_ips]
        probe_results = await asyncio.gather(*probe_tasks, *ios_tasks, return_exceptions=True)

        open_adb = [r for r in probe_results[: len(probe_tasks)] if isinstance(r, str)]
        for cand in open_adb:
            c_rc, c_out, _ = await self._run_adb(["connect", cand], timeout=3.5)
            c_msg = c_out.decode("utf-8", errors="replace").strip().lower()
            if c_rc == 0 and ("connected to" in c_msg or "already connected" in c_msg):
                auto_connected.append(cand)
                self._remember_wireless_device(cand)
                break

        for r in probe_results[len(probe_tasks) :]:
            if isinstance(r, dict):
                detected_peers.append(r)
        for p in pairing_svcs:
            detected_peers.append(
                {
                    "ip": p["address"],
                    "platform": "android",
                    "state": "android_needs_pair",
                    "label": f"Android ({p['address']})",
                }
            )

        if auto_connected or force:
            self.invalidate_device_cache()
        devices = await self.detect_devices(use_cache=False if (auto_connected or force) else True)
        wireless_ready = [
            d.to_dict() for d in devices if d.state == "ready" and d.connection in {"wifi_adb", "wifi_ios"}
        ]

        # Build clear, actionable consumer diagnosis so clicking「立即感应连接」ALWAYS gives an exact answer!
        diagnosis = ""
        recommended_action = "none"
        if wireless_ready:
            names = "、".join(d.get("model") or d.get("serial") or "手机" for d in wireless_ready[:2])
            diagnosis = f"已无线连上 {names}，可直接浏览文件、投屏或发指令给 AI。"
            recommended_action = "connected"
        elif any(p.get("state") == "android_needs_pair" for p in detected_peers):
            ap = next(p for p in detected_peers if p.get("state") == "android_needs_pair")
            diagnosis = f"已感应到附近安卓手机（{ap['ip']}），点下方「去扫码直接连」扫一下即可完成首次配对。"
            recommended_action = "android_adb_qr"
        elif any(p.get("state") == "ios_needs_wifi_sync" for p in detected_peers):
            ip_p = next(p for p in detected_peers if p.get("state") == "ios_needs_wifi_sync")
            diagnosis = (
                f"已感应到同网 iPhone（{ip_p['ip']}），但尚未开启 iOS Wi-Fi 文件同步。"
                "不想插线可直接点下方「用 iPhone 相机扫码直连」传文件/投屏/发指令；"
                "如需免线直读整个相册，仅首次需插线点「信任」并在访达勾选「在 Wi-Fi 上显示此 iPhone」。"
            )
            recommended_action = "ios_camera_qr"
        elif wifi_info.get("mode") == "offline":
            diagnosis = "电脑当前未连接 Wi-Fi 或热点，请先连接网络后再试。"
            recommended_action = "none"
        else:
            diagnosis = (
                f"已扫描当前网段（{local_ip}，发现 {len(arp_peers)} 台在线设备），未发现已开启无线调试或 Wi-Fi 同步的手机。"
                "首次免线连接请点下方「去扫码直接连」（安卓扫无线调试码，iPhone 直接用相机扫）。"
            )
            recommended_action = "android_adb_qr"

        return {
            "ok": True,
            "throttled": False,
            "connect_services": connect_svcs,
            "pairing_services": pairing_svcs,
            "auto_connected": auto_connected,
            "wireless_ready_count": len(wireless_ready),
            "wireless_devices": wireless_ready,
            "devices": [d.to_dict() for d in devices],
            "wifi_info": wifi_info,
            "scanned_peers_count": len(arp_peers),
            "detected_peers": detected_peers,
            "diagnosis": diagnosis,
            "recommended_action": recommended_action,
        }

    @staticmethod
    def infer_image_origin_and_time(name: str, remote_path: str, modified_hint: str = "") -> Dict[str, str]:
        """Derive human-readable photo origin and local timestamp from filename patterns (e.g. wx_camera_1770526360568.jpg)."""
        low_n = (name or "").lower()
        low_p = (remote_path or "").lower()

        friendly_time = (modified_hint or "").strip()
        ts_sec: Optional[float] = None
        if friendly_time:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    dt = datetime.strptime(friendly_time[:19], fmt)
                    ts_sec = dt.timestamp()
                    friendly_time = dt.strftime("%Y-%m-%d %H:%M")
                    break
                except Exception:
                    pass
        if ts_sec is None:
            m_ms = re.search(r"(1[678]\d{11})", name or "")
            if m_ms:
                try:
                    ms = int(m_ms.group(1))
                    dt = datetime.fromtimestamp(ms / 1000.0)
                    ts_sec = ms / 1000.0
                    friendly_time = dt.strftime("%Y-%m-%d %H:%M")
                except Exception:
                    pass

        origin = ""
        is_wechat = ("weixin" in low_p) or ("wechat" in low_p) or ("tencent.mm" in low_p) or low_n.startswith(("wx_camera_", "mmexport"))
        if is_wechat:
            if low_n.startswith("wx_camera_"):
                origin = "微信聊天保存/拍摄"
            elif low_n.startswith("mmexport"):
                origin = "微信聊天保存原图"
            elif "download/weixin" in low_p:
                origin = "微信群/好友下载文件"
            else:
                origin = "微信图片/文件"
        elif "douyin" in low_p:
            origin = "抖音评论保存" if low_n.startswith("comment_") else "抖音保存"
        elif "/bili" in low_p or "bilibili" in low_p:
            origin = "哔哩哔哩保存"
        elif "sgame" in low_p:
            origin = "王者荣耀分享"
        elif "/qq" in low_p or "mobileqq" in low_p:
            origin = "QQ 聊天保存"
        elif "screenshot" in low_p or "screencapture" in low_p:
            origin = "手机截屏"
        elif "dcim/camera" in low_p:
            origin = "相机原图"

        return {
            "friendly_time": friendly_time,
            "origin_label": origin,
            "is_wechat": "1" if is_wechat else "",
            "ts_sec": str(int(ts_sec)) if ts_sec is not None else "",
        }

    @staticmethod
    def _extract_chat_header_from_ocr(lines: List[str]) -> tuple[str, str]:
        """Extract probable WeChat/QQ group chat title (e.g. `项目讨论群 (18)`) and concise visual snippet from OCR lines."""
        cleaned = [ln.strip() for ln in lines if ln and ln.strip()]
        if not cleaned:
            return "", ""
        group_name = ""
        # Top few lines in a chat screenshot often contain `<Group Name>(12)` or `<Group Name> (48)`
        for ln in cleaned[:5]:
            if re.match(r"^\d{1,2}:\d{2}$", ln) or re.match(r"^\d{1,3}%$", ln):
                continue
            m_grp = re.match(r"^(.{2,24}?)\s*[（(]\s*(\d{2,4})\s*[)）]$", ln)
            if m_grp:
                group_name = f"{m_grp.group(1).strip()} ({m_grp.group(2)})"
                break
        # Pick the first meaningful non-clock/non-battery text line as a concise visual cue
        meaningful = [
            ln
            for ln in cleaned
            if len(ln) >= 2
            and not re.match(r"^[\d:.\-/%+]+$", ln)
            and ln.lower() not in {"4g", "5g", "wifi", "hd", "volte"}
        ]
        snippet = " · ".join(meaningful[:2])[:56]
        return group_name, snippet

    async def _get_recent_wechat_notifications(self, dev: PhoneDeviceInfo) -> List[Dict[str, Any]]:
        """Read active WeChat notification group/sender titles when connected over ADB."""
        if dev.platform != "android" or dev.connection not in {"usb", "wifi_adb"}:
            return []
        try:
            data = await self._android_read_notifications(dev.serial, app_filter="com.tencent.mm")
            notifs = data.get("notifications") or []
            out: List[Dict[str, Any]] = []
            for n in notifs:
                title = str(n.get("title") or "").strip()
                text = str(n.get("text") or "").strip()
                if title and title not in {"微信", "WeChat"}:
                    out.append({"title": title, "text": text})
            return out
        except Exception:
            return []

    async def fetch_file_previews(
        self,
        items: List[Dict[str, Any]],
        *,
        serial: Optional[str] = None,
        with_ocr: bool = False,
        ocr_limit: int = 4,
    ) -> Dict[str, Any]:
        """Fetch real visual thumbnails (MTP OP_GET_THUMB 0x100A), human-readable timestamps, and optional parallel OCR clues."""
        import tempfile
        from ag_phone_bridge.phone.ios_screen_ocr import ocr_image_async

        dev = await self.resolve_device(serial)
        target_items = list(items or [])[:24]
        img_exts = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif", ".bmp", ".mp4", ".mov"}

        previews: Dict[str, Dict[str, Any]] = {}
        handle_to_rpath: Dict[int, str] = {}

        for it in target_items:
            rpath = str(it.get("remote_path") or "")
            name = str(it.get("name") or Path(rpath).name)
            mtime = str(it.get("modified_hint") or "")
            meta = self.infer_image_origin_and_time(name, rpath, mtime)
            previews[rpath] = {
                "remote_path": rpath,
                "thumb_uri": "",
                "preview_uri": "",
                "friendly_time": meta["friendly_time"],
                "origin_label": meta["origin_label"],
                "chat_group": "",
                "chat_note": "",
                "ocr_snippet": "",
                "ocr_done": False,
            }
            if Path(name).suffix.lower() in img_exts:
                raw_h = (it.get("metadata") or {}).get("handle")
                if raw_h is None and rpath.startswith("mtp://"):
                    head = rpath[len("mtp://") :].split("/", 1)[0]
                    if head.isdigit():
                        raw_h = int(head)
                if raw_h is not None:
                    try:
                        handle_to_rpath[int(raw_h)] = rpath
                    except ValueError:
                        pass

        # 1. Batch fetch real JPEG thumbnails over MTP (single fast session!)
        raw_jpegs: Dict[str, bytes] = {}
        if dev.platform == "android" and dev.connection == "usb_mtp" and handle_to_rpath:
            try:
                th_map = await self.mtp.fetch_thumbnails_batch(
                    serial=dev.serial,
                    handles=list(handle_to_rpath.keys()),
                )
                for h, tinfo in th_map.items():
                    rp = handle_to_rpath.get(h)
                    if not rp or rp not in previews:
                        continue
                    previews[rp]["thumb_uri"] = tinfo["thumb_uri"]
                    previews[rp]["preview_uri"] = tinfo["preview_uri"]
                    previews[rp]["width"] = tinfo["width"]
                    previews[rp]["height"] = tinfo["height"]
                    if tinfo.get("raw_jpeg"):
                        raw_jpegs[rp] = tinfo["raw_jpeg"]
            except Exception:
                pass

        # 2. If ADB is active, check live WeChat notifications for group chat hints
        wx_notifs = await self._get_recent_wechat_notifications(dev)
        if wx_notifs:
            img_notifs = [n for n in wx_notifs if any(k in n["text"] for k in ("[图片]", "[视频]", "[文件]", "照片", "图片"))]
            if img_notifs:
                latest_grp = img_notifs[0]["title"]
                for it in target_items[:1]:
                    rp = str(it.get("remote_path") or "")
                    if rp in previews and "微信" in previews[rp]["origin_label"]:
                        previews[rp]["chat_group"] = f"最近通知：{latest_grp}"
                        previews[rp]["chat_note"] = ""

        # 3. Optional concurrent Apple Vision OCR (only when explicitly requested, e.g. lightbox / lazy WeChat pass)
        if with_ocr and raw_jpegs:
            ocr_targets = list(raw_jpegs.items())[: max(0, min(8, ocr_limit))]
            with tempfile.TemporaryDirectory() as td:
                async def _run_one(idx: int, rp: str, jbytes: bytes) -> None:
                    tmp_jpg = Path(td) / f"th_{idx}.jpg"
                    tmp_jpg.write_bytes(jbytes)
                    try:
                        ocr = await asyncio.wait_for(ocr_image_async(tmp_jpg), timeout=2.5)
                        lines = [str(x).strip() for x in (ocr.get("lines") or []) if str(x).strip()]
                        grp, snip = self._extract_chat_header_from_ocr(lines)
                        if grp and not previews[rp]["chat_group"]:
                            previews[rp]["chat_group"] = grp
                            previews[rp]["chat_note"] = ""
                        if snip:
                            previews[rp]["ocr_snippet"] = snip
                    except Exception:
                        pass
                    finally:
                        previews[rp]["ocr_done"] = True

                await asyncio.gather(*(_run_one(i, rp, jb) for i, (rp, jb) in enumerate(ocr_targets)))

        return {
            "ok": True,
            "device": dev.to_dict(),
            "count": len(previews),
            "previews": previews,
        }
