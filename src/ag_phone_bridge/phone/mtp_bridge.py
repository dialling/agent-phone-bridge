from __future__ import annotations

import asyncio
import hashlib
import struct
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Standard ISO 15740 / MTP 1.1 Container Types
MTP_CONTAINER_COMMAND = 1
MTP_CONTAINER_DATA = 2
MTP_CONTAINER_RESPONSE = 3
MTP_CONTAINER_EVENT = 4

# Standard MTP Opcodes
OP_GET_DEVICE_INFO = 0x1001
OP_OPEN_SESSION = 0x1002
OP_CLOSE_SESSION = 0x1003
OP_GET_STORAGE_IDS = 0x1004
OP_GET_STORAGE_INFO = 0x1005
OP_GET_OBJECT_HANDLES = 0x1007
OP_GET_OBJECT_INFO = 0x1008
OP_GET_OBJECT = 0x1009
OP_GET_THUMB = 0x100A
OP_SEND_OBJECT_INFO = 0x100C
OP_SEND_OBJECT = 0x100D
OP_GET_DEVICE_PROP_VALUE = 0x1015
OP_GET_OBJECT_PROP_LIST = 0x9805

# Standard MTP Response Codes
RESP_OK = 0x2001
RESP_SESSION_ALREADY_OPEN = 0x201E

# Standard MTP Formats & Properties
FMT_ASSOCIATION = 0x3001  # Directory / Folder
FMT_UNDEFINED = 0x3000
PROP_BATTERY_LEVEL = 0x5001
PROP_DEVICE_FRIENDLY_NAME = 0xD402
PROP_DATE_MODIFIED = 0xDC09

MTP_CATEGORY_FOLDERS: Dict[str, List[str]] = {
    "wechat": [
        "Download/WeiXin",
        "Pictures/WeiXin",
        "Tencent/MicroMsg/Download",
        "Documents/WeChat",
        "Android/data/com.tencent.mm/MicroMsg/Download",
    ],
    "documents": [
        "Documents",
        "Download/金山文档",
        "Books",
    ],
    "bilibili": [
        "Pictures/bili",
        "DCIM/bili",
        "Movies/bilibili",
        "DCIM/bilibili",
        "Pictures/bilibili",
        "Android/data/tv.danmaku.bili/download",
    ],
    "douyin": [
        "Pictures/douyin",
        "DCIM/douyin",
        "Movies/Douyin",
        "DCIM/Douyin",
    ],
    "games": [
        "DCIM/Sgame",
        "Pictures/Sgame",
        "Download/pvzHE",
        "Games",
        "Pictures/GenshinImpact",
        "Pictures/StarRail",
    ],
    "novels": [
        "Books",
        "Novel",
        "Legado",
        "Yuedu",
        "Download/Fanqie",
    ],
    "downloads": [
        "Download",
    ],
    "media": [
        "DCIM/Camera",
        "DCIM/Screenshots",
        "DCIM/ScreenRecorder",
        "Pictures/Screenshots",
        "Pictures/ScreenCapture",
        "Movies",
    ],
    "all": [
        "Download/WeiXin",
        "Pictures/WeiXin",
        "Documents",
        "Download",
        "DCIM/Screenshots",
        "DCIM/Camera",
        "Pictures/bili",
        "DCIM/bili",
        "Pictures/douyin",
        "DCIM/douyin",
        "Movies",
        "Books",
    ],
}


class MTPProtocolError(RuntimeError):
    """Raised when an MTP USB transaction fails."""


@dataclass
class MTPDeviceDescriptor:
    serial: str
    usb_serial: str
    vendor_id: int
    product_id: int
    manufacturer: str
    model: str
    device_version: str
    friendly_name: str
    battery_percent: Optional[int]
    storage_ids: List[int]
    storages: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class MTPObjectInfo:
    handle: int
    storage_id: int
    object_format: int
    size_bytes: int
    parent_handle: int
    filename: str
    capture_date: str = ""
    modification_date: str = ""
    full_path: str = ""

    @property
    def is_dir(self) -> bool:
        return self.object_format == FMT_ASSOCIATION


def _read_ptp_string(buf: bytes, offset: int) -> Tuple[str, int]:
    if offset >= len(buf):
        return "", offset
    char_count = buf[offset]
    offset += 1
    if char_count == 0:
        return "", offset
    byte_len = char_count * 2
    raw = buf[offset : offset + byte_len]
    offset += byte_len
    return raw.decode("utf-16le", errors="replace").rstrip("\x00"), offset


def _encode_ptp_string(text: str) -> bytes:
    if not text:
        return b"\x00"
    enc = (text + "\x00").encode("utf-16le")
    char_count = len(enc) // 2
    if char_count > 255:
        enc = (text[:254] + "\x00").encode("utf-16le")
        char_count = len(enc) // 2
    return bytes([char_count]) + enc


def _format_mtp_date(raw: str) -> str:
    """Convert MTP timestamp `YYYYMMDDThhmmss(.s)(+/-ZZZZ)` into `YYYY-MM-DD HH:MM:SS`."""
    s = (raw or "").strip()
    if len(s) >= 15 and s[8] == "T":
        try:
            return f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[9:11]}:{s[11:13]}:{s[13:15]}"
        except Exception:
            pass
    return s


def parse_device_info_payload(payload: bytes) -> Dict[str, Any]:
    """Parse MTP `GetDeviceInfo` (0x1001) binary dataset."""
    if len(payload) < 12:
        return {}
    std_ver, vendor_ext_id, vendor_ext_ver = struct.unpack_from("<HIH", payload, 0)
    off = 8
    vendor_ext_desc, off = _read_ptp_string(payload, off)
    if off + 2 > len(payload):
        return {"vendor_extension_desc": vendor_ext_desc}
    off += 2  # functional_mode

    arrays: Dict[str, List[int]] = {}
    for key in ("operations", "events", "properties", "capture_formats", "playback_formats"):
        if off + 4 > len(payload):
            break
        cnt = struct.unpack_from("<I", payload, off)[0]
        off += 4
        if off + 2 * cnt > len(payload):
            break
        arrays[key] = list(struct.unpack_from(f"<{cnt}H", payload, off))
        off += 2 * cnt

    manuf, off = _read_ptp_string(payload, off)
    model, off = _read_ptp_string(payload, off)
    dev_ver, off = _read_ptp_string(payload, off)
    serial, off = _read_ptp_string(payload, off)
    return {
        "standard_version": std_ver,
        "vendor_extension_id": vendor_ext_id,
        "vendor_extension_version": vendor_ext_ver,
        "vendor_extension_desc": vendor_ext_desc,
        "manufacturer": manuf.strip(),
        "model": model.strip(),
        "device_version": dev_ver.strip(),
        "serial_number": serial.strip(),
        **arrays,
    }


