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


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif", ".bmp", ".avif"}


def _is_within_dir(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _display_home_path(p: Path) -> str:
    try:
        rel = p.resolve().relative_to(Path.home().resolve())
        return "~/" + rel.as_posix()
    except ValueError:
        return str(p)


def _is_direct_hotspot_ip(ip: str) -> bool:
    clean = (ip or "").strip()
    return clean.startswith("172.20.10.") or clean.startswith("192.168.2.")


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
            next_ts_mark = 1024 * 1024
            try:
                with open(out_path, "wb", buffering=512 * 1024) as fh:
                    async for chunk in request.stream():
                        if not chunk:
                            continue
                        fh.write(chunk)
                        hasher.update(chunk)
                        received_bytes += len(chunk)
                        if received_bytes >= next_ts_mark:
                            finfo["bytes_received"] = received_bytes
                            sess["updated_ts"] = time.time()
                            next_ts_mark = received_bytes + 1024 * 1024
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

    # ------------------------------------------------------------------
    # High-Speed Single-RTT Upload + Bidirectional Mac -> Phone Browser
    # ------------------------------------------------------------------
    def _allocate_receive_path(
        self,
        file_name: str,
        *,
        sender_alias: str = "手机浏览器",
        batch_id: str = "",
    ) -> Path:
        label = _sanitize_dir_label(sender_alias or "手机浏览器")
        if batch_id:
            dir_name = _sanitize_dir_label(batch_id)[:48]
        else:
            dir_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{label}"
        dest_dir = (self.receive_root / dir_name).resolve()
        if not _is_within_dir(dest_dir, self.receive_root):
            dest_dir = (self.receive_root / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_drop").resolve()
        dest_dir.mkdir(parents=True, exist_ok=True)
        rel = _safe_rel_path(file_name)
        out_path = (dest_dir / rel).resolve()
        if not _is_within_dir(out_path, dest_dir):
            out_path = dest_dir / f"file_{secrets.token_hex(3)}.bin"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.exists():
            idx = 1
            while out_path.exists():
                out_path = out_path.with_name(f"{out_path.stem}_{idx}{out_path.suffix}")
                idx += 1
        return out_path

    def save_received_bytes(
        self,
        *,
        file_name: str,
        data: bytes,
        file_type: str = "",
        sender_alias: str = "手机浏览器",
        sender_ip: str = "127.0.0.1",
        batch_id: str = "",
        compute_hash: bool = True,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        out_path = self._allocate_receive_path(file_name, sender_alias=sender_alias, batch_id=batch_id)
        with open(out_path, "wb", buffering=512 * 1024) as fh:
            fh.write(data)
        elapsed_ms = max(0.1, (time.perf_counter() - t0) * 1000.0)
        ftype = (file_type or _guess_mime(out_path)).strip() or "application/octet-stream"
        sha = hashlib.sha256(data).hexdigest() if compute_hash else ""
        is_text = ftype.lower().startswith("text/") and len(data) <= 16384
        preview = data.decode("utf-8", errors="replace")[:500] if is_text else ""
        entry = LanDropHistoryEntry(
            entry_id=f"hist_{secrets.token_hex(5)}",
            direction="receive",
            peer_alias=sender_alias,
            peer_ip=sender_ip,
            file_name=out_path.name,
            size_bytes=len(data),
            file_type=ftype,
            local_path=str(out_path),
            sha256=sha,
            is_text=is_text,
            text_preview=preview,
        )
        self._record_history(entry)
        mbps = (len(data) / 1048576.0) / max(0.0005, elapsed_ms / 1000.0)
        return {
            "ok": True,
            "entry_id": entry.entry_id,
            "file_name": out_path.name,
            "size_bytes": len(data),
            "file_type": ftype,
            "is_image": out_path.suffix.lower() in IMAGE_EXTS or ftype.lower().startswith("image/"),
            "saved_path": str(out_path),
            "display_path": _display_home_path(out_path),
            "receive_root": str(self.receive_root),
            "receive_root_display": _display_home_path(self.receive_root),
            "rel_path": out_path.relative_to(self.receive_root).as_posix(),
            "sha256": sha,
            "duration_ms": round(elapsed_ms, 1),
            "speed_mbps": round(mbps, 2),
        }

    async def save_fast_upload_stream(
        self,
        request: Request,
        *,
        file_name: str,
        file_type: str = "",
        sender_alias: str = "手机浏览器",
        sender_ip: str = "127.0.0.1",
        batch_id: str = "",
        compute_hash: bool = False,
    ) -> Dict[str, Any]:
        """Single-RTT 512KB buffered streaming upload directly to disk (50–140 MB/s on LAN)."""
        t0 = time.perf_counter()
        out_path = self._allocate_receive_path(file_name, sender_alias=sender_alias, batch_id=batch_id)
        hasher = hashlib.sha256() if compute_hash else None
        received_bytes = 0
        try:
            with open(out_path, "wb", buffering=512 * 1024) as fh:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    fh.write(chunk)
                    if hasher is not None:
                        hasher.update(chunk)
                    received_bytes += len(chunk)
        except Exception as exc:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise LanDropError(f"流式写入失败：{exc}") from exc

        elapsed_ms = max(0.1, (time.perf_counter() - t0) * 1000.0)
        ftype = (file_type or _guess_mime(out_path)).strip() or "application/octet-stream"
        sha = hasher.hexdigest() if hasher is not None else ""
        is_text = ftype.lower().startswith("text/") and received_bytes <= 16384
        preview = ""
        if is_text:
            try:
                preview = out_path.read_text(encoding="utf-8", errors="replace")[:500]
            except Exception:
                preview = ""
        entry = LanDropHistoryEntry(
            entry_id=f"hist_{secrets.token_hex(5)}",
            direction="receive",
            peer_alias=sender_alias,
            peer_ip=sender_ip,
            file_name=out_path.name,
            size_bytes=received_bytes,
            file_type=ftype,
            local_path=str(out_path),
            sha256=sha,
            is_text=is_text,
            text_preview=preview,
        )
        self._record_history(entry)
        mbps = (received_bytes / 1048576.0) / max(0.0005, elapsed_ms / 1000.0)
        return {
            "ok": True,
            "entry_id": entry.entry_id,
            "file_name": out_path.name,
            "size_bytes": received_bytes,
            "file_type": ftype,
            "is_image": out_path.suffix.lower() in IMAGE_EXTS or ftype.lower().startswith("image/"),
            "saved_path": str(out_path),
            "display_path": _display_home_path(out_path),
            "receive_root": str(self.receive_root),
            "receive_root_display": _display_home_path(self.receive_root),
            "rel_path": out_path.relative_to(self.receive_root).as_posix(),
            "sha256": sha,
            "duration_ms": round(elapsed_ms, 1),
            "speed_mbps": round(mbps, 2),
        }

    def mac_browse_roots(self) -> Dict[str, Tuple[str, Path]]:
        home = Path.home().resolve()
        return {
            "inbox": ("快传收件箱", self.receive_root.resolve()),
            "desktop": ("电脑桌面", (home / "Desktop").resolve()),
            "downloads": ("电脑下载", (home / "Downloads").resolve()),
            "documents": ("电脑文稿", (home / "Documents").resolve()),
            "sandbox": ("AI 沙盘产物", self.sandbox_root.resolve()),
        }

    def list_mac_files(
        self,
        *,
        scope: str = "desktop",
        subpath: str = "",
        query: str = "",
        limit: int = 80,
    ) -> Dict[str, Any]:
        clean_scope = (scope or "desktop").strip().lower()
        if clean_scope == "shared":
            share = self.get_share_status()
            items: List[Dict[str, Any]] = []
            if share.get("active"):
                sid = urllib.parse.quote(str(share["session_id"]), safe="")
                for f in share.get("files") or []:
                    fid = urllib.parse.quote(str(f["id"]), safe="")
                    fn = str(f.get("fileName") or "file")
                    if query.strip() and query.strip().lower() not in fn.lower():
                        continue
                    ext = Path(fn).suffix.lower()
                    items.append(
                        {
                            "name": fn,
                            "rel_path": fn,
                            "size_bytes": int(f.get("size") or 0),
                            "modified_ts": time.time(),
                            "modified_label": "正在分享",
                            "is_dir": False,
                            "is_image": ext in IMAGE_EXTS,
                            "mime": str(f.get("fileType") or "application/octet-stream"),
                            "download_url": f"/api/localsend/v2/download?sessionId={sid}&fileId={fid}",
                        }
                    )
            return {
                "ok": True,
                "scope": "shared",
                "root_label": "电脑正在分享",
                "root_display": "手动分享队列",
                "subpath": "",
                "parent_subpath": "",
                "items": items[:limit],
            }

        roots = self.mac_browse_roots()
        if clean_scope not in roots:
            raise ValueError(f"不支持的目录范围：{clean_scope}")
        label, root_dir = roots[clean_scope]
        if not root_dir.exists() or not root_dir.is_dir():
            return {
                "ok": True,
                "scope": clean_scope,
                "root_label": label,
                "root_display": _display_home_path(root_dir),
                "subpath": "",
                "parent_subpath": "",
                "items": [],
            }

        clean_sub = (subpath or "").replace("\\", "/").strip("/")
        if clean_sub:
            if any(part in {"", ".", ".."} or part.startswith(".") for part in clean_sub.split("/")):
                raise ValueError("非法子路径")
            target_dir = (root_dir / clean_sub).resolve()
            if not _is_within_dir(target_dir, root_dir) or not target_dir.is_dir():
                raise ValueError("目标目录不存在或超出允许范围")
        else:
            target_dir = root_dir

        q_low = (query or "").strip().lower()
        entries: List[Dict[str, Any]] = []
        try:
            with os.scandir(target_dir) as it:
                for de in it:
                    name = de.name
                    if not name or name.startswith(".") or name in {"__pycache__", "node_modules"}:
                        continue
                    if q_low and q_low not in name.lower():
                        continue
                    try:
                        full = Path(de.path).resolve()
                        if not _is_within_dir(full, root_dir):
                            continue
                        st = de.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    is_dir = de.is_dir(follow_symlinks=False)
                    if not is_dir and not de.is_file(follow_symlinks=False):
                        continue
                    rel = full.relative_to(root_dir).as_posix()
                    ext = full.suffix.lower()
                    dt_lbl = datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M")
                    entries.append(
                        {
                            "name": name,
                            "rel_path": rel,
                            "size_bytes": 0 if is_dir else int(st.st_size),
                            "modified_ts": float(st.st_mtime),
                            "modified_label": dt_lbl,
                            "is_dir": is_dir,
                            "is_image": (not is_dir) and (ext in IMAGE_EXTS),
                            "mime": "inode/directory" if is_dir else _guess_mime(full),
                        }
                    )
        except PermissionError as exc:
            raise ValueError(f"系统尚未授权读取「{label}」，请在 macOS 系统设置 → 隐私与安全性 → 文件与文件夹 中允许访问。") from exc

        # Sort newest-first so freshly exported/saved files always sit at the top
        entries.sort(key=lambda x: (0 if x["is_dir"] else 1, -float(x["modified_ts"])))
        parent_sub = ""
        if clean_sub and "/" in clean_sub:
            parent_sub = clean_sub.rsplit("/", 1)[0]
        return {
            "ok": True,
            "scope": clean_scope,
            "root_label": label,
            "root_display": _display_home_path(root_dir),
            "subpath": clean_sub,
            "parent_subpath": parent_sub,
            "items": entries[: max(1, min(200, int(limit)))],
        }

    def resolve_mac_file(self, *, scope: str, rel_path: str) -> Path:
        clean_scope = (scope or "").strip().lower()
        roots = self.mac_browse_roots()
        if clean_scope not in roots:
            raise ValueError(f"不支持的目录范围：{clean_scope}")
        _, root_dir = roots[clean_scope]
        clean_rel = (rel_path or "").replace("\\", "/").strip("/")
        if not clean_rel or any(part in {"", ".", ".."} or part.startswith(".") for part in clean_rel.split("/")):
            raise ValueError("非法文件路径")
        target = (root_dir / clean_rel).resolve()
        if not _is_within_dir(target, root_dir) or not target.exists() or not target.is_file():
            raise FileNotFoundError("文件不存在或不在允许下载范围内")
        return target

    def is_allowed_reveal_path(self, raw_path: str) -> Optional[Path]:
        if not raw_path or not raw_path.strip():
            return None
        try:
            p = Path(raw_path).expanduser().resolve()
        except Exception:
            return None
        if not p.exists():
            return None
        if _is_within_dir(p, self.receive_root) or _is_within_dir(p, self.sandbox_root):
            return p
        for h in self._history:
            if h.local_path:
                try:
                    if Path(h.local_path).resolve() == p:
                        return p
                except Exception:
                    continue
        return None

    def render_websend_html(self, *, gateway_port: int = 8787) -> str:
        """Self-contained dual-mode mobile Web UI: (1) Direct to AI, (2) 100x LAN Bidirectional Transfer."""
        share = self.get_share_status()
        alias_esc = html.escape(self.alias.replace("万物协同 · ", ""))
        lan_ip = get_lan_ip()
        lan_direct_base = f"http://{lan_ip}:{int(gateway_port)}" if (lan_ip and lan_ip != "127.0.0.1") else ""
        recv_display = html.escape(_display_home_path(self.receive_root))
        hotspot_flag = "true" if _is_direct_hotspot_ip(lan_ip) else "false"
        share_count = len(share.get("files") or []) if share.get("active") else 0

        tpl = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover" />
<title>局域网快传 · __ALIAS__</title>
<style>
  :root{--bg:#0f1115;--s1:#171a21;--s2:#212631;--ink:#f0f2f6;--ink2:#939ba8;--line:#282e3b;--ok:#3fb950;--warn:#e3b341;--err:#f85149;--accent:#f0f2f6;}
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  body{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;font-size:14.5px;line-height:1.45}
  main{max-width:540px;margin:0 auto;padding:14px 14px 44px;display:flex;flex-direction:column;gap:12px}
  .hdr{display:flex;align-items:center;justify-content:space-between;gap:8px}
  h1{margin:0;font-size:17px;font-weight:700;display:flex;align-items:center;gap:6px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  h2{margin:0;font-size:14px;font-weight:600;color:var(--ink)}
  .back{font-size:12.5px;color:var(--ink);text-decoration:none;padding:6px 11px;border:1px solid var(--line);border-radius:9px;background:var(--s1);white-space:nowrap}
  .speed-bar{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:9px 12px;border-radius:11px;border:1px solid var(--line);background:var(--s1);font-size:12.5px}
  .speed-bar[data-mode="lan"]{border-color:rgba(63,185,80,.45);background:rgba(63,185,80,.1)}
  .speed-bar[data-mode="relay"]{border-color:rgba(227,179,65,.45);background:rgba(227,179,65,.09)}
  .speed-left{display:flex;flex-direction:column;gap:2px;min-width:0}
  .speed-left b{font-size:12.5px;color:var(--ink)}
  .speed-left span{font-size:11.5px;color:var(--ink2)}
  .turbo-btn{flex-shrink:0;padding:6px 11px;border-radius:8px;background:var(--ok);color:#08120a;font-weight:700;font-size:12px;text-decoration:none;white-space:nowrap;border:none;cursor:pointer}
  .seg{display:grid;grid-template-columns:1fr 1fr;gap:4px;padding:4px;border-radius:12px;background:var(--s1);border:1px solid var(--line)}
  .seg button{border:none;background:transparent;color:var(--ink2);font-size:13.5px;font-weight:600;padding:9px 8px;border-radius:9px;cursor:pointer;transition:all .14s ease}
  .seg button.active{background:var(--accent);color:#0f1115}
  .pane{display:flex;flex-direction:column;gap:12px}
  .pane[hidden]{display:none !important}
  .card{background:var(--s1);border:1px solid var(--line);border-radius:13px;padding:13px;display:flex;flex-direction:column;gap:10px}
  .card-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
  .muted{font-size:12px;color:var(--ink2)}
  .drop-zone{position:relative;border:1.5px dashed #374052;border-radius:11px;padding:14px 12px;text-align:center;background:#12151b;cursor:pointer;transition:border-color .15s}
  .drop-zone:active{border-color:var(--ok)}
  .drop-zone input[type=file]{position:absolute;inset:0;opacity:0;width:100%;height:100%;cursor:pointer}
  .drop-title{font-size:14px;font-weight:600;color:var(--ink)}
  .drop-sub{font-size:11.5px;color:var(--ink2);margin-top:3px}
  .preview-strip{display:flex;gap:8px;overflow-x:auto;padding-bottom:2px}
  .preview-strip[hidden]{display:none !important}
  .p-item{position:relative;flex:0 0 auto;width:68px;display:flex;flex-direction:column;gap:3px;align-items:center}
  .p-item img,.p-file-ico{width:64px;height:64px;border-radius:8px;object-fit:cover;border:1px solid var(--line);background:var(--s2);display:flex;align-items:center;justify-content:center;font-size:20px}
  .p-item span{font-size:10.5px;color:var(--ink2);max-width:66px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .chips{display:flex;gap:6px;flex-wrap:wrap}
  .chip{padding:5px 10px;border-radius:999px;border:1px solid var(--line);background:var(--s2);color:var(--ink);font-size:12px;cursor:pointer;white-space:nowrap}
  .chip.active{background:var(--accent);color:#0f1115;border-color:transparent;font-weight:600}
  input[type=text],input[type=search],textarea,select{width:100%;background:#11141a;color:var(--ink);border:1px solid var(--line);border-radius:9px;padding:9px 10px;font-size:14px;font-family:inherit}
  .grid2{display:grid;grid-template-columns:1fr auto;gap:8px;align-items:center}
  .toggle-row{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12.5px;color:var(--ink2);padding:4px 2px}
  .toggle-row label{display:flex;align-items:center;gap:7px;cursor:pointer;color:var(--ink)}
  .toggle-row input[type=checkbox]{width:17px;height:17px;accent-color:var(--ok);margin:0}
  .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:10px 14px;border-radius:10px;border:1px solid var(--line);background:var(--s2);color:var(--ink);text-decoration:none;font-size:13.5px;font-weight:600;cursor:pointer}
  .btn.primary{background:var(--accent);color:#0f1115;border-color:transparent}
  .btn.ok{background:var(--ok);color:#08120a;border-color:transparent}
  .btn.sm{padding:6px 10px;font-size:12px;border-radius:8px}
  .btn:disabled{opacity:.45;cursor:not-allowed}
  .prog-wrap{display:flex;flex-direction:column;gap:5px}
  .prog-wrap[hidden]{display:none !important}
  .prog-head{display:flex;justify-content:space-between;font-size:12px;color:var(--ink2);font-variant-numeric:tabular-nums}
  .prog-track{height:6px;border-radius:999px;background:var(--s2);overflow:hidden}
  .prog-fill{height:100%;width:0%;background:var(--ok);transition:width .12s linear}
  .result-card{padding:11px 12px;border-radius:11px;border:1px solid rgba(63,185,80,.45);background:rgba(63,185,80,.08);display:flex;flex-direction:column;gap:8px}
  .result-card[hidden]{display:none !important}
  .result-card[data-tone="err"]{border-color:rgba(248,81,73,.5);background:rgba(248,81,73,.1)}
  .path-box{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;padding:7px 9px;border-radius:8px;background:#0c0e12;border:1px solid var(--line);color:#cde3ff;word-break:break-all}
  .btn-row{display:flex;gap:8px;flex-wrap:wrap}
  .row{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:9px 0;border-bottom:1px solid var(--line)}
  .row:last-child{border-bottom:none}
  .file-l{display:flex;align-items:center;gap:9px;min-width:0;flex:1}
  .f-thumb{width:40px;height:40px;border-radius:7px;object-fit:cover;background:var(--s2);border:1px solid var(--line);flex-shrink:0}
  .f-ico{width:40px;height:40px;border-radius:7px;background:var(--s2);border:1px solid var(--line);display:flex;align-items:center;justify-content:center;font-size:18px;flex-shrink:0}
  .meta{display:flex;flex-direction:column;gap:2px;min-width:0}
  .meta b{font-size:13.5px;word-break:break-all;font-weight:500}
  .meta span{font-size:11.5px;color:var(--ink2)}
  .crumb{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--ink2)}
  .crumb[hidden]{display:none !important}
  .scope-bar{display:flex;gap:6px;overflow-x:auto;padding-bottom:2px}
  .empty{padding:16px 4px;text-align:center;color:var(--ink2);font-size:12.5px}
</style>
</head>
<body>
<main>
  <div class="hdr">
    <h1>⚡ 局域网快传 · __ALIAS__</h1>
    <a id="back-mobile-link" class="back" href="/mobile" hidden>← 返回对话</a>
  </div>

  <div id="speed-bar" class="speed-bar" data-mode="lan">
    <div class="speed-left">
      <b id="speed-title">⚡ 正在检测通道速度…</b>
      <span id="speed-sub">收件目录：__RECV_DISPLAY__</span>
    </div>
    <a id="btn-turbo-lan" class="turbo-btn" href="#" hidden>切局域网提速 100×</a>
  </div>

  <nav class="seg" role="tablist">
    <button id="tab-ai" class="active" type="button" onclick="switchMode('ai')">🤖 发给 AI 干活</button>
    <button id="tab-xfer" type="button" onclick="switchMode('xfer')">⇄ 电脑 ↔ 手机互传</button>
  </nav>

  <!-- Mode 1: Direct to AI -->
  <section id="pane-ai" class="pane">
    <div class="card">
      <div class="card-head">
        <h2>选照片或文件，直接派给 AI 执行</h2>
        <span class="muted">不绕路 · 立刻开工</span>
      </div>

      <label class="drop-zone">
        <input id="ai-files" type="file" multiple accept="image/*,*/*" onchange="onAiFilesChange()" />
        <div class="drop-title" id="ai-drop-title">📷 点此选照片 / 拍照 / 选文件</div>
        <div class="drop-sub">支持一次多选，发完直接进当前 AI 对话</div>
      </label>
      <div id="ai-previews" class="preview-strip" hidden></div>

      <div class="toggle-row">
        <label><input id="ai-compress" type="checkbox" checked /> ⚡ AI 极速压缩照片（3MB → ~120KB，5G 也秒传）</label>
      </div>

      <div class="chips">
        <button class="chip" type="button" onclick="fillAiPrompt('请识别这张图片里的全部文字并整理成清晰要点。')">识别文字</button>
        <button class="chip" type="button" onclick="fillAiPrompt('请看这张图片的内容，直接帮我解答并给出具体建议。')">看图解答</button>
        <button class="chip" type="button" onclick="fillAiPrompt('请阅读并分析我发来的文件，总结核心结论与下一步行动。')">分析文件</button>
        <button class="chip" type="button" onclick="fillAiPrompt('请看图里的报错或需求，直接帮我写代码修复。')">看图写代码</button>
      </div>

      <textarea id="ai-text" rows="3" placeholder="告诉 AI 要对这些照片/文件做什么…（留空则自动让 AI 识别并整理）"></textarea>

      <div class="grid2">
        <select id="ai-conv-sel" aria-label="目标对话">
          <option value="__auto__">当前活跃对话（自动直达）</option>
          <option value="__new__">+ 新建独立任务对话</option>
        </select>
        <select id="ai-send-mode" aria-label="发送方式" style="width:auto">
          <option value="auto">智能发送</option>
          <option value="immediate">立刻发送</option>
          <option value="queue">排队发送</option>
        </select>
      </div>

      <button id="btn-ai-go" class="btn ok" type="button" onclick="sendToAi()">🚀 发给 AI 干活</button>

      <div id="ai-prog" class="prog-wrap" hidden>
        <div class="prog-head"><span id="ai-prog-lbl">准备中…</span><span id="ai-prog-stat">0%</span></div>
        <div class="prog-track"><div id="ai-prog-fill" class="prog-fill"></div></div>
      </div>

      <div id="ai-res" class="result-card" hidden>
        <div id="ai-res-msg" style="font-weight:600"></div>
        <div id="ai-res-sub" class="muted"></div>
        <div class="btn-row">
          <a id="ai-res-chat" class="btn ok sm" href="/mobile">← 返回对话看 AI 回复</a>
          <button class="btn sm" type="button" onclick="openMacFolder(lastAiSavedPath)">📂 在电脑访达显示</button>
        </div>
      </div>
    </div>
  </section>

  <!-- Mode 2: Bidirectional Mac <-> Phone Transfer -->
  <section id="pane-xfer" class="pane" hidden>
    <div class="card">
      <div class="card-head">
        <h2>📤 手机 → 电脑（原图无损保存）</h2>
        <span class="muted">4 路并发直传</span>
      </div>
      <label class="drop-zone">
        <input id="f" type="file" multiple onchange="onXferFilesChange()" />
        <div class="drop-title" id="xfer-drop-title">📁 点此选择要传到电脑的照片 / 视频 / 文件</div>
        <div class="drop-sub">保持 100% 原始画质与文件名，保存在电脑 __RECV_DISPLAY__</div>
      </label>
      <div id="xfer-previews" class="preview-strip" hidden></div>
      <textarea id="t" rows="2" placeholder="或直接输入要传到电脑的文字 / 链接…"></textarea>
      <input id="pin" type="text" placeholder="口令（未设置留空）" style="display:none" />
      <button id="btn-xfer-go" class="btn primary" type="button" onclick="sendDrop()">⚡ 无损传到电脑</button>

      <div id="xfer-prog" class="prog-wrap" hidden>
        <div class="prog-head"><span id="xfer-prog-lbl">发送中…</span><span id="xfer-prog-stat">0%</span></div>
        <div class="prog-track"><div id="xfer-prog-fill" class="prog-fill"></div></div>
      </div>

      <div id="st" class="muted">选择文件或输入文字后点击发送。</div>

      <div id="xfer-res" class="result-card" hidden>
        <div id="xfer-res-msg" style="font-weight:600"></div>
        <div class="muted">电脑保存位置（点下方按钮可直接在电脑访达弹开）：</div>
        <div id="xfer-res-path" class="path-box"></div>
        <div class="btn-row">
          <button class="btn sm primary" type="button" onclick="openMacFolder(lastSavedPaths[0] || '')">📂 在电脑访达中打开</button>
          <button class="btn sm ok" type="button" onclick="handOffSavedToAi()">🤖 把刚传的文件交给 AI</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>📥 电脑 → 手机（直接浏览下载）</h2>
        <button class="btn sm" type="button" onclick="loadMacFiles(currentScope, currentSubpath)">刷新</button>
      </div>
      <div class="scope-bar" id="mac-scopes">
        <button class="chip" type="button" data-scope="shared" onclick="loadMacFiles('shared','')">电脑分享 (__SHARE_COUNT__)</button>
        <button class="chip active" type="button" data-scope="desktop" onclick="loadMacFiles('desktop','')">桌面</button>
        <button class="chip" type="button" data-scope="downloads" onclick="loadMacFiles('downloads','')">下载</button>
        <button class="chip" type="button" data-scope="inbox" onclick="loadMacFiles('inbox','')">快传收件箱</button>
        <button class="chip" type="button" data-scope="documents" onclick="loadMacFiles('documents','')">文稿</button>
        <button class="chip" type="button" data-scope="sandbox" onclick="loadMacFiles('sandbox','')">AI 产物</button>
      </div>
      <input id="mac-q" type="search" placeholder="搜索电脑里的文件名…" oninput="debouncedMacSearch()" />
      <div id="mac-crumb" class="crumb" hidden>
        <button class="btn sm" type="button" onclick="goParentDir()">↑ 上一级</button>
        <span id="mac-crumb-path"></span>
      </div>
      <div id="mac-file-list"><div class="empty">正在读取电脑文件列表…</div></div>
    </div>
  </section>
</main>
<script>
const LD_BASE = location.pathname.replace(/\/landrop\/?$/, '').replace(/\/$/, '');
const LAN_DIRECT_BASE = '__LAN_DIRECT_BASE__';
const IS_HOTSPOT = __IS_HOTSPOT__;
const RECV_DISPLAY = '__RECV_DISPLAY__';
const INITIAL_SHARE_COUNT = __SHARE_COUNT__;

function resolveVhToken(){
  const qTok = new URLSearchParams(location.search).get('token') || '';
  if(qTok) return qTok;
  try{
    const list = JSON.parse(localStorage.getItem('ag_machines_v1') || '[]');
    const active = localStorage.getItem('ag_active_machine_base') || '';
    const selfBase = (location.origin + LD_BASE).replace(/\/$/, '');
    const hit = (Array.isArray(list) ? list : []).find((m) => m && m.token && (m.base === active || m.base === selfBase))
      || (Array.isArray(list) ? list : []).find((m) => m && m.token);
    if(hit && hit.token) return String(hit.token);
    return localStorage.getItem('vh_remote_token') || '';
  }catch{ return ''; }
}
const VH_TOK = resolveVhToken();
const AUTH_HDR = VH_TOK ? {'X-VH-Token': VH_TOK} : {};
const TOK_Q = VH_TOK ? ('?token=' + encodeURIComponent(VH_TOK)) : '';
const FROM_URL = new URLSearchParams(location.search).get('from') || '';

function isPrivateHost(host){
  return /^(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host || '') || /\.local$/i.test(host || '');
}
const ON_LAN = isPrivateHost(location.hostname);

// Top navigation & LAN turbo speedup bar
const backEl = document.getElementById('back-mobile-link');
const chatBackHref = FROM_URL
  ? FROM_URL
  : (LD_BASE + '/mobile' + (VH_TOK ? ('?token=' + encodeURIComponent(VH_TOK)) : ''));
if(backEl && (VH_TOK || FROM_URL)){
  backEl.hidden = false;
  backEl.setAttribute('href', chatBackHref);
}
const aiResChat = document.getElementById('ai-res-chat');
if(aiResChat) aiResChat.setAttribute('href', chatBackHref);

(function initSpeedBar(){
  const bar = document.getElementById('speed-bar');
  const ttl = document.getElementById('speed-title');
  const sub = document.getElementById('speed-sub');
  const btn = document.getElementById('btn-turbo-lan');
  if(!bar || !ttl || !sub || !btn) return;
  if(ON_LAN){
    bar.dataset.mode = 'lan';
    ttl.textContent = '⚡ 局域网极速直连中（50–100 MB/s · 原图秒传）';
    sub.textContent = '电脑保存目录：' + RECV_DISPLAY;
    if(FROM_URL){
      btn.hidden = false;
      btn.textContent = '返回云端';
      btn.style.background = '#2b3240';
      btn.style.color = '#f0f2f6';
      btn.href = FROM_URL;
    }
  } else {
    bar.dataset.mode = 'relay';
    ttl.textContent = IS_HOTSPOT
      ? '🐢 当前走云端中继（约 0.1MB/s）· 检测到同热点，可一键提速 100×'
      : '☁️ 当前走云端中继（支持 5G/跨网 · 传 AI 已开启自动压缩秒发）';
    sub.textContent = LAN_DIRECT_BASE
      ? '同一 Wi-Fi / 热点下点右侧切换局域网直连，原图快传提速 100 倍以上'
      : ('电脑保存目录：' + RECV_DISPLAY);
    if(LAN_DIRECT_BASE){
      const backParam = '&from=' + encodeURIComponent(location.origin + LD_BASE + '/mobile' + (VH_TOK ? ('?token=' + encodeURIComponent(VH_TOK)) : ''));
      btn.href = LAN_DIRECT_BASE + '/landrop' + (VH_TOK ? ('?token=' + encodeURIComponent(VH_TOK) + backParam) : ('?lan=1' + backParam));
      btn.hidden = false;
    }
  }
})();

function escHtml(s){
  return String(s || '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmtSize(b){
  const n = Number(b || 0);
  if(n >= 1048576) return (n / 1048576).toFixed(2) + ' MB';
  if(n >= 1024) return Math.max(1, Math.round(n / 1024)) + ' KB';
  return n + ' B';
}

let currentMode = 'ai';
let currentScope = INITIAL_SHARE_COUNT > 0 ? 'shared' : 'desktop';
let currentSubpath = '';
let currentParentSub = '';
let macLoadedOnce = false;
let lastSavedPaths = [];
let lastAiSavedPath = '';
let macSearchTimer = null;

function switchMode(mode){
  currentMode = mode;
  document.getElementById('tab-ai').classList.toggle('active', mode === 'ai');
  document.getElementById('tab-xfer').classList.toggle('active', mode === 'xfer');
  document.getElementById('pane-ai').hidden = (mode !== 'ai');
  document.getElementById('pane-xfer').hidden = (mode !== 'xfer');
  if(mode === 'xfer' && !macLoadedOnce){
    macLoadedOnce = true;
    loadMacFiles(currentScope, '');
  }
}

// Check URL query ?mode=xfer
if(new URLSearchParams(location.search).get('mode') === 'xfer'){
  switchMode('xfer');
}

function fillAiPrompt(txt){
  const el = document.getElementById('ai-text');
  el.value = txt;
  el.focus();
}

function renderFileStrip(inputId, stripId, titleId, emptyText){
  const files = document.getElementById(inputId).files;
  const strip = document.getElementById(stripId);
  const ttl = document.getElementById(titleId);
  if(!files || !files.length){
    strip.hidden = true;
    strip.innerHTML = '';
    ttl.textContent = emptyText;
    return;
  }
  let total = 0;
  for(const f of files) total += f.size;
  ttl.textContent = `已选 ${files.length} 个文件（共 ${fmtSize(total)}）· 点此重选`;
  strip.innerHTML = '';
  for(let i = 0; i < Math.min(files.length, 12); i++){
    const f = files[i];
    const div = document.createElement('div');
    div.className = 'p-item';
    if((f.type || '').startsWith('image/')){
      const img = document.createElement('img');
      img.src = URL.createObjectURL(f);
      img.onload = () => URL.revokeObjectURL(img.src);
      div.appendChild(img);
    } else {
      const ico = document.createElement('div');
      ico.className = 'p-file-ico';
      ico.textContent = '📄';
      div.appendChild(ico);
    }
    const sp = document.createElement('span');
    sp.textContent = f.name;
    div.appendChild(sp);
    strip.appendChild(div);
  }
  strip.hidden = false;
}

function onAiFilesChange(){
  renderFileStrip('ai-files', 'ai-previews', 'ai-drop-title', '📷 点此选照片 / 拍照 / 选文件');
}
function onXferFilesChange(){
  renderFileStrip('f', 'xfer-previews', 'xfer-drop-title', '📁 点此选择要传到电脑的照片 / 视频 / 文件');
}

async function compressPhotoForAi(file){
  if(!file || !(file.type || '').startsWith('image/') || file.type === 'image/gif' || file.size < 180 * 1024){
    return {blob: file, name: file.name, type: file.type || 'application/octet-stream'};
  }
  return new Promise((resolve) => {
    const img = new Image();
    const u = URL.createObjectURL(file);
    img.onload = () => {
      try{
        const maxD = 1600;
        let w = img.naturalWidth || img.width;
        let h = img.naturalHeight || img.height;
        if(w > maxD || h > maxD){
          const s = maxD / Math.max(w, h);
          w = Math.max(1, Math.round(w * s));
          h = Math.max(1, Math.round(h * s));
        }
        const c = document.createElement('canvas');
        c.width = w; c.height = h;
        const ctx = c.getContext('2d');
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        c.toBlob((blob) => {
          URL.revokeObjectURL(u);
          if(blob && blob.size > 0 && blob.size < file.size){
            const base = file.name.replace(/\.[^.]+$/, '');
            resolve({blob, name: base + '.jpg', type: 'image/jpeg'});
          } else {
            resolve({blob: file, name: file.name, type: file.type || 'application/octet-stream'});
          }
        }, 'image/jpeg', 0.80);
      }catch{
        URL.revokeObjectURL(u);
        resolve({blob: file, name: file.name, type: file.type || 'application/octet-stream'});
      }
    };
    img.onerror = () => {
      URL.revokeObjectURL(u);
      resolve({blob: file, name: file.name, type: file.type || 'application/octet-stream'});
    };
    img.src = u;
  });
}

function xhrSend(url, body, headers, onProgress){
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url, true);
    xhr.timeout = 180000;
    for(const [k, v] of Object.entries(headers || {})){
      if(v) xhr.setRequestHeader(k, v);
    }
    xhr.upload.onprogress = (e) => {
      if(e.lengthComputable && onProgress) onProgress(e.loaded, e.total);
    };
    xhr.onload = () => resolve({ok: xhr.status >= 200 && xhr.status < 300, status: xhr.status, text: xhr.responseText});
    xhr.onerror = () => reject(new Error('网络中断，请重试'));
    xhr.ontimeout = () => reject(new Error('传输超时'));
    xhr.send(body);
  });
}

async function loadActiveConversations(){
  if(!VH_TOK) return;
  try{
    const r = await fetch(LD_BASE + '/api/remote/conversations?limit=12&token=' + encodeURIComponent(VH_TOK), {headers: AUTH_HDR});
    if(!r.ok) return;
    const d = await r.json();
    const convs = Array.isArray(d.conversations) ? d.conversations : [];
    const sel = document.getElementById('ai-conv-sel');
    if(!sel || !convs.length) return;
    const opts = ['<option value="__auto__">当前活跃对话（自动：' + escHtml((convs[0].title || '最近对话').slice(0, 22)) + '）</option>'];
    for(const c of convs.slice(0, 10)){
      const tag = c.running ? ' [工作中]' : '';
      opts.push('<option value="' + escHtml(c.id) + '">' + escHtml((c.title || c.id).slice(0, 28)) + tag + '</option>');
    }
    opts.push('<option value="__new__">+ 新建独立任务对话</option>');
    sel.innerHTML = opts.join('');
  }catch{}
}
loadActiveConversations();

// Mode 1: Send directly to AI
async function sendToAi(){
  const files = document.getElementById('ai-files').files;
  const txt = document.getElementById('ai-text').value.trim();
  const compress = document.getElementById('ai-compress').checked;
  const convId = document.getElementById('ai-conv-sel').value || '__auto__';
  const sendMode = document.getElementById('ai-send-mode').value || 'auto';
  const btn = document.getElementById('btn-ai-go');
  const prog = document.getElementById('ai-prog');
  const pLbl = document.getElementById('ai-prog-lbl');
  const pStat = document.getElementById('ai-prog-stat');
  const pFill = document.getElementById('ai-prog-fill');
  const resCard = document.getElementById('ai-res');
  const resMsg = document.getElementById('ai-res-msg');
  const resSub = document.getElementById('ai-res-sub');

  if((!files || !files.length) && !txt){
    resCard.hidden = false; resCard.dataset.tone = 'err';
    resMsg.textContent = '请先选一张照片/文件，或输入给 AI 的指令';
    resSub.textContent = '';
    return;
  }
  if(!VH_TOK){
    resCard.hidden = false; resCard.dataset.tone = 'err';
    resMsg.textContent = '缺少配对凭证，请从「万物协同」主页点「快传」进入或重新扫码';
    resSub.textContent = '';
    return;
  }

  btn.disabled = true;
  resCard.hidden = true;
  prog.hidden = false;
  pFill.style.width = '6%';
  pLbl.textContent = (files && files.length && compress) ? '正在极速压缩照片…' : '准备发送给 AI…';
  pStat.textContent = '0%';
  const t0 = performance.now();

  try{
    const fd = new FormData();
    fd.append('instruction', txt);
    fd.append('conv_id', convId);
    fd.append('send_mode', sendMode);
    let origTotal = 0, sendTotal = 0;
    if(files && files.length){
      const prepared = await Promise.all(
        Array.from(files).map((f) => compress ? compressPhotoForAi(f) : Promise.resolve({blob: f, name: f.name, type: f.type}))
      );
      for(let i = 0; i < files.length; i++){
        origTotal += files[i].size;
        sendTotal += prepared[i].blob.size;
        fd.append('files', prepared[i].blob, prepared[i].name);
      }
    }
    const compNote = (origTotal > 0 && sendTotal < origTotal * 0.8)
      ? `（已压缩 ${fmtSize(origTotal)} → ${fmtSize(sendTotal)}）` : '';
    pLbl.textContent = '正在直发电脑 AI' + compNote + '…';

    const resp = await xhrSend(
      LD_BASE + '/api/remote/landrop/send-to-ai' + TOK_Q,
      fd,
      AUTH_HDR,
      (loaded, total) => {
        const pct = Math.min(99, Math.round((loaded / Math.max(1, total)) * 100));
        const sec = Math.max(0.05, (performance.now() - t0) / 1000);
        const mbps = (loaded / 1048576 / sec).toFixed(1);
        pFill.style.width = pct + '%';
        pStat.textContent = pct + '% · ' + mbps + ' MB/s';
      }
    );
    const dt = Math.round(performance.now() - t0);
    let data = {};
    try{ data = JSON.parse(resp.text || '{}'); }catch{}
    if(!resp.ok || data.ok === false){
      throw new Error(data.detail || data.error || ('HTTP ' + resp.status));
    }
    pFill.style.width = '100%';
    pStat.textContent = '100% · ' + (dt >= 1000 ? (dt/1000).toFixed(1)+'s' : dt+'ms');
    pLbl.textContent = '✓ 已送达电脑 AI！';
    const saved = Array.isArray(data.saved_files) ? data.saved_files : [];
    lastAiSavedPath = saved[0]?.saved_path || '';
    resCard.hidden = false;
    resCard.dataset.tone = 'ok';
    resMsg.textContent = '✓ ' + (data.message || '已发送给 AI 开始干活！');
    resSub.textContent = (saved.length ? ('同时备份在：' + saved[0].display_path + ' · ') : '') + '耗时 ' + (dt >= 1000 ? (dt/1000).toFixed(2)+' 秒' : dt+' 毫秒') + compNote;
    document.getElementById('ai-files').value = '';
    document.getElementById('ai-text').value = '';
    onAiFilesChange();
  }catch(err){
    resCard.hidden = false;
    resCard.dataset.tone = 'err';
    resMsg.textContent = '发送失败：' + (err && err.message ? err.message : String(err));
    resSub.textContent = '若文件很大，建议切到顶部「局域网直连」后重试。';
  }finally{
    btn.disabled = false;
  }
}

// Mode 2A: Phone -> Mac Lossless 4-way Parallel Fast Upload
async function sendDrop(){
  const files = document.getElementById('f').files;
  const txt = document.getElementById('t').value.trim();
  const pin = document.getElementById('pin').value.trim();
  const st = document.getElementById('st');
  const btn = document.getElementById('btn-xfer-go');
  const prog = document.getElementById('xfer-prog');
  const pLbl = document.getElementById('xfer-prog-lbl');
  const pStat = document.getElementById('xfer-prog-stat');
  const pFill = document.getElementById('xfer-prog-fill');
  const resCard = document.getElementById('xfer-res');
  if((!files || !files.length) && !txt){ st.textContent = '请先选择文件或输入文字'; return; }

  btn.disabled = true;
  resCard.hidden = true;
  prog.hidden = false;
  pFill.style.width = '4%';
  const t0 = performance.now();

  try{
    // Pure text drop via instant LocalSend v2 (204)
    if(txt && (!files || !files.length)){
      pLbl.textContent = '正在发送文字…';
      const b = new TextEncoder().encode(txt);
      const q = pin ? '?pin=' + encodeURIComponent(pin) : '';
      const prep = await fetch(LD_BASE + '/api/localsend/v2/prepare-upload' + q, {
        method:'POST',
        headers:{'Content-Type':'application/json', ...AUTH_HDR},
        body: JSON.stringify({info:{alias:'手机浏览器',version:'2.1',deviceModel:navigator.platform||'Browser',deviceType:'web',fingerprint:'web_'+Date.now(),port:0,protocol:'http'},files:{m1:{id:'m1',fileName:'message.txt',size:b.length,fileType:'text/plain',preview:txt}}})
      });
      if(prep.status === 204 || prep.ok){
        document.getElementById('t').value = '';
        pFill.style.width = '100%';
        pStat.textContent = Math.round(performance.now() - t0) + ' ms';
        st.textContent = '✓ 文字已传到电脑（保存在 ' + RECV_DISPLAY + '）';
        return;
      }
      throw new Error('HTTP ' + prep.status);
    }

    const fileList = Array.from(files);
    const totalBytes = fileList.reduce((acc, f) => acc + f.size, 0);
    const loadedPerFile = new Array(fileList.length).fill(0);
    const batchId = new Date().toISOString().replace(/[-:T]/g,'').slice(0,15) + '_手机快传';
    const savedResults = [];

    const updateProg = () => {
      const doneBytes = loadedPerFile.reduce((a, b) => a + b, 0);
      const pct = Math.min(99, Math.round((doneBytes / Math.max(1, totalBytes)) * 100));
      const sec = Math.max(0.02, (performance.now() - t0) / 1000);
      const mbps = (doneBytes / 1048576 / sec).toFixed(1);
      pFill.style.width = pct + '%';
      pLbl.textContent = `并发传到电脑 (${savedResults.length}/${fileList.length})…`;
      pStat.textContent = `${pct}% · ${mbps} MB/s`;
    };

    if(VH_TOK){
      // Single-RTT 4-way parallel raw streaming upload (zero prepare-upload RTT overhead!)
      let nextIdx = 0;
      const concurrency = Math.min(4, fileList.length);
      const worker = async () => {
        while(nextIdx < fileList.length){
          const idx = nextIdx++;
          const file = fileList[idx];
          const url = LD_BASE + '/api/remote/landrop/fast-upload' + TOK_Q
            + '&name=' + encodeURIComponent(file.name)
            + '&batch=' + encodeURIComponent(batchId);
          const r = await xhrSend(
            url,
            file,
            {
              ...AUTH_HDR,
              'Content-Type': 'application/octet-stream',
              'X-File-Type': file.type || 'application/octet-stream',
              'X-Sender-Alias': encodeURIComponent('手机浏览器'),
            },
            (loaded) => { loadedPerFile[idx] = loaded; updateProg(); }
          );
          if(!r.ok) throw new Error('上传失败：HTTP ' + r.status);
          const d = JSON.parse(r.text || '{}');
          loadedPerFile[idx] = file.size;
          savedResults.push(d);
          updateProg();
        }
      };
      await Promise.all(Array.from({length: concurrency}, () => worker()));
    } else {
      // Standalone :53317 fallback (standard LocalSend v2.2 protocol)
      const manifest = {};
      fileList.forEach((f, i) => { manifest['f'+i] = {id:'f'+i, fileName:f.name, size:f.size, fileType:f.type||'application/octet-stream'}; });
      const q = pin ? '?pin=' + encodeURIComponent(pin) : '';
      const prep = await fetch(LD_BASE + '/api/localsend/v2/prepare-upload' + q, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({info:{alias:'手机浏览器',version:'2.1',deviceModel:navigator.platform||'Browser',deviceType:'web',fingerprint:'web_'+Date.now(),port:0,protocol:'http'}, files:manifest})
      });
      if(!prep.ok) throw new Error('HTTP ' + prep.status);
      const pd = await prep.json();
      for(let i = 0; i < fileList.length; i++){
        const fid = 'f' + i;
        const r = await xhrSend(
          LD_BASE + '/api/localsend/v2/upload?sessionId=' + encodeURIComponent(pd.sessionId) + '&fileId=' + encodeURIComponent(fid) + '&token=' + encodeURIComponent(pd.files[fid]),
          fileList[i],
          {'Content-Type': 'application/octet-stream'},
          (loaded) => { loadedPerFile[i] = loaded; updateProg(); }
        );
        if(!r.ok) throw new Error('HTTP ' + r.status);
        loadedPerFile[i] = fileList[i].size;
        savedResults.push({file_name: fileList[i].name, display_path: RECV_DISPLAY + '/' + fileList[i].name, saved_path: ''});
      }
    }

    const dtMs = Math.max(1, Math.round(performance.now() - t0));
    const speedMbps = ((totalBytes / 1048576) / (dtMs / 1000)).toFixed(1);
    pFill.style.width = '100%';
    pLbl.textContent = '✓ 传输完成';
    pStat.textContent = `${fmtSize(totalBytes)} · ${dtMs >= 1000 ? (dtMs/1000).toFixed(2)+'s' : dtMs+'ms'} · ${speedMbps} MB/s`;

    lastSavedPaths = savedResults.map((x) => x.saved_path).filter(Boolean);
    document.getElementById('f').value = '';
    onXferFilesChange();
    st.textContent = '';
    resCard.hidden = false;
    resCard.dataset.tone = 'ok';
    document.getElementById('xfer-res-msg').textContent = `✓ 已将 ${savedResults.length} 个文件无损传到电脑（${fmtSize(totalBytes)} · ${speedMbps} MB/s）`;
    document.getElementById('xfer-res-path').textContent = savedResults.map((x) => x.display_path || x.file_name).join('\n');
    if(currentScope === 'inbox') loadMacFiles('inbox', '');
  }catch(err){
    st.textContent = '发送失败：' + (err && err.message ? err.message : String(err));
  }finally{
    btn.disabled = false;
  }
}

async function openMacFolder(filePath){
  if(!VH_TOK) return;
  try{
    const r = await fetch(LD_BASE + '/api/remote/landrop/open-folder' + TOK_Q, {
      method:'POST',
      headers:{'Content-Type':'application/json', ...AUTH_HDR},
      body: JSON.stringify({path: filePath || '', reveal: Boolean(filePath)})
    });
    if(r.ok){
      const el = document.getElementById('st');
      if(el) el.textContent = '✓ 已在电脑访达中弹开文件位置！';
    }
  }catch{}
}

async function handOffSavedToAi(){
  if(!lastSavedPaths.length){ switchMode('ai'); return; }
  const ask = prompt('告诉 AI 怎么处理刚传的这些文件？（留空则自动识别并总结）', '请直接查看我刚刚传到电脑的图片/文件，识别内容并帮我处理。');
  if(ask === null) return;
  const st = document.getElementById('st');
  st.textContent = '正在交给电脑 AI 执行…';
  try{
    const r = await fetch(LD_BASE + '/api/remote/landrop/send-to-ai' + TOK_Q, {
      method:'POST',
      headers:{'Content-Type':'application/json', ...AUTH_HDR},
      body: JSON.stringify({
        local_paths: lastSavedPaths,
        instruction: ask.trim() || '请查看我刚刚传到电脑的文件并整理重点。',
        conv_id: document.getElementById('ai-conv-sel')?.value || '__auto__',
        send_mode: document.getElementById('ai-send-mode')?.value || 'auto'
      })
    });
    const d = await r.json();
    if(!r.ok || d.ok === false) throw new Error(d.detail || ('HTTP ' + r.status));
    st.textContent = '✓ ' + (d.message || '已交给 AI 开始干活！点右上角「返回对话」查看进度。');
  }catch(err){
    st.textContent = '派发 AI 失败：' + (err && err.message ? err.message : String(err));
  }
}

// Mode 2B: Mac -> Phone File Browser & 1-Tap Download
function debouncedMacSearch(){
  if(macSearchTimer) clearTimeout(macSearchTimer);
  macSearchTimer = setTimeout(() => loadMacFiles(currentScope, currentSubpath), 220);
}
function goParentDir(){
  loadMacFiles(currentScope, currentParentSub || '');
}
async function loadMacFiles(scope, subpath){
  currentScope = scope || 'desktop';
  currentSubpath = subpath || '';
  document.querySelectorAll('#mac-scopes .chip').forEach((c) => {
    c.classList.toggle('active', c.dataset.scope === currentScope);
  });
  const listEl = document.getElementById('mac-file-list');
  const crumb = document.getElementById('mac-crumb');
  const crumbP = document.getElementById('mac-crumb-path');
  if(!VH_TOK){
    listEl.innerHTML = '<div class="empty">通过「万物协同」扫码或打开页面后即可直接浏览下载电脑文件。</div>';
    return;
  }
  listEl.innerHTML = '<div class="empty">正在读取电脑文件…</div>';
  const qVal = (document.getElementById('mac-q')?.value || '').trim();
  try{
    const url = LD_BASE + '/api/remote/landrop/mac-files' + TOK_Q
      + '&scope=' + encodeURIComponent(currentScope)
      + '&subpath=' + encodeURIComponent(currentSubpath)
      + '&q=' + encodeURIComponent(qVal);
    const r = await fetch(url, {headers: AUTH_HDR});
    const d = await r.json();
    if(!r.ok || d.ok === false) throw new Error(d.detail || ('HTTP ' + r.status));
    currentParentSub = d.parent_subpath || '';
    if(currentSubpath){
      crumb.hidden = false;
      crumbP.textContent = (d.root_label || currentScope) + ' / ' + currentSubpath;
    } else {
      crumb.hidden = true;
    }
    const items = Array.isArray(d.items) ? d.items : [];
    if(!items.length){
      listEl.innerHTML = '<div class="empty">' + (currentScope === 'shared'
        ? '当前暂无手动分享的文件，可点上方「桌面 / 下载 / 快传收件箱」直接下载电脑文件。'
        : '这个文件夹里暂时没有匹配的文件。') + '</div>';
      return;
    }
    listEl.innerHTML = items.map((it) => {
      if(it.is_dir){
        return `<div class="row">
          <div class="file-l" style="cursor:pointer" data-dir-scope="${escHtml(currentScope)}" data-dir-path="${escHtml(it.rel_path)}">
            <div class="f-ico">📁</div>
            <div class="meta"><b>${escHtml(it.name)}</b><span>文件夹 · ${escHtml(it.modified_label || '')}</span></div>
          </div>
          <button class="btn sm" type="button" data-dir-scope="${escHtml(currentScope)}" data-dir-path="${escHtml(it.rel_path)}">打开</button>
        </div>`;
      }
      const dlHref = it.download_url
        ? (LD_BASE + it.download_url + (VH_TOK ? '&token=' + encodeURIComponent(VH_TOK) : ''))
        : (LD_BASE + '/api/remote/landrop/mac-download' + TOK_Q + '&scope=' + encodeURIComponent(currentScope) + '&path=' + encodeURIComponent(it.rel_path));
      const thumbHtml = it.is_image && !it.download_url
        ? `<img class="f-thumb" loading="lazy" src="${dlHref}&inline=1" alt="" />`
        : `<div class="f-ico">${it.is_image ? '🖼️' : '📄'}</div>`;
      return `<div class="row">
        <div class="file-l">
          ${thumbHtml}
          <div class="meta"><b>${escHtml(it.name)}</b><span>${fmtSize(it.size_bytes)} · ${escHtml(it.modified_label || '')}</span></div>
        </div>
        <a class="btn primary sm" href="${dlHref}" download="${escHtml(it.name)}">下载</a>
      </div>`;
    }).join('');
    listEl.querySelectorAll('[data-dir-path]').forEach((el) => {
      el.addEventListener('click', () => loadMacFiles(el.dataset.dirScope || currentScope, el.dataset.dirPath || ''));
    });
  }catch(err){
    listEl.innerHTML = '<div class="empty">读取失败：' + escHtml(err && err.message ? err.message : String(err)) + '</div>';
  }
}
</script>
</body>
</html>"""

        return (
            tpl.replace("__ALIAS__", alias_esc)
            .replace("__LAN_DIRECT_BASE__", lan_direct_base)
            .replace("__IS_HOTSPOT__", hotspot_flag)
            .replace("__RECV_DISPLAY__", recv_display)
            .replace("__SHARE_COUNT__", str(share_count))
        )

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
            "receive_root_display": _display_home_path(self.receive_root),
            "hotspot_direct": _is_direct_hotspot_ip(lan_ip),
            "web_url": f"{self.protocol}://{lan_ip}:{self.bound_port}/",
            "peers": self.list_peers(),
            "pending_incoming": self.list_pending_incoming(),
            "share": self.get_share_status(),
            "history": [h.to_dict() for h in reversed(self._history[-30:])],
            "error": self._last_error,
        }
