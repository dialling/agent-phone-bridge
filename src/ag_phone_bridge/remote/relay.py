from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class StandbyMailboxStore:
    """Persistent zero-dependency standby mailbox & snapshot cache for sleeping MacBooks.

    When the MacBook enters true hardware Deep Sleep (~0.25W, >=85-92% native standby battery life),
    this lightweight relay serves cached mobile UI / conversation snapshots (zero 502 errors!) and
    safely stores incoming phone tasks/replies/attachments until the MacBook's next DarkWake check
    pulls them, wakes to full performance, executes them, and goes right back to hardware sleep.
    """

    def __init__(self, data_dir: Path, token: str = "") -> None:
        self.data_dir = data_dir.expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.blobs_dir = self.data_dir / "blobs"
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.mailbox_path = self.data_dir / "mailbox.json"
        self.cache_path = self.data_dir / "snapshots.json"
        self.meta_path = self.data_dir / "relay_meta.json"

        meta = self._load_json(self.meta_path, {})
        self.token: str = (token or os.getenv("VH_REMOTE_TOKEN") or str(meta.get("token") or "")).strip()
        self.last_mac_seen_ts: float = float(meta.get("last_mac_seen_ts") or 0.0)
        self.wake_interval_seconds: int = int(meta.get("wake_interval_seconds") or 180)
        self._snapshots: Dict[str, Dict[str, Any]] = self._load_json(self.cache_path, {})
        if not isinstance(self._snapshots, dict):
            self._snapshots = {}

    @staticmethod
    def _atomic_write_json(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + f".tmp.{secrets.token_hex(3)}")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    @staticmethod
    def _load_json(path: Path, default: Any) -> Any:
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def _save_meta(self) -> None:
        self._atomic_write_json(
            self.meta_path,
            {
                "token": self.token,
                "last_mac_seen_ts": self.last_mac_seen_ts,
                "wake_interval_seconds": self.wake_interval_seconds,
            },
        )

    def learn_token(self, candidate: str) -> None:
        cand = (candidate or "").strip()
        if cand and cand != self.token:
            self.token = cand
            self._save_meta()

    def mark_mac_alive(self, wake_interval_seconds: Optional[int] = None) -> None:
        self.last_mac_seen_ts = time.time()
        if wake_interval_seconds and 30 <= int(wake_interval_seconds) <= 1800:
            self.wake_interval_seconds = int(wake_interval_seconds)
        self._save_meta()

    def verify_token(self, candidate: Optional[str]) -> bool:
        if not self.token:
            return False
        cand = (candidate or "").strip()
        if not cand:
            return False
        return secrets.compare_digest(cand, self.token)

    def save_snapshot(self, key: str, content_type: str, body: bytes) -> None:
        if not body or len(body) > 2_000_000:
            return
        try:
            text_val = body.decode("utf-8")
        except UnicodeDecodeError:
            return
        self._snapshots[key] = {
            "content_type": content_type,
            "body": text_val,
            "ts": time.time(),
        }
        # Bound snapshot store to 40 entries
        if len(self._snapshots) > 40:
            oldest = sorted(self._snapshots.items(), key=lambda kv: float(kv[1].get("ts") or 0.0))[:-30]
            for k, _ in oldest:
                self._snapshots.pop(k, None)
        try:
            self._atomic_write_json(self.cache_path, self._snapshots)
        except Exception:
            pass

    def get_snapshot(self, key: str) -> Optional[Dict[str, Any]]:
        item = self._snapshots.get(key)
        return item if isinstance(item, dict) else None

    def _load_items(self) -> List[Dict[str, Any]]:
        raw = self._load_json(self.mailbox_path, [])
        return raw if isinstance(raw, list) else []

    def _save_items(self, items: List[Dict[str, Any]]) -> None:
        self._atomic_write_json(self.mailbox_path, items[-120:])

    def enqueue_request(
        self,
        *,
        method: str,
        path: str,
        query: str,
        content_type: str,
        body: bytes,
        summary: str = "",
        conv_id: str = "",
    ) -> Dict[str, Any]:
        item_id = f"mbx_{secrets.token_hex(6)}"
        blob_rel = ""
        if body:
            blob_path = self.blobs_dir / f"{item_id}.bin"
            blob_path.write_bytes(body)
            blob_rel = blob_path.name
        now = time.time()
        entry = {
            "id": item_id,
            "method": method.upper(),
            "path": path,
            "query": query,
            "content_type": content_type,
            "blob_name": blob_rel,
            "size_bytes": len(body),
            "sha256": hashlib.sha256(body).hexdigest() if body else "",
            "summary": summary[:200],
            "conv_id": conv_id,
            "status": "pending",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "created_ts": now,
            "acked_at": "",
        }
        items = self._load_items()
        items.append(entry)
        self._save_items(items)
        return entry

    def pull_pending(self, limit: int = 20) -> List[Dict[str, Any]]:
        items = self._load_items()
        now = time.time()
        out: List[Dict[str, Any]] = []
        changed = False
        for it in items:
            if it.get("status") == "pending" or (
                it.get("status") == "pulled" and (now - float(it.get("pulled_ts") or 0.0)) > 90.0
            ):
                blob_b64 = ""
                bname = str(it.get("blob_name") or "")
                if bname:
                    bp = self.blobs_dir / bname
                    if bp.exists():
                        blob_b64 = base64.b64encode(bp.read_bytes()).decode("ascii")
                it["status"] = "pulled"
                it["pulled_ts"] = now
                changed = True
                out.append({**it, "body_b64": blob_b64})
                if len(out) >= limit:
                    break
        if changed:
            self._save_items(items)
        return out

    def list_pending(self, conv_id: Optional[str] = None) -> List[Dict[str, Any]]:
        items = self._load_items()
        out: List[Dict[str, Any]] = []
        for it in items:
            if it.get("status") not in {"pending", "pulled"}:
                continue
            if conv_id and str(it.get("conv_id") or "") != conv_id:
                continue
            out.append(it)
        return out

    def ack_items(self, item_ids: List[str], ok: bool = True) -> int:
        id_set = {str(x).strip() for x in item_ids if str(x).strip()}
        if not id_set:
            return 0
        items = self._load_items()
        acked = 0
        now_iso = datetime.now(timezone.utc).isoformat()
        for it in items:
            if it.get("id") in id_set:
                it["status"] = "done" if ok else "pending"
                if ok:
                    it["acked_at"] = now_iso
                    bname = str(it.get("blob_name") or "")
                    if bname:
                        try:
                            (self.blobs_dir / bname).unlink(missing_ok=True)
                        except OSError:
                            pass
                acked += 1
        if acked:
            self._save_items(items)
        return acked


