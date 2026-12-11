from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import json
import mimetypes
import os
import platform
import re
import secrets
import socket
import struct
import time
import unicodedata
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from ag_phone_bridge.lan_drop.crypto import (
    LanDropIdentity,
    build_client_ssl_context,
    load_or_create_identity,
)
from ag_phone_bridge.remote.net import get_lan_ip, get_machine_name

PROTOCOL_VERSION = "2.1"
MULTICAST_GROUP = "224.0.0.167"
MULTICAST_PORT = 53317
DEFAULT_TCP_PORT = 53317


class LanDropError(RuntimeError):
    """Raised on LAN Drop discovery or transfer failures."""


@dataclass
class LanDropPeer:
    fingerprint: str
    alias: str
    ip: str
    port: int = DEFAULT_TCP_PORT
    protocol: str = "https"  # "https" | "http"
    version: str = PROTOCOL_VERSION
    device_model: str = ""
    device_type: str = "desktop"  # mobile | desktop | web | headless | server
    download: bool = False
    last_seen_ts: float = field(default_factory=time.time)
    source: str = "multicast"  # "multicast" | "register" | "scan" | "manual"

    def base_url(self) -> str:
        proto = "http" if str(self.protocol).lower() == "http" else "https"
        return f"{proto}://{self.ip}:{self.port}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            **asdict(self),
            "base_url": self.base_url(),
            "age_seconds": max(0, round(time.time() - self.last_seen_ts, 1)),
        }


@dataclass
class LanDropHistoryEntry:
    entry_id: str
    direction: str  # "receive" | "send"
    peer_alias: str
    peer_ip: str
    file_name: str
    size_bytes: int
    file_type: str
    local_path: str
    sha256: str = ""
    is_text: bool = False
    text_preview: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _normalize_device_type(raw: Optional[str]) -> str:
    val = (raw or "desktop").strip().lower()
    if val in {"mobile", "desktop", "web", "headless", "server"}:
        return val
    return "desktop"


def _safe_rel_path(raw_name: str) -> Path:
    """Normalize NFD->NFC and sanitize relative file/folder path strictly against directory traversal."""
    normalized = unicodedata.normalize("NFC", str(raw_name or "")).replace("\\", "/").strip()
    parts: List[str] = []
    for seg in normalized.split("/"):
        cleaned = re.sub(r"[\x00-\x1f:*?\"<>|]+", "_", seg).strip(" .")
        if not cleaned or cleaned in {".", ".."}:
            continue
        parts.append(cleaned[:120])
    if not parts:
        return Path(f"file_{secrets.token_hex(3)}.bin")
    return Path(*parts)


