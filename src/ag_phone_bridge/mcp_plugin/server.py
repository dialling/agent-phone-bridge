from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sys
import time
import urllib.parse
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from mcp import types
from mcp.server.mcpserver import MCPServer

from ag_phone_bridge.phone import USBPhoneBridge, USBPhoneError
from ag_phone_bridge.remote.net import get_lan_ip
from ag_phone_bridge.sandbox import TaskFolderError, TaskFolderManager

APP_URI = "ui://phone-bridge/panel.html"

PANE_META: Dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "万物协同"},
            {"type": "global", "title": "万物协同"},
        ]
    },
}

APP_ONLY_META: Dict[str, Any] = {"ui": {"visibility": ["app"]}}

_DEVICE_TTL_SECONDS = 12.0
_GATEWAY_TTL_SECONDS = 12.0
_SNAPSHOT_TTL_SECONDS = 8.0


def _resolve_workspace(workspace_root: Optional[str] = None) -> Path:
    if workspace_root and workspace_root.strip():
        return Path(workspace_root).expanduser().resolve()
    env_ws = os.getenv("AG_PHONE_WORKSPACE_ROOT", "").strip()
    if env_ws:
        return Path(env_ws).expanduser().resolve()
    return Path.cwd().resolve()


def _resolve_sandbox_root(ws: Path, explicit_workspace: Optional[str] = None) -> Optional[Path]:
    env_sb = os.getenv("VH_SANDBOX_ROOT", "").strip() or os.getenv("AG_PHONE_SANDBOX_ROOT", "").strip()
    if env_sb:
        p = Path(env_sb).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p
    if explicit_workspace and explicit_workspace.strip():
        return None
    p = (Path.home() / "Antigravity-Phone-Sandbox").resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def _result(summary_text: str, payload: Dict[str, Any], is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=summary_text)],
        structured_content=payload,
        is_error=is_error,
    )