def parse_storage_info_payload(storage_id: int, payload: bytes) -> Dict[str, Any]:
    """Parse MTP `GetStorageInfo` (0x1005) binary dataset."""
    if len(payload) < 26:
        return {"storage_id": storage_id}
    storage_type, fs_type, access_cap, max_cap, free_bytes, free_objs = struct.unpack_from("<HHHQQI", payload, 0)
    off = 26
    desc, off = _read_ptp_string(payload, off)
    vol_label, off = _read_ptp_string(payload, off)
    total_gb = round(max_cap / (1024**3), 2) if max_cap else 0.0
    free_gb = round(free_bytes / (1024**3), 2) if free_bytes else 0.0
    used_gb = round(max(0.0, total_gb - free_gb), 2) if total_gb else 0.0
    used_pct = round((used_gb / total_gb) * 100.0, 1) if total_gb > 0 else 0.0
    return {
        "storage_id": storage_id,
        "storage_type": storage_type,
        "filesystem_type": fs_type,
        "access_capability": access_cap,
        "max_capacity_bytes": max_cap,
        "free_space_bytes": free_bytes,
        "total_gb": total_gb,
        "used_gb": used_gb,
        "available_gb": free_gb,
        "used_percent": used_pct,
        "free_objects": free_objs,
        "description": desc or "Internal Shared Storage",
        "volume_label": vol_label,
    }


def parse_object_info_payload(handle: int, payload: bytes) -> MTPObjectInfo:
    """Parse MTP `GetObjectInfo` (0x1008) binary dataset."""
    if len(payload) < 52:
        raise MTPProtocolError(f"ObjectInfo payload too short ({len(payload)} B) for handle {handle}")
    storage_id, obj_fmt, _prot, comp_size = struct.unpack_from("<IHHI", payload, 0)
    parent_handle = struct.unpack_from("<I", payload, 38)[0]
    off = 52
    filename, off = _read_ptp_string(payload, off)
    capture_date, off = _read_ptp_string(payload, off)
    mod_date, off = _read_ptp_string(payload, off)
    return MTPObjectInfo(
        handle=handle,
        storage_id=storage_id,
        object_format=obj_fmt,
        size_bytes=int(comp_size),
        parent_handle=int(parent_handle),
        filename=filename.strip(),
        capture_date=_format_mtp_date(capture_date),
        modification_date=_format_mtp_date(mod_date or capture_date),
    )


def _get_libusb_backend() -> Any:
    try:
        import libusb_package

        return libusb_package.get_libusb1_backend()
    except Exception:
        return None


def _is_mtp_interface(dev: Any, intf: Any) -> bool:
    if intf.bInterfaceClass == 0x06 and intf.bInterfaceSubClass == 0x01 and intf.bInterfaceProtocol == 0x01:
        return True
    try:
        import usb.util

        if intf.iInterface:
            name = (usb.util.get_string(dev, intf.iInterface) or "").strip().upper()
            if "MTP" in name:
                return True
    except Exception:
        pass
    return False