def _sanitize_dir_label(raw: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", unicodedata.normalize("NFC", str(raw or "")).strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip(" ._-")
    return (cleaned or "peer")[:36]


def _guess_mime(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "application/octet-stream"


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class _MulticastProtocol(asyncio.DatagramProtocol):
    def __init__(self, on_datagram: Callable[[bytes, Tuple[str, int]], None]) -> None:
        self._on_datagram = on_datagram

    def datagram_received(self, data: bytes, addr: Tuple[str, int]) -> None:
        try:
            self._on_datagram(data, addr)
        except Exception:
            pass

    def error_received(self, exc: Exception) -> None:
        pass


class LanDropService:
    """Native LocalSend v2.2 compatible LAN file/folder/text transfer engine integrated into 万物协同.

    Features:
    - Zero-config UDP multicast peer discovery (`224.0.0.167:53317`) + `/24` HTTP subnet scan fallback
    - Persistent RSA-2048 self-signed X.509 certificate & mTLS SHA-256 fingerprint identity
    - Full LocalSend v2.2 server (`/register`, `/info`, `/prepare-upload`, `/upload`, `/cancel`,
      `/prepare-download`, `/download`) with streaming SHA-256 verification and folder preservation
    - Quick-Save auto-receive directly into isolated sandbox (`<sandbox>/局域网快传/`) OR manual Accept/Decline
    - Optional PIN code protection with per-IP rate limiting (`401` / `429`)
    - Built-in reverse transfer (Share via Link / WebSend) for phones/PCs without any app installed
    - Full bidirectional outbound client to send files, folders, or text to any nearby LocalSend/万物协同 device
    """

    def __init__(
        self,
        workspace_root: Path,
        sandbox_root: Optional[Path] = None,
        *,
        alias: Optional[str] = None,
        port: Optional[int] = None,
        protocol: str = "https",
        multicast_group: str = MULTICAST_GROUP,
        multicast_port: int = MULTICAST_PORT,
        enable_multicast: bool = True,
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.state_dir = (self.workspace_root / ".harness").resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.state_dir / "lan_drop_config.json"
        self.history_path = self.state_dir / "lan_drop_history.json"

        resolved_sb = sandbox_root or Path(os.getenv("AG_PHONE_SANDBOX_ROOT") or (Path.home() / "Antigravity-Phone-Sandbox"))
        self.sandbox_root = resolved_sb.expanduser().resolve()
        self.receive_root = (self.sandbox_root / "局域网快传").resolve()
        self.receive_root.mkdir(parents=True, exist_ok=True)

        self.identity: LanDropIdentity = load_or_create_identity(self.state_dir)
        persisted = self._load_config()

        default_alias = f"万物协同 · {get_machine_name()}"
        self.alias: str = (alias or os.getenv("AG_PHONE_LANDROP_ALIAS") or str(persisted.get("alias") or default_alias)).strip()[:48]
        env_port = (os.getenv("AG_PHONE_LANDROP_PORT") or "").strip()
        self.configured_port: int = int(port if port is not None else (env_port or persisted.get("port") or DEFAULT_TCP_PORT))
        self.bound_port: int = self.configured_port
        self.protocol: str = str(persisted.get("protocol") or protocol or "https").strip().lower()
        if self.protocol not in {"http", "https"}:
            self.protocol = "https"
        self.quick_save: bool = bool(persisted.get("quick_save", True))
        self.pin: str = str(persisted.get("pin") or "").strip()[:16]
        self.multicast_group = multicast_group
        self.multicast_port = int(multicast_port)
        self.enable_multicast = bool(enable_multicast)
        self.device_model: str = self._detect_device_model()
        self.device_type: str = "desktop"

        # Live runtime state
        self.peers: Dict[str, LanDropPeer] = {}
        self._pin_failures: Dict[str, Tuple[int, float]] = {}
        self._active_upload_session: Optional[Dict[str, Any]] = None
        self._pending_decisions: Dict[str, Tuple[asyncio.Event, Dict[str, Any]]] = {}
        self._share_session: Optional[Dict[str, Any]] = None
        self._history: List[LanDropHistoryEntry] = self._load_history()

        self._udp_transport: Optional[asyncio.DatagramTransport] = None
        self._server: Optional[uvicorn.Server] = None
        self._server_task: Optional[asyncio.Task[Any]] = None
        self._running: bool = False
        self._started_at: float = 0.0
        self._last_error: str = ""
        self._save_config()

    @staticmethod
    def _detect_device_model() -> str:
        sys_name = platform.system()
        if sys_name == "Darwin":
            return "macOS"
        if sys_name == "Windows":
            return "Windows"
        if sys_name == "Linux":
            return "Linux"
        return sys_name or "Desktop"

    def _load_config(self) -> Dict[str, Any]:
        if not self.cfg_path.exists():
            return {}
        try:
            data = json.loads(self.cfg_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_config(self) -> None:
        payload = {
            "alias": self.alias,
            "port": self.configured_port,
            "protocol": self.protocol,
            "quick_save": self.quick_save,
            "pin": self.pin,
            "fingerprint": self.identity.fingerprint,
            "receive_root": str(self.receive_root),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        tmp = self.cfg_path.with_suffix(f".tmp.{secrets.token_hex(3)}")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.cfg_path)

    def _load_history(self) -> List[LanDropHistoryEntry]:
        if not self.history_path.exists():
            return []
        try:
            raw = json.loads(self.history_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            valid_fields = set(LanDropHistoryEntry.__dataclass_fields__.keys())
            return [LanDropHistoryEntry(**{k: v for k, v in row.items() if k in valid_fields}) for row in raw if isinstance(row, dict)][-100:]
        except Exception:
            return []

    def _save_history(self) -> None:
        tmp = self.history_path.with_suffix(f".tmp.{secrets.token_hex(3)}")
        tmp.write_text(json.dumps([e.to_dict() for e in self._history[-100:]], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.history_path)

    def _record_history(self, entry: LanDropHistoryEntry) -> None:
        self._history.append(entry)
        self._history = self._history[-100:]
        try:
            self._save_history()
        except Exception:
            pass

    def self_info_dto(self, *, include_port_protocol: bool = True, announce: Optional[bool] = None) -> Dict[str, Any]:
        dto: Dict[str, Any] = {
            "alias": self.alias,
            "version": PROTOCOL_VERSION,
            "deviceModel": self.device_model,
            "deviceType": self.device_type,
            "fingerprint": self.identity.fingerprint,
            "download": bool(self._share_session and self._share_session.get("files")),
        }
        if include_port_protocol:
            dto["port"] = self.bound_port
            dto["protocol"] = self.protocol
        if announce is not None:
            dto["announce"] = announce
        return dto

    def update_settings(
        self,
        *,
        alias: Optional[str] = None,
        quick_save: Optional[bool] = None,
        pin: Optional[str] = None,
    ) -> Dict[str, Any]:
        if alias is not None and alias.strip():
            self.alias = alias.strip()[:48]
        if quick_save is not None:
            self.quick_save = bool(quick_save)
        if pin is not None:
            self.pin = pin.strip()[:16]
        self._save_config()
        if self._running:
            self.announce_multicast(announce=True)
        return self.status()

    # ------------------------------------------------------------------
    # Peer Registry & UDP Multicast + Subnet Discovery
    # ------------------------------------------------------------------
    def _upsert_peer(
        self,
        *,
        ip: str,
        info: Dict[str, Any],
        source: str,
        default_port: int = DEFAULT_TCP_PORT,
        default_protocol: str = "https",
    ) -> Optional[LanDropPeer]:
        fp = str(info.get("fingerprint") or "").strip()
        if fp and fp.upper() == self.identity.fingerprint.upper():
            return None
        peer_port = int(info.get("port") or default_port)
        peer_proto = str(info.get("protocol") or default_protocol).strip().lower()
        if peer_proto not in {"http", "https"}:
            peer_proto = default_protocol
        key = fp.upper() if fp else f"{ip}:{peer_port}"
        peer = LanDropPeer(
            fingerprint=fp or key,
            alias=str(info.get("alias") or ip).strip()[:64],
            ip=ip,
            port=peer_port,
            protocol=peer_proto,
            version=str(info.get("version") or PROTOCOL_VERSION),
            device_model=str(info.get("deviceModel") or ""),
            device_type=_normalize_device_type(info.get("deviceType")),
            download=bool(info.get("download", False)),
            last_seen_ts=time.time(),
            source=source,
        )
        self.peers[key] = peer
        return peer

    def list_peers(self, max_age_seconds: float = 900.0) -> List[Dict[str, Any]]:
        now = time.time()
        alive: List[LanDropPeer] = []
        stale_keys: List[str] = []
        for k, p in self.peers.items():
            if (now - p.last_seen_ts) > max_age_seconds and p.source != "manual":
                stale_keys.append(k)
            else:
                alive.append(p)
        for k in stale_keys:
            self.peers.pop(k, None)
        alive.sort(key=lambda x: x.last_seen_ts, reverse=True)
        return [p.to_dict() for p in alive]

    def _make_httpx_client(self, timeout: float = 10.0) -> httpx.AsyncClient:
        ssl_ctx = build_client_ssl_context(self.identity)
        return httpx.AsyncClient(verify=ssl_ctx, timeout=timeout, trust_env=False)

    def _on_udp_datagram(self, data: bytes, addr: Tuple[str, int]) -> None:
        try:
            payload = json.loads(data.decode("utf-8"))
        except Exception:
            return
        if not isinstance(payload, dict):
            return
        sender_ip = addr[0]
        peer = self._upsert_peer(ip=sender_ip, info=payload, source="multicast")
        if peer is None:
            return
        if bool(payload.get("announce", False)):
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._reply_to_announcement(peer))
            except RuntimeError:
                pass

    async def _reply_to_announcement(self, peer: LanDropPeer) -> None:
        """Respond to a multicast announcement via HTTP POST /api/localsend/v2/register (fallback UDP)."""
        url = f"{peer.base_url()}/api/localsend/v2/register"
        try:
            async with self._make_httpx_client(timeout=2.5) as client:
                resp = await client.post(url, json=self.self_info_dto(include_port_protocol=True))
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        self._upsert_peer(
                            ip=peer.ip,
                            info={**data, "port": peer.port, "protocol": peer.protocol},
                            source="register",
                        )
                    return
        except Exception:
            pass
        # Fallback: UDP multicast reply with announce=False
        self.announce_multicast(announce=False)

    def announce_multicast(self, *, announce: bool = True) -> bool:
        """Broadcast a LocalSend v2 UDP multicast presence packet on 224.0.0.167:53317."""
        if not self.enable_multicast:
            return False
        payload = json.dumps(self.self_info_dto(include_port_protocol=True, announce=announce), ensure_ascii=False).encode("utf-8")
        try:
            if self._udp_transport is not None and not self._udp_transport.is_closing():
                self._udp_transport.sendto(payload, (self.multicast_group, self.multicast_port))
                return True
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
                lan_ip = get_lan_ip()
                if lan_ip and lan_ip != "127.0.0.1":
                    try:
                        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lan_ip))
                    except OSError:
                        pass
                sock.sendto(payload, (self.multicast_group, self.multicast_port))
                return True
            finally:
                sock.close()
        except Exception:
            return False

    async def probe_peer(
        self,
        ip: str,
        port: int = DEFAULT_TCP_PORT,
        protocol: Optional[str] = None,
        timeout: float = 1.5,
        source: str = "manual",
    ) -> Optional[LanDropPeer]:
        """Directly discover a peer via HTTP/HTTPS POST /api/localsend/v2/register."""
        clean_ip = (ip or "").strip()
        if not clean_ip:
            return None
        protos = [protocol] if protocol in {"http", "https"} else ["https", "http"]
        reg_body = self.self_info_dto(include_port_protocol=True)
        async with self._make_httpx_client(timeout=timeout) as client:
            for proto in protos:
                url = f"{proto}://{clean_ip}:{port}/api/localsend/v2/register"
                try:
                    resp = await client.post(url, json=reg_body)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, dict) and data.get("alias"):
                            return self._upsert_peer(
                                ip=clean_ip,
                                info={**data, "port": port, "protocol": proto},
                                source=source,
                            )
                except Exception:
                    continue
        return None

    async def scan_network(self, *, subnet_scan: bool = False, port: int = DEFAULT_TCP_PORT) -> List[Dict[str, Any]]:
        """Trigger instant multicast discovery bursts plus optional /24 HTTP legacy subnet scan."""
        self.announce_multicast(announce=True)
        await asyncio.sleep(0.18)
        self.announce_multicast(announce=True)

        if subnet_scan:
            lan_ip = get_lan_ip()
            try:
                net = ipaddress.IPv4Network(f"{lan_ip}/24", strict=False)
                sem = asyncio.Semaphore(48)

                async def _probe_host(host_ip: str) -> None:
                    if host_ip == lan_ip:
                        return
                    async with sem:
                        await self.probe_peer(host_ip, port=port, timeout=0.45, source="scan")

                await asyncio.gather(*[_probe_host(str(h)) for h in net.hosts()], return_exceptions=True)
            except Exception:
                pass
        else:
            await asyncio.sleep(0.35)
        return self.list_peers()

    # ------------------------------------------------------------------
    # PIN Validation & Pending Manual-Accept Control
    # ------------------------------------------------------------------
    def _verify_pin(self, client_ip: str, provided_pin: Optional[str]) -> None:
        if not self.pin:
            return
        now = time.time()
        fails, last_ts = self._pin_failures.get(client_ip, (0, 0.0))
        if fails >= 3 and (now - last_ts) < 60.0:
            raise HTTPException(status_code=429, detail="PIN 错误次数过多，请 1 分钟后再试")
        if (now - last_ts) >= 60.0:
            fails = 0
        if not provided_pin or not secrets.compare_digest(provided_pin.strip(), self.pin):
            self._pin_failures[client_ip] = (fails + 1, now)
            raise HTTPException(status_code=401, detail="PIN required / Invalid PIN")
        self._pin_failures.pop(client_ip, None)

    def list_pending_incoming(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for sid, (_ev, meta) in list(self._pending_decisions.items()):
            if meta.get("decision") is None:
                out.append(
                    {
                        "session_id": sid,
                        "sender_alias": meta.get("sender_alias", ""),
                        "sender_ip": meta.get("sender_ip", ""),
                        "files": meta.get("files_summary", []),
                        "created_at": meta.get("created_at", ""),
                    }
                )
        return out

    def decide_incoming_session(self, session_id: str, *, accept: bool) -> Dict[str, Any]:
        entry = self._pending_decisions.get(session_id)
        if entry is None:
            raise KeyError(f"未找到待确认的传输请求：{session_id}")
        ev, meta = entry
        meta["decision"] = "accept" if accept else "decline"
        ev.set()
        return {"ok": True, "session_id": session_id, "accepted": bool(accept)}

    # ------------------------------------------------------------------
    # Reverse File Transfer (Share via Link / WebSend)
    # ------------------------------------------------------------------
    def start_share_session(
        self,
        *,
        file_paths: Optional[List[str]] = None,
        text: str = "",
        pin: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Publish local files or text over the LocalSend v2 Download API & browser WebSend page."""
        files_map: Dict[str, Dict[str, Any]] = {}
        clean_text = (text or "").strip()
        if clean_text:
            raw_b = clean_text.encode("utf-8")
            fid = f"txt_{secrets.token_hex(4)}"
            files_map[fid] = {
                "dto": {
                    "id": fid,
                    "fileName": "message.txt",
                    "size": len(raw_b),
                    "fileType": "text/plain",
                    "sha256": hashlib.sha256(raw_b).hexdigest(),
                    "preview": clean_text[:4000],
                },
                "bytes": raw_b,
                "path": None,
            }

        for raw_p in file_paths or []:
            p = Path(raw_p).expanduser().resolve()
            if not p.exists():
                raise LanDropError(f"待分享文件不存在：{p}")
            if p.is_dir():
                for child in sorted(p.rglob("*")):
                    if not child.is_file() or child.name.startswith("."):
                        continue
                    rel = f"{p.name}/{child.relative_to(p).as_posix()}"
                    fid = f"f_{secrets.token_hex(4)}"
                    files_map[fid] = {
                        "dto": {
                            "id": fid,
                            "fileName": rel,
                            "size": child.stat().st_size,
                            "fileType": _guess_mime(child),
                            "sha256": None,
                            "preview": None,
                        },
                        "bytes": None,
                        "path": str(child),
                    }
            else:
                fid = f"f_{secrets.token_hex(4)}"
                files_map[fid] = {
                    "dto": {
                        "id": fid,
                        "fileName": p.name,
                        "size": p.stat().st_size,
                        "fileType": _guess_mime(p),
                        "sha256": None,
                        "preview": None,
                    },
                    "bytes": None,
                    "path": str(p),
                }

        if not files_map:
            raise LanDropError("请至少提供一个待分享的本地文件或文本。")

        sid = f"dl_{secrets.token_hex(6)}"
        self._share_session = {
            "session_id": sid,
            "pin": (pin.strip() if pin is not None else self.pin),
            "files": files_map,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "downloads": 0,
        }
        if self._running:
            self.announce_multicast(announce=True)
        return self.get_share_status()

    def stop_share_session(self) -> Dict[str, Any]:
        self._share_session = None
        if self._running:
            self.announce_multicast(announce=True)
        return self.get_share_status()

    def get_share_status(self) -> Dict[str, Any]:
        if not self._share_session:
            return {"active": False, "session_id": "", "files": [], "url": "", "downloads": 0}
        lan_ip = get_lan_ip()
        url = f"{self.protocol}://{lan_ip}:{self.bound_port}/"
        return {
            "active": True,
            "session_id": self._share_session["session_id"],
            "url": url,
            "pin_required": bool(self._share_session.get("pin")),
            "downloads": int(self._share_session.get("downloads") or 0),
            "created_at": self._share_session.get("created_at", ""),
            "files": [v["dto"] for v in self._share_session["files"].values()],
        }

    # ------------------------------------------------------------------
    # Outbound Client: Send Files, Folders, or Text to Nearby Peer
    # ------------------------------------------------------------------
    def _resolve_peer(self, target: str) -> LanDropPeer:
        q = (target or "").strip()
        if not q:
            peers = list(self.peers.values())
            if len(peers) == 1:
                return peers[0]
            raise LanDropError("请指定目标设备名称、指纹或 IP 地址（例如 `192.168.1.20` 或设备名）。")

        # Direct IP or IP:port
        m_ip = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){3})(?::(\d{2,5}))?", q)
        if m_ip:
            ip = m_ip.group(1)
            port = int(m_ip.group(2) or DEFAULT_TCP_PORT)
            for p in self.peers.values():
                if p.ip == ip and p.port == port:
                    return p
            return LanDropPeer(fingerprint=f"{ip}:{port}", alias=ip, ip=ip, port=port, protocol="https", source="manual")

        q_low = q.lower()
        for p in self.peers.values():
            if p.fingerprint.lower() == q_low or p.alias.lower() == q_low or p.ip == q:
                return p
        for p in self.peers.values():
            if q_low in p.alias.lower() or q_low in p.device_model.lower():
                return p
        raise LanDropError(f"未在局域网附近设备中找到「{q}」，请先刷新扫描或直接填写对方 IP。")

    async def send_to_peer(
        self,
        *,
        target: str,
        file_paths: Optional[List[str]] = None,
        text: str = "",
        pin: str = "",
        protocol_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Send files, folders, or plain text to a LocalSend v2.2 / 万物协同 peer on the LAN."""
        peer = self._resolve_peer(target)
        if protocol_override in {"http", "https"}:
            peer = LanDropPeer(**{**asdict(peer), "protocol": protocol_override})
        elif peer.source == "manual" and peer.fingerprint == f"{peer.ip}:{peer.port}":
            probed = await self.probe_peer(peer.ip, port=peer.port, timeout=2.0, source="manual")
            if probed is not None:
                peer = probed

        # Prepare file manifest (supports files, nested folders, and text messages)
        items: List[Dict[str, Any]] = []
        clean_text = (text or "").strip()
        if clean_text and not file_paths:
            raw_b = clean_text.encode("utf-8")
            fid = f"msg_{secrets.token_hex(4)}"
            items.append(
                {
                    "id": fid,
                    "dto": {
                        "id": fid,
                        "fileName": "message.txt",
                        "size": len(raw_b),
                        "fileType": "text/plain",
                        "sha256": hashlib.sha256(raw_b).hexdigest(),
                        "preview": clean_text,
                    },
                    "bytes": raw_b,
                    "path": None,
                    "is_text": True,
                }
            )
        else:
            if clean_text:
                raw_b = clean_text.encode("utf-8")
                fid = f"msg_{secrets.token_hex(4)}"
                items.append(
                    {
                        "id": fid,
                        "dto": {
                            "id": fid,
                            "fileName": "message.txt",
                            "size": len(raw_b),
                            "fileType": "text/plain",
                            "sha256": hashlib.sha256(raw_b).hexdigest(),
                            "preview": clean_text[:2000],
                        },
                        "bytes": raw_b,
                        "path": None,
                        "is_text": True,
                    }
                )
            for raw_p in file_paths or []:
                p = Path(raw_p).expanduser().resolve()
                if not p.exists():
                    raise LanDropError(f"要发送的文件不存在：{p}")
                if p.is_dir():
                    for child in sorted(p.rglob("*")):
                        if not child.is_file() or child.name.startswith("."):
                            continue
                        rel = f"{p.name}/{child.relative_to(p).as_posix()}"
                        fid = f"f_{secrets.token_hex(4)}"
                        st = child.stat()
                        items.append(
                            {
                                "id": fid,
                                "dto": {
                                    "id": fid,
                                    "fileName": rel,
                                    "size": st.st_size,
                                    "fileType": _guess_mime(child),
                                    "sha256": _file_sha256(child),
                                    "preview": None,
                                },
                                "bytes": None,
                                "path": child,
                                "is_text": False,
                            }
                        )
                else:
                    fid = f"f_{secrets.token_hex(4)}"
                    st = p.stat()
                    items.append(
                        {
                            "id": fid,
                            "dto": {
                                "id": fid,
                                "fileName": p.name,
                                "size": st.st_size,
                                "fileType": _guess_mime(p),
                                "sha256": _file_sha256(p),
                                "preview": None,
                            },
                            "bytes": None,
                            "path": p,
                            "is_text": False,
                        }
                    )

        if not items:
            raise LanDropError("请提供至少一个本地文件、文件夹或文本内容。")

        files_payload = {it["id"]: it["dto"] for it in items}
        prep_body = {
            "info": self.self_info_dto(include_port_protocol=True),
            "files": files_payload,
        }
        q_pin = f"?pin={urllib.parse.quote(pin.strip())}" if pin.strip() else ""
        prep_url = f"{peer.base_url()}/api/localsend/v2/prepare-upload{q_pin}"

        async with self._make_httpx_client(timeout=120.0) as client:
            try:
                prep_resp = await client.post(prep_url, json=prep_body)
            except Exception as exc:
                raise LanDropError(f"无法连接到目标设备 {peer.alias} ({peer.base_url()})：{exc}") from exc

            if prep_resp.status_code == 204:
                # Receiver accepted text/preview immediately with no upload required!
                for it in items:
                    self._record_history(
                        LanDropHistoryEntry(
                            entry_id=f"hist_{secrets.token_hex(5)}",
                            direction="send",
                            peer_alias=peer.alias,
                            peer_ip=peer.ip,
                            file_name=it["dto"]["fileName"],
                            size_bytes=int(it["dto"]["size"]),
                            file_type=it["dto"]["fileType"],
                            local_path=str(it["path"] or ""),
                            sha256=str(it["dto"].get("sha256") or ""),
                            is_text=bool(it["is_text"]),
                            text_preview=str(it["dto"].get("preview") or "")[:300],
                        )
                    )
                return {
                    "ok": True,
                    "peer": peer.to_dict(),
                    "status": "delivered_instant",
                    "sent_count": len(items),
                    "total_bytes": sum(int(it["dto"]["size"]) for it in items),
                    "files": [it["dto"]["fileName"] for it in items],
                }

            if prep_resp.status_code == 401:
                raise LanDropError("目标设备开启了 PIN 码保护，请提供正确的 PIN 码。")
            if prep_resp.status_code == 403:
                raise LanDropError(f"目标设备 {peer.alias} 拒绝了本次接收请求。")
            if prep_resp.status_code == 409:
                raise LanDropError(f"目标设备 {peer.alias} 正在进行另一项传输，请稍后重试。")
            if prep_resp.status_code == 429:
                raise LanDropError("PIN 码尝试次数过多，请稍后再试。")
            if prep_resp.status_code >= 400:
                raise LanDropError(f"目标设备返回异常 HTTP {prep_resp.status_code}：{prep_resp.text[:200]}")

            prep_data = prep_resp.json()
            session_id = str(prep_data.get("sessionId") or "")
            accepted_tokens = prep_data.get("files") or {}
            if not session_id or not isinstance(accepted_tokens, dict):
                raise LanDropError("目标设备返回的 prepare-upload 响应缺少 sessionId 或文件令牌。")

            sem = asyncio.Semaphore(3)
            sent_files: List[Dict[str, Any]] = []
            errors: List[str] = []

            async def _upload_one(it: Dict[str, Any]) -> None:
                fid = it["id"]
                tok = accepted_tokens.get(fid)
                if not tok:
                    return
                up_url = (
                    f"{peer.base_url()}/api/localsend/v2/upload?"
                    f"sessionId={urllib.parse.quote(session_id)}&fileId={urllib.parse.quote(fid)}&token={urllib.parse.quote(str(tok))}"
                )
                async with sem:
                    if it["bytes"] is not None:
                        content: Any = it["bytes"]
                    else:
                        file_path: Path = it["path"]

                        async def _file_iter(fp: Path = file_path):
                            with open(fp, "rb") as fh:
                                while True:
                                    chunk = fh.read(256 * 1024)
                                    if not chunk:
                                        break
                                    yield chunk

                        content = _file_iter()
                    r_up = await client.post(
                        up_url,
                        content=content,
                        headers={"Content-Type": "application/octet-stream"},
                        timeout=300.0,
                    )
                    if r_up.status_code >= 400:
                        errors.append(f"{it['dto']['fileName']}: HTTP {r_up.status_code} {r_up.text[:120]}")
                    else:
                        sent_files.append(
                            {
                                "file_name": it["dto"]["fileName"],
                                "size_bytes": int(it["dto"]["size"]),
                                "sha256": str(it["dto"].get("sha256") or ""),
                            }
                        )
                        self._record_history(
                            LanDropHistoryEntry(
                                entry_id=f"hist_{secrets.token_hex(5)}",
                                direction="send",
                                peer_alias=peer.alias,
                                peer_ip=peer.ip,
                                file_name=it["dto"]["fileName"],
                                size_bytes=int(it["dto"]["size"]),
                                file_type=it["dto"]["fileType"],
                                local_path=str(it["path"] or ""),
                                sha256=str(it["dto"].get("sha256") or ""),
                                is_text=bool(it["is_text"]),
                                text_preview=str(it["dto"].get("preview") or "")[:300],
                            )
                        )

            await asyncio.gather(*[_upload_one(it) for it in items])
            if errors:
                raise LanDropError("部分文件发送失败：" + "；".join(errors[:3]))

            return {
                "ok": True,
                "peer": peer.to_dict(),
                "session_id": session_id,
                "status": "completed",
                "sent_count": len(sent_files),
                "total_bytes": sum(f["size_bytes"] for f in sent_files),
                "files": [f["file_name"] for f in sent_files],
            }

    # ------------------------------------------------------------------
    # Embedded LocalSend v2.2 Protocol FastAPI Application
    # ------------------------------------------------------------------
    def create_protocol_app(self) -> FastAPI:
        app = FastAPI(title="万物协同 · 局域网快传 (LocalSend v2.2 Protocol)", version=PROTOCOL_VERSION)

        @app.get("/api/localsend/v2/info")
        async def api_info() -> Dict[str, Any]:
            return self.self_info_dto(include_port_protocol=False)

        @app.post("/api/localsend/v2/register")
        async def api_register(request: Request) -> Dict[str, Any]:
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Invalid JSON") from exc
            if isinstance(body, dict):
                client_ip = request.client.host if request.client else "127.0.0.1"
                self._upsert_peer(ip=client_ip, info=body, source="register")
            return self.self_info_dto(include_port_protocol=False)

        @app.post("/api/localsend/v2/prepare-upload")
        async def api_prepare_upload(
            request: Request,
            pin: Optional[str] = Query(default=None),
        ) -> Response:
            client_ip = request.client.host if request.client else "127.0.0.1"
            self._verify_pin(client_ip, pin)

            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="Invalid body")

            info = body.get("info") if isinstance(body.get("info"), dict) else {}
            files_in = body.get("files") if isinstance(body.get("files"), dict) else {}
            if not files_in:
                raise HTTPException(status_code=400, detail="No files provided")

            sender_alias = str(info.get("alias") or client_ip).strip()[:48]
            if info.get("alias"):
                self._upsert_peer(ip=client_ip, info=info, source="register")

            # Clean stale active session older than 10 minutes
            if self._active_upload_session is not None:
                if (time.time() - float(self._active_upload_session.get("updated_ts") or 0.0)) > 600.0:
                    self._active_upload_session = None

            if self._active_upload_session is not None:
                raise HTTPException(status_code=409, detail="Blocked by another session")

            # Normalize file metadata
            normalized_files: Dict[str, Dict[str, Any]] = {}
            all_text_previews = True
            for fid, fobj in files_in.items():
                if not isinstance(fobj, dict):
                    continue
                fname = unicodedata.normalize("NFC", str(fobj.get("fileName") or f"file_{fid}"))
                ftype = str(fobj.get("fileType") or "application/octet-stream")
                fsize = int(fobj.get("size") or 0)
                preview = fobj.get("preview")
                normalized_files[str(fid)] = {
                    "id": str(fid),
                    "fileName": fname,
                    "size": fsize,
                    "fileType": ftype,
                    "sha256": str(fobj.get("sha256") or "").strip().lower(),
                    "preview": str(preview) if preview is not None else None,
                }
                is_pure_text = (
                    preview is not None
                    and ftype.lower() in {"text/plain", "text"}
                    and fsize <= len(str(preview).encode("utf-8")) + 128
                )
                if not is_pure_text:
                    all_text_previews = False

            if not normalized_files:
                raise HTTPException(status_code=400, detail="No valid files provided")

            session_id = f"ls_{secrets.token_hex(8)}"
            ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
            dest_dir = (self.receive_root / f"{ts_tag}_{_sanitize_dir_label(sender_alias)}").resolve()

            # Manual approval gate when Quick Save is disabled
            if not self.quick_save:
                ev = asyncio.Event()
                meta = {
                    "session_id": session_id,
                    "sender_alias": sender_alias,
                    "sender_ip": client_ip,
                    "files_summary": [
                        {"id": f["id"], "fileName": f["fileName"], "size": f["size"], "fileType": f["fileType"]}
                        for f in normalized_files.values()
                    ],
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "decision": None,
                }
                self._pending_decisions[session_id] = (ev, meta)
                try:
                    await asyncio.wait_for(ev.wait(), timeout=120.0)
                except asyncio.TimeoutError:
                    self._pending_decisions.pop(session_id, None)
                    raise HTTPException(status_code=403, detail="Timed out waiting for acceptance")
                decision = meta.get("decision")
                self._pending_decisions.pop(session_id, None)
                if decision != "accept":
                    raise HTTPException(status_code=403, detail="Rejected by receiver")

            # Instant text/clipboard message (204 No Content per LocalSend protocol)
            if all_text_previews:
                dest_dir.mkdir(parents=True, exist_ok=True)
                for f in normalized_files.values():
                    txt = str(f.get("preview") or "")
                    rel = _safe_rel_path(f["fileName"])
                    out_p = (dest_dir / rel).resolve()
                    if not str(out_p).startswith(str(dest_dir) + os.sep):
                        out_p = dest_dir / "message.txt"
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    raw_b = txt.encode("utf-8")
                    out_p.write_bytes(raw_b)
                    self._record_history(
                        LanDropHistoryEntry(
                            entry_id=f"hist_{secrets.token_hex(5)}",
                            direction="receive",
                            peer_alias=sender_alias,
                            peer_ip=client_ip,
                            file_name=rel.as_posix(),
                            size_bytes=len(raw_b),
                            file_type="text/plain",
                            local_path=str(out_p),
                            sha256=hashlib.sha256(raw_b).hexdigest(),
                            is_text=True,
                            text_preview=txt[:500],
                        )
                    )
                return Response(status_code=204)

            # Standard binary upload session
            dest_dir.mkdir(parents=True, exist_ok=True)
            file_tokens: Dict[str, str] = {}
            session_files: Dict[str, Dict[str, Any]] = {}
            for fid, f in normalized_files.items():
                tok = secrets.token_urlsafe(16)
                file_tokens[fid] = tok
                session_files[fid] = {
                    **f,
                    "token": tok,
                    "status": "pending",
                    "bytes_received": 0,
                    "saved_path": "",
                }

            self._active_upload_session = {
                "session_id": session_id,
                "sender_ip": client_ip,
                "sender_alias": sender_alias,
                "dest_dir": str(dest_dir),
                "files": session_files,
                "created_ts": time.time(),
                "updated_ts": time.time(),
            }
            return JSONResponse({"sessionId": session_id, "files": file_tokens}, status_code=200)

        @app.post("/api/localsend/v2/upload")
        async def api_upload(
            request: Request,
            sessionId: str = Query(default=""),
            fileId: str = Query(default=""),
            token: str = Query(default=""),
            fileToken: str = Query(default=""),
        ) -> Response:
            effective_tok = (fileToken or token).strip()
            if not sessionId or not fileId or not effective_tok:
                raise HTTPException(status_code=400, detail="Missing parameters")

            sess = self._active_upload_session
            if sess is None or sess.get("session_id") != sessionId:
                raise HTTPException(status_code=403, detail="Invalid or expired session")

            client_ip = request.client.host if request.client else "127.0.0.1"
            if sess.get("sender_ip") and sess["sender_ip"] != client_ip:
                raise HTTPException(status_code=403, detail="Sender IP mismatch")

            finfo = (sess.get("files") or {}).get(fileId)
            if not finfo or not secrets.compare_digest(str(finfo.get("token") or ""), effective_tok):
                raise HTTPException(status_code=403, detail="Invalid file token")

            dest_dir = Path(sess["dest_dir"]).resolve()
            rel = _safe_rel_path(finfo["fileName"])
            out_path = (dest_dir / rel).resolve()
            if not str(out_path).startswith(str(dest_dir) + os.sep):
                raise HTTPException(status_code=400, detail="Invalid destination path")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            # Avoid overwriting existing file inside same session
            if out_path.exists():
                idx = 1
                while out_path.exists():
                    out_path = out_path.with_name(f"{out_path.stem}_{idx}{out_path.suffix}")
                    idx += 1

            finfo["status"] = "receiving"
            sess["updated_ts"] = time.time()
            hasher = hashlib.sha256()
            received_bytes = 0
            try:
                with open(out_path, "wb") as fh:
                    async for chunk in request.stream():
                        if not chunk:
                            continue
                        fh.write(chunk)
                        hasher.update(chunk)
                        received_bytes += len(chunk)
                        finfo["bytes_received"] = received_bytes
                        sess["updated_ts"] = time.time()
            except Exception as exc:
                try:
                    out_path.unlink(missing_ok=True)
                except OSError:
                    pass
                finfo["status"] = "failed"
                raise HTTPException(status_code=500, detail=f"Receive stream error: {exc}") from exc

            actual_sha = hasher.hexdigest()
            expected_sha = str(finfo.get("sha256") or "").strip().lower()
            if expected_sha and actual_sha != expected_sha:
                try:
                    out_path.unlink(missing_ok=True)
                except OSError:
                    pass
                finfo["status"] = "checksum_mismatch"
                raise HTTPException(status_code=422, detail="Checksum mismatch (sha256)")

            finfo["status"] = "finished"
            finfo["saved_path"] = str(out_path)
            is_text = finfo["fileType"].lower() in {"text/plain", "text"} and received_bytes <= 16384
            preview = ""
            if is_text:
                try:
                    preview = out_path.read_text(encoding="utf-8", errors="replace")[:500]
                except Exception:
                    preview = ""
            self._record_history(
                LanDropHistoryEntry(
                    entry_id=f"hist_{secrets.token_hex(5)}",
                    direction="receive",
                    peer_alias=str(sess.get("sender_alias") or client_ip),
                    peer_ip=client_ip,
                    file_name=rel.as_posix(),
                    size_bytes=received_bytes,
                    file_type=finfo["fileType"],
                    local_path=str(out_path),
                    sha256=actual_sha,
                    is_text=is_text,
                    text_preview=preview,
                )
            )

            # Release single-session slot once every accepted file has finished
            if all(f.get("status") == "finished" for f in (sess.get("files") or {}).values()):
                self._active_upload_session = None

            return Response(status_code=200)

        @app.post("/api/localsend/v2/cancel")
        async def api_cancel(sessionId: str = Query(default="")) -> Response:
            if sessionId and self._active_upload_session and self._active_upload_session.get("session_id") == sessionId:
                self._active_upload_session = None
            if sessionId in self._pending_decisions:
                ev, meta = self._pending_decisions[sessionId]
                meta["decision"] = "decline"
                ev.set()
            return Response(status_code=200)

        @app.post("/api/localsend/v2/prepare-download")
        async def api_prepare_download(
            request: Request,
            sessionId: Optional[str] = Query(default=None),
            pin: Optional[str] = Query(default=None),
        ) -> Dict[str, Any]:
            if not self._share_session:
                raise HTTPException(status_code=403, detail="No active share session")
            share_pin = str(self._share_session.get("pin") or "")
            if share_pin:
                client_ip = request.client.host if request.client else "127.0.0.1"
                saved_pin = self.pin
                try:
                    self.pin = share_pin
                    self._verify_pin(client_ip, pin)
                finally:
                    self.pin = saved_pin
            return {
                "info": self.self_info_dto(include_port_protocol=False),
                "sessionId": self._share_session["session_id"],
                "files": {fid: v["dto"] for fid, v in self._share_session["files"].items()},
            }

        @app.get("/api/localsend/v2/download")
        async def api_download(
            sessionId: str = Query(default=""),
            fileId: str = Query(default=""),
        ) -> Response:
            if not self._share_session or self._share_session.get("session_id") != sessionId:
                raise HTTPException(status_code=403, detail="Invalid download session")
            item = (self._share_session.get("files") or {}).get(fileId)
            if not item:
                raise HTTPException(status_code=404, detail="File not found")
            self._share_session["downloads"] = int(self._share_session.get("downloads") or 0) + 1
            dto = item["dto"]
            fname = Path(dto["fileName"]).name or "download.bin"
            encoded = urllib.parse.quote(fname)
            if item["bytes"] is not None:
                return Response(
                    content=item["bytes"],
                    media_type=dto["fileType"],
                    headers={"Content-Disposition": f'attachment; filename="{encoded}"; filename*=UTF-8\'\'{encoded}'},
                )
            return FileResponse(
                path=str(item["path"]),
                media_type=dto["fileType"],
                filename=fname,
            )

        @app.get("/", response_class=HTMLResponse)
        async def web_drop_page() -> HTMLResponse:
            return HTMLResponse(self.render_websend_html())

        return app

    def render_websend_html(self) -> str:
        """Self-contained dark browser WebSend/WebReceive page (no app needed on phone/PC!)."""
        share = self.get_share_status()
        alias_esc = html.escape(self.alias)
        share_rows = ""
        if share["active"]:
            sid = urllib.parse.quote(share["session_id"])
            for f in share["files"]:
                fid = urllib.parse.quote(f["id"])
                fn = html.escape(f["fileName"])
                sz = int(f.get("size") or 0)
                sz_lbl = f"{sz / 1048576:.2f} MB" if sz >= 1048576 else f"{max(1, round(sz / 1024))} KB"
                share_rows += (
                    f'<div class="row"><div class="meta"><b>{fn}</b><span>{sz_lbl}</span></div>'
                    f'<a class="btn primary" data-dl="/api/localsend/v2/download?sessionId={sid}&fileId={fid}" href="/api/localsend/v2/download?sessionId={sid}&fileId={fid}">下载</a></div>'
                )
        share_block = (
            f'<section class="card"><h2>电脑正在分享的文件</h2>{share_rows}</section>'
            if share_rows
            else '<section class="card muted">当前暂无分享中的电脑文件，可直接从下方把照片、文件或文字传给电脑。</section>'
        )
        return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>局域网快传 · {alias_esc}</title>
<style>
  :root{{--bg:#111317;--s1:#181b21;--s2:#22262f;--ink:#eceef2;--ink2:#8e96a3;--line:#282d37;--ok:#4ac26b;}}
  *{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;font-size:15px}}
  main{{max-width:520px;margin:0 auto;padding:18px 16px 36px;display:flex;flex-direction:column;gap:14px}}
  .hdr{{display:flex;align-items:center;justify-content:space-between;gap:10px}}
  h1{{margin:0;font-size:18px}} h2{{margin:0 0 10px;font-size:14px;color:var(--ink2)}}
  .back{{font-size:13px;color:var(--ink2);text-decoration:none;padding:5px 10px;border:1px solid var(--line);border-radius:8px;background:var(--s1);white-space:nowrap}}
  .card{{background:var(--s1);border:1px solid var(--line);border-radius:12px;padding:14px;display:flex;flex-direction:column;gap:10px}}
  .row{{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid var(--line)}}
  .row:last-child{{border-bottom:none}} .meta{{display:flex;flex-direction:column;gap:2px;min-width:0}}
  .meta b{{font-size:13.5px;word-break:break-all}} .meta span,.muted{{font-size:12px;color:var(--ink2)}}
  input,textarea{{width:100%;background:#111317;color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:9px 10px;font-size:14px}}
  .btn{{display:inline-flex;align-items:center;justify-content:center;padding:8px 14px;border-radius:8px;border:1px solid var(--line);background:var(--s2);color:var(--ink);text-decoration:none;font-size:13.5px;cursor:pointer}}
  .btn.primary{{background:#eceef2;color:#111317;border-color:transparent;font-weight:600}}
</style>
</head>
<body>
<main>
  <div class="hdr">
    <h1>⚡ 局域网快传 · {alias_esc}</h1>
    <a id="back-mobile-link" class="back" href="/mobile" hidden>← 返回对话</a>
  </div>
  <div class="muted">免装 App，直接互传照片、文件或文字到这台电脑。</div>
  {share_block}
  <section class="card">
    <h2>发送到这台电脑</h2>
    <input id="f" type="file" multiple />
    <textarea id="t" rows="3" placeholder="或直接输入要发给电脑的文字/链接…"></textarea>
    <input id="pin" type="text" placeholder="口令（未设置留空）" />
    <button class="btn primary" onclick="sendDrop()">⚡ 发送到电脑</button>
    <div id="st" class="muted">选择文件或输入文字后点击发送。</div>
  </section>
</main>
<script>
const LD_BASE = location.pathname.replace(/\\/landrop\\/?$/, '').replace(/\\/$/, '');
function resolveVhToken(){{
  const qTok = new URLSearchParams(location.search).get('token') || '';
  if(qTok) return qTok;
  try{{
    const list = JSON.parse(localStorage.getItem('ag_machines_v1') || '[]');
    const active = localStorage.getItem('ag_active_machine_base') || '';
    const selfBase = (location.origin + LD_BASE).replace(/\\/$/, '');
    const hit = (Array.isArray(list) ? list : []).find((m) => m && m.token && (m.base === active || m.base === selfBase))
      || (Array.isArray(list) ? list : []).find((m) => m && m.token);
    return (hit && hit.token) ? String(hit.token) : '';
  }}catch{{ return ''; }}
}}
const VH_TOK = resolveVhToken();
const AUTH_HDR = VH_TOK ? {{'X-VH-Token': VH_TOK}} : {{}};
const backEl = document.getElementById('back-mobile-link');
if(backEl && VH_TOK){{
  backEl.hidden = false;
  backEl.setAttribute('href', LD_BASE + '/mobile?token=' + encodeURIComponent(VH_TOK));
}}
document.querySelectorAll('a[data-dl]').forEach((a) => {{
  const p = a.getAttribute('data-dl') || '';
  a.setAttribute('href', LD_BASE + p + (VH_TOK ? '&token=' + encodeURIComponent(VH_TOK) : ''));
}});
async function sendDrop(){{
  const files = document.getElementById('f').files;
  const txt = document.getElementById('t').value.trim();
  const pin = document.getElementById('pin').value.trim();
  const st = document.getElementById('st');
  if(!files.length && !txt){{ st.textContent='请选择文件或输入文本'; return; }}
  const q = pin ? '?pin=' + encodeURIComponent(pin) : '';
  const manifest = {{}};
  const map = {{}};
  if(txt && !files.length){{
    const b = new TextEncoder().encode(txt);
    manifest['m1'] = {{id:'m1',fileName:'message.txt',size:b.length,fileType:'text/plain',preview:txt}};
  }} else {{
    for(let i=0;i<files.length;i++){{
      const id = 'f'+i;
      manifest[id] = {{id,fileName:files[i].name,size:files[i].size,fileType:files[i].type||'application/octet-stream'}};
      map[id] = files[i];
    }}
  }}
  st.textContent = '正在连接电脑…';
  const prep = await fetch(LD_BASE + '/api/localsend/v2/prepare-upload'+q,{{
    method:'POST',headers:{{'Content-Type':'application/json',...AUTH_HDR}},
    body:JSON.stringify({{info:{{alias:'手机浏览器',version:'2.1',deviceModel:navigator.platform||'Browser',deviceType:'web',fingerprint:'web_'+Date.now(),port:0,protocol:'http'}},files:manifest}})
  }});
  if(prep.status===204){{ document.getElementById('t').value=''; st.textContent='✓ 文本已发送到电脑！'; return; }}
  if(!prep.ok){{
    st.textContent = prep.status === 401
      ? '配对凭证失效，请返回首页重新点击「快传」或重新扫描电脑端二维码。'
      : ('发送被拒绝：HTTP ' + prep.status);
    return;
  }}
  const pd = await prep.json();
  let done = 0;
  const ids = Object.keys(pd.files||{{}});
  for(const fid of ids){{
    st.textContent = '正在发送 ('+(done+1)+'/'+ids.length+')…';
    const tokKey = VH_TOK ? 'fileToken' : 'token';
    const up = await fetch(LD_BASE + '/api/localsend/v2/upload?sessionId='+encodeURIComponent(pd.sessionId)+'&fileId='+encodeURIComponent(fid)+'&'+tokKey+'='+encodeURIComponent(pd.files[fid]),{{
      method:'POST',headers:{{'Content-Type':'application/octet-stream',...AUTH_HDR}},body:map[fid]
    }});
    if(!up.ok){{ st.textContent='发送失败：HTTP '+up.status; return; }}
    done++;
  }}
  document.getElementById('f').value='';
  st.textContent='✓ 全部 '+done+' 个文件已发送到电脑！';
}}
</script>
</body>
</html>"""

    # ------------------------------------------------------------------
    # Lifecycle: Start / Stop UDP Multicast + Embedded LocalSend Server
    # ------------------------------------------------------------------
    def _bind_multicast_socket(self) -> Optional[socket.socket]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind(("", self.multicast_port))
        mreq = struct.pack("4s4s", socket.inet_aton(self.multicast_group), socket.inet_aton("0.0.0.0"))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        lan_ip = get_lan_ip()
        if lan_ip and lan_ip != "127.0.0.1":
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lan_ip))
            except OSError:
                pass
        sock.setblocking(False)
        return sock

    @staticmethod
    def _pick_free_tcp_port(preferred: int) -> int:
        if preferred == 0:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("0.0.0.0", 0))
            port = int(s.getsockname()[1])
            s.close()
            return port
        for cand in range(preferred, preferred + 10):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", cand))
                s.close()
                return cand
            except OSError:
                s.close()
                continue
        return preferred

    async def start(self) -> Dict[str, Any]:
        """Start both the LocalSend v2.2 TCP HTTPS/HTTP server and UDP multicast discovery."""
        if self._running:
            return self.status()

        self._last_error = ""
        self.bound_port = self._pick_free_tcp_port(self.configured_port)
        proto_app = self.create_protocol_app()

        uv_kwargs: Dict[str, Any] = {
            "app": proto_app,
            "host": "0.0.0.0",
            "port": self.bound_port,
            "log_level": "error",
            "access_log": False,
        }
        if self.protocol == "https":
            uv_kwargs["ssl_certfile"] = str(self.identity.cert_path)
            uv_kwargs["ssl_keyfile"] = str(self.identity.key_path)

        cfg = uvicorn.Config(**uv_kwargs)
        server = uvicorn.Server(cfg)
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._server = server
        self._server_task = asyncio.create_task(server.serve())

        # Wait briefly until uvicorn binds the listening socket
        for _ in range(40):
            if server.started or self._server_task.done():
                break
            await asyncio.sleep(0.05)

        if self._server_task.done() and not server.started:
            exc = self._server_task.exception()
            self._last_error = str(exc or "Failed to bind LAN Drop TCP server")
            self._running = False
            return self.status()

        # Start UDP multicast listener
        if self.enable_multicast:
            try:
                loop = asyncio.get_running_loop()
                sock = self._bind_multicast_socket()
                if sock is not None:
                    self._udp_transport, _ = await loop.create_datagram_endpoint(
                        lambda: _MulticastProtocol(self._on_udp_datagram),
                        sock=sock,
                    )
            except Exception as exc:
                self._last_error = f"UDP 多播监听受限（可改用子网扫描/手动 IP）：{exc}"

        self._running = True
        self._started_at = time.time()
        self.announce_multicast(announce=True)
        return self.status()

    async def stop(self) -> Dict[str, Any]:
        if self._udp_transport is not None:
            try:
                self._udp_transport.close()
            except Exception:
                pass
            self._udp_transport = None
        if self._server is not None:
            self._server.should_exit = True
        if self._server_task is not None:
            try:
                await asyncio.wait_for(self._server_task, timeout=3.0)
            except Exception:
                self._server_task.cancel()
            self._server_task = None
        self._server = None
        self._running = False
        return self.status()

    def status(self) -> Dict[str, Any]:
        lan_ip = get_lan_ip()
        return {
            "ok": True,
            "running": self._running,
            "alias": self.alias,
            "protocol": self.protocol,
            "version": PROTOCOL_VERSION,
            "lan_ip": lan_ip,
            "port": self.bound_port,
            "multicast": f"{self.multicast_group}:{self.multicast_port}",
            "fingerprint": self.identity.fingerprint,
            "fingerprint_short": self.identity.fingerprint[:12],
            "quick_save": self.quick_save,
            "pin_enabled": bool(self.pin),
            "receive_root": str(self.receive_root),
            "web_url": f"{self.protocol}://{lan_ip}:{self.bound_port}/",
            "peers": self.list_peers(),
            "pending_incoming": self.list_pending_incoming(),
            "share": self.get_share_status(),
            "history": [h.to_dict() for h in reversed(self._history[-30:])],
            "error": self._last_error,
        }