def _read_pairing_config_fast(ws: Path) -> tuple[str, str]:
    """Read `(pairing_token, public_base_url)` from `.harness/remote_bridge.json` in <0.1ms and sync live AGY env."""
    cfg_path = ws / ".harness" / "remote_bridge.json"
    data: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}

    env_tok = os.getenv("VH_REMOTE_TOKEN", "").strip()
    tok = env_tok or str(data.get("pairing_token") or "").strip()
    public_url = (os.getenv("AG_PHONE_PUBLIC_URL") or str(data.get("public_base_url") or "")).strip().rstrip("/")
    dirty = False

    if not tok:
        tok = secrets.token_urlsafe(18)
        data["pairing_token"] = tok
        data.setdefault("workspace_root", str(ws))
        dirty = True

    # Auto-sync fresh Antigravity LS credentials if present in MCP server env
    env_ls = os.getenv("ANTIGRAVITY_LS_ADDRESS", "").strip()
    env_csrf = os.getenv("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if env_ls and env_csrf and (data.get("ls_address") != env_ls or data.get("csrf_token") != env_csrf):
        data["ls_address"] = env_ls
        data["csrf_token"] = env_csrf
        dirty = True

    if dirty:
        try:
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                cfg_path.chmod(0o600)
            except Exception:
                pass
        except Exception:
            pass
    return tok, public_url


async def _check_gateway_fast(port: int, timeout: float = 0.08) -> bool:
    """Check whether the local remote gateway is listening on 127.0.0.1:<port> in <1ms using raw TCP."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout=timeout)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True
    except Exception:
        return False


def create_mcp_server(default_workspace_root: Optional[Path] = None) -> MCPServer:
    """Antigravity Phone Bridge MCP Server: Type-C Multi-App Phone Reader + Pairing QR + Isolated Sandbox Tasks."""
    if default_workspace_root is not None:
        os.environ.setdefault("AG_PHONE_WORKSPACE_ROOT", str(default_workspace_root.resolve()))

    # Immediately sync live Antigravity LS port/CSRF into `.harness/remote_bridge.json` on MCP startup
    try:
        _read_pairing_config_fast(_resolve_workspace(None))
    except Exception:
        pass

    phone = USBPhoneBridge()
    stream_mgr_holder: Dict[str, Any] = {"mgr": None}

    def _get_stream_mgr() -> Any:
        if stream_mgr_holder["mgr"] is None:
            from ag_phone_bridge.phone.live_stream import PhoneLiveStreamManager

            stream_mgr_holder["mgr"] = PhoneLiveStreamManager(phone)
        return stream_mgr_holder["mgr"]

    # In-memory caches for <1ms zero-I/O panel open + SSR boot injection + instant SWR file browsing
    html_cache: Dict[str, Any] = {"path": "", "mtime_ns": 0, "content": ""}
    device_cache: Dict[str, Any] = {"devices": [], "ts": 0.0, "inflight": None}
    qr_cache: Dict[str, str] = {}
    gateway_cache: Dict[int, tuple[bool, float]] = {}
    snapshot_cache: Dict[str, Any] = {"data": None, "boot_json": "null", "ts": 0.0, "inflight": None}
    file_list_cache: Dict[tuple[Any, ...], tuple[str, Dict[str, Any], float]] = {}
    filter_cache: Dict[str, tuple[Dict[str, Any], float]] = {}
    preview_cache: Dict[str, Dict[str, Any]] = {}
    http_client_holder: Dict[str, Any] = {"client": None}

    def _get_http_client() -> Any:
        import httpx

        c = http_client_holder.get("client")
        if c is None or getattr(c, "is_closed", False):
            c = httpx.AsyncClient(
                trust_env=False,
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            )
            http_client_holder["client"] = c
        return c

    def _get_panel_html_cached() -> str:
        override = os.getenv("AG_PHONE_PANEL_HTML", "").strip()
        path = Path(override).expanduser() if override else (Path(__file__).parent / "panel.html")
        try:
            stat = path.stat()
        except OSError:
            return html_cache["content"] or "<!doctype html><html><body><p>panel.html not built</p></body></html>"
        p_str = str(path)
        if html_cache["path"] == p_str and html_cache["mtime_ns"] == stat.st_mtime_ns and html_cache["content"]:
            return html_cache["content"]
        text = path.read_text(encoding="utf-8")
        html_cache.update({"path": p_str, "mtime_ns": stat.st_mtime_ns, "content": text})
        return text

    def _get_qr_cached(content: str) -> str:
        svg = qr_cache.get(content)
        if svg is not None:
            return svg
        from ag_phone_bridge.remote.android_builder import make_qr_svg

        svg = make_qr_svg(content)
        if len(qr_cache) > 64:
            qr_cache.clear()
        qr_cache[content] = svg
        return svg

    async def _refresh_devices_singleflight() -> List[Dict[str, Any]]:
        inflight = device_cache.get("inflight")
        if inflight is not None and not inflight.done():
            return await inflight

        async def _scan() -> List[Dict[str, Any]]:
            try:
                prev_serials = tuple((d.get("serial"), d.get("state")) for d in device_cache.get("devices") or [])
                devs = await phone.detect_devices()
                data = [d.to_dict() for d in devs]
                next_serials = tuple((d.get("serial"), d.get("state")) for d in data)
                if next_serials != prev_serials:
                    file_list_cache.clear()
                    filter_cache.clear()
                device_cache["devices"] = data
                device_cache["ts"] = time.monotonic()
                return data
            finally:
                device_cache["inflight"] = None

        task = asyncio.create_task(_scan())
        device_cache["inflight"] = task
        return await task

    def _schedule_device_refresh() -> None:
        inflight = device_cache.get("inflight")
        if inflight is None or inflight.done():
            asyncio.create_task(_refresh_devices_singleflight())

    async def _is_gateway_running(port: int, allow_cached: bool = True) -> bool:
        now = time.monotonic()
        if allow_cached:
            cached = gateway_cache.get(port)
            if cached and (now - cached[1]) < _GATEWAY_TTL_SECONDS:
                return cached[0]
        ok = await _check_gateway_fast(port, timeout=0.08)
        gateway_cache[port] = (ok, time.monotonic())
        return ok

    async def _build_pairing_info(
        workspace_root: Optional[str] = None,
        custom_base_url: str = "",
        port: int = 8787,
        allow_cached_gw: bool = False,
    ) -> Dict[str, Any]:
        from ag_phone_bridge.remote.antigravity_bridge import PRIVACY_GUARANTEE, SERVER_MODE_ALIASES

        ws = _resolve_workspace(workspace_root)
        tok, persisted_public_url = _read_pairing_config_fast(ws)
        cfg_raw: Dict[str, Any] = {}
        cfg_file = ws / ".harness" / "remote_bridge.json"
        if cfg_file.exists():
            try:
                cfg_raw = json.loads(cfg_file.read_text(encoding="utf-8"))
            except Exception:
                cfg_raw = {}
        lan_ip = get_lan_ip()
        lan_url = f"http://{lan_ip}:{port}"
        official_url = (os.getenv("AG_PHONE_OFFICIAL_RELAY_URL") or str(cfg_raw.get("official_relay_url") or "")).strip().rstrip("/")
        custom_url = (os.getenv("AG_PHONE_CUSTOM_SERVER_URL") or str(cfg_raw.get("custom_server_url") or "")).strip().rstrip("/")
        raw_mode = (os.getenv("AG_PHONE_SERVER_MODE") or str(cfg_raw.get("server_mode") or "")).strip().lower()
        if raw_mode in SERVER_MODE_ALIASES:
            srv_mode = SERVER_MODE_ALIASES[raw_mode]
        elif persisted_public_url:
            srv_mode = "official_relay" if (official_url and persisted_public_url == official_url) else "custom_server"
            if srv_mode == "custom_server" and not custom_url:
                custom_url = persisted_public_url
        else:
            srv_mode = "lan"

        if custom_base_url.strip():
            base = custom_base_url.strip().rstrip("/")
        elif srv_mode == "lan":
            base = lan_url
        elif srv_mode == "official_relay":
            base = (official_url or persisted_public_url or lan_url).rstrip("/")
        else:
            base = (custom_url or persisted_public_url or lan_url).rstrip("/")

        mode_label = (
            "局域网直连（零服务器经过）"
            if srv_mode == "lan"
            else ("托管中继服务器（零数据留存）" if srv_mode == "official_relay" else "自有服务器（100% 自托管）")
        )
        server_config = {
            "mode": srv_mode,
            "mode_label": mode_label,
            "active_base_url": base,
            "lan_url": lan_url,
            "official_relay_url": official_url,
            "custom_server_url": custom_url,
            "uses_our_server": srv_mode == "official_relay",
            "zero_external_server": srv_mode == "lan",
            "privacy": PRIVACY_GUARANTEE,
        }
        q_tok = urllib.parse.quote(tok, safe="")

        iphone_url = f"{base}/shortcuts?token={q_tok}"
        android_url = f"{base}/android?token={q_tok}"
        mobile_url = f"{base}/mobile?token={q_tok}"

        gateway_running = await _is_gateway_running(port, allow_cached=allow_cached_gw)
        from ag_phone_bridge.harness_installer import detect_installed_harnesses

        return {
            "gateway_running": gateway_running,
            "base_url": base,
            "lan_ip": lan_ip,
            "port": port,
            "token": tok,
            "iphone_url": iphone_url,
            "android_url": android_url,
            "mobile_url": mobile_url,
            "iphone_qr_svg": _get_qr_cached(iphone_url),
            "android_qr_svg": _get_qr_cached(android_url),
            "mobile_qr_svg": _get_qr_cached(mobile_url),
            "server_config": server_config,
            "harnesses": detect_installed_harnesses(),
        }

    def _list_folders_fast(ws: Path, sb: Optional[Path]) -> List[Dict[str, Any]]:
        folders = []
        seen: set[str] = set()
        if sb is not None:
            for f in TaskFolderManager(sb, tasks_dir_name="").list_task_folders(limit=20):
                if f.folder_path not in seen:
                    seen.add(f.folder_path)
                    folders.append(f.to_dict())
        for f in TaskFolderManager(ws, tasks_dir_name="tasks").list_task_folders(limit=15):
            if f.folder_path not in seen:
                seen.add(f.folder_path)
                folders.append(f.to_dict())
        return folders[:25]

    async def _collect_dashboard(
        workspace_root: Optional[str] = None,
        *,
        fresh: bool = True,
        include_pairing: bool = False,
    ) -> Dict[str, Any]:
        ws = _resolve_workspace(workspace_root)
        sb = _resolve_sandbox_root(ws, explicit_workspace=workspace_root)
        now = time.monotonic()
        age = now - float(device_cache["ts"]) if device_cache["ts"] else float("inf")

        if fresh:
            devices = await _refresh_devices_singleflight()
            devices_stale = False
        else:
            devices = list(device_cache["devices"])
            devices_stale = age > _DEVICE_TTL_SECONDS
            if devices_stale:
                _schedule_device_refresh()

        from ag_phone_bridge.remote.power import KeepAwakeManager

        payload: Dict[str, Any] = {
            "workspace_root": str(ws),
            "sandbox_root": str(sb) if sb is not None else str((ws / "tasks").resolve()),
            "devices": devices,
            "devices_stale": devices_stale,
            "task_folders": _list_folders_fast(ws, sb),
            "keep_awake": KeepAwakeManager(ws).status(),
        }
        if include_pairing:
            payload["pairing"] = await _build_pairing_info(workspace_root=str(ws), allow_cached_gw=not fresh)
        return payload

    def _update_snapshot_cache(payload: Dict[str, Any]) -> None:
        safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
        snapshot_cache["data"] = payload
        snapshot_cache["boot_json"] = safe_json
        snapshot_cache["ts"] = time.monotonic()

    async def _refresh_snapshot_bg(fresh_devices: bool = True) -> None:
        inflight = snapshot_cache.get("inflight")
        if inflight is not None and not inflight.done():
            return

        async def _run() -> None:
            try:
                data = await _collect_dashboard(None, fresh=fresh_devices, include_pairing=True)
                _update_snapshot_cache(data)
            except Exception:
                pass
            finally:
                snapshot_cache["inflight"] = None

        snapshot_cache["inflight"] = asyncio.create_task(_run())

    def _sync_live_ag_env_to_bridge_config() -> None:
        """Persist Antigravity's injected env (`ANTIGRAVITY_LS_ADDRESS`/`CSRF_TOKEN`) into `.harness/remote_bridge.json`.

        Guarantees the background LaunchAgent remote gateway automatically picks up fresh credentials
        after every MacBook reboot or Antigravity restart without manual intervention.
        """
        ls_addr = (os.getenv("ANTIGRAVITY_LS_ADDRESS") or "").strip()
        csrf = (os.getenv("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
        proj_id = (os.getenv("ANTIGRAVITY_PROJECT_ID") or "").strip()
        if not (ls_addr and csrf):
            return
        try:
            ws = _resolve_workspace(None)
            cfg_path = (ws / ".harness" / "remote_bridge.json").resolve()
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            data: Dict[str, Any] = {}
            if cfg_path.exists():
                try:
                    loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        data = loaded
                except Exception:
                    pass
            changed = (data.get("ls_address") != ls_addr) or (data.get("csrf_token") != csrf)
            if proj_id and not data.get("project_id"):
                data["project_id"] = proj_id
                data["target_project_id"] = proj_id
                changed = True
            if changed:
                data["ls_address"] = ls_addr
                data["csrf_token"] = csrf
                tmp = cfg_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, cfg_path)
                try:
                    os.chmod(cfg_path, 0o600)
                except OSError:
                    pass
        except Exception:
            pass

    async def _warm_caches_bg() -> None:
        try:
            _sync_live_ag_env_to_bridge_config()
            _get_panel_html_cached()
            data = await _collect_dashboard(None, fresh=True, include_pairing=True)
            _update_snapshot_cache(data)
            # Pre-warm installed app chips & MTP directory handle table once on startup so first open is <1ms!
            ready_dev = next((d for d in (data.get("devices") or []) if d.get("state") == "ready"), None)
            if ready_dev and ready_dev.get("serial"):
                try:
                    ser = str(ready_dev["serial"])
                    fdata = await phone.discover_filters(serial=ser)
                    filter_cache[ser] = (fdata, time.monotonic())
                    filter_cache["_default_"] = (fdata, time.monotonic())
                except Exception:
                    pass
            # Keep RAM snapshot warm periodically without ever contending with active user USB clicks!
            while True:
                await asyncio.sleep(35.0)
                _sync_live_ag_env_to_bridge_config()
                usb_busy = phone.mtp._lock.locked() or phone.mtp.seconds_since_last_io() < 15.0
                data = await _collect_dashboard(None, fresh=not usb_busy, include_pairing=True)
                _update_snapshot_cache(data)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _desktop_reply_bridge_loop() -> None:
        """Antigravity-hosted desktop delivery worker: inherits Antigravity.app's macOS Accessibility trust
        so mobile replies from `:8787` gateway enter ANY original conversation directly without opening any sidebar!
        """
        from ag_phone_bridge.remote.desktop_sender import AntigravityDesktopSender

        sender = AntigravityDesktopSender()
        if not sender.is_available():
            return
        try:
            await sender.ensure_binary()
        except Exception:
            return

        br = _get_bridge(None)
        q_path = br.reply_queue_path
        last_mt = -1
        last_hb = 0.0
        try:
            br.register_desktop_bridge(available=True, pid=os.getpid(), capabilities=["antigravity", "workbuddy"])
            last_hb = time.monotonic()
            while True:
                now_m = time.monotonic()
                if (now_m - last_hb) >= 8.0:
                    br.register_desktop_bridge(available=True, pid=os.getpid(), capabilities=["antigravity", "workbuddy"])
                    last_hb = now_m
                try:
                    cur_mt = int(q_path.stat().st_mtime_ns) if q_path.exists() else 0
                except OSError:
                    cur_mt = 0
                if cur_mt != last_mt:
                    last_mt = cur_mt
                    while True:
                        claimed = br.claim_next_desktop_reply(worker_id=f"mcp_{os.getpid()}")
                        if claimed is None:
                            break
                        res = await sender.send_to_conversation(
                            conv_id=str(claimed.get("conv_id") or ""),
                            text=str(claimed.get("delivery_text") or claimed.get("user_text") or ""),
                            title=str(claimed.get("title") or ""),
                            send_mode=str(claimed.get("send_mode") or "auto"),
                            action=str(claimed.get("action") or "send"),
                        )
                        if res.get("ok"):
                            br.ack_pending_reply(claimed["reply_id"], ok=True, meta=res)
                        else:
                            br.ack_pending_reply(
                                claimed["reply_id"],
                                ok=False,
                                error=str(res.get("error") or "desktop_send_failed"),
                            )
                        try:
                            last_mt = int(q_path.stat().st_mtime_ns) if q_path.exists() else 0
                        except OSError:
                            pass
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    @asynccontextmanager
    async def _lifespan(_server: MCPServer):
        warm_task = asyncio.create_task(_warm_caches_bg())
        desktop_task = asyncio.create_task(_desktop_reply_bridge_loop())
        try:
            yield {}
        finally:
            warm_task.cancel()
            desktop_task.cancel()
            c = http_client_holder.get("client")
            if c is not None and not getattr(c, "is_closed", False):
                try:
                    await c.aclose()
                except Exception:
                    pass

    mcp = MCPServer("ag-phone-bridge", lifespan=_lifespan)

    def _active_folder_mgr(workspace_root: Optional[str] = None) -> TaskFolderManager:
        ws = _resolve_workspace(workspace_root)
        sb = _resolve_sandbox_root(ws, explicit_workspace=workspace_root)
        if sb is not None:
            return TaskFolderManager(sb, tasks_dir_name="")
        return TaskFolderManager(ws, tasks_dir_name="tasks")

    # ------------------------------------------------------------------
    # MCP App HTML Resource (`ui://phone-bridge/panel.html`)
    # ------------------------------------------------------------------
    @mcp.resource(
        APP_URI,
        name="Phone Bridge Panel",
        title="万物协同面板",
        description="Interactive side-pane MCP App for USB Type-C phone file bridging and isolated sandbox task folders.",
        mime_type="text/html;profile=mcp-app",
        meta={"ui": {"prefersBorder": False}},
    )
    def panel_html() -> str:
        tpl = _get_panel_html_cached()
        boot = snapshot_cache.get("boot_json") or "null"
        if "/*__BOOT__*/null" in tpl:
            return tpl.replace("/*__BOOT__*/null", boot, 1)
        return tpl

    @mcp.tool(
        name="open_phone_bridge_panel",
        title="万物协同",
        description=(
            "Open or refresh the 万物协同 (Phone Bridge) panel showing USB Type-C connected phones, pairing QR codes, "
            "and isolated sandbox task folders. Pass `conversation_id` when opening inside a conversation to bind mobile "
            "in-session replies directly to this conversation via app.sendMessage()."
        ),
        meta=PANE_META,
    )
    async def open_phone_bridge_panel(
        workspace_root: Optional[str] = None,
        conversation_id: Optional[str] = None,
    ) -> types.CallToolResult:
        # Pure-RAM 0-I/O instant snapshot (<0.2ms); refreshes asynchronously if stale.
        cached = snapshot_cache.get("data")
        if cached is not None and not workspace_root:
            if (time.monotonic() - float(snapshot_cache["ts"])) > _SNAPSHOT_TTL_SECONDS:
                await _refresh_snapshot_bg(fresh_devices=True)
            state = dict(cached)
        else:
            state = await _collect_dashboard(workspace_root, fresh=False, include_pairing=True)
            if not workspace_root:
                _update_snapshot_cache(state)
        bound_cid = (conversation_id or os.getenv("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
        if bound_cid:
            state["bound_conversation_id"] = bound_cid
        summary = (
            f"已打开万物协同面板（沙盘目录：{state['sandbox_root']}，"
            f"Type-C 手机：{len(state['devices'])} 台，沙盘任务：{len(state['task_folders'])} 个）。"
        )
        return _result(summary, state)

    # ------------------------------------------------------------------
    # Module 1 (Wired): USB Type-C Multi-Category Phone Reader
    # ------------------------------------------------------------------
    @mcp.tool(
        name="phone_detect_usb",
        title="检测已连接的手机（支持数据线与 Wi-Fi 无线）",
        description="Detect Android (USB ADB / Wi-Fi Wireless ADB / USB MTP) and iPhone/iPad (USB / Wi-Fi Sync usbmux) devices.",
    )
    async def phone_detect_usb() -> types.CallToolResult:
        devices_dicts = await _refresh_devices_singleflight()
        payload = {"connected": len(devices_dicts) > 0, "count": len(devices_dicts), "devices": devices_dicts}
        if not devices_dicts:
            txt = "未检测到已连接的手机。可插入数据线，或在同 Wi-Fi 下使用无线连接（Android 无线调试 / iPhone Wi-Fi 同步）。"
        else:
            desc = "；".join(f"{d['model']} [{d['platform']}/{d.get('connection','usb')}/{d['state']}] ({d['serial']})" for d in devices_dicts)
            txt = f"检测到 {len(devices_dicts)} 台已连接手机：{desc}"
        return _result(txt, payload)

    @mcp.tool(
        name="phone_connect_wireless",
        title="免数据线无线连接手机（扫码直连 / 连 Wi-Fi 自动连）",
        description=(
            "Cable-free wireless phone connection supporting two zero-typing modes: "
            "(1) QR code instant connect ('qr_start' / 'qr_status' / 'qr_stop' using official Android Wireless Debugging QR WIFI:T:ADB + camera quick-connect QR); "
            "(2) Same-Wi-Fi zero-click auto-connect & hotspot helper ('wifi_sync' / 'wifi_info' / 'wifi_save_profile' / 'wifi_open_sharing'). "
            "Also supports legacy 'discover' | 'pair' | 'connect' | 'tcpip_upgrade'."
        ),
    )
    async def phone_connect_wireless(
        action: str = "wifi_sync",
        connect_addr: str = "",
        pair_addr: str = "",
        pair_code: str = "",
        serial: Optional[str] = None,
        ssid: str = "",
        password: str = "",
        security: str = "WPA",
        force: bool = True,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        act = (action or "wifi_sync").strip().lower()
        # Prefer hot-reloaded :8787 gateway so desktop panel, MCP tools, and mobile web share ONE live wireless state
        proxied = await _live_stream_proxy(
            {
                "action": act,
                "connect_addr": connect_addr or ssid,
                "pair_addr": pair_addr,
                "pair_code": pair_code or password,
                "serial": serial,
                "ssid": ssid,
                "password": password,
                "security": security,
                "force": force,
                "include_preview": bool(force),
            },
            workspace_root=workspace_root,
            timeout=12.0,
        )
        if proxied is not None:
            if not proxied.get("ok"):
                return _result(str(proxied.get("error") or "无线连接操作失败"), proxied, is_error=True)
            if proxied.get("devices") and (act in {"qr_status", "wifi_sync", "discover", "pair", "connect", "tcpip_upgrade"}):
                if act != "qr_status" or proxied.get("status") == "connected":
                    device_cache["devices"] = proxied["devices"]
                    device_cache["ts"] = time.monotonic()
                    if proxied.get("auto_connected") or proxied.get("status") == "connected" or act in {"pair", "connect", "tcpip_upgrade"}:
                        file_list_cache.clear()
                        filter_cache.clear()
            return _result(str(proxied.get("message") or proxied.get("hint") or "ok"), proxied)

        try:
            if act == "qr_start":
                res = await phone.start_wireless_qr_pairing()
                # Also provide a normal-camera QR (works for iPhone & Android without Developer Mode!)
                ws = _resolve_workspace(workspace_root)
                tok, base = _read_pairing_config_fast(ws)
                if not base:
                    base = f"http://{get_lan_ip()}:8787"
                cam_url = f"{base.rstrip('/')}/mobile?token={urllib.parse.quote(tok, safe='')}" if (base and tok) else ""
                cam_qr_svg = ""
                if cam_url:
                    try:
                        cam_qr_svg = _get_qr_cached(cam_url)
                    except Exception:
                        pass
                res["camera_connect_url"] = cam_url
                res["camera_qr_svg"] = cam_qr_svg
                res["wifi_info"] = phone.get_wifi_bridge_info()
                return _result("已生成无线直连二维码，用手机扫码即可自动连上。", res)

            if act == "qr_status":
                res = await phone.get_wireless_qr_status()
                if res.get("status") == "connected" and res.get("devices"):
                    device_cache["devices"] = res["devices"]
                    device_cache["ts"] = time.monotonic()
                    file_list_cache.clear()
                    filter_cache.clear()
                return _result(str(res.get("message") or "等待扫码中"), res)

            if act == "qr_stop":
                res = await phone.stop_wireless_qr_pairing()
                return _result("已停止扫码等待", res)

            if act == "wifi_info":
                info = phone.get_wifi_bridge_info()
                return _result(str(info.get("mode_label") or "Wi-Fi 状态"), {"ok": True, "wifi_info": info})

            if act == "wifi_save_profile":
                info = phone.save_wifi_profile(ssid=ssid, password=password, security=security)
                return _result(
                    f"已生成 Wi-Fi「{ssid}」直连二维码，手机相机扫一下即可连上该 Wi-Fi 并自动连接电脑。" if ssid.strip() else "已清除保存的 Wi-Fi 信息",
                    {"ok": True, "wifi_info": info},
                )

            if act == "wifi_open_sharing":
                res = await phone.open_mac_internet_sharing()
                res["wifi_info"] = phone.get_wifi_bridge_info()
                return _result(str(res.get("hint") or res.get("error") or "已打开系统共享设置"), res, is_error=not res.get("ok"))

            if act in {"wifi_sync", "discover"}:
                res = await phone.wifi_auto_connect_tick(force=bool(force))
                if not res.get("throttled"):
                    device_cache["devices"] = res.get("devices") or []
                    device_cache["ts"] = time.monotonic()
                    if res.get("auto_connected"):
                        file_list_cache.clear()
                        filter_cache.clear()
                w_cnt = int(res.get("wireless_ready_count") or 0)
                txt = (
                    f"已通过 Wi-Fi 自动连上 {w_cnt} 台手机。"
                    if w_cnt
                    else "正在守候同 Wi-Fi 手机，连上同一 Wi-Fi 后将自动连接。"
                )
                return _result(txt, res)

            if act == "tcpip_upgrade":
                res = await phone.enable_adb_tcpip(serial=serial)
            else:
                res = await phone.pair_wireless_adb(
                    connect_addr=connect_addr,
                    pair_addr=pair_addr,
                    pair_code=pair_code,
                )
            device_cache["devices"] = res.get("devices") or []
            device_cache["ts"] = time.monotonic()
            file_list_cache.clear()
            filter_cache.clear()
            return _result(f"无线手机已连接就绪（{res.get('connected_addr') or 'Wi-Fi'}），现在可免数据线读取手机数据。", res)
        except USBPhoneError as exc:
            return _result(str(exc), {"ok": False, "error": str(exc)}, is_error=True)

    @mcp.tool(name="app_phone_wireless_action", meta=APP_ONLY_META)
    async def app_phone_wireless_action(
        action: str = "wifi_sync",
        connect_addr: str = "",
        pair_addr: str = "",
        pair_code: str = "",
        serial: Optional[str] = None,
        ssid: str = "",
        password: str = "",
        security: str = "WPA",
        force: bool = True,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        return await phone_connect_wireless(
            action=action,
            connect_addr=connect_addr,
            pair_addr=pair_addr,
            pair_code=pair_code,
            serial=serial,
            ssid=ssid,
            password=password,
            security=security,
            force=force,
            workspace_root=workspace_root,
        )

    @mcp.tool(
        name="phone_list_apps",
        title="列出手机已安装应用",
        description="List installed third-party Android packages or iOS File-Sharing apps over USB Type-C.",
    )
    async def phone_list_apps(query: str = "", serial: Optional[str] = None) -> types.CallToolResult:
        try:
            data = await phone.list_apps(serial=serial, query=query)
            return _result(json.dumps(data, ensure_ascii=False, indent=2), data)
        except USBPhoneError as exc:
            return _result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(
        name="phone_list_files",
        title="按动态应用或分类浏览手机文件",
        description=(
            "List or search files on the USB Type-C connected phone. "
            "Supports dynamic app-specific `paths` (returned by `app_phone_detect_filters`), "
            "legacy `category`, query filter, Android `package_name`, `custom_path`, `extensions`, and iOS `bundle_id`."
        ),
    )
    async def phone_list_files(
        category: str = "all",
        query: str = "",
        max_results: int = 40,
        serial: Optional[str] = None,
        bundle_id: Optional[str] = None,
        package_name: Optional[str] = None,
        custom_path: Optional[str] = None,
        paths: Optional[List[str]] = None,
        extensions: Optional[List[str]] = None,
        fresh: bool = False,
    ) -> types.CallToolResult:
        cache_key = (
            serial or "",
            (category or "all").strip().lower(),
            (query or "").strip().lower(),
            int(max_results),
            bundle_id or "",
            package_name or "",
            custom_path or "",
            tuple(paths or ()),
            tuple(extensions or ()),
        )
        now = time.monotonic()
        if not fresh:
            hit = file_list_cache.get(cache_key)
            if hit and (now - hit[2]) < 25.0:
                return _result(hit[0], hit[1])
        try:
            dev, entries = await phone.list_files(
                serial=serial,
                category=category,
                query=query,
                max_results=max_results,
                bundle_id=bundle_id,
                package_name=package_name,
                custom_path=custom_path,
                paths=paths,
                extensions=extensions,
            )
            payload = {
                "device": dev.to_dict(),
                "category": category,
                "paths": paths or [],
                "query": query,
                "count": len(entries),
                "files": [e.to_dict() for e in entries],
            }
            lines = []
            for e in entries[:20]:
                meta_tag = f" [《{e.metadata['title']}》 {e.metadata.get('bvid', '')}]" if e.metadata.get("title") else ""
                lines.append(f"- {e.name}{meta_tag} ({e.size_bytes} B) -> `{e.remote_path}`")
            txt = f"手机 {dev.model} ({dev.platform}) 匹配到 {len(entries)} 个文件：\n" + ("\n".join(lines) if lines else "（无匹配）")
            if len(file_list_cache) > 64:
                file_list_cache.clear()
            file_list_cache[cache_key] = (txt, payload, time.monotonic())
            return _result(txt, payload)
        except USBPhoneError as exc:
            return _result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(name="app_phone_detect_filters", meta=APP_ONLY_META)
    async def app_phone_detect_filters(
        serial: Optional[str] = None,
        fresh: bool = False,
    ) -> types.CallToolResult:
        cache_key = serial or "_default_"
        now = time.monotonic()
        cached = filter_cache.get(cache_key)
        if not fresh and cached and (now - cached[1]) < 45.0:
            return _result("ok", {"ok": True, **cached[0]})
        try:
            if fresh:
                phone.invalidate_device_cache()
                file_list_cache.clear()
            data = await phone.discover_filters(serial=serial)
            filter_cache[cache_key] = (data, time.monotonic())
            return _result("ok", {"ok": True, **data})
        except USBPhoneError as exc:
            return _result(str(exc), {"ok": False, "error": str(exc), "filters": []}, is_error=True)

    @mcp.tool(name="app_phone_fetch_previews", meta=APP_ONLY_META)
    async def app_phone_fetch_previews(
        items: List[Dict[str, Any]],
        serial: Optional[str] = None,
        with_ocr: bool = False,
    ) -> types.CallToolResult:
        """Fetch real MTP/USB image thumbnails, readable timestamps, and optional on-demand OCR clues with RAM caching."""
        import base64
        import tempfile

        hit: Dict[str, Dict[str, Any]] = {}
        missing: List[Dict[str, Any]] = []
        need_ram_ocr: List[str] = []
        for it in (items or [])[:24]:
            rp = str(it.get("remote_path") or "")
            if not rp:
                continue
            cached = preview_cache.get(rp)
            if cached is not None:
                hit[rp] = cached
                if with_ocr and not cached.get("ocr_done") and str(cached.get("preview_uri") or "").startswith("data:image/jpeg;base64,"):
                    need_ram_ocr.append(rp)
            else:
                missing.append(it)

        if missing:
            try:
                res = await phone.fetch_file_previews(missing, serial=serial, with_ocr=with_ocr, ocr_limit=4)
                fetched = res.get("previews") or {}
                for rp, info in fetched.items():
                    if len(preview_cache) > 320:
                        preview_cache.clear()
                    preview_cache[rp] = info
                    hit[rp] = info
            except USBPhoneError as exc:
                if not hit:
                    return _result(str(exc), {"ok": False, "error": str(exc), "previews": {}}, is_error=True)

        # Upgrade cached thumbnails with concurrent Apple Vision OCR directly from RAM (ZERO USB I/O!)
        if with_ocr and need_ram_ocr:
            from ag_phone_bridge.phone.ios_screen_ocr import ocr_image_async

            targets = need_ram_ocr[:4]
            with tempfile.TemporaryDirectory() as td:
                async def _ocr_cached(idx: int, rp: str) -> None:
                    entry = preview_cache.get(rp)
                    if not entry:
                        return
                    uri = str(entry.get("preview_uri") or "")
                    b64 = uri.split(",", 1)[1] if "," in uri else ""
                    if not b64:
                        entry["ocr_done"] = True
                        return
                    tmp_p = Path(td) / f"c_{idx}.jpg"
                    try:
                        tmp_p.write_bytes(base64.b64decode(b64))
                        ocr = await asyncio.wait_for(ocr_image_async(tmp_p), timeout=2.5)
                        lines = [str(x).strip() for x in (ocr.get("lines") or []) if str(x).strip()]
                        grp, snip = phone._extract_chat_header_from_ocr(lines)
                        if grp and not entry.get("chat_group"):
                            entry["chat_group"] = grp
                            entry["chat_note"] = ""
                        if snip:
                            entry["ocr_snippet"] = snip
                    except Exception:
                        pass
                    finally:
                        entry["ocr_done"] = True
                        hit[rp] = entry

                await asyncio.gather(*(_ocr_cached(i, rp) for i, rp in enumerate(targets)))

        return _result("ok", {"ok": True, "count": len(hit), "previews": hit})

    @mcp.tool(
        name="phone_read_context",
        title="读取手机屏幕/通知/截屏或 iOS 信息",
        description="Read on-screen UI text (`screen`), notifications (`notifications`), screenshot (`screenshot`), or iOS info (`info`).",
    )
    async def phone_read_context(
        mode: str = "screen",
        app_filter: str = "",
        task_dir: Optional[str] = None,
        serial: Optional[str] = None,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        try:
            dest_png: Optional[Path] = None
            if mode == "screenshot":
                base = (
                    Path(task_dir).expanduser().resolve() / "inbound"
                    if task_dir
                    else _active_folder_mgr(workspace_root).tasks_root / "_phone_captures"
                )
                dest_png = base / f"phone_screen_{int(time.time())}.png"
            data = await phone.read_context(serial=serial, mode=mode, app_filter=app_filter, screenshot_dest=dest_png)
            return _result(json.dumps(data, ensure_ascii=False, indent=2), data)
        except USBPhoneError as exc:
            return _result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(
        name="phone_pull_file",
        title="经 Type-C 拉取手机文件到沙盘任务目录",
        description="Pull a specific file from the USB Type-C phone into `<task_dir>/inbound/` with SHA-256 verification.",
    )
    async def phone_pull_file(
        remote_path: str,
        task_dir: str,
        serial: Optional[str] = None,
        bundle_id: Optional[str] = None,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        try:
            target = Path(task_dir).expanduser().resolve()
            mgr = _active_folder_mgr(workspace_root)
            resolved_task = mgr._assert_inside_tasks_root(target)
            pulled = await phone.pull_file(
                remote_path=remote_path, dest_dir=resolved_task / "inbound", serial=serial, bundle_id=bundle_id
            )
            try:
                mgr.record_imported_file(resolved_task, pulled.to_dict())
            except Exception:
                pass
            txt = f"已拉取 `{remote_path}` -> `{pulled.local_path}` ({pulled.size_bytes} B, SHA-256: `{pulled.sha256[:16]}...`)。"
            return _result(txt, pulled.to_dict())
        except (USBPhoneError, TaskFolderError) as exc:
            return _result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(
        name="phone_live_stream",
        title="手机实时连贯演示视频流（开始/查看/抓帧/停止）",
        description=(
            "Control or inspect a continuous real-time phone video stream — works for BOTH USB/Wi-Fi ADB streams "
            "AND remote phone browser `/cast` (screen share, rear camera, front camera, or uploaded screen recording). "
            "action: 'start' | 'status' | 'snapshot' | 'stop'. Call 'status' to check if the user is streaming from their phone "
            "and read the OCR timeline + latest frame path; call 'snapshot' to save an immutable JPEG frame while streaming continues; "
            "call 'stop' to finalize `live.mp4` so you can watch the full demo video via read_file."
        ),
    )
    async def phone_live_stream(
        action: str = "status",
        fps: float = 10.0,
        max_width: int = 720,
        record_video: bool = True,
        ocr_timeline: bool = True,
        serial: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> types.CallToolResult:
        act = (action or "status").strip().lower()
        # Check live :8787 gateway FIRST so phone-initiated `/cast` screen/camera streams are immediately visible to AI!
        proxied = await _live_stream_proxy(
            {
                "action": act,
                "fps": fps,
                "max_width": max_width,
                "record_video": record_video,
                "ocr_timeline": ocr_timeline,
                "serial": serial,
                "session_id": session_id,
                "include_preview": False,
            },
            workspace_root=None,
        )
        if proxied is not None and proxied.get("ok"):
            if act == "snapshot":
                sp = proxied.get("snapshot_path") or ""
                txt = f"已抓取实时画面当前帧：`{sp}`（可直接用 read_file 查看画面内容）"
                return _result(txt, proxied)
            s = proxied.get("session")
            if act == "start" and s:
                txt = (
                    f"已连接手机实时画面流（会话 `{s.get('session_id')}`，来源：{s.get('source')}，"
                    f"已收 {s.get('frame_count', 0)} 帧，最新帧：`{s.get('latest_frame_path')}`，时间线：`{s.get('timeline_md_path')}`）。"
                )
                return _result(txt, proxied)
            if act == "stop":
                if not s:
                    return _result("当前没有运行中的实时视频流。", proxied)
                txt = (
                    f"已结束实时视频录制（时长 {s.get('elapsed_seconds', 0)}s，总帧数 {s.get('frame_count', 0)}，"
                    f"画面变化关键帧 {s.get('keyframe_count', 0)}）。\n"
                    f"- 连续演示视频：`{s.get('video_path')}`（可直接用 read_file 观看连贯视频）\n"
                    f"- 连续文字时间线：`{s.get('timeline_md_path')}`"
                )
                return _result(txt, proxied)
            if s:
                txt = (
                    f"实时画面流 [{s.get('status')} / {s.get('source')}]：已同步 {s.get('elapsed_seconds', 0)}s / "
                    f"{s.get('frame_count', 0)} 帧 / {s.get('keyframe_count', 0)} 个变化关键帧\n"
                    f"- 最新画面：`{s.get('latest_frame_path')}`（可用 action='snapshot' 抓取定格帧并用 read_file 查看）\n"
                    f"- 文字时间线：`{s.get('timeline_md_path')}`\n"
                    f"- 连续视频：`{s.get('video_path')}`"
                )
                return _result(txt, proxied)
            # If gateway is idle, still fall through to check in-process mgr below

        mgr = _get_stream_mgr()
        try:
            if act == "snapshot":
                snap = await mgr.snapshot_latest_frame(session_id=session_id)
                snap.pop("snapshot_bytes", None)
                return _result(f"已抓取实时画面当前帧：`{snap['snapshot_path']}`", snap)
            if act == "start":
                sess = await mgr.start_stream(
                    serial=serial,
                    fps=fps,
                    max_width=max_width,
                    record_video=record_video,
                    ocr_timeline=ocr_timeline,
                )
                data = mgr.get_status(sess.session_id, include_preview_b64=False)
                txt = (
                    f"已开启 Type-C 实时连贯视频流（会话 `{sess.session_id}`，设备：{sess.device.get('model')}，"
                    f"{sess.fps} FPS，连续视频：`{sess.video_path}`，文字时间线：`{sess.timeline_md_path}`）。"
                )
                return _result(txt, {"ok": True, **data})
            if act == "stop":
                sess = await mgr.stop_stream()
                if sess is None:
                    return _result("当前没有运行中的实时视频流。", {"ok": True, "active": False, "session": None})
                data = mgr.get_status(sess.session_id, include_preview_b64=False, max_timeline=50)
                txt = (
                    f"已结束实时视频录制（时长 {sess.elapsed_seconds}s，总帧数 {sess.frame_count}，"
                    f"画面变化关键帧 {sess.keyframe_count}）。\n"
                    f"- 连续演示视频：`{sess.video_path}`（可直接用 read_file 观看连贯视频）\n"
                    f"- 连续文字时间线：`{sess.timeline_md_path}`"
                )
                return _result(txt, {"ok": True, **data})

            data = mgr.get_status(session_id, include_preview_b64=False, max_timeline=30)
            s = data.get("session")
            if not s:
                return _result("当前未开启实时视频流（可用 action='start'、手机 /cast 投屏或 phone_watch_live_video 启动）。", {"ok": True, **data})
            txt = (
                f"实时视频流 [{s['status']}]：已录制 {s['elapsed_seconds']}s / {s['frame_count']} 帧 / "
                f"{s['keyframe_count']} 个变化关键帧（时间线：{s['timeline_md_path']}，视频：{s['video_path']}）"
            )
            return _result(txt, {"ok": True, **data})
        except USBPhoneError as exc:
            return _result(str(exc), {"ok": False, "error": str(exc)}, is_error=True)

    @mcp.tool(
        name="phone_watch_live_video",
        title="连贯观看手机 Type-C 实时演示视频（N 秒）",
        description=(
            "Continuously watch and record the USB Type-C phone screen for `duration_seconds` (default 10s, 2–120s) "
            "as a smooth real H.264 `.mp4` video plus a continuous deduplicated OCR timeline (`TIMELINE.md`). "
            "After it finishes, read `video_path` with read_file to watch the uninterrupted demo video directly."
        ),
    )
    async def phone_watch_live_video(
        duration_seconds: float = 10.0,
        fps: float = 10.0,
        max_width: int = 720,
        ocr_timeline: bool = True,
        serial: Optional[str] = None,
    ) -> types.CallToolResult:
        mgr = _get_stream_mgr()
        try:
            sess = await mgr.watch_video(
                duration_seconds=duration_seconds,
                fps=fps,
                max_width=max_width,
                ocr_timeline=ocr_timeline,
                serial=serial,
            )
            data = mgr.get_status(sess.session_id, include_preview_b64=False, max_timeline=60)
            tl_preview = ""
            if sess.timeline_md_path and Path(sess.timeline_md_path).exists():
                tl_preview = Path(sess.timeline_md_path).read_text(encoding="utf-8", errors="replace")[:4000]
            txt = (
                f"已完成 {sess.elapsed_seconds}s 手机实时演示视频采集（{sess.frame_count} 帧，{sess.keyframe_count} 个画面变化节点）。\n"
                f"- **连续演示视频**：`{sess.video_path}`（可直接用 `read_file` 观看连续视频）\n"
                f"- **连续文字时间线**：`{sess.timeline_md_path}`\n\n"
                + tl_preview
            )
            return _result(txt, {"ok": True, **data})
        except USBPhoneError as exc:
            return _result(str(exc), {"ok": False, "error": str(exc)}, is_error=True)

    @mcp.tool(
        name="phone_inspect_system",
        title="深度读取手机内存、存储、进程、电池与系统日志",
        description=(
            "Inspect deep real-time phone telemetry over USB Type-C: RAM memory & top memory-using processes, "
            "ROM storage breakdown & largest folders, battery health/cycles/temperature, running processes, "
            "foreground app, Wi-Fi network, live system logs (`logcat`/iOS `syslog`), and crash reports. "
            "sections: list of any of ['hardware','memory','storage','battery','processes','foreground','network','logs','crashes','all']."
        ),
    )
    async def phone_inspect_system(
        sections: Optional[List[str]] = None,
        log_lines: int = 60,
        log_filter: str = "",
        serial: Optional[str] = None,
    ) -> types.CallToolResult:
        try:
            data = await phone.inspect_device_data(
                serial=serial,
                sections=sections,
                log_lines=log_lines,
                log_filter=log_filter,
            )
            return _result(json.dumps(data, ensure_ascii=False, indent=2), {"ok": True, **data})
        except USBPhoneError as exc:
            return _result(str(exc), {"ok": False, "error": str(exc)}, is_error=True)

    @mcp.tool(
        name="phone_browse_storage",
        title="按目录树自由浏览手机内存与存储文件",
        description=(
            "Browse any authorized directory on the USB Type-C phone (Android `/sdcard/...` or iOS AFC `/` & App container `/Documents`), "
            "returning subfolders and files sorted by 'size' (largest first), 'mtime', or 'name'."
        ),
    )
    async def phone_browse_storage(
        path: str = "",
        sort_by: str = "size",
        limit: int = 60,
        bundle_id: Optional[str] = None,
        serial: Optional[str] = None,
    ) -> types.CallToolResult:
        try:
            data = await phone.browse_storage(
                path=path,
                serial=serial,
                bundle_id=bundle_id,
                sort_by=sort_by,
                limit=limit,
            )
            lines = []
            for e in data["entries"][:30]:
                tag = "[目录]" if e["is_dir"] else f"{e['size_bytes']} B"
                lines.append(f"- {e['name']} ({tag}) -> `{e['path']}`")
            txt = f"目录 `{data['path']}` 共 {data['count']} 项：\n" + ("\n".join(lines) if lines else "（空目录）")
            return _result(txt, {"ok": True, **data})
        except USBPhoneError as exc:
            return _result(str(exc), {"ok": False, "error": str(exc)}, is_error=True)

    async def _live_stream_proxy(
        body: Dict[str, Any],
        workspace_root: Optional[str] = None,
        timeout: float = 20.0,
    ) -> Optional[Dict[str, Any]]:
        ws = _resolve_workspace(workspace_root)
        tok, _ = _read_pairing_config_fast(ws)
        url = "http://127.0.0.1:8787/api/usb/stream"
        try:
            hc = _get_http_client()
            r = await hc.post(url, headers={"X-VH-Token": tok}, json=body, timeout=timeout)
            if r.status_code < 500:
                data = r.json()
                if r.status_code >= 400:
                    return {"ok": False, "error": data.get("detail") or f"HTTP {r.status_code}"}
                return data
        except Exception:
            return None
        return None

    @mcp.tool(name="app_phone_stream_action", meta=APP_ONLY_META)
    async def app_phone_stream_action(
        action: str = "status",
        mode: str = "auto",
        fps: float = 10.0,
        max_width: int = 640,
        include_preview: bool = True,
        serial: Optional[str] = None,
        connect_addr: str = "",
        pair_addr: str = "",
        pair_code: str = "",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        act = (action or "status").strip().lower()
        body: Dict[str, Any] = {
            "action": act,
            "mode": mode,
            "fps": fps,
            "max_width": max_width,
            "include_preview": include_preview,
            "serial": serial,
            "connect_addr": connect_addr,
            "pair_addr": pair_addr,
            "pair_code": pair_code,
        }
        proxied = await _live_stream_proxy(body, workspace_root=workspace_root)
        if proxied is not None:
            if not proxied.get("ok"):
                return _result(str(proxied.get("error") or "实时视频操作失败"), proxied, is_error=True)
            if act == "adb_wireless":
                device_cache["ts"] = 0.0
                return _result("无线调试已连接", proxied)
            if act == "snapshot":
                return _result("已抓取当前画面帧", proxied)
            msg = "实时视频流已停止" if act == "stop" else ("实时视频流已启动" if act == "start" else "ok")
            return _result(msg, proxied)

        # Fallback to in-process stream manager when :8787 gateway is offline
        mgr = _get_stream_mgr()
        try:
            if act == "snapshot":
                snap = await mgr.snapshot_latest_frame()
                snap.pop("snapshot_bytes", None)
                return _result("已抓取当前画面帧", snap)
            if act == "adb_wireless":
                res = await phone.pair_wireless_adb(
                    connect_addr=connect_addr,
                    pair_addr=pair_addr,
                    pair_code=pair_code,
                )
                device_cache["ts"] = 0.0
                return _result("无线调试已连接", res)
            if act == "start":
                sess = await mgr.start_stream(
                    serial=serial,
                    fps=fps,
                    max_width=max_width,
                    record_video=True,
                    ocr_timeline=True,
                    mode=mode,
                )
                data = mgr.get_status(sess.session_id, include_preview_b64=include_preview, max_timeline=12)
                return _result("实时视频流已启动", {"ok": True, **data})
            if act == "stop":
                sess = await mgr.stop_stream()
                data = mgr.get_status(sess.session_id if sess else None, include_preview_b64=include_preview, max_timeline=20)
                return _result("实时视频流已停止", {"ok": True, **data})
            data = mgr.get_status(None, include_preview_b64=include_preview, max_timeline=12)
            return _result("ok", {"ok": True, **data})
        except USBPhoneError as exc:
            return _result(str(exc), {"ok": False, "error": str(exc)}, is_error=True)

    @mcp.tool(name="app_phone_inspect_system", meta=APP_ONLY_META)
    async def app_phone_inspect_system(
        sections: Optional[List[str]] = None,
        log_lines: int = 40,
        serial: Optional[str] = None,
    ) -> types.CallToolResult:
        try:
            data = await phone.inspect_device_data(
                serial=serial,
                sections=sections or ["hardware", "memory", "storage", "battery", "processes", "foreground", "network", "crashes"],
                log_lines=log_lines,
            )
            return _result("ok", {"ok": True, **data})
        except USBPhoneError as exc:
            return _result(str(exc), {"ok": False, "error": str(exc)}, is_error=True)

    # ------------------------------------------------------------------
    # Module 2: Isolated Sandbox Task Folders
    # ------------------------------------------------------------------
    @mcp.tool(
        name="sandbox_open_task_folder",
        title="新建独立沙盘任务文件夹",
        description="Create a new isolated task folder inside the configured sandbox root with `TASK.md`, `inbound/`, and `output/`.",
    )
    async def sandbox_open_task_folder(
        task_name: str,
        requirement: str,
        phone_context: str = "",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        try:
            info = _active_folder_mgr(workspace_root).open_task_folder(
                task_name=task_name, requirement=requirement, phone_context=phone_context
            )
            txt = f"已创建沙盘任务目录：`{info.folder_path}`（附件目录：`{info.inbound_path}`）"
            return _result(txt, info.to_dict())
        except TaskFolderError as exc:
            return _result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(
        name="sandbox_list_task_folders",
        title="列出沙盘任务文件夹",
        description="List isolated task folders under the sandbox directory.",
    )
    async def sandbox_list_task_folders(limit: int = 20, workspace_root: Optional[str] = None) -> types.CallToolResult:
        state = await _collect_dashboard(workspace_root, fresh=False)
        folders = state["task_folders"][:limit]
        lines = [f"- `{f['name']}` [{f['status']}] -> `{f['folder_path']}`" for f in folders]
        return _result(f"共 {len(folders)} 个沙盘任务：\n" + ("\n".join(lines) if lines else "（暂无）"), state)

    @mcp.tool(
        name="sandbox_finalize_task_folder",
        title="固化或清理沙盘任务文件夹",
        description="Finalize a sandbox task folder: action='commit' (write RECEIPT.json & optional rename) or action='discard' (delete).",
    )
    async def sandbox_finalize_task_folder(
        task_dir: str,
        action: str = "commit",
        final_name: str = "",
        summary: str = "",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        try:
            target = Path(task_dir).expanduser().resolve()
            ws = _resolve_workspace(workspace_root)
            sb = _resolve_sandbox_root(ws, explicit_workspace=workspace_root)
            if sb is not None and str(target).startswith(str(sb) + os.sep):
                mgr = TaskFolderManager(sb, tasks_dir_name="")
            else:
                mgr = TaskFolderManager(ws, tasks_dir_name="tasks")
            res = mgr.finalize_task_folder(task_dir=target, action=action, final_name=final_name, summary=summary)
            return _result(json.dumps(res, ensure_ascii=False, indent=2), res)
        except TaskFolderError as exc:
            return _result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(
        name="phone_push_android_plugin",
        title="经 Type-C 一键安装安卓手机快捷配置包",
        description=(
            "Push pre-configured Android HTTP Shortcuts JSON (`antigravity-android-shortcuts.json`) and Termux helper "
            "(`ag-android-helper.sh`) to `/sdcard/Download/Antigravity/` over USB Type-C ADB and open the setup page on Android."
        ),
    )
    async def phone_push_android_plugin(
        base_url: str = "",
        serial: Optional[str] = None,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        try:
            from ag_phone_bridge.remote.android_builder import push_android_bundle_via_adb

            info = await _build_pairing_info(workspace_root=workspace_root, custom_base_url=base_url)
            res = await push_android_bundle_via_adb(
                bridge=phone,
                base_url=info["base_url"],
                token=info["token"],
                serial=serial,
                open_browser=True,
            )
            txt = (
                f"已通过 Type-C 推送安卓插件包至手机 `{res['remote_dir']}` "
                f"（包含 HTTP Shortcuts 一键导入 JSON 与 Termux 脚本），并已在手机浏览器打开配置页。"
            )
            return _result(txt, res)
        except USBPhoneError as exc:
            return _result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(name="app_get_dashboard_state", meta=APP_ONLY_META)
    async def app_get_dashboard_state(
        workspace_root: Optional[str] = None,
        fresh: bool = True,
    ) -> types.CallToolResult:
        return _result("ok", await _collect_dashboard(workspace_root, fresh=fresh, include_pairing=True))

    @mcp.tool(name="app_get_pairing_info", meta=APP_ONLY_META)
    async def app_get_pairing_info(
        custom_base_url: str = "",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        info = await _build_pairing_info(
            workspace_root=workspace_root, custom_base_url=custom_base_url, allow_cached_gw=False
        )
        return _result("ok", info)

    @mcp.tool(name="app_set_server_config", meta=APP_ONLY_META)
    async def app_set_server_config(
        mode: str = "lan",
        custom_server_url: Optional[str] = None,
        official_relay_url: Optional[str] = None,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        br = _get_bridge(workspace_root)
        try:
            cfg = br.set_server_config(
                mode=mode,
                custom_server_url=custom_server_url,
                official_relay_url=official_relay_url,
            )
        except ValueError as exc:
            return _result(str(exc), {"ok": False, "error": str(exc)}, is_error=True)
        info = await _build_pairing_info(workspace_root=workspace_root, allow_cached_gw=True)
        info["server_config"] = cfg
        return _result(f"已切换服务器模式：{cfg['mode_label']}", {"ok": True, **info})

    @mcp.tool(name="app_export_client_bundle", meta=APP_ONLY_META)
    async def app_export_client_bundle(
        target: str = "iphone",
        custom_base_url: str = "",
        open_finder: bool = True,
        step_key: str = "",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        import hashlib
        import shutil
        import subprocess

        ws = _resolve_workspace(workspace_root)
        info = await _build_pairing_info(workspace_root=str(ws), custom_base_url=custom_base_url, allow_cached_gw=True)
        downloads = Path.home() / "Downloads"
        if target == "android":
            from ag_phone_bridge.remote.android_builder import (
                build_android_http_shortcuts_json,
                build_android_termux_helper,
            )

            out_dir = downloads / "Antigravity-Android-Plugin"
            out_dir.mkdir(parents=True, exist_ok=True)
            p_json = out_dir / "antigravity-android-shortcuts.json"
            p_sh = out_dir / "ag-android-helper.sh"
            p_json.write_text(
                json.dumps(build_android_http_shortcuts_json(info["base_url"], info["token"]), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            p_sh.write_text(build_android_termux_helper(info["base_url"], info["token"]), encoding="utf-8")
            files = [str(p_json), str(p_sh)]
            if open_finder and shutil.which("open"):
                subprocess.Popen(["open", str(out_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return _result(f"已导出至 {out_dir}", {"ok": True, "complete": True, "target": target, "out_dir": str(out_dir), "files": files})

        from ag_phone_bridge.remote.shortcuts_builder import (
            generate_all_iphone_shortcuts,
            generate_single_iphone_shortcut,
            is_apple_signed_shortcut,
        )

        out_dir = downloads / "Antigravity-iPhone-Shortcuts"
        out_dir.mkdir(parents=True, exist_ok=True)
        cache_sub = hashlib.sha256(f"{info['base_url']}|{info['token']}".encode("utf-8")).hexdigest()[:10]
        cache_dir = (ws / ".harness" / "shortcuts_cache" / cache_sub).resolve()
        cache_dir.mkdir(parents=True, exist_ok=True)

        key_files = {
            "open": ("打开万物协同.shortcut", "打开万物协同"),
            "screen": ("截屏发给Antigravity.shortcut", "截屏发给 Antigravity"),
            "voice": ("语音指挥Antigravity.shortcut", "语音指挥 Antigravity"),
            "share": ("发送文件到Antigravity.shortcut", "发送文件到 Antigravity"),
            "status": ("查Antigravity进度.shortcut", "查 Antigravity 进度"),
        }

        if step_key == "open_only":
            if shutil.which("open"):
                subprocess.Popen(["open", str(out_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return _result(f"已打开 {out_dir}", {"ok": True, "complete": True, "target": target, "out_dir": str(out_dir)})

        if step_key == "check":
            exported: List[str] = []
            missing: List[str] = []
            for k, (fname, _) in key_files.items():
                cached = cache_dir / fname
                dest = out_dir / fname
                if is_apple_signed_shortcut(cached):
                    shutil.copy2(cached, dest)
                    exported.append(str(dest))
                else:
                    missing.append(k)
            complete = len(missing) == 0
            if complete and open_finder and shutil.which("open"):
                subprocess.Popen(["open", str(out_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return _result(
                f"缓存命中 {len(exported)}/{len(key_files)}",
                {
                    "ok": True,
                    "complete": complete,
                    "cached_count": len(exported),
                    "total": len(key_files),
                    "missing": missing,
                    "target": target,
                    "out_dir": str(out_dir),
                    "files": exported,
                },
            )

        if step_key in key_files:
            item = await asyncio.to_thread(
                generate_single_iphone_shortcut,
                step_key,
                info["base_url"],
                info["token"],
                cache_dir,
                True,
                True,
            )
            dest = out_dir / item.filename
            shutil.copy2(item.path, dest)
            if open_finder and shutil.which("open"):
                subprocess.Popen(["open", str(out_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return _result(
                f"已签发 {item.title}",
                {
                    "ok": item.signed,
                    "key": step_key,
                    "title": item.title,
                    "signed": item.signed,
                    "out_dir": str(out_dir),
                    "file": str(dest),
                },
                is_error=not item.signed,
            )

        # Default full export: reuse cache + sign missing concurrently in parallel
        built = await asyncio.to_thread(
            generate_all_iphone_shortcuts,
            info["base_url"],
            info["token"],
            cache_dir,
            True,
            True,
        )
        files = []
        for it in built:
            dest = out_dir / it.filename
            shutil.copy2(it.path, dest)
            files.append(str(dest))
        if open_finder and shutil.which("open"):
            subprocess.Popen(["open", str(out_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return _result(
            f"已导出至 {out_dir}",
            {"ok": True, "complete": True, "target": target, "out_dir": str(out_dir), "files": files},
        )

    @mcp.tool(name="app_open_sandbox_dir", meta=APP_ONLY_META)
    async def app_open_sandbox_dir(workspace_root: Optional[str] = None) -> types.CallToolResult:
        import shutil
        import subprocess

        ws = _resolve_workspace(workspace_root)
        sb = _resolve_sandbox_root(ws, explicit_workspace=workspace_root) or (ws / "tasks").resolve()
        sb.mkdir(parents=True, exist_ok=True)
        if shutil.which("open"):
            subprocess.Popen(["open", str(sb)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return _result(f"已打开独立沙盘目录 {sb}", {"ok": True, "sandbox_root": str(sb)})

    @mcp.tool(name="app_qr_action", meta=APP_ONLY_META)
    async def app_qr_action(
        action: str = "save",
        target: str = "mobile",
        custom_base_url: str = "",
        reveal_in_finder: bool = True,
        save_dir: str = "",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        """Save the pairing QR code as a crisp PNG or copy the PNG image directly to the macOS clipboard."""
        import base64
        import shutil
        import subprocess
        import tempfile

        from ag_phone_bridge.remote.android_builder import make_qr_png

        info = await _build_pairing_info(
            workspace_root=workspace_root, custom_base_url=custom_base_url, allow_cached_gw=True
        )
        t = (target or "iphone").strip().lower()
        url_map = {
            "iphone": ("iphone_url", "agent-phone-iphone-qr.png", "iPhone 快捷指令"),
            "android": ("android_url", "agent-phone-android-qr.png", "Android 插件"),
            "mobile": ("mobile_url", "agent-phone-mobile-qr.png", "手机网页控制台"),
        }
        url_key, fname, label = url_map.get(t, url_map["iphone"])
        qr_url = str(info[url_key])
        png_bytes = await asyncio.to_thread(make_qr_png, qr_url, 12)

        act = (action or "save").strip().lower()
        if act == "save":
            out_dir = Path(save_dir).expanduser().resolve() if save_dir.strip() else (Path.home() / "Downloads")
            out_dir.mkdir(parents=True, exist_ok=True)
            dest = out_dir / fname
            dest.write_bytes(png_bytes)
            if reveal_in_finder and shutil.which("open"):
                subprocess.Popen(["open", "-R", str(dest)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return _result(
                f"已保存 {label} 二维码至 {dest}",
                {"ok": True, "action": "save", "target": t, "saved_path": str(dest), "size_bytes": len(png_bytes)},
            )

        if act == "copy":
            copied_native = False
            osascript = shutil.which("osascript")
            if osascript:
                with tempfile.NamedTemporaryFile(prefix="ag_qr_", suffix=".png", delete=False) as tf:
                    tf.write(png_bytes)
                    tmp_path = tf.name
                try:
                    proc = await asyncio.to_thread(
                        subprocess.run,
                        [
                            osascript,
                            "-e",
                            "on run argv",
                            "-e",
                            "set the clipboard to (read (POSIX file (item 1 of argv)) as «class PNGf»)",
                            "-e",
                            "end run",
                            tmp_path,
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                    )
                    copied_native = proc.returncode == 0
                finally:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            return _result(
                f"已复制 {label} 二维码图片到剪贴板" if copied_native else "已生成二维码图片",
                {
                    "ok": True,
                    "action": "copy",
                    "target": t,
                    "copied_native": copied_native,
                    "png_base64": "" if copied_native else base64.b64encode(png_bytes).decode("ascii"),
                    "size_bytes": len(png_bytes),
                },
            )

        return _result(f"不支持的操作：{action}", {"ok": False, "error": f"Unsupported action: {action}"}, is_error=True)

    @mcp.tool(name="app_start_remote_gateway", meta=APP_ONLY_META)
    async def app_start_remote_gateway(
        port: int = 8787,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        """Start `ag-phone remote` cleanly in background on a fresh machine if not yet listening."""
        import subprocess

        ws = _resolve_workspace(workspace_root)
        sb = _resolve_sandbox_root(ws, explicit_workspace=workspace_root)
        _read_pairing_config_fast(ws)
        if await _is_gateway_running(port, allow_cached=False):
            return _result("远程网关已在运行", {"ok": True, "already_running": True, "port": port})

        py_bin = ws / ".venv" / "bin" / "python"
        exe = str(py_bin if py_bin.exists() else Path(sys.executable))
        log_path = ws / ".harness" / "remote_gateway.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [exe, "-m", "ag_phone_bridge.cli", "--workspace", str(ws), "remote", "--host", "0.0.0.0", "--port", str(port)]
        if sb is not None:
            cmd.extend(["--sandbox", str(sb)])
        with open(log_path, "ab") as lf:
            subprocess.Popen(
                cmd,
                cwd=str(ws),
                env=dict(os.environ),
                stdout=lf,
                stderr=lf,
                start_new_session=True,
            )
        started = False
        for _ in range(25):
            await asyncio.sleep(0.12)
            if await _is_gateway_running(port, allow_cached=False):
                started = True
                break
        if started:
            gateway_cache[port] = (True, time.monotonic())
        return _result(
            "远程服务已启动" if started else f"已触发启动，请查看日志 {log_path}",
            {"ok": started, "started": started, "port": port, "log_path": str(log_path)},
            is_error=not started,
        )

    @mcp.tool(
        name="mac_keep_awake",
        title="MacBook 真·深度休眠按需唤醒（≥85%原待机）",
        description=(
            "Query or control MacBook True Hardware Deep Sleep + On-Demand Wake (NEVER modifies macOS system Low Power Mode). "
            "Idle on battery enters real ~0.25W hardware sleep (freezing GPU/Electron/games) with periodic DarkWake mailbox checks; "
            "incoming phone tasks immediately wake full speed. "
            "action: 'status' | 'on' | 'off' | 'deep_sleep_now' | 'screen_off' | 'wake_screen' | 'eco_on' | 'eco_off' | 'set_mode' | 'restore_system_lpm'."
        ),
    )
    async def mac_keep_awake(
        action: str = "status",
        lid_close: bool = True,
        low_power_mode: bool = True,
        gui_ready: Optional[bool] = None,
        screen_off_now: bool = False,
        standby_mode: Optional[str] = None,
        wake_interval_seconds: Optional[int] = None,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        from ag_phone_bridge.remote.power import KeepAwakeManager

        ws = _resolve_workspace(workspace_root)
        mgr = KeepAwakeManager(ws)
        act = (action or "status").strip().lower()
        if act in {"on", "enable", "true"}:
            res = await asyncio.to_thread(
                mgr.enable, lid_close, True, low_power_mode, gui_ready, screen_off_now, standby_mode, wake_interval_seconds
            )
        elif act in {"off", "disable", "false"}:
            res = await asyncio.to_thread(mgr.disable, True)
        elif act in {"deep_sleep_now", "sleep_now", "deep_sleep"}:
            res = await asyncio.to_thread(mgr.enter_deep_sleep_now, manual=True, wake_interval_seconds=wake_interval_seconds)
        elif act in {"screen_off", "dim", "sleep_display"}:
            res = await asyncio.to_thread(mgr.screen_off_now, gui_ready)
        elif act in {"wake_screen", "wake"}:
            res = await asyncio.to_thread(mgr.wake_screen)
        elif act in {"eco_on", "eco_enable", "set_mode"}:
            res = await asyncio.to_thread(
                mgr.set_eco_mode,
                True,
                screen_off=screen_off_now,
                standby_mode=standby_mode,
                wake_interval_seconds=wake_interval_seconds,
            )
        elif act in {"eco_off", "eco_disable"}:
            res = await asyncio.to_thread(mgr.set_eco_mode, False)
        elif act in {"restore_system_lpm", "clear_legacy_lpm"}:
            res = await asyncio.to_thread(mgr.restore_system_low_power_mode, True)
        else:
            res = await asyncio.to_thread(mgr.status)
        if snapshot_cache.get("data") is not None and not workspace_root:
            snap = dict(snapshot_cache["data"])
            snap["keep_awake"] = res
            _update_snapshot_cache(snap)
        return _result(str(res.get("message") or res.get("detail") or res.get("label")), res)

    @mcp.tool(name="app_set_keep_awake", meta=APP_ONLY_META)
    async def app_set_keep_awake(
        enabled: bool = True,
        lid_close: bool = True,
        low_power_mode: bool = True,
        gui_ready: Optional[bool] = None,
        action: Optional[str] = None,
        screen_off_now: bool = False,
        standby_mode: Optional[str] = None,
        wake_interval_seconds: Optional[int] = None,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        from ag_phone_bridge.remote.power import KeepAwakeManager

        ws = _resolve_workspace(workspace_root)
        mgr = KeepAwakeManager(ws)
        act = (action or "").strip().lower()
        if act in {"deep_sleep_now", "sleep_now", "deep_sleep"}:
            res = await asyncio.to_thread(mgr.enter_deep_sleep_now, manual=True, wake_interval_seconds=wake_interval_seconds)
        elif act in {"screen_off", "dim", "sleep_display"}:
            res = await asyncio.to_thread(mgr.screen_off_now, gui_ready)
        elif act in {"wake_screen", "wake"}:
            res = await asyncio.to_thread(mgr.wake_screen)
        elif act in {"eco_on", "eco_enable", "set_mode"}:
            res = await asyncio.to_thread(
                mgr.set_eco_mode,
                True,
                screen_off=screen_off_now,
                standby_mode=standby_mode,
                wake_interval_seconds=wake_interval_seconds,
            )
        elif act in {"eco_off", "eco_disable"}:
            res = await asyncio.to_thread(mgr.set_eco_mode, False)
        elif act in {"restore_system_lpm", "clear_legacy_lpm"}:
            res = await asyncio.to_thread(mgr.restore_system_low_power_mode, True)
        elif enabled:
            res = await asyncio.to_thread(
                mgr.enable, lid_close, True, low_power_mode, gui_ready, screen_off_now, standby_mode, wake_interval_seconds
            )
        else:
            res = await asyncio.to_thread(mgr.disable, True)
        if snapshot_cache.get("data") is not None and not workspace_root:
            snap = dict(snapshot_cache["data"])
            snap["keep_awake"] = res
            _update_snapshot_cache(snap)
        return _result(str(res.get("message") or res.get("label")), res)

    @mcp.tool(name="app_install_all_harnesses", meta=APP_ONLY_META)
    async def app_install_all_harnesses(
        target: str = "all",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        from ag_phone_bridge.harness_installer import detect_installed_harnesses, install_harness_integration

        ws = _resolve_workspace(workspace_root)
        sb = _resolve_sandbox_root(ws, explicit_workspace=workspace_root)
        res = await asyncio.to_thread(install_harness_integration, target, ws, sb)
        res["harnesses"] = detect_installed_harnesses()
        return _result("已同步注册 Phone Bridge MCP 到已检测的 AgentHarness", res)

    # ------------------------------------------------------------------
    # Module 3: Cross-Agent Collaboration (Verbatim Handoff & Delegation)
    # ------------------------------------------------------------------
    bridge_cache: Dict[str, Any] = {}

    def _get_bridge(workspace_root: Optional[str] = None) -> Any:
        from ag_phone_bridge.remote.antigravity_bridge import RemoteAntigravityBridge

        ws = _resolve_workspace(workspace_root)
        key = str(ws)
        br = bridge_cache.get(key)
        if br is None:
            sb = _resolve_sandbox_root(ws, explicit_workspace=workspace_root)
            br = RemoteAntigravityBridge(workspace_root=ws, sandbox_root=sb)
            bridge_cache[key] = br
        else:
            # Refresh token / AGY credentials if updated on disk
            br.ag_client._reload_from_config()
        return br

    @mcp.tool(name="app_pane_poll_replies", meta=APP_ONLY_META)
    async def app_pane_poll_replies(
        pane_id: str,
        bound_conv_id: str = "",
        can_send: bool = True,
        include_conversations: bool = False,
        wait_ms: int = 0,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        """Heartbeat from an Antigravity `aux_pane` MCP App and atomically claim the next mobile reply for `app.sendMessage()`.

        Supports optional `wait_ms` long-polling (up to 12000ms) checking `.harness/in_session_replies.json`
        mtime every 35ms for near-instant (<40ms) mobile-to-conversation delivery!
        """
        br = _get_bridge(workspace_root)
        cid = (bound_conv_id or "").strip()
        conv_opts: List[Dict[str, Any]] = []
        if include_conversations or not cid:
            try:
                live = await br.list_live_conversations(limit=25, include_archived=False)
                ag_convs = [c for c in live.get("conversations", []) if c.get("kind") == "antigravity"]
                conv_opts = [
                    {
                        "id": c["id"],
                        "title": c.get("title") or c["id"][:8],
                        "folder_name": c.get("folder_name") or "",
                        "running": bool(c.get("running")),
                    }
                    for c in ag_convs[:20]
                ]
                if not cid and ag_convs:
                    running = [c for c in ag_convs if c.get("running")]
                    cid = str((running[0] if running else ag_convs[0])["id"])
            except Exception:
                pass

        claimed = br.claim_pending_reply(pane_id=pane_id, bound_conv_id=cid) if can_send else None
        # Long-poll wakeup: wake within ~35ms the instant a phone message lands!
        if claimed is None and can_send and wait_ms > 0 and not include_conversations:
            cap_s = min(12.0, max(0.0, float(wait_ms) / 1000.0))
            deadline = time.monotonic() + cap_s
            last_hb = time.monotonic()
            q_path = br.reply_queue_path
            try:
                last_mt = int(q_path.stat().st_mtime_ns) if q_path.exists() else 0
            except OSError:
                last_mt = 0
            while time.monotonic() < deadline:
                await asyncio.sleep(0.10)
                try:
                    cur_mt = int(q_path.stat().st_mtime_ns) if q_path.exists() else 0
                except OSError:
                    cur_mt = 0
                if cur_mt != last_mt:
                    last_mt = cur_mt
                    claimed = br.claim_pending_reply(pane_id=pane_id, bound_conv_id=cid)
                    if claimed is not None:
                        break
                now_m = time.monotonic()
                if (now_m - last_hb) >= 4.0:
                    last_hb = now_m
                    br.register_aux_pane(pane_id=pane_id, bound_conv_id=cid, can_send=True)

        pending_cnt = len(br.list_pending_replies(cid)) if cid else 0
        rec_poll_ms = 60 if (claimed or pending_cnt > 0) else br.power_mgr.recommended_poll_ms_fast()
        payload: Dict[str, Any] = {
            "ok": True,
            "bound_conv_id": cid,
            "claimed": claimed,
            "pending_count": pending_cnt,
            "recommended_poll_ms": rec_poll_ms,
        }
        if include_conversations:
            payload["conversations"] = conv_opts
        return _result("ok", payload)

    @mcp.tool(name="app_pane_ack_reply", meta=APP_ONLY_META)
    async def app_pane_ack_reply(
        reply_id: str,
        ok: bool = True,
        error: str = "",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        """Acknowledge delivery of a mobile in-session reply after `app.sendMessage()` resolves."""
        br = _get_bridge(workspace_root)
        updated = br.ack_pending_reply(reply_id=reply_id, ok=ok, error=error)
        return _result("ok", {"ok": True, "reply": updated})

    @mcp.tool(
        name="agent_list_harnesses",
        title="列出本机可协作的 Agent 引擎",
        description=(
            "List all desktop AgentHarnesses installed on this computer (Antigravity, DeepSeek Harness dsh, "
            "WorkBuddy AI, OpenAI Codex, Claude Code, Gemini CLI, OpenCode, DeepSeek API, Custom CLI) and their live availability."
        ),
    )
    async def agent_list_harnesses(workspace_root: Optional[str] = None) -> types.CallToolResult:
        br = _get_bridge(workspace_root)
        info = br.list_harnesses()
        ready = [f"{h['name']} ({h['id']})" for h in info["harnesses"] if h.get("available")]
        txt = f"本机已就绪 {len(ready)} 个可协作引擎：" + ("、".join(ready) if ready else "无")
        return _result(txt, {"ok": True, **info})

    @mcp.tool(
        name="agent_delegate_task",
        title="委派任务给其他 Agent 引擎",
        description=(
            "Command another AgentHarness installed on this computer (e.g. 'workbuddy', 'deepseek-harness', 'codex', "
            "'claude-code', 'antigravity', 'gemini-cli', 'opencode') to write code, review, test, or execute a subtask in `workdir`. "
            "Set wait=True (default) to wait for completion and receive the full response, or wait=False to run asynchronously."
        ),
    )
    async def agent_delegate_task(
        target_harness: str,
        task: str,
        workdir: str = "",
        model: str = "default",
        thinking_effort: str = "medium",
        security_level: str = "proceed-in-sandbox",
        wait: bool = True,
        timeout_seconds: int = 300,
        source_agent: str = "antigravity",
        source_conversation_id: str = "",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        br = _get_bridge(workspace_root)
        try:
            rec = await br.coordinator.delegate_task(
                target_harness=target_harness,
                task=task,
                workdir=workdir,
                model=model,
                thinking_effort=thinking_effort,
                security_level=security_level,
                source_agent=source_agent,
                source_conversation_id=source_conversation_id,
                wait=wait,
                timeout_seconds=float(timeout_seconds),
                allow_arbitrary_workdir=True,
            )
        except (ValueError, KeyError, RuntimeError) as exc:
            return _result(f"委派失败：{exc}", {"ok": False, "error": str(exc)}, is_error=True)

        data = rec.to_dict()
        ok = rec.status != "failed"
        if not ok:
            txt = f"委派给 {rec.target_harness_name} 失败：{rec.error}"
        elif rec.status == "running":
            txt = (
                f"已将任务委派给 {rec.target_harness_name}（后台运行中，handoff_id={rec.handoff_id}，"
                f"工作目录={rec.workdir}）。可用 agent_handoff_status 查询进展。"
            )
        else:
            body = rec.output_preview or rec.summary
            txt = (
                f"{rec.target_harness_name} 已完成委派任务（耗时 {rec.elapsed_seconds}s，handoff_id={rec.handoff_id}，"
                f"目录={rec.workdir}）：\n\n{body}"
            )
        return _result(txt, {"ok": ok, "collaboration": data}, is_error=not ok)

    @mcp.tool(
        name="agent_handoff_conversation",
        title="一字不差交接对话给其他 Agent",
        description=(
            "Export a conversation 100% verbatim (zero truncation from transcript_full.jsonl) into a Markdown handoff package "
            "and hand it off to another AgentHarness (e.g. 'deepseek-harness', 'workbuddy', 'codex', 'claude-code', 'antigravity') "
            "to continue seamlessly. Pass `source_conversation_id` (or leave empty to auto-detect the active Antigravity conversation)."
        ),
    )
    async def agent_handoff_conversation(
        target_harness: str,
        instruction: str = "",
        source_conversation_id: str = "",
        workdir: str = "",
        model: str = "default",
        thinking_effort: str = "medium",
        security_level: str = "proceed-in-sandbox",
        include_full_verbatim: bool = True,
        wait: bool = False,
        timeout_seconds: int = 300,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        br = _get_bridge(workspace_root)
        try:
            rec = await br.coordinator.handoff_conversation(
                source_conversation_id=source_conversation_id,
                target_harness=target_harness,
                instruction=instruction,
                workdir=workdir,
                model=model,
                thinking_effort=thinking_effort,
                security_level=security_level,
                include_full_verbatim=include_full_verbatim,
                wait=wait,
                timeout_seconds=float(timeout_seconds),
                allow_arbitrary_workdir=True,
            )
        except (ValueError, KeyError, RuntimeError) as exc:
            return _result(f"跨 Agent 对话交接失败：{exc}", {"ok": False, "error": str(exc)}, is_error=True)

        data = rec.to_dict()
        ok = rec.status != "failed"
        mode_desc = "完整原文直传" if rec.inlined_full_verbatim else "完整无损原文文件 + 最近原文直传"
        if not ok:
            txt = f"交接给 {rec.target_harness_name} 失败：{rec.error}（无损交接包已保存：{rec.handoff_file}）"
        elif rec.status == "running":
            txt = (
                f"已将对话（{rec.verbatim_turn_count} 条消息 / {rec.verbatim_char_count} 字符，SHA-256: {rec.verbatim_sha256[:12]}）"
                f"一字不差交接给 {rec.target_harness_name}（{mode_desc}，handoff_id={rec.handoff_id}）。\n"
                f"- 无损交接包：`{rec.handoff_file}`\n"
                f"- 工作目录：`{rec.workdir}`\n"
                f"- 状态：运行中（可用 agent_handoff_status 查询进展，或在手机端「进行中对话」查看）"
            )
        else:
            body = rec.output_preview or rec.summary
            txt = (
                f"已一字不差交接给 {rec.target_harness_name} 并收到回复（{rec.verbatim_turn_count} 条消息 / {rec.verbatim_char_count} 字符，"
                f"交接包：`{rec.handoff_file}`）：\n\n{body}"
            )
        return _result(txt, {"ok": ok, "collaboration": data}, is_error=not ok)

    @mcp.tool(
        name="agent_handoff_status",
        title="查询跨 Agent 交接与委派状态",
        description="Inspect live status, verbatim handoff package path, and output of a cross-agent handoff/delegation by `handoff_id`, or list recent collaborations.",
    )
    async def agent_handoff_status(
        handoff_id: str = "",
        limit: int = 15,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        br = _get_bridge(workspace_root)
        hid = (handoff_id or "").strip()
        if hid:
            try:
                rec = await br.coordinator.get_handoff(hid)
            except KeyError as exc:
                return _result(str(exc), {"ok": False, "error": str(exc)}, is_error=True)
            data = rec.to_dict()
            txt = (
                f"[{rec.handoff_id}] {rec.source_harness} → {rec.target_harness_name} | 状态={rec.status} ({rec.run_state})\n"
                + (f"交接包：{rec.handoff_file}\n" if rec.handoff_file else "")
                + (f"结果文件：{rec.response_file}\n" if rec.response_file else "")
                + (f"\n{rec.output_preview or rec.summary}" if (rec.output_preview or rec.summary) else "")
            )
            return _result(txt, {"ok": True, "collaboration": data})

        items = await br.coordinator.list_handoffs(limit=max(1, min(50, limit)))
        lines = [
            f"- {r.handoff_id} [{r.kind}] {r.source_harness}→{r.target_harness_name} ({r.status}) {r.source_title[:32]}"
            for r in items
        ]
        txt = f"最近 {len(items)} 条跨 Agent 协作记录：\n" + ("\n".join(lines) if lines else "暂无记录")
        return _result(txt, {"ok": True, "collaborations": [r.to_dict() for r in items]})

    @mcp.tool(
        name="phone_request_approval",
        title="向手机推送高风险命令远程审批（允许/拒绝）",
        description=(
            "Push an interactive approval card to the user's phone before running risky shell commands, "
            "deployments, git pushes, or destructive edits. When `wait=True`, pauses until the user taps "
            "'允许执行' (approve) or '拒绝' (deny) on their phone (wakes within ~35ms)."
        ),
    )
    async def phone_request_approval(
        title: str,
        command: str = "",
        detail: str = "",
        risk_level: str = "medium",
        conv_id: str = "",
        agent: str = "antigravity",
        workdir: str = "",
        timeout_seconds: int = 180,
        wait: bool = True,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        br = _get_bridge(workspace_root)
        entry = br.approval_mgr.create_request(
            title=title,
            command=command,
            detail=detail,
            risk_level=risk_level,
            conv_id=conv_id,
            agent=agent,
            workdir=workdir,
            timeout_seconds=float(timeout_seconds),
        )
        if not wait:
            return _result(
                f"已向手机推送远程审批请求 `{entry['id']}`：{entry['title']}（待手机端确认）。",
                {"ok": True, "approved": False, "approval": entry},
            )
        final = await br.approval_mgr.wait_for_decision(entry["id"], timeout_seconds=float(timeout_seconds))
        approved = final.get("status") == "approved"
        note_str = f"（备注：{final['decision_note']}）" if final.get("decision_note") else ""
        if approved:
            txt = f"手机端已批准执行 `{entry['id']}`：{entry['title']}{note_str}"
        else:
            txt = f"手机端未批准 `{entry['id']}`（状态：{final.get('status')}）：{entry['title']}{note_str}"
        return _result(txt, {"ok": True, "approved": approved, "approval": final})

    @mcp.tool(
        name="git_worktree_workflow",
        title="内置 Git Worktree 隔离分支 / Diff / Commit / Push / PR",
        description=(
            "Manage isolated per-thread git worktrees and mobile-ready Git workflows. "
            "action: 'diff' | 'list' | 'create_worktree' | 'remove_worktree' | 'commit' | 'push' | 'pr'."
        ),
    )
    async def git_worktree_workflow(
        action: str = "diff",
        repo_path: str = "",
        workdir: str = "",
        branch_name: str = "",
        base_ref: str = "HEAD",
        worktree_path: str = "",
        delete_branch: bool = False,
        message: str = "",
        stage_all: bool = True,
        remote: str = "origin",
        pr_title: str = "",
        pr_body: str = "",
        pr_base: str = "",
        draft: bool = False,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        from ag_phone_bridge.remote.git_workflow import GitWorkflowError

        br = _get_bridge(workspace_root)
        act = (action or "diff").strip().lower()
        target_dir = Path((workdir or repo_path or str(br.workspace_root)).strip()).expanduser().resolve()
        try:
            if act == "list":
                wts = await asyncio.to_thread(br.git_mgr.list_worktrees, target_dir)
                return _result(json.dumps(wts, ensure_ascii=False, indent=2), {"ok": True, "worktrees": wts})
            if act == "create_worktree":
                res = await asyncio.to_thread(
                    br.git_mgr.create_worktree, target_dir, branch_name=branch_name, base_ref=base_ref
                )
                return _result(
                    f"已创建隔离 Git Worktree：`{res['worktree_path']}`（分支 `{res['branch']}`）",
                    res,
                )
            if act == "remove_worktree":
                res = await asyncio.to_thread(
                    br.git_mgr.remove_worktree,
                    target_dir,
                    Path(worktree_path).expanduser().resolve(),
                    delete_branch=delete_branch,
                )
                return _result(f"已移除 Worktree：`{res['removed']}`", res)
            if act == "commit":
                res = await asyncio.to_thread(br.git_mgr.commit_changes, target_dir, message, stage_all=stage_all)
                return _result(f"已提交 `{res['commit_sha']}` 到分支 `{res['branch']}`", res)
            if act == "push":
                res = await asyncio.to_thread(br.git_mgr.push_branch, target_dir, remote=remote)
                return _result(f"已推送分支 `{res['branch']}` 到 `{res['remote']}`", res)
            if act == "pr":
                res = await asyncio.to_thread(
                    br.git_mgr.create_pull_request,
                    target_dir,
                    title=pr_title or message,
                    body=pr_body,
                    base=pr_base,
                    draft=draft,
                )
                return _result(f"已创建 PR：{res['pr_url']}", res)
            res = await asyncio.to_thread(br.git_mgr.inspect_diff, target_dir)
            txt = (
                f"分支 `{res['branch']}` ({res['head']}) | 变更 {res['changed_count']} 文件 "
                f"(+{res['total_added']} / -{res['total_deleted']})\n\n"
                + (res["diff"][:4000] if res["diff"] else "工作区干净，无未提交变更。")
            )
            return _result(txt, res)
        except (GitWorkflowError, ValueError) as exc:
            return _result(f"Git 工作流失败：{exc}", {"ok": False, "error": str(exc)}, is_error=True)

    # ------------------------------------------------------------------
    # Native LAN Drop (LocalSend v2.2 Compatible) MCP & Sidecar Tools
    # ------------------------------------------------------------------
    async def _landrop_proxy(
        method: str,
        endpoint: str,
        body: Optional[Dict[str, Any]] = None,
        workspace_root: Optional[str] = None,
        timeout: float = 20.0,
    ) -> Optional[Dict[str, Any]]:
        ws = _resolve_workspace(workspace_root)
        tok, _ = _read_pairing_config_fast(ws)
        url = f"http://127.0.0.1:8787/api/remote/landrop/{endpoint.lstrip('/')}"
        try:
            hc = _get_http_client()
            if method.upper() == "GET":
                r = await hc.get(url, headers={"X-VH-Token": tok}, timeout=timeout)
            else:
                r = await hc.post(url, headers={"X-VH-Token": tok}, json=body or {}, timeout=timeout)
            if r.status_code < 500:
                data = r.json()
                if r.status_code >= 400:
                    return {"ok": False, "error": data.get("detail") or f"HTTP {r.status_code}"}
                return data
        except Exception:
            return None
        return None

    def _local_landrop_fallback(workspace_root: Optional[str] = None) -> Any:
        from ag_phone_bridge.lan_drop import LanDropService

        ws = _resolve_workspace(workspace_root)
        sb = _resolve_sandbox_root(ws, explicit_workspace=workspace_root)
        return LanDropService(workspace_root=ws, sandbox_root=sb)

    @mcp.tool(
        name="lan_drop_discover",
        title="发现局域网内附近设备（局域网快传 / LocalSend v2.2 互通）",
        description=(
            "Discover nearby phones, tablets, and computers on the same Wi-Fi LAN using zero-config UDP multicast "
            "(224.0.0.167:53317) or optional /24 subnet scan / direct IP probe. Compatible with all LocalSend v2.2 devices."
        ),
    )
    async def lan_drop_discover(
        subnet_scan: bool = False,
        probe_ip: str = "",
        port: int = 53317,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        if probe_ip.strip():
            data = await _landrop_proxy(
                "POST", "probe", {"ip": probe_ip.strip(), "port": port}, workspace_root=workspace_root
            )
            if data is None:
                svc = _local_landrop_fallback(workspace_root)
                peer = await svc.probe_peer(probe_ip.strip(), port=port, source="manual")
                data = {"ok": peer is not None, "peer": peer.to_dict() if peer else None, "status": svc.status()}
            if not data.get("ok"):
                return _result(f"未在 {probe_ip}:{port} 发现设备：{data.get('error', '')}", data, is_error=True)
            p = data.get("peer") or {}
            return _result(f"已发现设备：{p.get('alias')} ({p.get('ip')}:{p.get('port')} · {p.get('device_model')})", data)

        data = await _landrop_proxy(
            "POST", "scan", {"subnet_scan": subnet_scan, "port": port}, workspace_root=workspace_root, timeout=15.0
        )
        if data is None:
            svc = _local_landrop_fallback(workspace_root)
            await svc.scan_network(subnet_scan=subnet_scan, port=port)
            data = svc.status()
        peers = data.get("peers") or []
        lines = [f"- {p['alias']} [{p.get('device_type')}] {p['ip']}:{p['port']} ({p.get('protocol')})" for p in peers]
        txt = (
            f"局域网快传本机「{data.get('alias')}」（{data.get('lan_ip')}:{data.get('port')}）已发现 {len(peers)} 台附近设备：\n"
            + ("\n".join(lines) if lines else "暂无其他在线设备（请确认对方已打开万物协同或 LocalSend 且在同一 Wi-Fi）。")
        )
        return _result(txt, data)

    @mcp.tool(
        name="lan_drop_send",
        title="向局域网内手机/电脑极速直传文件、文件夹或文本",
        description=(
            "Beam local files, folders, or text messages straight to any nearby phone or computer over Wi-Fi LAN "
            "(full LocalSend v2.2 protocol, SHA-256 verified, zero internet/cable needed). "
            "`target` can be a discovered device alias, fingerprint, or IP[:port]."
        ),
    )
    async def lan_drop_send(
        target: str,
        file_paths: Optional[List[str]] = None,
        text: str = "",
        pin: str = "",
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        from ag_phone_bridge.lan_drop import LanDropError

        body = {"target": target, "file_paths": file_paths or [], "text": text, "pin": pin}
        data = await _landrop_proxy("POST", "send", body, workspace_root=workspace_root, timeout=180.0)
        if data is None:
            svc = _local_landrop_fallback(workspace_root)
            try:
                data = await svc.send_to_peer(target=target, file_paths=file_paths, text=text, pin=pin)
            except LanDropError as exc:
                return _result(f"局域网快传发送失败：{exc}", {"ok": False, "error": str(exc)}, is_error=True)
        if not data.get("ok"):
            return _result(f"局域网快传发送失败：{data.get('error', '未知错误')}", data, is_error=True)
        peer = data.get("peer") or {}
        txt = f"已通过局域网快传发送 {data.get('sent_count', 0)} 项（{data.get('total_bytes', 0)} B）给「{peer.get('alias', target)}」({peer.get('ip', '')})。"
        return _result(txt, data)

    @mcp.tool(
        name="lan_drop_inbox",
        title="查看局域网快传收件箱（已接收文件与文本历史）",
        description="List recent files, folders, and text messages received over LAN Drop in the isolated sandbox (`局域网快传/`).",
    )
    async def lan_drop_inbox(
        limit: int = 20,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        data = await _landrop_proxy("GET", "status", workspace_root=workspace_root)
        if data is None:
            data = _local_landrop_fallback(workspace_root).status()
        hist = (data.get("history") or [])[: max(1, min(50, limit))]
        lines = [
            f"- [{'收' if h.get('direction') == 'receive' else '发'}] {h.get('file_name')} ({h.get('size_bytes')} B) "
            f"来自/发往 {h.get('peer_alias')} -> `{h.get('local_path')}`"
            for h in hist
        ]
        txt = (
            f"局域网快传收件箱（保存目录：`{data.get('receive_root')}`，最近 {len(hist)} 条）：\n"
            + ("\n".join(lines) if lines else "暂无传输记录")
        )
        return _result(txt, data)

    @mcp.tool(
        name="lan_drop_share_link",
        title="开启/关闭局域网免 App 网页快传分享（浏览器扫码即下）",
        description="Start or stop a LAN reverse-transfer share session (LocalSend Download API + built-in browser page) so any phone can download files with zero app installed.",
    )
    async def lan_drop_share_link(
        action: str = "start",
        file_paths: Optional[List[str]] = None,
        text: str = "",
        pin: Optional[str] = None,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        body: Dict[str, Any] = {"action": action, "file_paths": file_paths or [], "text": text}
        if pin is not None:
            body["pin"] = pin
        data = await _landrop_proxy("POST", "share", body, workspace_root=workspace_root)
        if data is None:
            return _result("请先启动本地远程网关（侧边栏点「一键启动服务」或 `agent-phone remote`）以保持网页分享链接在线。", {"ok": False}, is_error=True)
        if not data.get("ok"):
            return _result(f"网页快传操作失败：{data.get('error', '')}", data, is_error=True)
        sh = data.get("share") or {}
        if sh.get("active"):
            lan_ip = get_lan_ip()
            http_url = f"http://{lan_ip}:8787/landrop"
            txt = f"已开启局域网免 App 网页快传（{len(sh.get('files') or [])} 个文件）：浏览器打开 `{http_url}` 或 `{sh.get('url')}` 即可直接下载。"
        else:
            txt = "已停止局域网网页快传分享。"
        return _result(txt, data)

    @mcp.tool(name="app_landrop_action", meta=APP_ONLY_META)
    async def app_landrop_action(
        action: str = "status",
        subnet_scan: bool = False,
        probe_ip: str = "",
        port: int = 53317,
        target: str = "",
        file_paths: Optional[List[str]] = None,
        text: str = "",
        alias: Optional[str] = None,
        quick_save: Optional[bool] = None,
        pin: Optional[str] = None,
        session_id: str = "",
        accept: bool = True,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        act = (action or "status").strip().lower()
        if act == "scan":
            res = await _landrop_proxy("POST", "scan", {"subnet_scan": subnet_scan, "port": port}, workspace_root=workspace_root, timeout=15.0)
        elif act == "probe":
            res = await _landrop_proxy("POST", "probe", {"ip": probe_ip, "port": port}, workspace_root=workspace_root)
        elif act == "settings":
            payload: Dict[str, Any] = {}
            if alias is not None:
                payload["alias"] = alias
            if quick_save is not None:
                payload["quick_save"] = quick_save
            if pin is not None:
                payload["pin"] = pin
            res = await _landrop_proxy("POST", "settings", payload, workspace_root=workspace_root)
        elif act == "send":
            res = await _landrop_proxy(
                "POST", "send", {"target": target, "file_paths": file_paths or [], "text": text, "pin": pin or ""}, workspace_root=workspace_root, timeout=180.0
            )
        elif act == "decide":
            res = await _landrop_proxy("POST", "decide", {"session_id": session_id, "accept": accept}, workspace_root=workspace_root)
        elif act in {"share_start", "share_stop"}:
            res = await _landrop_proxy(
                "POST",
                "share",
                {"action": "start" if act == "share_start" else "stop", "file_paths": file_paths or [], "text": text},
                workspace_root=workspace_root,
            )
        elif act == "reveal":
            res = await _landrop_proxy(
                "POST",
                "open-folder",
                {"path": (file_paths or [""])[0], "reveal": True},
                workspace_root=workspace_root,
            )
            if res is not None:
                st_after = await _landrop_proxy("GET", "status", workspace_root=workspace_root)
                if st_after:
                    res = {**st_after, "revealed_path": res.get("path", "")}
        elif act == "pick_share":
            res = await _landrop_proxy(
                "POST",
                "pick-and-share",
                {},
                workspace_root=workspace_root,
                timeout=125.0,
            )
        elif act == "open_inbox":
            import shutil as _shutil
            import subprocess as _subprocess

            svc = _local_landrop_fallback(workspace_root)
            svc.receive_root.mkdir(parents=True, exist_ok=True)
            if _shutil.which("open"):
                _subprocess.Popen(["open", str(svc.receive_root)], stdout=_subprocess.DEVNULL, stderr=_subprocess.DEVNULL)
            res = await _landrop_proxy("GET", "status", workspace_root=workspace_root) or svc.status()
        else:
            res = await _landrop_proxy("GET", "status", workspace_root=workspace_root)

        if res is None:
            svc = _local_landrop_fallback(workspace_root)
            res = svc.status()
            res["gateway_offline"] = True
        else:
            res.setdefault("gateway_offline", False)
            lan_ip = get_lan_ip()
            pinfo = await _build_pairing_info(workspace_root=workspace_root, allow_cached_gw=True)
            srv_cfg = pinfo.get("server_config") or {}
            active_base = str(pinfo.get("base_url") or "").rstrip("/")
            tok_q = urllib.parse.quote(str(pinfo.get("token") or ""), safe="")
            lan_url = f"http://{lan_ip}:8787/landrop?token={tok_q}" if tok_q else f"http://{lan_ip}:8787/landrop"
            res["lan_web_url"] = lan_url
            res["lan_web_qr_svg"] = _get_qr_cached(lan_url)
            hotspot_direct = bool(res.get("hotspot_direct")) or lan_ip.startswith("172.20.10.") or lan_ip.startswith("192.168.2.")
            res["hotspot_direct"] = hotspot_direct
            # When Mac is on direct hotspot / Mac Wi-Fi sharing, default QR to LAN (50-100 MB/s, 497x faster!)
            # Otherwise if user configured an HTTPS remote/relay server, default to remote QR so campus Wi-Fi / 5G never hangs.
            if srv_cfg.get("mode") != "lan" and active_base and active_base != f"http://{lan_ip}:8787":
                remote_url = f"{active_base}/landrop?token={tok_q}" if tok_q else f"{active_base}/landrop"
                res["remote_web_url"] = remote_url
                res["remote_web_qr_svg"] = _get_qr_cached(remote_url)
                if hotspot_direct:
                    res["http_web_url"] = lan_url
                    res["http_web_qr_svg"] = res["lan_web_qr_svg"]
                    res["qr_route"] = "lan"
                else:
                    res["http_web_url"] = remote_url
                    res["http_web_qr_svg"] = res["remote_web_qr_svg"]
                    res["qr_route"] = "remote"
            else:
                res["remote_web_url"] = ""
                res["remote_web_qr_svg"] = ""
                res["http_web_url"] = lan_url
                res["http_web_qr_svg"] = res["lan_web_qr_svg"]
                res["qr_route"] = "lan"
        return _result("ok", res, is_error=res.get("ok") is False)

    @mcp.tool(name="app_dispatch_phone_command", meta=APP_ONLY_META)
    async def app_dispatch_phone_command(
        instruction: str = "",
        phone_files: Optional[List[Dict[str, Any]]] = None,
        local_files: Optional[List[Dict[str, Any]]] = None,
        telemetry: Optional[Dict[str, Any]] = None,
        context_text: str = "",
        context_label: str = "",
        harness: str = "antigravity",
        prepare_only: bool = False,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        """Pull selected phone files & collected phone telemetry/context into an isolated sandbox and dispatch the user's instruction to AI."""
        import httpx
        from ag_phone_bridge.remote.antigravity_bridge import RemoteAntigravityBridge

        ws = _resolve_workspace(workspace_root)
        sb = _resolve_sandbox_root(ws, explicit_workspace=workspace_root)
        mgr = _active_folder_mgr(workspace_root)

        clean_inst = (instruction or "").strip()
        pfiles = list(phone_files or [])[:12]
        lfiles = list(local_files or [])[:12]
        has_tel = isinstance(telemetry, dict) and bool(telemetry)
        clean_ctx = (context_text or "").strip()

        if not clean_inst and not pfiles and not lfiles and not has_tel and not clean_ctx:
            return _result("请输入要执行的指令或先勾选要处理的手机数据。", {"ok": False, "error": "指令与数据均为空"}, is_error=True)

        if not clean_inst:
            clean_inst = "请读取并整理我收集的以下手机数据与文件，总结重点并给出清晰的处理建议。"

        short_title = re.sub(r"\s+", " ", clean_inst)[:24] or "手机数据处理"
        task_info = mgr.open_task_folder(
            task_name=short_title,
            requirement=clean_inst,
            phone_context=f"来源：万物协同侧边栏指令台（文件 {len(pfiles) + len(lfiles)} 个）",
        )
        inbound_dir = Path(task_info.inbound_path)
        inbound_dir.mkdir(parents=True, exist_ok=True)

        pulled_list: List[Dict[str, Any]] = []
        pull_errors: List[str] = []
        for item in pfiles:
            rpath = str(item.get("remote_path") or "").strip()
            if not rpath:
                continue
            bid = str(item.get("bundle_id") or "").strip() or None
            try:
                pulled = await phone.pull_file(remote_path=rpath, dest_dir=inbound_dir, bundle_id=bid)
                pdict = pulled.to_dict()
                try:
                    mgr.record_imported_file(Path(task_info.folder_path), pdict)
                except Exception:
                    pass
                pulled_list.append(pdict)
            except Exception as exc:
                pull_errors.append(f"{item.get('name') or rpath}: {exc}")

        snapshot_md_path = ""
        snapshot_json_path = ""
        if has_tel or clean_ctx:
            md_parts: List[str] = [f"# 手机采集数据快照（{context_label or 'Type-C 手机数据'}）", ""]
            if has_tel and telemetry:
                json_p = inbound_dir / "phone_telemetry.json"
                json_p.write_text(json.dumps(telemetry, ensure_ascii=False, indent=2), encoding="utf-8")
                snapshot_json_path = str(json_p)
                md_parts.append("## 手机内存、存储、电池与运行状态")
                md_parts.append("```json")
                md_parts.append(json.dumps(telemetry, ensure_ascii=False, indent=2)[:8000])
                md_parts.append("```")
                md_parts.append("")
            if clean_ctx:
                md_parts.append(f"## {context_label or '手机屏幕 / 通知 / 应用内容'}")
                md_parts.append(clean_ctx[:12000])
                md_parts.append("")
            snap_p = inbound_dir / "phone_data_snapshot.md"
            snap_p.write_text("\n".join(md_parts), encoding="utf-8")
            snapshot_md_path = str(snap_p)

        prompt_lines: List[str] = [clean_inst, "", "---", "### 已自动采集并落盘到独立沙盘的手机数据："]
        prompt_lines.append(f"- 独立沙盘任务目录：`{task_info.folder_path}`")
        for pf in pulled_list:
            prompt_lines.append(
                f"- 手机文件：`{pf['local_path']}`（原路径 `{pf['remote_path']}`，{pf['size_bytes']} B，SHA-256 `{str(pf['sha256'])[:16]}`）"
            )
        for lf in lfiles:
            lp = str(lf.get("local_path") or "").strip()
            if lp:
                prompt_lines.append(f"- 本地/快传文件：`{lp}`（{lf.get('name') or Path(lp).name}）")
        if snapshot_md_path:
            prompt_lines.append(f"- 手机数据快照：`{snapshot_md_path}`")
        if snapshot_json_path:
            prompt_lines.append(f"- 系统指标原始 JSON：`{snapshot_json_path}`")
        if pull_errors:
            prompt_lines.append(f"- 部分文件拉取跳过：{'; '.join(pull_errors)}")
        prompt_lines.append("")
        prompt_lines.append("请直接读取上述沙盘中的文件/数据快照，按要求完成处理并将输出产物写入该沙盘目录的 `output/` 中。")
        compiled_prompt = "\n".join(prompt_lines)

        if prepare_only:
            return _result(
                "已拉取手机数据并准备好指令",
                {
                    "ok": True,
                    "mode": "in_chat",
                    "compiled_prompt": compiled_prompt,
                    "task_dir": task_info.folder_path,
                    "task_rel_path": task_info.rel_path,
                    "pulled_files": pulled_list,
                    "pull_errors": pull_errors,
                },
            )

        # Standalone left-sidebar mode or explicit external harness: dispatch immediately via gateway or local bridge!
        chosen_harness = (harness or "antigravity").strip() or "antigravity"
        tok, _ = _read_pairing_config_fast(ws)
        dispatched_job: Optional[Dict[str, Any]] = None
        gw_err = ""
        try:
            async with httpx.AsyncClient(timeout=20.0, trust_env=False) as hc:
                r = await hc.post(
                    "http://127.0.0.1:8787/api/remote/dispatch",
                    headers={"X-VH-Token": tok},
                    json={
                        "text": compiled_prompt,
                        "task_name": short_title,
                        "target_folder": task_info.rel_path,
                        "harness": chosen_harness,
                        "source": "sidecar_panel",
                        "background": True,
                    },
                )
                if r.status_code < 400:
                    d = r.json()
                    if d.get("ok") and isinstance(d.get("job"), dict):
                        dispatched_job = d["job"]
                    else:
                        gw_err = str(d.get("spoken_ack") or d.get("detail") or "")
                else:
                    gw_err = f"HTTP {r.status_code}"
        except Exception as exc:
            gw_err = str(exc)

        if dispatched_job is None:
            try:
                br = RemoteAntigravityBridge(workspace_root=ws, sandbox_root=sb)
                job = await br.dispatch_task(
                    instruction=compiled_prompt,
                    source="sidecar_panel",
                    task_name=short_title,
                    target_folder=task_info.rel_path,
                    harness=chosen_harness,
                    background=False,
                )
                dispatched_job = job.to_dict()
            except Exception as exc:
                return _result(
                    f"派发指令失败：{exc}",
                    {
                        "ok": False,
                        "error": f"{exc} ({gw_err})" if gw_err else str(exc),
                        "task_dir": task_info.folder_path,
                        "pulled_files": pulled_list,
                    },
                    is_error=True,
                )

        return _result(
            f"已派发给 {chosen_harness} 执行",
            {
                "ok": not bool(dispatched_job.get("error")),
                "mode": "dispatched",
                "harness": chosen_harness,
                "job": dispatched_job,
                "task_dir": task_info.folder_path,
                "task_rel_path": task_info.rel_path,
                "pulled_files": pulled_list,
                "pull_errors": pull_errors,
                "error": dispatched_job.get("error") or "",
            },
            is_error=bool(dispatched_job.get("error")),
        )

    @mcp.tool(name="app_poll_phone_command", meta=APP_ONLY_META)
    async def app_poll_phone_command(
        job_id: str,
        workspace_root: Optional[str] = None,
    ) -> types.CallToolResult:
        import httpx

        ws = _resolve_workspace(workspace_root)
        tok, _ = _read_pairing_config_fast(ws)
        try:
            async with httpx.AsyncClient(timeout=8.0, trust_env=False) as hc:
                r = await hc.get(f"http://127.0.0.1:8787/api/remote/jobs/{job_id}", headers={"X-VH-Token": tok})
                if r.status_code < 400:
                    data = r.json()
                    return _result("ok", {"ok": True, "job": data.get("job") or data})
        except Exception:
            pass
        jobs_file = ws / ".harness" / "remote_jobs.json"
        if jobs_file.exists():
            try:
                raw = json.loads(jobs_file.read_text(encoding="utf-8"))
                items = raw if isinstance(raw, list) else raw.get("jobs", [])
                for j in items:
                    if isinstance(j, dict) and j.get("job_id") == job_id:
                        return _result("ok", {"ok": True, "job": j})
            except Exception:
                pass
        return _result("not found", {"ok": False, "error": "任务未找到"})

    return mcp


def main() -> None:
    ws = None
    for arg in sys.argv[1:]:
        if arg.startswith("--workspace="):
            ws = Path(arg.split("=", 1)[1]).expanduser().resolve()
    server = create_mcp_server(default_workspace_root=ws)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