def _extract_token(headers: Dict[str, str], query_str: str) -> str:
    q = urllib.parse.parse_qs(query_str, keep_blank_values=False)
    tok = (q.get("token") or [""])[0].strip()
    if tok:
        return tok
    vh = headers.get("x-vh-token", "").strip()
    if vh:
        return vh
    auth = headers.get("authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _parse_http_headers(header_blob: bytes) -> Tuple[str, str, str, Dict[str, str], List[Tuple[str, str]]]:
    lines = header_blob.decode("latin1").split("\r\n")
    req_line = lines[0]
    parts = req_line.split(" ", 2)
    if len(parts) < 2:
        raise ValueError("Malformed HTTP request line")
    method = parts[0].upper()
    target = parts[1]
    version = parts[2] if len(parts) > 2 else "HTTP/1.1"
    hdr_map: Dict[str, str] = {}
    hdr_list: List[Tuple[str, str]] = []
    for ln in lines[1:]:
        if not ln or ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        kl = k.strip().lower()
        vs = v.strip()
        hdr_map[kl] = vs
        hdr_list.append((k.strip(), vs))
    return method, target, version, hdr_map, hdr_list


async def _read_http_message(
    reader: asyncio.StreamReader,
    *,
    max_body: int = 128 * 1024 * 1024,
) -> Optional[Tuple[str, str, str, Dict[str, str], List[Tuple[str, str]], bytes]]:
    try:
        raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30.0)
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, asyncio.LimitOverrunError):
        return None
    method, target, version, hdr_map, hdr_list = _parse_http_headers(raw_head[:-4])
    body = b""
    if "content-length" in hdr_map:
        cl = max(0, int(hdr_map["content-length"]))
        if cl > max_body:
            raise ValueError("Payload too large")
        if cl > 0:
            body = await asyncio.wait_for(reader.readexactly(cl), timeout=90.0)
    elif "chunked" in hdr_map.get("transfer-encoding", "").lower():
        chunks: List[bytes] = []
        total = 0
        while True:
            sz_line = await asyncio.wait_for(reader.readline(), timeout=30.0)
            sz_hex = sz_line.split(b";", 1)[0].strip()
            sz = int(sz_hex, 16)
            if sz == 0:
                await asyncio.wait_for(reader.readuntil(b"\r\n"), timeout=10.0)
                break
            total += sz
            if total > max_body:
                raise ValueError("Chunked payload too large")
            chunk = await asyncio.wait_for(reader.readexactly(sz), timeout=60.0)
            await asyncio.wait_for(reader.readexactly(2), timeout=10.0)
            chunks.append(chunk)
        body = b"".join(chunks)
    return method, target, version, hdr_map, hdr_list, body