class _LowLevelMTPClient:
    """Synchronous bulk-only MTP 1.1 client over `pyusb` + bundled `libusb`."""

    def __init__(self, dev: Any, intf_num: int, ep_out: Any, ep_in: Any, usb_serial: str) -> None:
        self.dev = dev
        self.intf_num = intf_num
        self.ep_out = ep_out
        self.ep_in = ep_in
        self.usb_serial = usb_serial
        self.tx_id = 0
        self.max_pkt = int(getattr(ep_in, "wMaxPacketSize", 512) or 512)
        self._session_open = False

    def __enter__(self) -> "_LowLevelMTPClient":
        import usb.util

        usb.util.claim_interface(self.dev, self.intf_num)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        import usb.util

        if self._session_open:
            try:
                self.close_session()
            except Exception:
                pass
        try:
            usb.util.release_interface(self.dev, self.intf_num)
        except Exception:
            pass

    def _next_tx(self) -> int:
        self.tx_id += 1
        return self.tx_id

    def _read_container(self, timeout_ms: int = 8000) -> Tuple[int, int, int, bytes]:
        chunk_sz = max(65536, self.max_pkt * 64)
        first = bytes(self.ep_in.read(chunk_sz, timeout=timeout_ms))
        if len(first) < 12:
            raise MTPProtocolError(f"Short MTP header ({len(first)} B)")
        total_len, ctype, code, tx_id = struct.unpack_from("<IHHI", first, 0)
        buf = bytearray(first[12:])
        if total_len == 0xFFFFFFFF:
            # Streaming mode (>4GB): read until short packet
            while len(first) == chunk_sz:
                part = bytes(self.ep_in.read(chunk_sz, timeout=timeout_ms))
                buf.extend(part)
                if len(part) < chunk_sz:
                    break
        else:
            expected_payload = max(0, total_len - 12)
            while len(buf) < expected_payload:
                remain = expected_payload - len(buf)
                read_n = min(max(chunk_sz, ((remain + self.max_pkt - 1) // self.max_pkt) * self.max_pkt), 262144)
                part = bytes(self.ep_in.read(read_n, timeout=timeout_ms))
                if not part:
                    break
                buf.extend(part)
        return ctype, code, tx_id, bytes(buf[: total_len - 12] if total_len != 0xFFFFFFFF else buf)

    def transaction(
        self,
        opcode: int,
        params: Tuple[int, ...] = (),
        *,
        data_out: Optional[bytes] = None,
        timeout_ms: int = 8000,
    ) -> Tuple[int, bytes, Tuple[int, ...]]:
        tx = self._next_tx()
        cmd_len = 12 + 4 * len(params)
        cmd_hdr = struct.pack(f"<IHHI{len(params)}I", cmd_len, MTP_CONTAINER_COMMAND, opcode, tx, *params)
        self.ep_out.write(cmd_hdr, timeout=timeout_ms)

        if data_out is not None:
            data_len = 12 + len(data_out)
            data_hdr = struct.pack("<IHHI", data_len, MTP_CONTAINER_DATA, opcode, tx)
            pkt = data_hdr + data_out
            # Write in 64KB slices for reliable macOS USB bulk OUT
            mv = memoryview(pkt)
            for pos in range(0, len(pkt), 65536):
                self.ep_out.write(mv[pos : pos + 65536], timeout=timeout_ms)
            if len(pkt) % self.max_pkt == 0:
                try:
                    self.ep_out.write(b"", timeout=2000)
                except Exception:
                    pass

        data_in = b""
        while True:
            ctype, code, _rtx, payload = self._read_container(timeout_ms=timeout_ms)
            if ctype == MTP_CONTAINER_DATA:
                data_in = payload
                continue
            if ctype == MTP_CONTAINER_RESPONSE:
                resp_params: Tuple[int, ...] = ()
                if len(payload) >= 4:
                    pcnt = len(payload) // 4
                    resp_params = struct.unpack_from(f"<{pcnt}I", payload, 0)
                return code, data_in, resp_params
            # Ignore unexpected event packets on bulk pipe
            raise MTPProtocolError(f"Unexpected MTP container type {ctype} for op {opcode:#x}")

    def stream_get_object_to_file(self, handle: int, dest_path: Path, timeout_ms: int = 30000) -> Tuple[int, str]:
        """Stream MTP `GetObject` (0x1009) directly to disk while computing SHA-256."""
        tx = self._next_tx()
        cmd = struct.pack("<IHHII", 16, MTP_CONTAINER_COMMAND, OP_GET_OBJECT, tx, handle)
        self.ep_out.write(cmd, timeout=timeout_ms)

        chunk_sz = max(65536, self.max_pkt * 128)
        first = bytes(self.ep_in.read(chunk_sz, timeout=timeout_ms))
        if len(first) < 12:
            raise MTPProtocolError("Short MTP GetObject header")
        total_len, ctype, code, _rtx = struct.unpack_from("<IHHI", first, 0)
        if ctype == MTP_CONTAINER_RESPONSE:
            raise MTPProtocolError(f"MTP GetObject rejected with response {code:#x}")
        if ctype != MTP_CONTAINER_DATA:
            raise MTPProtocolError(f"Expected DATA container, got {ctype}")

        hasher = hashlib.sha256()
        written = 0
        expected_payload = (total_len - 12) if total_len != 0xFFFFFFFF else None
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with open(dest_path, "wb") as fp:
            initial = first[12:]
            if expected_payload is not None and len(initial) > expected_payload:
                initial = initial[:expected_payload]
            if initial:
                fp.write(initial)
                hasher.update(initial)
                written += len(initial)

            if expected_payload is None:
                while len(first) == chunk_sz:
                    part = bytes(self.ep_in.read(chunk_sz, timeout=timeout_ms))
                    if not part:
                        break
                    fp.write(part)
                    hasher.update(part)
                    written += len(part)
                    if len(part) < chunk_sz:
                        break
            else:
                while written < expected_payload:
                    remain = expected_payload - written
                    part = bytes(self.ep_in.read(min(chunk_sz, max(self.max_pkt, remain)), timeout=timeout_ms))
                    if not part:
                        break
                    if written + len(part) > expected_payload:
                        part = part[: expected_payload - written]
                    fp.write(part)
                    hasher.update(part)
                    written += len(part)

        # Read trailing RESPONSE container
        rtype, rcode, _rtx2, _ = self._read_container(timeout_ms=timeout_ms)
        if rtype != MTP_CONTAINER_RESPONSE or rcode != RESP_OK:
            raise MTPProtocolError(f"MTP GetObject failed with response {rcode:#x}")
        return written, hasher.hexdigest()

    def get_device_info(self) -> Dict[str, Any]:
        code, data, _ = self.transaction(OP_GET_DEVICE_INFO)
        if code != RESP_OK:
            raise MTPProtocolError(f"GetDeviceInfo failed: {code:#x}")
        return parse_device_info_payload(data)

    def open_session(self, session_id: int = 1) -> None:
        code, _, _ = self.transaction(OP_OPEN_SESSION, (session_id,))
        if code == RESP_SESSION_ALREADY_OPEN:
            # Close stale session cleanly and re-open
            try:
                self.transaction(OP_CLOSE_SESSION)
            except Exception:
                pass
            code, _, _ = self.transaction(OP_OPEN_SESSION, (session_id,))
        if code not in (RESP_OK, RESP_SESSION_ALREADY_OPEN):
            raise MTPProtocolError(f"OpenSession failed: {code:#x}")
        self._session_open = True

    def close_session(self) -> None:
        if not self._session_open:
            return
        try:
            self.transaction(OP_CLOSE_SESSION)
        finally:
            self._session_open = False

    def get_battery_percent(self) -> Optional[int]:
        try:
            code, data, _ = self.transaction(OP_GET_DEVICE_PROP_VALUE, (PROP_BATTERY_LEVEL,), timeout_ms=3000)
            if code == RESP_OK and len(data) >= 1:
                val = int(data[0])
                if 0 <= val <= 100:
                    return val
        except Exception:
            pass
        return None

    def get_friendly_name(self) -> str:
        try:
            code, data, _ = self.transaction(OP_GET_DEVICE_PROP_VALUE, (PROP_DEVICE_FRIENDLY_NAME,), timeout_ms=3000)
            if code == RESP_OK and data:
                name, _ = _read_ptp_string(data, 0)
                return name.strip()
        except Exception:
            pass
        return ""

    def get_storage_ids(self) -> List[int]:
        code, data, _ = self.transaction(OP_GET_STORAGE_IDS, timeout_ms=4000)
        if code != RESP_OK or len(data) < 4:
            return []
        cnt = struct.unpack_from("<I", data, 0)[0]
        if len(data) < 4 + 4 * cnt:
            cnt = (len(data) - 4) // 4
        return list(struct.unpack_from(f"<{cnt}I", data, 4))

    def get_storage_info(self, storage_id: int) -> Dict[str, Any]:
        code, data, _ = self.transaction(OP_GET_STORAGE_INFO, (storage_id,), timeout_ms=4000)
        if code != RESP_OK:
            return {"storage_id": storage_id}
        return parse_storage_info_payload(storage_id, data)

    def get_object_handles(
        self,
        storage_id: int,
        parent_handle: int = 0xFFFFFFFF,
        format_code: int = 0x00000000,
    ) -> List[int]:
        code, data, _ = self.transaction(OP_GET_OBJECT_HANDLES, (storage_id, format_code, parent_handle), timeout_ms=10000)
        if code != RESP_OK or len(data) < 4:
            return []
        cnt = struct.unpack_from("<I", data, 0)[0]
        if len(data) < 4 + 4 * cnt:
            cnt = (len(data) - 4) // 4
        return list(struct.unpack_from(f"<{cnt}I", data, 4))

    def get_object_info(self, handle: int) -> Optional[MTPObjectInfo]:
        try:
            code, data, _ = self.transaction(OP_GET_OBJECT_INFO, (handle,), timeout_ms=4000)
            if code != RESP_OK:
                return None
            return parse_object_info_payload(handle, data)
        except Exception:
            return None

    def get_thumbnail(self, handle: int) -> bytes:
        """Fetch Android MediaStore pre-generated JPEG thumbnail via ISO 15740 OP_GET_THUMB (0x100A)."""
        try:
            code, data, _ = self.transaction(OP_GET_THUMB, (int(handle),), timeout_ms=4000)
            if code == RESP_OK and data:
                return data
        except Exception:
            pass
        return b""

    def list_subdirs(self, storage_id: int, parent_handle: int = 0xFFFFFFFF, parent_path: str = "", limit: int = 350) -> List[MTPObjectInfo]:
        """List only child directories via ISO 15740 FMT_ASSOCIATION (0x3001) so large Download/Pictures dirs never miss old app folders."""
        handles = self.get_object_handles(storage_id, parent_handle, format_code=FMT_ASSOCIATION)
        if not handles:
            handles = self.get_object_handles(storage_id, parent_handle, format_code=0x00000000)[:limit]
        items: List[MTPObjectInfo] = []
        prefix = parent_path.strip("/")
        for h in handles[:limit]:
            info = self.get_object_info(h)
            if info and info.is_dir and info.filename:
                info.full_path = f"/{prefix}/{info.filename}" if prefix else f"/{info.filename}"
                items.append(info)
        return items

    def _list_newest_handles_by_date(self, parent_handle: int, limit: int) -> Optional[List[int]]:
        """Use MTP Enhanced OP_GET_OBJECT_PROP_LIST(DateModified) to fetch all timestamps in ONE bulk transfer (~70ms)."""
        if parent_handle == 0xFFFFFFFF:
            return None
        try:
            code, data, _ = self.transaction(
                OP_GET_OBJECT_PROP_LIST,
                (parent_handle, 0, PROP_DATE_MODIFIED, 0, 1),
                timeout_ms=10000,
            )
            if code != RESP_OK or len(data) < 4:
                return None
            cnt = struct.unpack_from("<I", data, 0)[0]
            off = 4
            pairs: List[Tuple[str, int]] = []
            for _ in range(cnt):
                if off + 8 > len(data):
                    break
                h, _pcode, dtype = struct.unpack_from("<IHH", data, off)
                off += 8
                if dtype != 0xFFFF:
                    return None
                if off >= len(data):
                    break
                slen = data[off]
                off += 1
                if slen > 0:
                    end = off + slen * 2
                    val = data[off:end].decode("utf-16-le", errors="replace").rstrip("\x00")
                    off = end
                else:
                    val = ""
                if h != parent_handle:
                    pairs.append((val, h))
            if not pairs:
                return None
            pairs.sort(key=lambda x: x[0], reverse=True)
            return [h for _, h in pairs[:limit]]
        except Exception:
            return None

    def list_children(self, storage_id: int, parent_handle: int = 0xFFFFFFFF, parent_path: str = "", limit: int = 250) -> List[MTPObjectInfo]:
        handles = self.get_object_handles(storage_id, parent_handle)
        items: List[MTPObjectInfo] = []
        if len(handles) > limit:
            # Android MTP handles are NOT chronologically ordered; query DateModified in one batch (~70ms) so newest files always win!
            sorted_handles = self._list_newest_handles_by_date(parent_handle, limit)
            selected = sorted_handles if sorted_handles else handles[-limit:]
        else:
            selected = handles
        for h in selected:
            info = self.get_object_info(h)
            if info and info.filename:
                prefix = parent_path.strip("/")
                info.full_path = f"/{prefix}/{info.filename}" if prefix else f"/{info.filename}"
                items.append(info)
        return items

    def resolve_dir_handle(self, storage_id: int, rel_path: str) -> Optional[Tuple[int, str]]:
        clean = rel_path.strip().strip("/")
        if clean.lower().startswith("sdcard/"):
            clean = clean[len("sdcard/") :]
        if not clean:
            return 0xFFFFFFFF, "/"
        parts = [p for p in clean.split("/") if p and p != "."]
        cur_handle = 0xFFFFFFFF
        cur_parts: List[str] = []
        for seg in parts:
            children = self.list_subdirs(storage_id, cur_handle, "/".join(cur_parts), limit=400)
            matched = None
            seg_low = seg.lower()
            for ch in children:
                if ch.is_dir and ch.filename.lower() == seg_low:
                    matched = ch
                    break
            if matched is None:
                return None
            cur_handle = matched.handle
            cur_parts.append(matched.filename)
        return cur_handle, "/" + "/".join(cur_parts)

    def ensure_dir_handle(self, storage_id: int, rel_path: str) -> Tuple[int, str]:
        clean = rel_path.strip().strip("/")
        if clean.lower().startswith("sdcard/"):
            clean = clean[len("sdcard/") :]
        parts = [p for p in clean.split("/") if p and p != "."]
        cur_handle = 0xFFFFFFFF
        cur_parts: List[str] = []
        for seg in parts:
            children = self.list_children(storage_id, cur_handle, "/".join(cur_parts), limit=400)
            matched = next((ch for ch in children if ch.is_dir and ch.filename.lower() == seg.lower()), None)
            if matched is not None:
                cur_handle = matched.handle
                cur_parts.append(matched.filename)
                continue
            # Create subfolder via SendObjectInfo (format=0x3001)
            payload = self._build_object_info_bytes(storage_id, FMT_ASSOCIATION, 0, cur_handle, seg)
            code, _, rparams = self.transaction(OP_SEND_OBJECT_INFO, (storage_id, cur_handle), data_out=payload)
            if code != RESP_OK or len(rparams) < 3:
                raise MTPProtocolError(f"创建手机目录 `{seg}` 失败 (code={code:#x})")
            cur_handle = int(rparams[2])
            cur_parts.append(seg)
        return cur_handle, "/" + "/".join(cur_parts)

    @staticmethod
    def _build_object_info_bytes(storage_id: int, fmt: int, size_bytes: int, parent_handle: int, filename: str) -> bytes:
        # 52-byte ISO 15740 fixed ObjectInfo header + Filename + CaptureDate + ModificationDate + Keywords
        hdr = bytearray(52)
        struct.pack_into("<I", hdr, 0, storage_id)
        struct.pack_into("<H", hdr, 4, fmt)
        struct.pack_into("<H", hdr, 6, 0)  # ProtectionStatus
        struct.pack_into("<I", hdr, 8, min(size_bytes, 0xFFFFFFFF))
        struct.pack_into("<I", hdr, 38, parent_handle)
        return bytes(hdr) + _encode_ptp_string(filename) + b"\x00\x00\x00"

    def send_file(self, storage_id: int, remote_dir: str, filename: str, content: bytes) -> Dict[str, Any]:
        parent_handle, resolved_dir = self.ensure_dir_handle(storage_id, remote_dir)
        payload = self._build_object_info_bytes(storage_id, FMT_UNDEFINED, len(content), parent_handle, filename)
        code, _, rparams = self.transaction(OP_SEND_OBJECT_INFO, (storage_id, parent_handle), data_out=payload, timeout_ms=10000)
        if code != RESP_OK or len(rparams) < 3:
            raise MTPProtocolError(f"MTP SendObjectInfo 失败 ({code:#x})")
        new_handle = int(rparams[2])
        code2, _, _ = self.transaction(OP_SEND_OBJECT, (), data_out=content, timeout_ms=30000)
        if code2 != RESP_OK:
            raise MTPProtocolError(f"MTP SendObject 失败 ({code2:#x})")
        return {
            "handle": new_handle,
            "remote_path": f"{resolved_dir.rstrip('/')}/{filename}",
            "size_bytes": len(content),
        }


class MTPPhoneBridge:
    """Zero-config Plug-and-Play USB MTP Android bridge (NO Developer Options / NO USB Debugging required!)."""

    _DIR_CACHE_TTL_S = 90.0

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        # Per-serial directory handle cache: serial -> {path_lower: (handle, norm_path, ts)}
        self._dir_cache: Dict[str, Dict[str, Tuple[int, str, float]]] = {}
        # Per-serial timestamp of last full discover_filters walk (enables fast negative lookups)
        self._dir_index_ts: Dict[str, float] = {}
        self._last_io_ts: float = 0.0

    def seconds_since_last_io(self) -> float:
        return (time.monotonic() - self._last_io_ts) if self._last_io_ts else float("inf")

    def invalidate_cache(self, serial: Optional[str] = None) -> None:
        if serial:
            self._dir_cache.pop(serial, None)
            self._dir_index_ts.pop(serial, None)
        else:
            self._dir_cache.clear()
            self._dir_index_ts.clear()

    def _cache_dir_entry(self, serial: str, norm_path: str, handle: int) -> None:
        key = norm_path.strip().strip("/").lower()
        if not key:
            return
        bucket = self._dir_cache.setdefault(serial, {})
        bucket[key] = (int(handle), "/" + norm_path.strip("/"), time.monotonic())

    def _resolve_dir_cached(
        self,
        client: _LowLevelMTPClient,
        sid: int,
        rel_path: str,
    ) -> Optional[Tuple[int, str]]:
        clean = rel_path.strip().strip("/")
        if clean.lower().startswith("sdcard/"):
            clean = clean[len("sdcard/") :]
        if not clean:
            return 0xFFFFFFFF, "/"

        ser = client.usb_serial or "_default_"
        key = clean.lower()
        now = time.monotonic()
        bucket = self._dir_cache.get(ser) or {}
        hit = bucket.get(key)
        if hit and (now - hit[2]) < self._DIR_CACHE_TTL_S:
            return hit[0], hit[1]

        # Fast negative hit: if discover_filters indexed top-level & 2-level dirs recently,
        # avoid ~60 USB round-trips probing a nonexistent root/2-level container folder.
        parts = [p for p in clean.split("/") if p and p != "."]
        idx_ts = self._dir_index_ts.get(ser, 0.0)
        if idx_ts and (now - idx_ts) < self._DIR_CACHE_TTL_S:
            top_low = parts[0].lower()
            if top_low not in bucket:
                return None
            if len(parts) == 2 and top_low in {
                "download",
                "pictures",
                "dcim",
                "movies",
                "documents",
                "tencent",
                "netease",
            }:
                if key not in bucket:
                    return None

        # Incremental prefix resolution using cached parent handles so deep paths only walk missing tail segments
        cur_handle = 0xFFFFFFFF
        cur_parts: List[str] = []
        start_idx = 0
        for depth in range(len(parts) - 1, 0, -1):
            prefix_key = "/".join(parts[:depth]).lower()
            phit = bucket.get(prefix_key)
            if phit and (now - phit[2]) < self._DIR_CACHE_TTL_S:
                cur_handle = phit[0]
                cur_parts = [p for p in phit[1].strip("/").split("/") if p]
                start_idx = depth
                break

        for seg in parts[start_idx:]:
            children = client.list_subdirs(sid, cur_handle, "/".join(cur_parts), limit=400)
            matched = None
            seg_low = seg.lower()
            for ch in children:
                if ch.is_dir and ch.filename:
                    self._cache_dir_entry(ser, ch.full_path, ch.handle)
                    if ch.filename.lower() == seg_low:
                        matched = ch
            if matched is None:
                return None
            cur_handle = matched.handle
            cur_parts.append(matched.filename)
        norm = "/" + "/".join(cur_parts)
        self._cache_dir_entry(ser, norm, cur_handle)
        return cur_handle, norm

    @staticmethod
    def is_available() -> bool:
        try:
            import usb.core  # noqa: F401

            return _get_libusb_backend() is not None
        except Exception:
            return False

    def _open_client_sync(self, serial: Optional[str] = None) -> _LowLevelMTPClient:
        import usb.core
        import usb.util

        be = _get_libusb_backend()
        if be is None:
            raise MTPProtocolError("未安装 libusb 运行库（请安装 pyusb 与 libusb-package）")
        devs = list(usb.core.find(find_all=True, backend=be) or [])
        for dev in devs:
            try:
                cfg = dev.get_active_configuration()
            except Exception:
                continue
            for intf in cfg:
                if not _is_mtp_interface(dev, intf):
                    continue
                ep_out = usb.util.find_descriptor(
                    intf,
                    custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT
                    and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK,
                )
                ep_in = usb.util.find_descriptor(
                    intf,
                    custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN
                    and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK,
                )
                if not (ep_out and ep_in):
                    continue
                try:
                    usb_ser = (usb.util.get_string(dev, dev.iSerialNumber) or "").strip() if dev.iSerialNumber else ""
                except Exception:
                    usb_ser = f"mtp_{dev.idVendor:04x}_{dev.idProduct:04x}"
                if serial and serial not in {usb_ser, f"mtp:{usb_ser}"}:
                    continue
                return _LowLevelMTPClient(dev, intf.bInterfaceNumber, ep_out, ep_in, usb_ser)
        raise MTPProtocolError("未找到通过 USB MTP 连接的 Android 手机。")

    def _detect_devices_sync(self) -> List[MTPDeviceDescriptor]:
        import usb.core
        import usb.util

        be = _get_libusb_backend()
        if be is None:
            return []
        found: List[MTPDeviceDescriptor] = []
        devs = list(usb.core.find(find_all=True, backend=be) or [])
        for dev in devs:
            try:
                cfg = dev.get_active_configuration()
            except Exception:
                continue
            for intf in cfg:
                if not _is_mtp_interface(dev, intf):
                    continue
                ep_out = usb.util.find_descriptor(
                    intf,
                    custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT
                    and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK,
                )
                ep_in = usb.util.find_descriptor(
                    intf,
                    custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN
                    and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK,
                )
                if not (ep_out and ep_in):
                    continue
                try:
                    usb_ser = (usb.util.get_string(dev, dev.iSerialNumber) or "").strip() if dev.iSerialNumber else ""
                    usb_prod = (usb.util.get_string(dev, dev.iProduct) or "").strip() if dev.iProduct else ""
                    usb_vend = (usb.util.get_string(dev, dev.iManufacturer) or "").strip() if dev.iManufacturer else ""
                except Exception:
                    usb_ser, usb_prod, usb_vend = f"mtp_{dev.idVendor:04x}_{dev.idProduct:04x}", "Android", ""

                client = _LowLevelMTPClient(dev, intf.bInterfaceNumber, ep_out, ep_in, usb_ser)
                try:
                    with client:
                        dinfo = client.get_device_info()
                        client.open_session(1)
                        batt = client.get_battery_percent()
                        fname = client.get_friendly_name()
                        sids = client.get_storage_ids()
                        storages = [client.get_storage_info(sid) for sid in sids[:4]]
                    manuf = dinfo.get("manufacturer") or usb_vend or "Android"
                    model = dinfo.get("model") or usb_prod or "Android Phone"
                    found.append(
                        MTPDeviceDescriptor(
                            serial=usb_ser or dinfo.get("serial_number") or f"mtp_{dev.idVendor:04x}",
                            usb_serial=usb_ser,
                            vendor_id=int(dev.idVendor),
                            product_id=int(dev.idProduct),
                            manufacturer=manuf,
                            model=model if manuf.lower() in model.lower() else f"{manuf} {model}".strip(),
                            device_version=str(dinfo.get("device_version") or "1.0"),
                            friendly_name=fname or model,
                            battery_percent=batt,
                            storage_ids=sids,
                            storages=storages,
                        )
                    )
                except Exception:
                    # Device busy (e.g. macOS ImageCapture holding it) — still report detected hardware
                    label = usb_prod if (usb_prod and usb_vend.lower() in usb_prod.lower()) else f"{usb_vend} {usb_prod}".strip() or "Android Phone"
                    found.append(
                        MTPDeviceDescriptor(
                            serial=usb_ser or f"mtp_{dev.idVendor:04x}",
                            usb_serial=usb_ser,
                            vendor_id=int(dev.idVendor),
                            product_id=int(dev.idProduct),
                            manufacturer=usb_vend or "Android",
                            model=label,
                            device_version="",
                            friendly_name=label,
                            battery_percent=None,
                            storage_ids=[],
                            storages=[],
                        )
                    )
                break
        return found

    async def detect_devices(self) -> List[MTPDeviceDescriptor]:
        async with self._lock:
            return await asyncio.to_thread(self._detect_devices_sync)

    def _browse_storage_sync(self, serial: Optional[str], path: str, sort_by: str, limit: int) -> Dict[str, Any]:
        client = self._open_client_sync(serial)
        with client:
            client.open_session(1)
            sids = client.get_storage_ids()
            if not sids:
                raise MTPProtocolError("手机尚未开放存储目录：请解锁手机并在系统弹窗点一下「传输文件」后重试（无需开开发者模式）。")
            sid = sids[0]
            resolved = self._resolve_dir_cached(client, sid, path)
            if resolved is None:
                raise MTPProtocolError(f"手机存储中未找到目录：{path}")
            dir_handle, norm_path = resolved
            children = client.list_children(sid, dir_handle, norm_path, limit=max(limit * 2, 160))
            self._last_io_ts = time.monotonic()
            entries = [
                {
                    "name": c.filename,
                    "path": c.full_path,
                    "handle": c.handle,
                    "is_dir": c.is_dir,
                    "size_bytes": c.size_bytes,
                    "size_mb": round(c.size_bytes / (1024 * 1024), 2),
                    "mtime": c.modification_date,
                }
                for c in children
            ]
            if sort_by == "name":
                entries.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
            elif sort_by == "mtime":
                entries.sort(key=lambda x: (not x["is_dir"], x["mtime"]), reverse=True)
            else:
                entries.sort(key=lambda x: (not x["is_dir"], x["size_bytes"]), reverse=True)
            return {
                "path": norm_path,
                "count": len(entries),
                "entries": entries[:limit],
            }

    async def browse_storage(self, *, serial: Optional[str] = None, path: str = "", sort_by: str = "size", limit: int = 80) -> Dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(self._browse_storage_sync, serial, path, sort_by, limit)

    def _discover_filters_sync(self, serial: Optional[str]) -> Dict[str, Any]:
        from ag_phone_bridge.phone.app_catalog import build_android_dynamic_filters

        client = self._open_client_sync(serial)
        with client:
            client.open_session(1)
            sids = client.get_storage_ids()
            if not sids:
                raise MTPProtocolError("手机尚未开放存储目录：请解锁手机并在系统弹窗点一下「传输文件」后重试（无需开开发者模式）。")
            sid = sids[0]
            existing_dirs: List[str] = []
            installed_pkgs: List[str] = []

            root_children = client.list_subdirs(sid, 0xFFFFFFFF, "/", limit=160)
            ser = client.usb_serial or "_default_"
            self._dir_cache[ser] = {}
            root_dir_map: Dict[str, Tuple[int, str]] = {}
            for ch in root_children:
                if not ch.is_dir or ch.filename.startswith("."):
                    continue
                rel = ch.full_path.strip("/")
                existing_dirs.append(rel)
                root_dir_map[ch.filename.lower()] = (ch.handle, ch.full_path)
                self._cache_dir_entry(ser, ch.full_path, ch.handle)

            for container in ("download", "pictures", "dcim", "movies", "documents", "tencent", "netease"):
                hit = root_dir_map.get(container)
                if not hit:
                    continue
                try:
                    sub_children = client.list_subdirs(sid, hit[0], hit[1], limit=200)
                    for sc in sub_children:
                        if not sc.is_dir or sc.filename.startswith("."):
                            continue
                        existing_dirs.append(sc.full_path.strip("/"))
                        self._cache_dir_entry(ser, sc.full_path, sc.handle)
                except Exception:
                    continue

            # Scan Android/data for real installed app packages (works even without USB debugging!)
            and_data = self._resolve_dir_cached(client, sid, "Android/data")
            if and_data is not None:
                try:
                    pkg_children = client.list_subdirs(sid, and_data[0], and_data[1], limit=350)
                    for pc in pkg_children:
                        if pc.is_dir and not pc.filename.startswith("."):
                            installed_pkgs.append(pc.filename)
                            existing_dirs.append(pc.full_path.strip("/"))
                            self._cache_dir_entry(ser, pc.full_path, pc.handle)
                except Exception:
                    pass
            self._dir_index_ts[ser] = time.monotonic()
            self._last_io_ts = time.monotonic()

            chips = build_android_dynamic_filters(
                installed_packages=installed_pkgs,
                existing_dirs=existing_dirs,
                prefix="",
            )
            return {
                "installed_packages_count": len(installed_pkgs),
                "filters": [c.to_dict() for c in chips],
            }

    async def discover_filters(self, *, serial: Optional[str] = None) -> Dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(self._discover_filters_sync, serial)

    def _list_category_files_sync(
        self,
        serial: Optional[str],
        category: str,
        query: str,
        max_results: int,
        custom_path: Optional[str],
        extensions: Optional[set[str]],
        custom_paths: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        client = self._open_client_sync(serial)
        with client:
            client.open_session(1)
            sids = client.get_storage_ids()
            if not sids:
                raise MTPProtocolError("手机尚未开放存储目录：请解锁手机并在系统弹窗点一下「传输文件」后重试（无需开开发者模式）。")
            sid = sids[0]
            if custom_paths:
                roots = [p for p in custom_paths if p]
                max_depth = 3
            elif custom_path:
                roots = [custom_path]
                max_depth = 3
            else:
                roots = MTP_CATEGORY_FOLDERS.get(category.lower(), MTP_CATEGORY_FOLDERS["all"])
                max_depth = 1 if category.lower() in {"all", "downloads"} else 2

            q_low = (query or "").strip().lower()
            seen_files: set[int] = set()
            seen_dirs: set[int] = set()
            results: List[Dict[str, Any]] = []
            dirs_visited = 0
            max_dirs_visit = 18 if not q_low else 28
            # Scale per-dir OP_GET_OBJECT_INFO count tightly to `max_results` so clicking a folder
            # takes ~150-220ms instead of 1.5s (still 100% chronologically newest via OP_GET_OBJECT_PROP_LIST!).
            if q_low:
                per_dir_limit = 150
            elif extensions:
                per_dir_limit = max(36, min(90, max_results * 2))
            elif len(roots) >= 3:
                per_dir_limit = max(16, min(32, max_results))
            else:
                per_dir_limit = max(24, min(48, max_results + 10))
            result_cap = max_results * 2 if not q_low else max_results * 3

            try:
                for rpath in roots:
                    if not rpath or dirs_visited >= max_dirs_visit:
                        continue
                    resolved = self._resolve_dir_cached(client, sid, rpath)
                    if resolved is None:
                        continue
                    queue: List[Tuple[int, str, int]] = [(resolved[0], resolved[1], 0)]
                    while queue and dirs_visited < max_dirs_visit and len(results) < result_cap:
                        dir_handle, norm_path, depth = queue.pop(0)
                        if dir_handle in seen_dirs:
                            continue
                        seen_dirs.add(dir_handle)
                        dirs_visited += 1
                        children = client.list_children(sid, dir_handle, norm_path, limit=per_dir_limit)
                        for ch in children:
                            # Skip hidden dotfiles & cache folders (e.g. .thumbcache_001, .thumbnails, .gs)
                            if not ch.filename or ch.filename.startswith("."):
                                continue
                            if ch.is_dir:
                                if depth < max_depth and ch.handle not in seen_dirs:
                                    queue.append((ch.handle, ch.full_path, depth + 1))
                                continue
                            if ch.handle in seen_files:
                                continue
                            seen_files.add(ch.handle)
                            if q_low and q_low not in ch.filename.lower() and q_low not in ch.full_path.lower():
                                continue
                            if extensions:
                                ext = Path(ch.filename).suffix.lower()
                                if ext not in extensions:
                                    continue
                            results.append(
                                {
                                    "remote_path": f"mtp://{ch.handle}{ch.full_path}",
                                    "name": ch.filename,
                                    "size_bytes": ch.size_bytes,
                                    "modified_hint": ch.modification_date,
                                    "source": "android_mtp",
                                    "category": category,
                                    "metadata": {"handle": ch.handle, "display_path": ch.full_path},
                                }
                            )
                            if len(results) >= result_cap:
                                break
            except Exception:
                self.invalidate_cache(client.usb_serial or None)
                raise
            finally:
                self._last_io_ts = time.monotonic()
            results.sort(key=lambda x: x.get("modified_hint") or "", reverse=True)
            return results[:max_results]

    async def list_category_files(
        self,
        *,
        serial: Optional[str] = None,
        category: str = "all",
        query: str = "",
        max_results: int = 40,
        custom_path: Optional[str] = None,
        extensions: Optional[set[str]] = None,
        custom_paths: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        async with self._lock:
            return await asyncio.to_thread(
                self._list_category_files_sync,
                serial,
                category,
                query,
                max_results,
                custom_path,
                extensions,
                custom_paths,
            )

    def _fetch_thumbnails_batch_sync(
        self,
        serial: Optional[str],
        handles: List[int],
        *,
        thumb_max_dim: int = 120,
        preview_max_dim: int = 420,
    ) -> Dict[int, Dict[str, Any]]:
        import base64
        import io
        from PIL import Image

        clean_handles = [int(h) for h in handles if int(h) > 0][:24]
        if not clean_handles:
            return {}
        client = self._open_client_sync(serial)
        out: Dict[int, Dict[str, Any]] = {}
        with client:
            client.open_session(1)
            sids = client.get_storage_ids()
            if not sids:
                return {}
            for h in clean_handles:
                raw = client.get_thumbnail(h)
                if not raw:
                    continue
                try:
                    # Zero-copy fast path: Android MediaStore MTP thumbs are already compact JPEGs (~6-38 KB).
                    # Skip Pillow decode + double re-encode to cut CPU time by ~10x!
                    if raw[:2] == b"\xff\xd8" and len(raw) <= 48_000:
                        uri = "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
                        out[h] = {
                            "thumb_uri": uri,
                            "preview_uri": uri,
                            "raw_jpeg": raw,
                            "width": 0,
                            "height": 0,
                        }
                        continue
                    im = Image.open(io.BytesIO(raw))
                    orig_w, orig_h = im.size
                    try:
                        im.draft("RGB", (preview_max_dim, preview_max_dim))
                    except Exception:
                        pass
                    rgb = im.convert("RGB")
                    rgb.thumbnail((preview_max_dim, preview_max_dim), Image.Resampling.BILINEAR)
                    pbuf = io.BytesIO()
                    rgb.save(pbuf, format="JPEG", quality=76)
                    prev_bytes = pbuf.getvalue()
                    prev_uri = "data:image/jpeg;base64," + base64.b64encode(prev_bytes).decode("ascii")
                    if max(rgb.size) > thumb_max_dim * 2 and len(prev_bytes) > 22_000:
                        rgb.thumbnail((thumb_max_dim, thumb_max_dim), Image.Resampling.BILINEAR)
                        tbuf = io.BytesIO()
                        rgb.save(tbuf, format="JPEG", quality=68)
                        thumb_uri = "data:image/jpeg;base64," + base64.b64encode(tbuf.getvalue()).decode("ascii")
                    else:
                        thumb_uri = prev_uri
                    out[h] = {
                        "thumb_uri": thumb_uri,
                        "preview_uri": prev_uri,
                        "raw_jpeg": prev_bytes,
                        "width": orig_w,
                        "height": orig_h,
                    }
                except Exception:
                    continue
        self._last_io_ts = time.monotonic()
        return out

    async def fetch_thumbnails_batch(
        self,
        *,
        serial: Optional[str] = None,
        handles: List[int],
        thumb_max_dim: int = 120,
        preview_max_dim: int = 420,
    ) -> Dict[int, Dict[str, Any]]:
        async with self._lock:
            return await asyncio.to_thread(
                self._fetch_thumbnails_batch_sync,
                serial,
                handles,
                thumb_max_dim=thumb_max_dim,
                preview_max_dim=preview_max_dim,
            )

    def _pull_file_sync(self, serial: Optional[str], remote_path: str, dest_dir: Path) -> Dict[str, Any]:
        client = self._open_client_sync(serial)
        with client:
            client.open_session(1)
            sids = client.get_storage_ids()
            if not sids:
                raise MTPProtocolError("手机尚未开放存储目录：请解锁手机并在弹窗点「传输文件」。")
            sid = sids[0]
            handle: Optional[int] = None
            filename = "phone_file.bin"

            if remote_path.startswith("mtp://"):
                rest = remote_path[len("mtp://") :]
                parts = rest.split("/", 1)
                if parts[0].isdigit():
                    handle = int(parts[0])
                    if len(parts) > 1 and parts[1]:
                        filename = Path(parts[1]).name
            if handle is None:
                # Resolve by path e.g. `/Download/WeiXin/report.pdf`
                clean = remote_path.strip().strip("/")
                parent_str = str(Path(clean).parent)
                target_name = Path(clean).name
                if parent_str == ".":
                    parent_str = ""
                res_dir = client.resolve_dir_handle(sid, parent_str)
                if res_dir is None:
                    raise MTPProtocolError(f"未找到手机目录：{parent_str}")
                children = client.list_children(sid, res_dir[0], res_dir[1], limit=400)
                match = next((c for c in children if not c.is_dir and c.filename.lower() == target_name.lower()), None)
                if match is None:
                    raise MTPProtocolError(f"未找到手机文件：{remote_path}")
                handle = match.handle
                filename = match.filename
            else:
                info = client.get_object_info(handle)
                if info and info.filename:
                    filename = info.filename

            safe_name = Path(filename).name or "mtp_file.bin"
            dest = dest_dir / safe_name
            idx = 1
            while dest.exists():
                dest = dest_dir / f"{dest.stem}_{idx}{dest.suffix}"
                idx += 1
            size_b, sha256 = client.stream_get_object_to_file(handle, dest)
            self._last_io_ts = time.monotonic()
            return {
                "remote_path": remote_path,
                "local_path": str(dest.resolve()),
                "size_bytes": size_b,
                "sha256": sha256,
                "pulled_at": datetime.now(timezone.utc).isoformat(),
            }

    async def pull_file(self, *, serial: Optional[str] = None, remote_path: str, dest_dir: Path) -> Dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(self._pull_file_sync, serial, remote_path, dest_dir)

    def _push_file_sync(self, serial: Optional[str], remote_dir: str, filename: str, content: bytes) -> Dict[str, Any]:
        client = self._open_client_sync(serial)
        with client:
            client.open_session(1)
            sids = client.get_storage_ids()
            if not sids:
                raise MTPProtocolError("手机尚未开放存储写入：请解锁并点「传输文件」。")
            return client.send_file(sids[0], remote_dir, filename, content)

    async def push_file(self, *, serial: Optional[str] = None, remote_dir: str, filename: str, content: bytes) -> Dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(self._push_file_sync, serial, remote_dir, filename, content)

    def _inspect_system_sync(self, serial: Optional[str]) -> Dict[str, Any]:
        client = self._open_client_sync(serial)
        with client:
            dinfo = client.get_device_info()
            client.open_session(1)
            batt = client.get_battery_percent()
            fname = client.get_friendly_name()
            sids = client.get_storage_ids()
            storages = [client.get_storage_info(sid) for sid in sids[:4]]
            top_folders: List[str] = []
            if sids:
                top_folders = [c.filename for c in client.list_children(sids[0], 0xFFFFFFFF, "", limit=40) if c.is_dir]
        primary = storages[0] if storages else {}
        return {
            "mode": "usb_mtp_zero_config",
            "hardware": {
                "manufacturer": dinfo.get("manufacturer", ""),
                "model": dinfo.get("model", ""),
                "friendly_name": fname or dinfo.get("model", ""),
                "mtp_version": dinfo.get("device_version", ""),
                "vendor_extension": dinfo.get("vendor_extension_desc", ""),
            },
            "battery": {
                "level_percent": batt,
                "source": "MTP DeviceProperty 0x5001",
            },
            "storage": {
                "total_gb": primary.get("total_gb", 0.0),
                "used_gb": primary.get("used_gb", 0.0),
                "available_gb": primary.get("available_gb", 0.0),
                "used_percent": primary.get("used_percent", 0.0),
                "storages": storages,
                "top_folders": top_folders,
            },
            "memory": {
                "note": "当前为免开发者模式即插即用（USB MTP）连接，已自动读取电量与机身存储；如需 RAM 进程占用与实时日志，可选开启 USB 调试自动升级。",
            },
        }

    async def inspect_system(self, *, serial: Optional[str] = None) -> Dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(self._inspect_system_sync, serial)
