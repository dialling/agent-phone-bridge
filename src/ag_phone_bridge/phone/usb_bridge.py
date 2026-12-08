from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import re
import shlex
import shutil
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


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
        "/sdcard/Download",
        "/sdcard/Android/data/cn.wps.moffice_eng/files",
        "/sdcard/Android/data/com.tencent.mm/MicroMsg/Download",
        "/sdcard/Android/data/com.tencent.mobileqq/Tencent/QQfile_recv",
        "/sdcard/Android/data/com.ss.android.lark/files",
        "/sdcard/Android/data/com.alibaba.android.rimet/files",
    ],
    "bilibili": [
        "/sdcard/Android/data/tv.danmaku.bili/download",
        "/sdcard/Android/data/com.bilibili.app.in/download",
        "/sdcard/Movies/bilibili",
        "/sdcard/DCIM/bilibili",
        "/sdcard/Pictures/bilibili",
    ],
    "douyin": [
        "/sdcard/DCIM/Camera",
        "/sdcard/Movies/Douyin",
        "/sdcard/DCIM/Douyin",
        "/sdcard/Android/data/com.ss.android.ugc.aweme/files",
        "/sdcard/Android/data/com.ss.android.ugc.aweme.lite/files",
        "/sdcard/Download",
    ],
    "games": [
        "/sdcard/Games",
        "/sdcard/RetroArch/saves",
        "/sdcard/PSP/SAVEDATA",
        "/sdcard/Android/data/com.miHoYo.Yuanshen/files",
        "/sdcard/Android/data/com.miHoYo.hkrpg/files",
        "/sdcard/Android/data/com.tencent.tmgp.sgame/files",
        "/sdcard/Android/data/com.tencent.tmgp.pubgmhd/files",
        "/sdcard/Android/data/com.mojang.minecraftpe/files",
        "/sdcard/Android/data/com.hypergryph.arknights/files",
        "/sdcard/Pictures/Screenshots",
        "/sdcard/Movies",
    ],
    "novels": [
        "/sdcard/Books",
        "/sdcard/Novel",
        "/sdcard/Legado",
        "/sdcard/Yuedu",
        "/sdcard/Documents",
        "/sdcard/Download",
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
    "wechat": ["/DCIM", "/Downloads", "/Documents"],
    "documents": ["/Documents", "/Downloads", "/Books"],
    "bilibili": ["/DCIM", "/Downloads", "/Documents"],
    "douyin": ["/DCIM", "/Downloads"],
    "games": ["/DCIM", "/Documents", "/Downloads"],
    "novels": ["/Books", "/Documents", "/Downloads"],
    "downloads": ["/Downloads", "/Documents", "/Books"],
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
    async def detect_devices(self) -> List[PhoneDeviceInfo]:
        android_task = asyncio.create_task(self._detect_android())
        ios_task = asyncio.create_task(self._detect_ios())
        android_devs, ios_devs = await asyncio.gather(android_task, ios_task)
        return android_devs + ios_devs

    async def _detect_android(self) -> List[PhoneDeviceInfo]:
        raw_text: Optional[str] = None
        if type(self)._run_adb is USBPhoneBridge._run_adb:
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
                devices.append(
                    PhoneDeviceInfo(
                        serial=serial,
                        platform="android",
                        state="ready",
                        model=model or serial,
                        os_version=os_ver,
                        connection="usb",
                        hint="已通过 Type-C USB 授权就绪，支持微信/文档/B站/抖音/游戏/小说目录读取与拉取。",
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
        return devices

    async def _detect_ios(self) -> List[PhoneDeviceInfo]:
        try:
            from pymobiledevice3 import usbmux
        except Exception:
            return []

        try:
            mux_devs = await asyncio.wait_for(usbmux.list_devices(), timeout=1.0)
        except Exception:
            return []

        usb_udids = [
            str(getattr(dev, "serial", ""))
            for dev in mux_devs
            if getattr(dev, "connection_type", "") == "USB" and getattr(dev, "serial", "")
        ]
        if not usb_udids:
            self._ios_info_cache.clear()
            return []

        now = time.monotonic()
        devices: List[PhoneDeviceInfo] = []
        missing_udids: List[str] = []
        for udid in usb_udids:
            cached = self._ios_info_cache.get(udid)
            if cached and (now - cached[1]) < 60.0:
                devices.append(cached[0])
            else:
                missing_udids.append(udid)

        if not missing_udids:
            return devices

        try:
            from pymobiledevice3.lockdown import create_using_usbmux
        except Exception:
            return devices

        for udid in missing_udids:
            lockdown = None
            try:
                lockdown = await asyncio.wait_for(create_using_usbmux(serial=udid, autopair=False), timeout=1.2)
                info = lockdown.all_values or {}
                model = str(info.get("DeviceName") or info.get("ProductType") or "iPhone")
                ios_ver = f"iOS {info.get('ProductVersion', '')}".strip()
                dev_info = PhoneDeviceInfo(
                    serial=udid,
                    platform="ios",
                    state="ready",
                    model=model,
                    os_version=ios_ver,
                    connection="usb",
                    hint="iPhone/iPad 已通过 Type-C 配对就绪（支持 AFC 媒体/下载/图书及文件共享 App 容器读取）。",
                )
                self._ios_info_cache[udid] = (dev_info, time.monotonic())
                devices.append(dev_info)
            except Exception as exc:
                devices.append(
                    PhoneDeviceInfo(
                        serial=udid,
                        platform="ios",
                        state="unauthorized",
                        model="iPhone/iPad",
                        os_version="iOS",
                        connection="usb",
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

    async def resolve_device(self, serial: Optional[str] = None) -> PhoneDeviceInfo:
        devices = await self.detect_devices()
        if not devices:
            raise USBPhoneError(
                "未检测到通过 Type-C 连接的手机。请确认：1) 使用支持数据传输的 Type-C 线连接手机与电脑；"
                "2) 手机已亮屏解锁；3) Android 开启「USB 调试」，iPhone 点击「信任此电脑」。"
            )
        if serial:
            for d in devices:
                if d.serial == serial:
                    if d.state != "ready":
                        raise USBPhoneError(f"设备 {d.model} ({d.serial}) 未就绪 ({d.state})：{d.hint}")
                    return d
            raise USBPhoneError(f"未找到指定设备 {serial}，当前已连接：{[d.serial for d in devices]}")

        ready = [d for d in devices if d.state == "ready"]
        if not ready:
            first = devices[0]
            raise USBPhoneError(f"检测到设备 {first.model} 但未授权 ({first.state})：{first.hint}")
        return ready[0]

    # ------------------------------------------------------------------
    # 2. List installed third-party apps (for games / readers / video apps)
    # ------------------------------------------------------------------
    async def list_apps(self, serial: Optional[str] = None, query: str = "") -> Dict[str, Any]:
        dev = await self.resolve_device(serial)
        q = query.strip().lower()
        if dev.platform == "android":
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
        extensions: Optional[List[str]] = None,
    ) -> tuple[PhoneDeviceInfo, List[PhoneFileEntry]]:
        dev = await self.resolve_device(serial)
        norm_cat = (category or "all").strip().lower()
        ext_filter = self._normalize_extensions(extensions, norm_cat)

        if dev.platform == "android":
            entries = await self._list_android_files(
                dev.serial,
                category=norm_cat,
                query=query,
                max_results=max_results,
                package_name=package_name,
                custom_path=custom_path,
                ext_filter=ext_filter,
            )
            if norm_cat == "bilibili":
                entries = await self._enrich_bilibili_entries(dev.serial, entries)
        else:
            entries = await self._list_ios_files(
                dev.serial,
                category=norm_cat,
                query=query,
                max_results=max_results,
                bundle_id=bundle_id,
                custom_path=custom_path,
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
        ext_filter: Optional[set[str]] = None,
    ) -> List[PhoneFileEntry]:
        roots: List[str] = []
        if custom_path and custom_path.strip():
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
            return "wechat"
        if "danmaku.bili" in pl or "bilibili" in pl:
            return "bilibili"
        if "ugc.aweme" in pl or "douyin" in pl:
            return "douyin"
        if any(k in pl for k in ("mihoyo", "tmgp", "minecraft", "arknights", "/games/", "retroarch", "psp")):
            return "games"
        if any(k in pl for k in ("dragon.read", "qdreader", "weread", "legado", "yuedu", "/books/", "/novel/", "kmxs")):
            return "novels"
        return "storage"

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
        return {
            "device": dev.to_dict(),
            "mode": "screen_ocr",
            "local_path": str(out_png.resolve()),
            "width": cap.get("width"),
            "height": cap.get("height"),
            "size_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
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