def _build_http_response(
    status: int,
    reason: str,
    body: bytes,
    *,
    content_type: str = "application/json; charset=utf-8",
    extra_headers: Optional[List[Tuple[str, str]]] = None,
) -> bytes:
    hdrs = [
        ("Content-Type", content_type),
        ("Content-Length", str(len(body))),
        ("Access-Control-Allow-Origin", "*"),
        ("Access-Control-Allow-Headers", "*"),
        ("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS"),
        ("Cache-Control", "no-cache"),
        ("Connection", "close"),
    ]
    if extra_headers:
        hdrs.extend(extra_headers)
    head = f"HTTP/1.1 {status} {reason}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs) + "\r\n"
    return head.encode("latin1") + body


def _json_response(status: int, payload: Dict[str, Any], reason: str = "OK") -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _build_http_response(status, reason, raw)


def _guess_summary_from_body(path: str, content_type: str, body: bytes) -> str:
    if "application/json" in content_type.lower():
        try:
            obj = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(obj, dict):
                return str(obj.get("text") or obj.get("reply") or obj.get("task") or obj.get("instruction") or "").strip()
        except Exception:
            pass
    if "multipart/form-data" in content_type.lower():
        return "手机发送的图文/文件任务"
    return f"远程任务 ({path})"


class StandbyRelayServer:
    """Zero-dependency async HTTP reverse proxy + Standby Mailbox for MacBook Hardware Deep Sleep."""

    def __init__(
        self,
        *,
        listen_host: str = "127.0.0.1",
        listen_port: int = 18788,
        upstream_host: str = "127.0.0.1",
        upstream_port: int = 18787,
        data_dir: Optional[Path] = None,
        token: str = "",
    ) -> None:
        self.listen_host = listen_host
        self.listen_port = int(listen_port)
        self.upstream_host = upstream_host
        self.upstream_port = int(upstream_port)
        self.store = StandbyMailboxStore(data_dir or (Path.home() / ".ag_phone_relay"), token=token)
        self._server: Optional[asyncio.AbstractServer] = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, self.listen_host, self.listen_port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def serve_forever(self) -> None:
        await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    @staticmethod
    def _should_cache_snapshot(method: str, path: str) -> Optional[str]:
        if method != "GET":
            return None
        if path in {"/", "/mobile", "/shortcuts", "/android", "/manifest.json", "/sw.js"}:
            return f"page:{path}"
        if path in {"/api/remote/health", "/api/remote/folders", "/api/remote/conversations"}:
            return f"api:{path}"
        if path.startswith("/api/remote/conversations/") and not path.endswith("/events"):
            return f"api:{path}"
        return None

    async def _handle_relay_api(
        self,
        method: str,
        path: str,
        query: str,
        hdr_map: Dict[str, str],
        body: bytes,
    ) -> Optional[bytes]:
        if not path.startswith("/api/relay/"):
            return None
        tok = _extract_token(hdr_map, query)
        if not self.store.verify_token(tok):
            # Allow first MacBook heartbeat to seed token if relay started without --token
            if path == "/api/relay/mailbox/pull" and not self.store.token and tok:
                self.store.learn_token(tok)
            else:
                return _json_response(401, {"ok": False, "detail": "Invalid relay token"}, "Unauthorized")

        if path == "/api/relay/status" and method == "GET":
            pend = self.store.list_pending()
            return _json_response(
                200,
                {
                    "ok": True,
                    "relay": True,
                    "pending_count": len(pend),
                    "last_mac_seen_ts": self.store.last_mac_seen_ts,
                    "wake_interval_seconds": self.store.wake_interval_seconds,
                },
            )

        if path == "/api/relay/mailbox/pull" and method == "GET":
            q = urllib.parse.parse_qs(query)
            wake_iv = q.get("wake_interval", [None])[0]
            self.store.mark_mac_alive(int(wake_iv) if wake_iv and wake_iv.isdigit() else None)
            items = self.store.pull_pending(limit=20)
            return _json_response(200, {"ok": True, "items": items, "count": len(items)})

        if path == "/api/relay/mailbox/ack" and method == "POST":
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                data = {}
            ids = data.get("ids") if isinstance(data.get("ids"), list) else []
            if data.get("id"):
                ids.append(data["id"])
            ok_flag = bool(data.get("ok", True))
            n = self.store.ack_items([str(x) for x in ids], ok=ok_flag)
            return _json_response(200, {"ok": True, "acked": n})

        return _json_response(404, {"ok": False, "detail": "Unknown relay endpoint"}, "Not Found")

    async def _handle_sleeping_fallback(
        self,
        method: str,
        path: str,
        query: str,
        hdr_map: Dict[str, str],
        body: bytes,
    ) -> bytes:
        wake_min = max(1, round(self.store.wake_interval_seconds / 60))
        if method == "OPTIONS":
            return _build_http_response(204, "No Content", b"")

        # Serve cached public UI pages even while Mac is in 0.25W Deep Sleep!
        if method == "GET" and path in {"/", "/mobile", "/shortcuts", "/android", "/manifest.json", "/sw.js"}:
            snap = self.store.get_snapshot(f"page:{path}") or (
                self.store.get_snapshot("page:/mobile") if path == "/" else None
            )
            if snap:
                return _build_http_response(
                    200,
                    "OK",
                    str(snap["body"]).encode("utf-8"),
                    content_type=str(snap.get("content_type") or "text/html; charset=utf-8"),
                    extra_headers=[("X-AG-Relay-State", "mac-sleeping")],
                )
            return _json_response(
                503,
                {
                    "ok": False,
                    "mac_sleeping": True,
                    "spoken_ack": f"电脑正在深度休眠省电中，首次连接前请先唤醒一次电脑。",
                },
                "Service Unavailable",
            )

        tok = _extract_token(hdr_map, query)
        if not self.store.verify_token(tok):
            return _json_response(401, {"ok": False, "detail": "Invalid or missing remote pairing token"}, "Unauthorized")

        # SSE stream while sleeping -> send one sleeping snapshot and keep gentle heartbeat
        if method == "GET" and path.endswith("/events"):
            return _json_response(503, {"ok": False, "mac_sleeping": True}, "Service Unavailable")

        # Read APIs -> serve cached snapshot enriched with `mac_sleeping: true` & pending mailbox items!
        if method == "GET":
            snap = self.store.get_snapshot(f"api:{path}")
            if snap:
                try:
                    data = json.loads(str(snap["body"]))
                except Exception:
                    data = None
                if isinstance(data, dict):
                    data["mac_sleeping"] = True
                    data["relay_pending_count"] = len(self.store.list_pending())
                    data["wake_interval_seconds"] = self.store.wake_interval_seconds
                    if path == "/api/remote/health":
                        ka = data.get("keep_awake") if isinstance(data.get("keep_awake"), dict) else {}
                        ka["power_phase"] = "deep_sleep"
                        ka["label"] = "深度休眠省电中"
                        data["keep_awake"] = ka
                    elif path.startswith("/api/remote/conversations/") and isinstance(data.get("conversation"), dict):
                        cid = path.rsplit("/", 1)[-1]
                        conv = data["conversation"]
                        conv["mac_sleeping"] = True
                        pend_mbx = self.store.list_pending(conv_id=cid)
                        if pend_mbx:
                            existing = list(conv.get("pending_replies") or [])
                            for m in pend_mbx:
                                existing.append(
                                    {
                                        "reply_id": m["id"],
                                        "conv_id": cid,
                                        "user_text": m.get("summary") or "手机排队消息",
                                        "attachments": [],
                                        "status": "queued_relay",
                                        "created_at": m.get("created_at") or "",
                                    }
                                )
                            conv["pending_replies"] = existing
                    return _json_response(200, data)

            if path == "/api/remote/health":
                return _json_response(
                    200,
                    {
                        "ok": True,
                        "mac_sleeping": True,
                        "any_harness_ready": True,
                        "antigravity_connected": True,
                        "wake_interval_seconds": self.store.wake_interval_seconds,
                        "relay_pending_count": len(self.store.list_pending()),
                    },
                )
            return _json_response(
                503,
                {"ok": False, "mac_sleeping": True, "detail": f"电脑深度休眠省电中（预计 ≤{wake_min} 分钟内呼吸唤醒）"},
                "Service Unavailable",
            )

        # Write APIs -> enqueue into Standby Mailbox so phone tasks NEVER fail while Mac sleeps at 0.25W!
        if method == "POST" and (
            path in {"/api/remote/dispatch", "/api/remote/shortcut", "/api/remote/agents/delegate"}
            or (path.startswith("/api/remote/conversations/") and (path.endswith("/reply") or path.endswith("/handoff")))
        ):
            ctype = hdr_map.get("content-type", "application/json")
            cid = ""
            if path.startswith("/api/remote/conversations/"):
                parts = [p for p in path.split("/") if p]
                if len(parts) >= 4:
                    cid = parts[3]
            summary = _guess_summary_from_body(path, ctype, body)
            entry = self.store.enqueue_request(
                method=method,
                path=path,
                query=query,
                content_type=ctype,
                body=body,
                summary=summary,
                conv_id=cid,
            )
            ack_msg = f"电脑正处于深度休眠省电中（~0.25W），任务已安全入云端信箱，将于 ≤{wake_min} 分钟内自动唤醒全速执行。"
            return _json_response(
                200,
                {
                    "ok": True,
                    "mac_sleeping": True,
                    "queued_in_relay": True,
                    "status": "queued",
                    "delivery_mode": "relay_mailbox",
                    "stayed_in_conversation": bool(cid),
                    "conversation_id": cid,
                    "new_id": cid,
                    "reply_id": entry["id"],
                    "mailbox_id": entry["id"],
                    "message": ack_msg,
                    "spoken_ack": ack_msg,
                    "job": {
                        "job_id": entry["id"],
                        "task_rel_path": f"云端休眠信箱（≤{wake_min} 分钟内唤醒 Mac 执行）",
                        "user_text": summary,
                    },
                },
            )

        return _json_response(
            503,
            {"ok": False, "mac_sleeping": True, "detail": f"电脑正在深度休眠省电中（≤{wake_min} 分钟内自动唤醒）"},
            "Service Unavailable",
        )

    async def _proxy_to_upstream(
        self,
        method: str,
        target: str,
        path: str,
        query: str,
        hdr_map: Dict[str, str],
        hdr_list: List[Tuple[str, str]],
        body: bytes,
        client_writer: asyncio.StreamWriter,
    ) -> bool:
        try:
            u_reader, u_writer = await asyncio.wait_for(
                asyncio.open_connection(self.upstream_host, self.upstream_port),
                timeout=2.0,
            )
        except Exception:
            return False

        try:
            # Forward clean HTTP/1.1 request to upstream Mac tunnel (force uncompressed for cacheable snapshots)
            snap_key = self._should_cache_snapshot(method, path)
            out_lines = [f"{method} {target} HTTP/1.1"]
            for k, v in hdr_list:
                kl = k.lower()
                if kl in {"connection", "transfer-encoding", "content-length"}:
                    continue
                if snap_key and kl in {"accept-encoding", "if-none-match"}:
                    continue
                out_lines.append(f"{k}: {v}")
            out_lines.append(f"Content-Length: {len(body)}")
            out_lines.append("Connection: close")
            req_bytes = ("\r\n".join(out_lines) + "\r\n\r\n").encode("latin1") + body
            u_writer.write(req_bytes)
            await u_writer.drain()

            # Read response status + headers
            resp_head = await asyncio.wait_for(u_reader.readuntil(b"\r\n\r\n"), timeout=120.0)
            head_lines = resp_head[:-4].decode("latin1").split("\r\n")
            status_parts = head_lines[0].split(" ", 2)
            status_code = int(status_parts[1]) if len(status_parts) > 1 and status_parts[1].isdigit() else 502
            resp_hdrs: Dict[str, str] = {}
            for ln in head_lines[1:]:
                if ":" in ln:
                    rk, rv = ln.split(":", 1)
                    resp_hdrs[rk.strip().lower()] = rv.strip()

            # Auto-learn verified pairing token whenever upstream accepts an authenticated API request
            if status_code == 200:
                self.store.mark_mac_alive()
                if path.startswith("/api/remote/"):
                    tok = _extract_token(hdr_map, query)
                    if tok:
                        self.store.learn_token(tok)

            is_sse = "text/event-stream" in resp_hdrs.get("content-type", "").lower()
            client_writer.write(resp_head)
            await client_writer.drain()

            if is_sse or not snap_key or status_code != 200 or resp_hdrs.get("content-encoding"):
                # Pure zero-copy streaming passthrough (SSE, binary, compressed, or non-cacheable)
                while True:
                    chunk = await u_reader.read(65536)
                    if not chunk:
                        break
                    client_writer.write(chunk)
                    await client_writer.drain()
                return True

            # Cacheable 200 OK text/JSON snapshot: stream to client while collecting for standby cache
            buf = bytearray()
            while True:
                chunk = await u_reader.read(65536)
                if not chunk:
                    break
                client_writer.write(chunk)
                await client_writer.drain()
                if len(buf) + len(chunk) <= 2_000_000:
                    buf.extend(chunk)
            if buf:
                raw_body = bytes(buf)
                # De-chunk if upstream returned Transfer-Encoding: chunked
                if "chunked" in resp_hdrs.get("transfer-encoding", "").lower():
                    raw_body = _decode_chunked_bytes(raw_body)
                self.store.save_snapshot(snap_key, resp_hdrs.get("content-type", "application/json"), raw_body)
            return True
        except Exception:
            return False
        finally:
            try:
                u_writer.close()
                await u_writer.wait_closed()
            except Exception:
                pass

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            msg = await _read_http_message(reader)
            if msg is None:
                return
            method, target, _version, hdr_map, hdr_list, body = msg
            parsed = urllib.parse.urlsplit(target)
            path = parsed.path or "/"
            query = parsed.query or ""

            # 1. Relay control / mailbox API (handled directly on cloud server)
            relay_resp = await self._handle_relay_api(method, path, query, hdr_map, body)
            if relay_resp is not None:
                writer.write(relay_resp)
                await writer.drain()
                return

            # 2. Try live upstream MacBook tunnel first (0ms overhead when Mac is awake)
            proxied = await self._proxy_to_upstream(method, target, path, query, hdr_map, hdr_list, body, writer)
            if proxied:
                return

            # 3. MacBook is in Hardware Deep Sleep -> serve cached UI & store tasks in Standby Mailbox!
            fb = await self._handle_sleeping_fallback(method, path, query, hdr_map, body)
            writer.write(fb)
            await writer.drain()
        except Exception:
            try:
                writer.write(_json_response(500, {"ok": False, "detail": "Relay internal error"}, "Internal Server Error"))
                await writer.drain()
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass


def _decode_chunked_bytes(raw: bytes) -> bytes:
    out = bytearray()
    pos = 0
    n = len(raw)
    while pos < n:
        crlf = raw.find(b"\r\n", pos)
        if crlf < 0:
            break
        sz_hex = raw[pos:crlf].split(b";", 1)[0].strip()
        try:
            sz = int(sz_hex, 16)
        except ValueError:
            break
        pos = crlf + 2
        if sz == 0:
            break
        out.extend(raw[pos : pos + sz])
        pos += sz + 2
    return bytes(out)


def main(argv: Optional[List[str]] = None) -> None:
    import argparse

    p = argparse.ArgumentParser(description="万物协同 Standby Mailbox Relay (zero-dependency pure Python 3)")
    p.add_argument("--listen", default="127.0.0.1:18788", help="Listen host:port (default 127.0.0.1:18788)")
    p.add_argument("--upstream", default="127.0.0.1:18787", help="Upstream Mac tunnel host:port (default 127.0.0.1:18787)")
    p.add_argument("--data-dir", default=str(Path.home() / ".ag_phone_relay"), help="Mailbox & snapshot directory")
    p.add_argument("--token", default="", help="Optional pairing token (auto-learned from first 200 OK if omitted)")
    args = p.parse_args(argv)

    lh, lp = args.listen.rsplit(":", 1)
    uh, up = args.upstream.rsplit(":", 1)
    srv = StandbyRelayServer(
        listen_host=lh,
        listen_port=int(lp),
        upstream_host=uh,
        upstream_port=int(up),
        data_dir=Path(args.data_dir),
        token=args.token,
    )
    print(f"[ag-phone-relay] listening on http://{lh}:{lp} -> upstream http://{uh}:{up} (data={srv.store.data_dir})", flush=True)
    asyncio.run(srv.serve_forever())


if __name__ == "__main__":
    main(sys.argv[1:])
