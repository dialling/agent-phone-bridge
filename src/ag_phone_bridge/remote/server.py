from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from fastapi import FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse

from ag_phone_bridge.lan_drop import LanDropError, LanDropService
from ag_phone_bridge.remote.android_builder import (
    build_android_http_shortcuts_json,
    build_android_termux_helper,
)
from ag_phone_bridge.remote.antigravity_bridge import PRIVACY_GUARANTEE, RemoteAntigravityBridge
from ag_phone_bridge.remote.asr_optional import OptionalLocalASR
from ag_phone_bridge.remote.git_workflow import GitWorkflowError
from ag_phone_bridge.remote.net import get_lan_ip, get_machine_name
from ag_phone_bridge.remote.power import KeepAwakeManager
from ag_phone_bridge.remote.shortcuts_builder import generate_all_iphone_shortcuts, is_apple_signed_shortcut


def decode_audio_to_16k_pcm16(raw_bytes: bytes, filename: str = "voice.webm") -> bytes:
    """Decode mobile audio container (m4a/aac/webm/opus/ogg/mp3/wav) into 16kHz mono PCM16 bytes."""
    if not raw_bytes:
        return b""
    try:
        import av

        out = bytearray()
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        with av.open(io.BytesIO(raw_bytes)) as container:
            audio_streams = [s for s in container.streams if s.type == "audio"]
            if audio_streams:
                for frame in container.decode(audio_streams[0]):
                    for rf in resampler.resample(frame):
                        out.extend(rf.to_ndarray().tobytes())
                for rf in resampler.resample(None):
                    out.extend(rf.to_ndarray().tobytes())
        if out:
            return bytes(out)
    except Exception:
        pass

    afconvert = shutil.which("afconvert")
    if afconvert:
        suffix = Path(filename).suffix or ".m4a"
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / f"in{suffix}"
            dst = Path(td) / "out.wav"
            src.write_bytes(raw_bytes)
            proc = subprocess.run(
                [afconvert, "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(src), str(dst)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if proc.returncode == 0 and dst.exists():
                import wave

                with wave.open(str(dst), "rb") as wf:
                    return wf.readframes(wf.getnframes())
    return b""


def synthesize_chinese_wav(text: str, voice: str = "Tingting") -> bytes:
    """Synthesize spoken Chinese summary to a compact 16kHz WAV for phone/Bluetooth earbud playback."""
    cleaned = " ".join(text.strip().split())[:600]
    say_bin = shutil.which("say")
    afconvert = shutil.which("afconvert")
    if not cleaned or not say_bin or not afconvert:
        return b""
    with tempfile.TemporaryDirectory() as td:
        aiff = Path(td) / "reply.aiff"
        wav = Path(td) / "reply.wav"
        p1 = subprocess.run([say_bin, "-v", voice, "-r", "205", "-o", str(aiff), cleaned], stderr=subprocess.DEVNULL)
        if p1.returncode != 0 or not aiff.exists():
            subprocess.run([say_bin, "-r", "205", "-o", str(aiff), cleaned], stderr=subprocess.DEVNULL)
        if not aiff.exists():
            return b""
        p2 = subprocess.run(
            [afconvert, "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(wav)],
            stderr=subprocess.DEVNULL,
        )
        if p2.returncode == 0 and wav.exists():
            return wav.read_bytes()
    return b""


def create_remote_app(
    bridge: Optional[RemoteAntigravityBridge] = None,
    workspace_root: Optional[Path] = None,
    asr_provider: Optional[Any] = None,
    lan_drop_service: Optional[LanDropService] = None,
) -> FastAPI:
    ws = (workspace_root or Path(os.getenv("AG_PHONE_WORKSPACE_ROOT") or Path.cwd())).expanduser().resolve()
    remote_bridge = bridge or RemoteAntigravityBridge(workspace_root=ws)
    power_mgr = remote_bridge.power_mgr
    asr = asr_provider if asr_provider is not None else OptionalLocalASR()
    lan_drop = lan_drop_service or LanDropService(
        workspace_root=remote_bridge.workspace_root,
        sandbox_root=remote_bridge.sandbox_root,
    )
    mobile_html_path = Path(__file__).parent / "mobile.html"

    app = FastAPI(title="Agent Phone Bridge Remote Gateway", version="0.2.0")
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    app.state.bridge = remote_bridge
    app.state.asr = asr
    app.state.lan_drop = lan_drop
    app.state.power_watchdog_task = None
    mobile_html_cache: Dict[str, Any] = {"mtime_ns": 0, "html": ""}
    health_cache: Dict[str, Any] = {"ts": 0.0, "payload": None}

    def _invalidate_health_cache() -> None:
        health_cache["ts"] = 0.0
        health_cache["payload"] = None

    def _compute_health() -> Dict[str, Any]:
        import platform as _platform

        harnesses_info = remote_bridge.list_harnesses()
        any_ready = any(bool(h.get("available")) for h in harnesses_info["harnesses"])
        m_name = get_machine_name()
        m_id = hashlib.sha256(f"{m_name}|{remote_bridge.sandbox_root}".encode("utf-8")).hexdigest()[:10]
        return {
            "ok": True,
            "machine_name": m_name,
            "machine_id": m_id,
            "platform": f"{_platform.system()} {_platform.machine()}",
            "workspace_root": str(remote_bridge.workspace_root),
            "sandbox_root": str(remote_bridge.sandbox_root),
            "antigravity_connected": remote_bridge.ag_client.is_configured,
            "any_harness_ready": any_ready,
            "default_harness": harnesses_info["default_harness"],
            "harnesses": harnesses_info["harnesses"],
            "project_id": remote_bridge.ag_client.project_id,
            "lan_ip": get_lan_ip(),
            "keep_awake": power_mgr.status(),
            "server_config": remote_bridge.get_server_config(),
            "lan_drop": {
                "running": lan_drop._running,
                "alias": lan_drop.alias,
                "port": lan_drop.bound_port,
                "peer_count": len(lan_drop.peers),
                "pending_count": len(lan_drop.list_pending_incoming()),
            },
            "pending_approvals_count": len(remote_bridge.approval_mgr.list_requests(status="pending", limit=50)),
        }

    def _get_mobile_html() -> str:
        try:
            mt = mobile_html_path.stat().st_mtime_ns
            if mobile_html_cache["html"] and mobile_html_cache["mtime_ns"] == mt:
                return str(mobile_html_cache["html"])
            content = mobile_html_path.read_text(encoding="utf-8")
            mobile_html_cache["mtime_ns"] = mt
            mobile_html_cache["html"] = content
            return content
        except Exception:
            return mobile_html_path.read_text(encoding="utf-8")

    @app.on_event("startup")
    async def _start_power_watchdog() -> None:
        power_mgr.register_gateway_pid(os.getpid())
        if remote_bridge.desktop_sender.is_available():
            async def _warm_ax_bin() -> None:
                try:
                    await remote_bridge.desktop_sender.ensure_binary()
                except Exception:
                    pass

            asyncio.create_task(_warm_ax_bin())

        async def _pull_and_replay_relay_mailbox(retries: int = 1) -> int:
            relay_base = remote_bridge.get_active_relay_url()
            if not relay_base or not remote_bridge.pairing_token:
                return 0
            st_cur = power_mgr._load_state()
            wake_iv = int(st_cur.get("wake_interval_seconds") or power_mgr.default_wake_interval_seconds)
            pull_url = f"{relay_base}/api/relay/mailbox/pull?wake_interval={wake_iv}&token={urllib.parse.quote(remote_bridge.pairing_token)}"
            ack_url = f"{relay_base}/api/relay/mailbox/ack?token={urllib.parse.quote(remote_bridge.pairing_token)}"
            import httpx

            items: List[Dict[str, Any]] = []
            for attempt in range(max(1, retries)):
                try:
                    async with httpx.AsyncClient(timeout=4.0) as hc:
                        r = await hc.get(pull_url, headers={"X-VH-Token": remote_bridge.pairing_token})
                        if r.status_code == 200:
                            data = r.json()
                            if data.get("ok") and isinstance(data.get("items"), list):
                                items = data["items"]
                            break
                except Exception:
                    if attempt + 1 < retries:
                        await asyncio.sleep(1.1)
            if not items:
                return 0

            # Wake full speed IMMEDIATELY before replaying tasks!
            replayed_ids: List[str] = []
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", timeout=60.0) as local_hc:
                for it in items:
                    mid = str(it.get("id") or "")
                    method = str(it.get("method") or "POST").upper()
                    path = str(it.get("path") or "/")
                    query = str(it.get("query") or "")
                    ctype = str(it.get("content_type") or "application/json")
                    raw_body = base64.b64decode(str(it.get("body_b64") or "")) if it.get("body_b64") else b""
                    full_path = f"{path}?{query}" if query else path
                    try:
                        await asyncio.to_thread(power_mgr.notify_work_started, f"mbx_{mid}")
                        resp = await local_hc.request(
                            method,
                            full_path,
                            content=raw_body,
                            headers={"Content-Type": ctype, "X-VH-Token": remote_bridge.pairing_token},
                        )
                        if resp.status_code < 500:
                            replayed_ids.append(mid)
                    except Exception:
                        pass
            if replayed_ids:
                try:
                    async with httpx.AsyncClient(timeout=4.0) as hc:
                        await hc.post(
                            ack_url,
                            headers={"X-VH-Token": remote_bridge.pairing_token},
                            json={"ids": replayed_ids, "ok": True},
                        )
                except Exception:
                    pass
            return len(replayed_ids)

        async def _warm_convs() -> None:
            try:
                health_cache["payload"] = await asyncio.to_thread(_compute_health)
                health_cache["ts"] = time.monotonic()
                await remote_bridge.list_live_conversations(limit=50, fresh=True)
                await _pull_and_replay_relay_mailbox(retries=1)
            except Exception:
                pass

        asyncio.create_task(_warm_convs())

        async def _loop() -> None:
            delay = 2.0
            prev_wall = time.time()
            prev_mono = time.monotonic()
            last_mbx_poll = time.monotonic()
            try:
                while True:
                    await asyncio.sleep(delay)
                    now_wall = time.time()
                    now_mono = time.monotonic()
                    wall_dt = now_wall - prev_wall
                    mono_dt = now_mono - prev_mono
                    prev_wall, prev_mono = now_wall, now_mono

                    # Detect genuine macOS Hardware Sleep -> DarkWake clock jump (> 5s wall drift)!
                    if (wall_dt - mono_dt) > 5.0:
                        try:
                            replayed = await _pull_and_replay_relay_mailbox(retries=8)
                            local_pending = bool(remote_bridge.list_pending_replies())
                            await asyncio.to_thread(
                                power_mgr.on_system_wake_check,
                                has_pending_work=(replayed > 0 or local_pending),
                            )
                            last_mbx_poll = time.monotonic()
                        except Exception:
                            pass
                    elif (now_mono - last_mbx_poll) >= 30.0:
                        last_mbx_poll = now_mono
                        try:
                            await _pull_and_replay_relay_mailbox(retries=1)
                        except Exception:
                            pass

                    try:
                        res = await asyncio.to_thread(power_mgr.tick)
                        delay = max(1.0, min(10.0, float((res or {}).get("next_tick_seconds") or 2.0)))
                    except Exception:
                        delay = 2.0
            except asyncio.CancelledError:
                return

        app.state.power_watchdog_task = asyncio.create_task(_loop())
        if not os.getenv("PYTEST_CURRENT_TEST") and os.getenv("AG_PHONE_DISABLE_LANDROP") != "1":
            try:
                await lan_drop.start()
            except Exception:
                pass

    @app.on_event("shutdown")
    async def _stop_power_watchdog() -> None:
        task = getattr(app.state, "power_watchdog_task", None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        try:
            await lan_drop.stop()
        except Exception:
            pass

    def _require_auth(
        token_q: Optional[str] = Query(default=None, alias="token"),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> None:
        candidate = token_q or x_vh_token
        if not candidate and authorization and authorization.lower().startswith("bearer "):
            candidate = authorization[7:].strip()
        if not remote_bridge.verify_token(candidate):
            raise HTTPException(status_code=401, detail="Invalid or missing remote pairing token")

    @app.get("/", response_class=HTMLResponse)
    @app.get("/mobile", response_class=HTMLResponse)
    async def serve_mobile() -> HTMLResponse:
        return HTMLResponse(
            _get_mobile_html(),
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/api/remote/health")
    async def remote_health(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        now_m = time.monotonic()
        cached = health_cache.get("payload")
        if cached is not None and (now_m - float(health_cache.get("ts") or 0.0)) < 3.0:
            if cached.get("project_id") == remote_bridge.ag_client.project_id and cached.get("default_harness") == remote_bridge.default_harness:
                cached["pending_approvals_count"] = len(remote_bridge.approval_mgr.list_requests(status="pending", limit=50))
                cached["server_config"] = remote_bridge.get_server_config()
                return cached
        payload = await asyncio.to_thread(_compute_health)
        health_cache["payload"] = payload
        health_cache["ts"] = time.monotonic()
        return payload

    @app.get("/api/remote/power")
    async def get_remote_power(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        return power_mgr.status()

    @app.post("/api/remote/power")
    async def set_remote_power(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        _invalidate_health_cache()
        body = await request.json()
        action = str(body.get("action") or "").strip().lower()
        gui_ready = bool(body["gui_ready"]) if "gui_ready" in body and body["gui_ready"] is not None else None
        prompt_admin = bool(body.get("prompt_admin", False))
        standby_mode = str(body.get("standby_mode") or "").strip().lower() or None
        wake_iv = int(body["wake_interval_seconds"]) if body.get("wake_interval_seconds") is not None else None
        if action in {"deep_sleep_now", "sleep_now", "deep_sleep"}:
            return await asyncio.to_thread(power_mgr.enter_deep_sleep_now, manual=True, wake_interval_seconds=wake_iv)
        if action in {"screen_off", "dim", "sleep_display"}:
            return await asyncio.to_thread(power_mgr.screen_off_now, gui_ready)
        if action in {"wake_screen", "wake"}:
            return await asyncio.to_thread(power_mgr.wake_screen)
        if action in {"eco_on", "eco_enable", "set_mode"}:
            return await asyncio.to_thread(
                power_mgr.set_eco_mode,
                True,
                screen_off=bool(body.get("screen_off_now", False)),
                standby_mode=standby_mode,
                wake_interval_seconds=wake_iv,
            )
        if action in {"eco_off", "eco_disable"}:
            return await asyncio.to_thread(power_mgr.set_eco_mode, False)
        if action in {"restore_system_lpm", "clear_legacy_lpm"}:
            return await asyncio.to_thread(power_mgr.restore_system_low_power_mode, prompt_admin)

        enabled = bool(body.get("enabled"))
        lid_close = bool(body.get("lid_close", False))
        low_power_mode = bool(body.get("low_power_mode", True))
        screen_off_now = bool(body.get("screen_off_now", False))
        if enabled:
            return await asyncio.to_thread(
                power_mgr.enable,
                lid_close,
                prompt_admin,
                low_power_mode,
                gui_ready,
                screen_off_now,
                standby_mode,
                wake_iv,
            )
        return await asyncio.to_thread(power_mgr.disable, prompt_admin)

    @app.get("/api/remote/harnesses")
    async def list_remote_harnesses(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        return {"ok": True, **remote_bridge.list_harnesses()}

    @app.post("/api/remote/config/harness")
    async def update_remote_harness(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        _invalidate_health_cache()
        body = await request.json()
        hid = str(body.get("harness") or body.get("default_harness") or "").strip()
        custom_cmd = body.get("custom_harness_cmd")
        try:
            updated = remote_bridge.set_default_harness(
                harness_id=hid,
                custom_cmd=str(custom_cmd) if custom_cmd is not None else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **updated}

    @app.get("/api/remote/privacy")
    async def get_remote_privacy_policy() -> Dict[str, Any]:
        return {"ok": True, "privacy": PRIVACY_GUARANTEE}

    @app.get("/api/remote/config/server")
    async def get_remote_server_config(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        return {"ok": True, "server_config": remote_bridge.get_server_config()}

    @app.post("/api/remote/config/server")
    async def update_remote_server_config(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        _invalidate_health_cache()
        body = await request.json()
        mode = str(body.get("mode") or body.get("server_mode") or "").strip()
        custom_url = body.get("custom_server_url")
        official_url = body.get("official_relay_url")
        try:
            cfg = remote_bridge.set_server_config(
                mode=mode,
                custom_server_url=str(custom_url) if custom_url is not None else None,
                official_relay_url=str(official_url) if official_url is not None else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "server_config": cfg}

    @app.get("/api/remote/folders")
    async def list_remote_folders(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        return {
            "ok": True,
            "sandbox_root": str(remote_bridge.sandbox_root),
            "folders": remote_bridge.list_work_folders(limit=50),
            "projects": remote_bridge.list_computer_projects(limit=50),
        }

    @app.post("/api/remote/folders")
    async def create_remote_folder(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        _invalidate_health_cache()
        body = await request.json()
        raw_name = str(body.get("name") or "").strip()
        try:
            folder = remote_bridge.create_work_folder(raw_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "ok": True,
            "folder": folder,
            "folders": remote_bridge.list_work_folders(limit=50),
            "projects": remote_bridge.list_computer_projects(limit=50),
        }

    @app.post("/api/remote/config/project")
    async def update_target_project(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        _invalidate_health_cache()
        body = await request.json()
        pid = str(body.get("project_id") or "").strip()
        sb = Path(str(body["sandbox_root"])) if body.get("sandbox_root") else None
        updated = remote_bridge.set_target_project(project_id=pid, sandbox_root=sb)
        return {"ok": True, **updated}

    @app.post("/api/remote/transcribe")
    async def remote_transcribe(
        audio: UploadFile = File(...),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        raw = await audio.read()
        pcm16 = await asyncio.to_thread(decode_audio_to_16k_pcm16, raw, audio.filename or "voice.webm")
        if not pcm16:
            raise HTTPException(status_code=400, detail="无法解码上传的音频文件")
        text = (await asr.transcribe_pcm16(pcm16, sample_rate=16000)).strip()
        return {"ok": True, "text": text, "pcm_bytes": len(pcm16)}

    @app.post("/api/remote/dispatch")
    async def remote_dispatch(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        ctype = (request.headers.get("content-type") or "").lower()
        text = ""
        task_name = ""
        model = "default"
        thinking_effort = "medium"
        security_level = "proceed-in-sandbox"
        target_folder = ""
        harness = ""
        use_worktree = False
        worktree_branch = ""
        source = "mobile_web"
        transcript = ""
        background = False
        staged_files: List[Tuple[str, bytes]] = []

        if "application/json" in ctype:
            body = await request.json()
            text = str(body.get("text") or body.get("instruction") or "").strip()
            task_name = str(body.get("task_name") or "").strip()
            model = str(body.get("model") or "default").strip()
            thinking_effort = str(body.get("thinking_effort") or "medium").strip()
            security_level = str(body.get("security_level") or "proceed-in-sandbox").strip()
            target_folder = str(body.get("target_folder") or "").strip()
            harness = str(body.get("harness") or "").strip()
            use_worktree = str(body.get("use_worktree") or "").strip().lower() in {"1", "true", "yes", "on"}
            worktree_branch = str(body.get("worktree_branch") or "").strip()
            source = str(body.get("source") or "shortcut").strip()
            background = str(body.get("background") or "").strip().lower() in {"1", "true", "yes"}
        else:
            form = await request.form()
            text = str(form.get("text") or form.get("instruction") or "").strip()
            task_name = str(form.get("task_name") or "").strip()
            model = str(form.get("model") or "default").strip()
            thinking_effort = str(form.get("thinking_effort") or "medium").strip()
            security_level = str(form.get("security_level") or "proceed-in-sandbox").strip()
            target_folder = str(form.get("target_folder") or "").strip()
            harness = str(form.get("harness") or "").strip()
            use_worktree = str(form.get("use_worktree") or "").strip().lower() in {"1", "true", "yes", "on"}
            worktree_branch = str(form.get("worktree_branch") or "").strip()
            source = str(form.get("source") or "mobile_web").strip()
            background = str(form.get("background") or "").strip().lower() in {"1", "true", "yes"}

            audio_up = form.get("audio")
            if isinstance(audio_up, UploadFile) or hasattr(audio_up, "read"):
                raw_audio = await audio_up.read()
                if raw_audio:
                    fname = getattr(audio_up, "filename", "voice.webm") or "voice.webm"
                    pcm16 = await asyncio.to_thread(decode_audio_to_16k_pcm16, raw_audio, fname)
                    if pcm16:
                        transcript = (await asr.transcribe_pcm16(pcm16, sample_rate=16000)).strip()
                        source = "mobile_voice"

            for key in ("files", "file"):
                for item in form.getlist(key):
                    if hasattr(item, "read"):
                        data = await item.read()
                        if data:
                            staged_files.append((getattr(item, "filename", "upload.bin") or "upload.bin", data))

        combined = "\n".join(x for x in [text, transcript] if x).strip()
        if not combined and not staged_files:
            raise HTTPException(status_code=400, detail="未收到有效指令、语音或文件")

        try:
            job = await remote_bridge.dispatch_task(
                instruction=combined,
                source=source,
                task_name=task_name,
                model=model,
                thinking_effort=thinking_effort,
                security_level=security_level,
                uploaded_files=staged_files,
                background=background,
                target_folder=target_folder,
                harness=harness,
                use_worktree=use_worktree,
                worktree_branch=worktree_branch,
            )
        except (ValueError, GitWorkflowError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        adapter = remote_bridge.harness_registry.get(job.harness)
        h_label = adapter.short_name if adapter else "Antigravity"
        return {
            "ok": not bool(job.error),
            "transcript": transcript,
            "job": job.to_dict(),
            "spoken_ack": (
                f"收到！已发给电脑上的 {h_label}，并在目录 {job.task_rel_path} 开始执行。"
                if not job.error
                else f"派发失败：{job.error}"
            ),
        }

    @app.get("/api/remote/jobs")
    async def list_remote_jobs(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        jobs = await remote_bridge.list_jobs(refresh_active=True, limit=20)
        return {"ok": True, "jobs": [j.to_dict() for j in jobs]}

    @app.get("/api/remote/jobs/{job_id}")
    async def get_remote_job(
        job_id: str,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        try:
            job = await remote_bridge.refresh_job(job_id)
            return {"ok": True, "job": job.to_dict()}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/remote/conversations")
    async def list_remote_conversations(
        limit: int = Query(default=50, ge=1, le=80),
        include_archived: bool = Query(default=False),
        fresh: bool = Query(default=False),
        if_none_match: Optional[str] = Header(default=None),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Response:
        _require_auth(token, authorization, x_vh_token)
        data = await remote_bridge.list_live_conversations(
            limit=limit,
            include_archived=include_archived,
            fresh=fresh,
        )
        payload = {"ok": True, **data}
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        etag = f'"{hashlib.md5(raw).hexdigest()}"'
        if if_none_match and if_none_match.strip() == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
        return Response(content=raw, media_type="application/json", headers={"ETag": etag, "Cache-Control": "no-cache"})

    @app.get("/api/remote/conversations/{conv_id}")
    async def get_remote_conversation_detail(
        conv_id: str,
        limit: int = Query(default=40, ge=1, le=120),
        if_none_match: Optional[str] = Header(default=None),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Response:
        _require_auth(token, authorization, x_vh_token)
        try:
            detail = await remote_bridge.get_conversation_detail(conv_id, limit=limit)
            payload = {"ok": True, "conversation": detail}
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            etag = f'"{hashlib.md5(raw).hexdigest()}"'
            if if_none_match and if_none_match.strip() == etag:
                return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
            return Response(content=raw, media_type="application/json", headers={"ETag": etag, "Cache-Control": "no-cache"})
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/remote/conversations/{conv_id}/events")
    async def stream_remote_conversation_events(
        conv_id: str,
        request: Request,
        limit: int = Query(default=40, ge=1, le=120),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> StreamingResponse:
        """Ultra-low-latency SSE push stream for live conversation replies, tool progress, and queue delivery."""
        _require_auth(token, authorization, x_vh_token)
        brain_transcript = (
            Path.home() / ".gemini" / "antigravity" / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        )

        def _stat_sig() -> Tuple[int, int, int, int]:
            def _m(p: Path) -> int:
                try:
                    return int(p.stat().st_mtime_ns)
                except OSError:
                    return 0

            def _sz(p: Path) -> int:
                try:
                    return int(p.stat().st_size)
                except OSError:
                    return 0

            return (
                _m(brain_transcript),
                _sz(brain_transcript),
                _m(remote_bridge.reply_queue_path),
                _m(remote_bridge.aux_panes_path),
            )

        async def _gen() -> AsyncIterator[bytes]:
            last_hash = ""
            last_fs = (-1, -1, -1, -1)
            last_ping = time.monotonic()
            last_full_check = 0.0
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    now = time.monotonic()
                    fs_now = _stat_sig()
                    # Check immediately whenever transcript/queue/pane files change, or every 2.5s for run_state
                    if fs_now != last_fs or (now - last_full_check) >= 2.5:
                        last_fs = fs_now
                        last_full_check = now
                        try:
                            detail = await remote_bridge.get_conversation_detail(conv_id, limit=limit)
                            raw = json.dumps({"ok": True, "conversation": detail}, ensure_ascii=False, separators=(",", ":"))
                            h = hashlib.md5(raw.encode("utf-8")).hexdigest()
                            if h != last_hash:
                                last_hash = h
                                yield f"event: update\ndata: {raw}\n\n".encode("utf-8")
                                last_ping = now
                        except Exception:
                            pass
                    if (now - last_ping) >= 14.0:
                        last_ping = now
                        yield b": ping\n\n"
                    await asyncio.sleep(0.18)
            except asyncio.CancelledError:
                return

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/remote/conversations/{conv_id}/reply")
    async def reply_remote_conversation(
        conv_id: str,
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        ctype = (request.headers.get("content-type") or "").lower()
        text = ""
        model = "default"
        thinking_effort = "medium"
        security_level = "proceed-in-sandbox"
        harness = ""
        send_mode = "auto"
        force_new = False
        staged_files: List[Tuple[str, bytes]] = []

        if "application/json" in ctype:
            body = await request.json()
            text = str(body.get("text") or body.get("reply") or "").strip()
            model = str(body.get("model") or "default").strip()
            thinking_effort = str(body.get("thinking_effort") or "medium").strip()
            security_level = str(body.get("security_level") or "proceed-in-sandbox").strip()
            harness = str(body.get("harness") or "").strip()
            send_mode = str(body.get("send_mode") or "auto").strip().lower()
            force_new = str(body.get("force_new_conversation") or "").strip().lower() in {"1", "true", "yes"}
        else:
            form = await request.form()
            text = str(form.get("text") or form.get("reply") or "").strip()
            model = str(form.get("model") or "default").strip()
            thinking_effort = str(form.get("thinking_effort") or "medium").strip()
            security_level = str(form.get("security_level") or "proceed-in-sandbox").strip()
            harness = str(form.get("harness") or "").strip()
            send_mode = str(form.get("send_mode") or "auto").strip().lower()
            force_new = str(form.get("force_new_conversation") or "").strip().lower() in {"1", "true", "yes"}
            for key in ("files", "file"):
                for item in form.getlist(key):
                    if hasattr(item, "read"):
                        data = await item.read()
                        if data:
                            staged_files.append((getattr(item, "filename", "upload.bin") or "upload.bin", data))

        try:
            return await remote_bridge.reply_to_conversation(
                conv_id,
                text,
                model=model,
                thinking_effort=thinking_effort,
                security_level=security_level,
                uploaded_files=staged_files,
                force_new_conversation=force_new,
                harness=harness,
                send_mode=send_mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/remote/conversations/{conv_id}/send-now")
    async def send_now_remote_conversation(
        conv_id: str,
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        text_hint = ""
        try:
            body = await request.json()
            text_hint = str(body.get("text") or "").strip()
        except Exception:
            pass
        try:
            return await remote_bridge.trigger_send_now(conv_id, text_hint=text_hint)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.delete("/api/remote/conversations/{conv_id}/queue/{reply_id}")
    @app.post("/api/remote/conversations/{conv_id}/queue/{reply_id}/cancel")
    async def cancel_remote_queued_reply(
        conv_id: str,
        reply_id: str,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        ok = remote_bridge.cancel_pending_reply(conv_id, reply_id)
        return {"ok": ok, "reply_id": reply_id}

    @app.post("/api/remote/conversations/{conv_id}/queue/{reply_id}/promote")
    async def promote_remote_queued_reply(
        conv_id: str,
        reply_id: str,
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        model = "default"
        try:
            body = await request.json()
            model = str(body.get("model") or "default").strip()
        except Exception:
            pass
        try:
            return await remote_bridge.promote_queued_reply(conv_id, reply_id, model=model)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.patch("/api/remote/conversations/{conv_id}")
    @app.post("/api/remote/conversations/{conv_id}/update")
    async def update_remote_conversation(
        conv_id: str,
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        _invalidate_health_cache()
        body = await request.json()
        try:
            return await remote_bridge.modify_conversation(
                conv_id,
                title=body.get("title"),
                pinned=body.get("pinned"),
                starred=body.get("starred"),
                archived=body.get("archived"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/remote/conversations/{conv_id}/handoff")
    async def handoff_remote_conversation(
        conv_id: str,
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        _invalidate_health_cache()
        body = await request.json()
        target_harness = str(body.get("target_harness") or body.get("harness") or "").strip()
        instruction = str(body.get("instruction") or body.get("text") or "").strip()
        workdir = str(body.get("workdir") or body.get("target_folder") or "").strip()
        model = str(body.get("model") or "default").strip()
        thinking_effort = str(body.get("thinking_effort") or "medium").strip()
        security_level = str(body.get("security_level") or "proceed-in-sandbox").strip()
        wait = bool(body.get("wait", False))
        try:
            rec = await remote_bridge.coordinator.handoff_conversation(
                source_conversation_id=conv_id,
                target_harness=target_harness,
                instruction=instruction,
                workdir=workdir,
                model=model,
                thinking_effort=thinking_effort,
                security_level=security_level,
                include_full_verbatim=True,
                wait=wait,
                allow_arbitrary_workdir=False,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {
            "ok": rec.status != "failed",
            "handoff": rec.to_dict(),
            "new_conv_id": rec.new_conv_id,
        }

    @app.post("/api/remote/agents/delegate")
    async def delegate_remote_agent(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        _invalidate_health_cache()
        body = await request.json()
        target_harness = str(body.get("target_harness") or body.get("harness") or "").strip()
        task = str(body.get("task") or body.get("instruction") or body.get("text") or "").strip()
        workdir = str(body.get("workdir") or body.get("target_folder") or "").strip()
        model = str(body.get("model") or "default").strip()
        thinking_effort = str(body.get("thinking_effort") or "medium").strip()
        security_level = str(body.get("security_level") or "proceed-in-sandbox").strip()
        source_agent = str(body.get("source_agent") or "mobile_web").strip()
        wait = bool(body.get("wait", False))
        try:
            rec = await remote_bridge.coordinator.delegate_task(
                target_harness=target_harness,
                task=task,
                workdir=workdir,
                model=model,
                thinking_effort=thinking_effort,
                security_level=security_level,
                source_agent=source_agent,
                wait=wait,
                allow_arbitrary_workdir=False,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {
            "ok": rec.status != "failed",
            "collaboration": rec.to_dict(),
            "new_conv_id": rec.new_conv_id,
        }

    @app.get("/api/remote/agents/handoffs")
    async def list_remote_handoffs(
        limit: int = Query(default=20, ge=1, le=50),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        items = await remote_bridge.coordinator.list_handoffs(limit=limit)
        return {"ok": True, "handoffs": [r.to_dict() for r in items]}

    @app.get("/api/remote/agents/handoffs/{handoff_id}")
    async def get_remote_handoff(
        handoff_id: str,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        try:
            rec = await remote_bridge.coordinator.get_handoff(handoff_id)
            return {"ok": True, "handoff": rec.to_dict()}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Git Worktree Isolation, Diff Inspection, Commit, Push & 1-Tap PR
    # ------------------------------------------------------------------
    @app.get("/api/remote/conversations/{conv_id}/git")
    async def get_conversation_git_diff(
        conv_id: str,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        try:
            wd = await remote_bridge.resolve_git_workdir(conv_id=conv_id)
            return await asyncio.to_thread(remote_bridge.git_mgr.inspect_diff, wd)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, GitWorkflowError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/remote/git/diff")
    async def get_remote_git_diff(
        conv_id: str = Query(default=""),
        workdir: str = Query(default=""),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        try:
            wd = await remote_bridge.resolve_git_workdir(conv_id=conv_id, workdir=workdir)
            return await asyncio.to_thread(remote_bridge.git_mgr.inspect_diff, wd)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, GitWorkflowError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/remote/git/worktrees")
    async def create_remote_git_worktree(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        try:
            wd = await remote_bridge.resolve_git_workdir(
                conv_id=str(body.get("conv_id") or ""),
                workdir=str(body.get("repo_path") or body.get("workdir") or ""),
            )
            return await asyncio.to_thread(
                remote_bridge.git_mgr.create_worktree,
                wd,
                branch_name=str(body.get("branch_name") or "").strip(),
                base_ref=str(body.get("base_ref") or "HEAD").strip() or "HEAD",
                label=str(body.get("label") or "").strip(),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, GitWorkflowError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/remote/git/worktrees")
    async def remove_remote_git_worktree(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        try:
            repo_wd = await remote_bridge.resolve_git_workdir(
                conv_id=str(body.get("conv_id") or ""),
                workdir=str(body.get("repo_path") or ""),
            )
            wt_path = await remote_bridge.resolve_git_workdir(workdir=str(body.get("worktree_path") or ""))
            return await asyncio.to_thread(
                remote_bridge.git_mgr.remove_worktree,
                repo_wd,
                wt_path,
                delete_branch=bool(body.get("delete_branch", False)),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, GitWorkflowError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/remote/git/commit")
    async def commit_remote_git_changes(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        try:
            wd = await remote_bridge.resolve_git_workdir(
                conv_id=str(body.get("conv_id") or ""),
                workdir=str(body.get("workdir") or ""),
            )
            return await asyncio.to_thread(
                remote_bridge.git_mgr.commit_changes,
                wd,
                str(body.get("message") or ""),
                stage_all=bool(body.get("stage_all", True)),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, GitWorkflowError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/remote/git/push")
    async def push_remote_git_branch(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        try:
            wd = await remote_bridge.resolve_git_workdir(
                conv_id=str(body.get("conv_id") or ""),
                workdir=str(body.get("workdir") or ""),
            )
            return await asyncio.to_thread(
                remote_bridge.git_mgr.push_branch,
                wd,
                remote=str(body.get("remote") or "origin").strip() or "origin",
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, GitWorkflowError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/remote/git/pr")
    async def create_remote_git_pr(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        try:
            wd = await remote_bridge.resolve_git_workdir(
                conv_id=str(body.get("conv_id") or ""),
                workdir=str(body.get("workdir") or ""),
            )
            return await asyncio.to_thread(
                remote_bridge.git_mgr.create_pull_request,
                wd,
                title=str(body.get("title") or ""),
                body=str(body.get("body") or ""),
                base=str(body.get("base") or ""),
                draft=bool(body.get("draft", False)),
                push_first=bool(body.get("push_first", True)),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, GitWorkflowError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Native LAN Drop (LocalSend v2.2 Compatible) Management & WebSend APIs
    # ------------------------------------------------------------------
    @app.get("/landrop", response_class=HTMLResponse)
    async def serve_landrop_web_page() -> HTMLResponse:
        gw_port = int(os.getenv("AG_PHONE_PORT") or 8787)
        return HTMLResponse(
            lan_drop.render_websend_html(gateway_port=gw_port),
            headers={"Cache-Control": "no-cache"},
        )

    # Also mount LocalSend v2 endpoints directly on the HTTP gateway so zero-app mobile browsers
    # visiting http://<lan-ip>:8787/landrop can upload/download without self-signed cert warnings!
    _ld_proto_app = lan_drop.create_protocol_app()
    for _route in _ld_proto_app.routes:
        if getattr(_route, "path", "").startswith("/api/localsend/v2/"):
            app.router.routes.append(_route)

    _ld_qr_cache: Dict[str, str] = {}

    @app.get("/api/remote/landrop/status")
    async def get_landrop_status(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        st = lan_drop.status()
        lan_ip = str(st.get("lan_ip") or get_lan_ip())
        gw_port = int(os.getenv("AG_PHONE_PORT") or 8787)
        tok_q = urllib.parse.quote(remote_bridge.pairing_token or "", safe="")
        lan_auth_url = f"http://{lan_ip}:{gw_port}/landrop?token={tok_q}" if tok_q else f"http://{lan_ip}:{gw_port}/landrop"
        st["lan_auth_url"] = lan_auth_url
        qr_svg = _ld_qr_cache.get(lan_auth_url)
        if qr_svg is None:
            try:
                from ag_phone_bridge.remote.android_builder import make_qr_svg

                qr_svg = make_qr_svg(lan_auth_url)
                if len(_ld_qr_cache) > 16:
                    _ld_qr_cache.clear()
                _ld_qr_cache[lan_auth_url] = qr_svg
            except Exception:
                qr_svg = ""
        st["lan_auth_qr_svg"] = qr_svg
        return st

    @app.post("/api/remote/landrop/scan")
    async def scan_landrop_peers(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body: Dict[str, Any] = {}
        try:
            body = await request.json()
        except Exception:
            pass
        subnet_scan = bool(body.get("subnet_scan", False))
        port = int(body.get("port") or 53317)
        await lan_drop.scan_network(subnet_scan=subnet_scan, port=port)
        return lan_drop.status()

    @app.post("/api/remote/landrop/probe")
    async def probe_landrop_peer(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        ip = str(body.get("ip") or "").strip()
        port = int(body.get("port") or 53317)
        proto = str(body.get("protocol") or "").strip() or None
        peer = await lan_drop.probe_peer(ip, port=port, protocol=proto, source="manual")
        if peer is None:
            raise HTTPException(status_code=404, detail=f"未能在 {ip}:{port} 发现支持局域网快传的设备")
        return {"ok": True, "peer": peer.to_dict(), "status": lan_drop.status()}

    @app.post("/api/remote/landrop/settings")
    async def update_landrop_settings(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        try:
            return lan_drop.update_settings(
                alias=body.get("alias") if "alias" in body else None,
                quick_save=bool(body["quick_save"]) if "quick_save" in body and body["quick_save"] is not None else None,
                pin=str(body["pin"]) if "pin" in body and body["pin"] is not None else None,
                receive_root=str(body["receive_root"]) if "receive_root" in body and body["receive_root"] is not None else None,
                receive_preset=str(body["receive_preset"]) if "receive_preset" in body and body["receive_preset"] is not None else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/remote/landrop/send")
    async def send_landrop_items(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        target = str(body.get("target") or "").strip()
        raw_paths = body.get("file_paths") or []
        file_paths = [str(p) for p in raw_paths] if isinstance(raw_paths, list) else []
        text = str(body.get("text") or "").strip()
        pin = str(body.get("pin") or "").strip()
        proto = str(body.get("protocol") or "").strip() or None
        try:
            return await lan_drop.send_to_peer(
                target=target,
                file_paths=file_paths,
                text=text,
                pin=pin,
                protocol_override=proto,
            )
        except LanDropError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/remote/landrop/decide")
    async def decide_landrop_incoming(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        sid = str(body.get("session_id") or "").strip()
        accept = bool(body.get("accept", True))
        try:
            return lan_drop.decide_incoming_session(sid, accept=accept)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    def _open_finder_target(raw_path: str = "", reveal: bool = False) -> Dict[str, Any]:
        lan_drop.receive_root.mkdir(parents=True, exist_ok=True)
        target = lan_drop.is_allowed_reveal_path(raw_path) if raw_path else None
        if not shutil.which("open"):
            return {"ok": False, "error": "仅 macOS 支持打开访达"}
        if target is not None and (reveal or target.is_file()):
            subprocess.Popen(["open", "-R", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "revealed": True, "path": str(target)}
        open_dir = target if (target is not None and target.is_dir()) else lan_drop.receive_root
        subprocess.Popen(["open", str(open_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "revealed": False, "path": str(open_dir)}

    def _pick_mac_files_via_finder() -> List[str]:
        if not shutil.which("osascript"):
            return []
        script = (
            'try\n'
            '  set picked to choose file with prompt "选择要分享给手机下载的电脑文件" with multiple selections allowed\n'
            '  set outLines to {}\n'
            '  repeat with f in picked\n'
            '    set end of outLines to POSIX path of f\n'
            '  end repeat\n'
            '  set AppleScript\'s text item delimiters to linefeed\n'
            '  return outLines as text\n'
            'on error number -128\n'
            '  return ""\n'
            'end try\n'
        )
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            return []
        return [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip() and Path(ln.strip()).exists()]

    def _pick_mac_folder_via_finder() -> str:
        if not shutil.which("osascript"):
            return ""
        script = (
            'try\n'
            '  set picked to choose folder with prompt "选择手机快传默认保存到电脑的文件夹"\n'
            '  return POSIX path of picked\n'
            'on error number -128\n'
            '  return ""\n'
            'end try\n'
        )
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            return ""
        out = (proc.stdout or "").strip()
        return out if out and Path(out).is_dir() else ""

    @app.post("/api/remote/landrop/share")
    async def manage_landrop_share(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        act = str(body.get("action") or "start").strip().lower()
        text = str(body.get("text") or "").strip()
        raw_paths = body.get("file_paths") or []
        file_paths = [str(p) for p in raw_paths] if isinstance(raw_paths, list) else []

        # Zero-restart sidecar compatibility helpers for Finder reveal, file picker & save folder chooser
        if act == "reveal" or text == "__reveal__":
            res_open = await asyncio.to_thread(_open_finder_target, file_paths[0] if file_paths else "", True)
            return {**res_open, "status": lan_drop.status()}
        if act == "pick_recv_dir" or text == "__pick_recv_dir__":
            picked_dir = await asyncio.to_thread(_pick_mac_folder_via_finder)
            if not picked_dir:
                return {"ok": True, "cancelled": True, "status": lan_drop.status()}
            try:
                st = lan_drop.update_settings(receive_root=picked_dir)
                return {"ok": True, "picked_dir": picked_dir, "status": st}
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if text.startswith("__set_recv_preset__:"):
            preset = text.split(":", 1)[1].strip()
            try:
                st = lan_drop.update_settings(receive_preset=preset)
                return {"ok": True, "preset": preset, "status": st}
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if act in {"pick", "pick_share"} or text == "__pick_share__":
            picked = await asyncio.to_thread(_pick_mac_files_via_finder)
            if not picked:
                return {"ok": True, "cancelled": True, "picked_count": 0, "status": lan_drop.status()}
            try:
                share = lan_drop.start_share_session(file_paths=picked)
                return {"ok": True, "picked_count": len(picked), "picked_paths": picked, "share": share, "status": lan_drop.status()}
            except LanDropError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        if act == "stop":
            return {"ok": True, "share": lan_drop.stop_share_session(), "status": lan_drop.status()}
        pin = str(body["pin"]) if "pin" in body and body["pin"] is not None else None
        try:
            share = lan_drop.start_share_session(file_paths=file_paths, text=text, pin=pin)
            return {"ok": True, "share": share, "status": lan_drop.status()}
        except LanDropError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/remote/landrop/pick-receive-dir")
    async def pick_landrop_receive_dir(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        picked_dir = await asyncio.to_thread(_pick_mac_folder_via_finder)
        if not picked_dir:
            return {"ok": True, "cancelled": True, "status": lan_drop.status()}
        try:
            st = lan_drop.update_settings(receive_root=picked_dir)
            return {"ok": True, "picked_dir": picked_dir, "status": st}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/remote/landrop/fast-upload")
    async def fast_upload_landrop_file(
        request: Request,
        name: str = Query(default="upload.bin"),
        batch: str = Query(default=""),
        dest: str = Query(default=""),
        dest_sub: str = Query(default=""),
        compute_hash: bool = Query(default=False, alias="hash"),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
        x_file_type: Optional[str] = Header(default=None),
        x_sender_alias: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        """Single-RTT streaming upload straight to user-selected Mac folder (50–250 MB/s on LAN)."""
        _require_auth(token, authorization, x_vh_token)
        sender_alias = urllib.parse.unquote(x_sender_alias or "手机浏览器").strip() or "手机浏览器"
        client_ip = request.client.host if request.client else "127.0.0.1"
        try:
            return await lan_drop.save_fast_upload_stream(
                request,
                file_name=name,
                file_type=(x_file_type or "").strip(),
                sender_alias=sender_alias,
                sender_ip=client_ip,
                batch_id=batch,
                dest_scope=dest,
                dest_subpath=dest_sub,
                compute_hash=compute_hash,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LanDropError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/remote/landrop/send-to-ai")
    async def landrop_send_to_ai(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        """Accept photo/file uploads (or already-received LAN Drop paths) and dispatch straight to AI."""
        _require_auth(token, authorization, x_vh_token)
        ctype = (request.headers.get("content-type") or "").lower()
        client_ip = request.client.host if request.client else "127.0.0.1"

        instruction = ""
        conv_id = "__auto__"
        send_mode = "auto"
        harness = ""
        model = "default"
        saved_files: List[Dict[str, Any]] = []
        staged_files: List[Tuple[str, bytes]] = []

        if "application/json" in ctype:
            body = await request.json()
            instruction = str(body.get("instruction") or body.get("text") or "").strip()
            conv_id = str(body.get("conv_id") or "__auto__").strip() or "__auto__"
            send_mode = str(body.get("send_mode") or "auto").strip().lower()
            harness = str(body.get("harness") or "").strip()
            model = str(body.get("model") or "default").strip()
            raw_lpaths = body.get("local_paths") or []
            if isinstance(raw_lpaths, list):
                for rp in raw_lpaths[:12]:
                    safe_p = lan_drop.is_allowed_reveal_path(str(rp))
                    if safe_p is not None and safe_p.is_file():
                        raw_b = await asyncio.to_thread(safe_p.read_bytes)
                        staged_files.append((safe_p.name, raw_b))
                        saved_files.append(
                            {
                                "file_name": safe_p.name,
                                "saved_path": str(safe_p),
                                "display_path": str(safe_p).replace(str(Path.home()), "~", 1),
                                "size_bytes": len(raw_b),
                            }
                        )
        else:
            form = await request.form()
            instruction = str(form.get("instruction") or form.get("text") or "").strip()
            conv_id = str(form.get("conv_id") or "__auto__").strip() or "__auto__"
            send_mode = str(form.get("send_mode") or "auto").strip().lower()
            harness = str(form.get("harness") or "").strip()
            model = str(form.get("model") or "default").strip()
            batch_tag = f"{time.strftime('%Y%m%d_%H%M%S')}_快传给AI"
            for key in ("files", "file"):
                for item in form.getlist(key):
                    if hasattr(item, "read"):
                        data = await item.read()
                        if data:
                            fname = getattr(item, "filename", "photo.jpg") or "photo.jpg"
                            ftype = getattr(item, "content_type", "") or ""
                            saved = await asyncio.to_thread(
                                lan_drop.save_received_bytes,
                                file_name=fname,
                                data=data,
                                file_type=ftype,
                                sender_alias="手机快传→AI",
                                sender_ip=client_ip,
                                batch_id=batch_tag,
                                compute_hash=False,
                            )
                            saved_files.append(saved)
                            staged_files.append((saved["file_name"], data))

        if not instruction and not staged_files:
            raise HTTPException(status_code=400, detail="请至少选择一张照片/文件或输入给 AI 的指令")
        if not instruction:
            instruction = "请直接查看我刚通过快传发来的照片/文件，识别关键内容并帮我处理或总结。"

        # Include exact saved Mac paths as helpful context alongside uploaded attachments
        if saved_files:
            path_notes = "\n".join(f"- `{sf['saved_path']}`" for sf in saved_files[:10])
            final_instruction = f"{instruction}\n\n（快传原始附件已同时保存于：\n{path_notes}）"
        else:
            final_instruction = instruction

        # Resolve target conversation when conv_id != __new__
        target_cid = ""
        target_title = ""
        if conv_id != "__new__":
            if conv_id != "__auto__":
                target_cid = conv_id
            else:
                try:
                    live = await remote_bridge.list_live_conversations(limit=12, fresh=False)
                    convs = live.get("conversations") or []
                    if convs:
                        # Prefer running conversation or most recent one
                        chosen = next((c for c in convs if c.get("running")), convs[0])
                        target_cid = str(chosen.get("id") or "")
                        target_title = str(chosen.get("title") or "")
                except Exception:
                    target_cid = ""

        if target_cid:
            try:
                reply_res = await remote_bridge.reply_to_conversation(
                    target_cid,
                    final_instruction,
                    model=model,
                    uploaded_files=staged_files,
                    harness=harness,
                    send_mode=send_mode,
                )
                dmode = str(reply_res.get("delivery_mode") or "sent")
                title_lbl = target_title or str(reply_res.get("title") or target_cid[:8])
                msg = (
                    f"已直达对话「{title_lbl[:22]}」，AI 正在处理！"
                    if dmode != "queued"
                    else f"已加入对话「{title_lbl[:22]}」排队队列，完成后自动执行！"
                )
                return {
                    "ok": True,
                    "mode": "reply",
                    "conversation_id": target_cid,
                    "conversation_title": title_lbl,
                    "delivery_mode": dmode,
                    "saved_files": saved_files,
                    "result": reply_res,
                    "message": msg,
                }
            except Exception:
                # Fall back to new standalone task if reply target is unreachable
                pass

        job = await remote_bridge.dispatch_task(
            instruction=final_instruction,
            source="landrop_ai",
            uploaded_files=staged_files,
            harness=harness,
            model=model,
            background=True,
        )
        return {
            "ok": not bool(job.error),
            "mode": "dispatch",
            "conversation_id": job.conversation_id or "",
            "job": job.to_dict(),
            "saved_files": saved_files,
            "message": f"已派发给 AI 新建任务（{job.task_rel_path}），正在执行！" if not job.error else f"派发失败：{job.error}",
        }

    @app.get("/api/remote/landrop/mac-files")
    async def list_landrop_mac_files(
        scope: str = Query(default="desktop"),
        subpath: str = Query(default=""),
        q: str = Query(default=""),
        limit: int = Query(default=80, ge=1, le=200),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        try:
            return await asyncio.to_thread(
                lan_drop.list_mac_files,
                scope=scope,
                subpath=subpath,
                query=q,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/remote/landrop/mac-download")
    async def download_landrop_mac_file(
        scope: str = Query(default="desktop"),
        path: str = Query(default=""),
        inline: bool = Query(default=False),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Response:
        _require_auth(token, authorization, x_vh_token)
        try:
            target = await asyncio.to_thread(lan_drop.resolve_mac_file, scope=scope, rel_path=path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if inline:
            return FileResponse(path=str(target))
        return FileResponse(path=str(target), filename=target.name)

    @app.post("/api/remote/landrop/open-folder")
    async def open_landrop_folder(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body: Dict[str, Any] = {}
        try:
            body = await request.json()
        except Exception:
            pass
        raw_path = str(body.get("path") or "").strip()
        reveal = bool(body.get("reveal", bool(raw_path)))
        return await asyncio.to_thread(_open_finder_target, raw_path, reveal)

    @app.post("/api/remote/landrop/pick-and-share")
    async def pick_and_share_landrop_files(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        picked = await asyncio.to_thread(_pick_mac_files_via_finder)
        if not picked:
            return {"ok": True, "cancelled": True, "picked_count": 0, "status": lan_drop.status()}
        try:
            share = lan_drop.start_share_session(file_paths=picked)
            return {"ok": True, "picked_count": len(picked), "picked_paths": picked, "share": share, "status": lan_drop.status()}
        except LanDropError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Interactive Remote Command / Action Approval Center
    # ------------------------------------------------------------------
    @app.get("/api/remote/approvals")
    async def list_remote_approvals(
        status: Optional[str] = Query(default=None),
        conv_id: Optional[str] = Query(default=None),
        limit: int = Query(default=30, ge=1, le=100),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        items = remote_bridge.approval_mgr.list_requests(status=status, conv_id=conv_id, limit=limit)
        pending_count = sum(1 for x in items if x.get("status") == "pending") if status != "pending" else len(items)
        if status and status != "pending":
            pending_count = len(remote_bridge.approval_mgr.list_requests(status="pending", limit=50))
        return {"ok": True, "approvals": items, "pending_count": pending_count}

    @app.post("/api/remote/approvals")
    async def create_remote_approval(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        entry = remote_bridge.approval_mgr.create_request(
            title=str(body.get("title") or "待审批操作"),
            command=str(body.get("command") or ""),
            detail=str(body.get("detail") or ""),
            risk_level=str(body.get("risk_level") or "medium"),
            conv_id=str(body.get("conv_id") or ""),
            agent=str(body.get("agent") or "agent"),
            workdir=str(body.get("workdir") or ""),
            timeout_seconds=float(body.get("timeout_seconds") or 300.0),
        )
        return {"ok": True, "approval": entry}

    @app.post("/api/remote/approvals/{approval_id}/decide")
    async def decide_remote_approval(
        approval_id: str,
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        body = await request.json()
        try:
            entry = remote_bridge.approval_mgr.decide(
                approval_id,
                str(body.get("decision") or ""),
                note=str(body.get("note") or ""),
            )
            return {"ok": True, "approval": entry}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # USB Type-C Live Video Stream (MJPEG) & Deep Device Telemetry APIs
    # ------------------------------------------------------------------
    usb_holder: Dict[str, Any] = {"bridge": None, "stream": None}

    def _usb_services() -> Tuple[Any, Any]:
        if usb_holder["bridge"] is None:
            from ag_phone_bridge.phone.live_stream import PhoneLiveStreamManager
            from ag_phone_bridge.phone.usb_bridge import USBPhoneBridge

            ub = USBPhoneBridge()
            usb_holder["bridge"] = ub
            usb_holder["stream"] = PhoneLiveStreamManager(ub)
        return usb_holder["bridge"], usb_holder["stream"]

    def _cast_meta_for_session(sess_dict: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not sess_dict:
            return {}
        sid = str(sess_dict.get("session_id") or "")
        ckey = str(sess_dict.get("cast_key") or "")
        if not sid or not ckey:
            return {}
        cfg = remote_bridge.get_server_config()
        lan_base = f"http://{get_lan_ip()}:8787"
        active_base = str(cfg.get("active_base_url") or lan_base).rstrip("/")
        tok_q = f"&token={urllib.parse.quote(remote_bridge.pairing_token)}" if remote_bridge.pairing_token else ""
        qs = f"?session={urllib.parse.quote(sid)}&key={urllib.parse.quote(ckey)}{tok_q}"
        cast_url = f"{active_base}/cast{qs}"
        lan_cast_url = f"{lan_base}/cast{qs}"
        qr_svg = ""
        try:
            from ag_phone_bridge.remote.android_builder import make_qr_svg

            qr_svg = make_qr_svg(cast_url)
        except Exception:
            pass
        return {
            "cast_url": cast_url,
            "lan_cast_url": lan_cast_url,
            "cast_qr_svg": qr_svg,
        }

    def _require_stream_ingest_auth(
        session_id: Optional[str],
        key: Optional[str],
        token: Optional[str],
        authorization: Optional[str],
        x_vh_token: Optional[str],
    ) -> None:
        _, smgr = _usb_services()
        sess = smgr._sessions.get(session_id) if session_id else smgr.active_session
        if key and sess is not None and sess.cast_key and key == sess.cast_key:
            return
        _require_auth(token, authorization, x_vh_token)

    @app.post("/api/usb/stream")
    @app.post("/api/usb/wireless")
    async def usb_stream_control(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        ub, smgr = _usb_services()
        body = await request.json()
        action = str(body.get("action") or "status").strip().lower()
        include_preview = bool(body.get("include_preview", False))
        try:
            if action == "qr_start":
                res = await ub.start_wireless_qr_pairing()
                cfg = remote_bridge.get_server_config()
                lan_base = f"http://{get_lan_ip()}:8787"
                active_base = str(cfg.get("active_base_url") or lan_base).rstrip("/")
                tok_q = f"?token={urllib.parse.quote(remote_bridge.pairing_token, safe='')}" if remote_bridge.pairing_token else ""
                cam_url = f"{active_base}/mobile{tok_q}"
                cam_qr_svg = ""
                if cam_url:
                    cached_qr = usb_holder.get("cam_qr_cache")
                    if not isinstance(cached_qr, dict):
                        cached_qr = {}
                        usb_holder["cam_qr_cache"] = cached_qr
                    if cam_url in cached_qr:
                        cam_qr_svg = cached_qr[cam_url]
                    else:
                        try:
                            from ag_phone_bridge.remote.android_builder import make_qr_svg

                            cam_qr_svg = make_qr_svg(cam_url)
                            cached_qr[cam_url] = cam_qr_svg
                        except Exception:
                            pass
                res["camera_connect_url"] = cam_url
                res["camera_qr_svg"] = cam_qr_svg
                res["wifi_info"] = ub.get_wifi_bridge_info(use_cache=True)
                return res
            if action == "qr_status":
                return await ub.get_wireless_qr_status()
            if action == "qr_stop":
                return await ub.stop_wireless_qr_pairing()
            if action in {"wifi_sync", "discover"}:
                force_flag = bool(body.get("force", include_preview))
                return await ub.wifi_auto_connect_tick(force=force_flag)
            if action == "wifi_info":
                return {"ok": True, "wifi_info": ub.get_wifi_bridge_info(use_cache=False)}
            if action == "wifi_save_profile":
                ssid = str(body.get("ssid") or body.get("connect_addr") or "").strip()
                pwd = str(body.get("password") if body.get("password") is not None else (body.get("pair_code") or ""))
                sec = str(body.get("security") or ("WPA" if pwd else "nopass")).strip()
                return {"ok": True, "wifi_info": ub.save_wifi_profile(ssid=ssid, password=pwd, security=sec)}
            if action == "wifi_open_sharing":
                res = await ub.open_mac_internet_sharing()
                res["wifi_info"] = ub.get_wifi_bridge_info(use_cache=False)
                return res
            if action == "tcpip_upgrade":
                return await ub.enable_adb_tcpip(serial=body.get("serial"))
            if action in {"adb_wireless", "pair", "connect"}:
                return await ub.pair_wireless_adb(
                    connect_addr=str(body.get("connect_addr") or ""),
                    pair_addr=str(body.get("pair_addr") or ""),
                    pair_code=str(body.get("pair_code") or ""),
                )
            if action == "snapshot":
                snap = await smgr.snapshot_latest_frame(session_id=body.get("session_id"))
                snap.pop("snapshot_bytes", None)
                return snap
            if action == "start":
                mode = str(body.get("mode") or "auto").strip().lower()
                fps = float(body.get("fps") or 10.0)
                max_width = int(body.get("max_width") or 720)
                record_video = bool(body.get("record_video", True))
                ocr_timeline = bool(body.get("ocr_timeline", True))
                restart = bool(body.get("restart", False))
                fallback_to_web_cast = False
                usb_hint = ""
                reused = False
                existing = smgr.active_session
                if (
                    not restart
                    and mode != "usb"
                    and existing is not None
                    and existing.status in {"starting", "streaming"}
                    and (existing.source == "web_cast" or existing.frame_count > 0)
                ):
                    # Preserve an active phone-initiated `/cast` or live session instead of destroying it!
                    sess = existing
                    reused = True
                elif mode == "web_cast":
                    sess = await smgr.start_web_cast_session(
                        fps=min(12.0, fps),
                        max_width=max_width,
                        record_video=record_video,
                        ocr_timeline=ocr_timeline,
                    )
                else:
                    try:
                        sess = await smgr.start_stream(
                            serial=body.get("serial"),
                            fps=fps,
                            max_width=max_width,
                            record_video=record_video,
                            ocr_timeline=ocr_timeline,
                            mode="usb",
                        )
                    except Exception as exc:
                        if mode == "usb":
                            raise
                        # Auto-fallback to zero-ADB wireless web cast so the user immediately gets live video!
                        fallback_to_web_cast = True
                        usb_hint = str(exc)
                        sess = await smgr.start_web_cast_session(
                            fps=min(12.0, fps),
                            max_width=max_width,
                            record_video=record_video,
                            ocr_timeline=ocr_timeline,
                        )
                st = smgr.get_status(sess.session_id, include_preview_b64=include_preview, max_timeline=16)
                return {
                    "ok": True,
                    "reused": reused,
                    "fallback_to_web_cast": fallback_to_web_cast,
                    "usb_hint": usb_hint,
                    **st,
                    **_cast_meta_for_session(st.get("session")),
                }
            if action == "stop":
                sess = await smgr.stop_stream()
                st = smgr.get_status(sess.session_id if sess else None, include_preview_b64=include_preview, max_timeline=24)
                return {"ok": True, **st}
            st = smgr.get_status(body.get("session_id"), include_preview_b64=include_preview, max_timeline=16)
            return {"ok": True, **st, **_cast_meta_for_session(st.get("session"))}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/usb/stream/frame")
    async def usb_stream_ingest_frame(
        request: Request,
        session_id: Optional[str] = Query(default=None),
        key: Optional[str] = Query(default=None),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_stream_ingest_auth(session_id, key, token, authorization, x_vh_token)
        _, smgr = _usb_services()
        raw = await request.body()
        if not raw or len(raw) > 8 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="帧图片为空或超过 8MB 限制")
        try:
            ev = await smgr.ingest_frame_bytes(raw, session_id=session_id)
            return {"ok": True, **ev}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/usb/stream/video")
    async def usb_stream_ingest_video(
        file: UploadFile = File(...),
        session_id: Optional[str] = Query(default=None),
        key: Optional[str] = Query(default=None),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_stream_ingest_auth(session_id, key, token, authorization, x_vh_token)
        _, smgr = _usb_services()
        raw = await file.read()
        if not raw or len(raw) > 120 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="文件为空或超过 120MB 限制")
        fname = file.filename or "recording.mp4"
        ctype = (file.content_type or "").lower()
        try:
            if ctype.startswith("image/") or Path(fname).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
                ev = await smgr.ingest_frame_bytes(raw, session_id=session_id)
                return {"ok": True, "frames_imported": 1, "frame_count": ev.get("seq", 1), "keyframe_count": ev.get("kf_index", 1)}
            res = await smgr.ingest_video_file(raw, filename=fname, session_id=session_id)
            return {"ok": True, **res}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/usb/stream/command")
    async def usb_stream_command(
        request: Request,
        session_id: Optional[str] = Query(default=None),
        key: Optional[str] = Query(default=None),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        """Issue an AI instruction directly against the live phone screen/camera frame or full recorded clip."""
        _require_stream_ingest_auth(session_id, key, token, authorization, x_vh_token)
        _, smgr = _usb_services()

        ctype = (request.headers.get("content-type") or "").lower()
        instruction = ""
        mode = "frame"
        conv_id = ""
        send_mode = "auto"
        raw_frame: Optional[bytes] = None
        if "application/json" in ctype:
            body = await request.json()
            instruction = str(body.get("instruction") or body.get("text") or "").strip()
            mode = str(body.get("mode") or "frame").strip().lower()
            conv_id = str(body.get("conv_id") or body.get("conversation_id") or "").strip()
            send_mode = str(body.get("send_mode") or "auto").strip().lower()
            session_id = session_id or str(body.get("session_id") or "").strip() or None
        else:
            form = await request.form()
            instruction = str(form.get("instruction") or form.get("text") or "").strip()
            mode = str(form.get("mode") or "frame").strip().lower()
            conv_id = str(form.get("conv_id") or form.get("conversation_id") or "").strip()
            send_mode = str(form.get("send_mode") or "auto").strip().lower()
            session_id = session_id or str(form.get("session_id") or "").strip() or None
            up = form.get("frame") or form.get("file")
            if hasattr(up, "read"):
                raw_frame = await up.read()

        if mode not in {"frame", "video"}:
            mode = "frame"
        if not instruction:
            instruction = (
                "请直接观看我刚才通过手机远程投屏/镜头演示录制的完整视频与文字时间线，分析演示内容并按画面需求协助处理。"
                if mode == "video"
                else "请直接查看我刚刚从手机远程共享屏幕/镜头画面抓取的当前画面，识别画面里的关键内容并帮我解答或处理。"
            )

        try:
            snap_info = await smgr.snapshot_latest_frame(session_id=session_id, raw_bytes=raw_frame)
            snap_bytes: bytes = snap_info.pop("snapshot_bytes", b"")
            video_path = str(snap_info.get("video_path") or "")
            timeline_md_path = str(snap_info.get("timeline_md_path") or "")
            if mode == "video":
                stopped = await smgr.stop_stream()
                if stopped is not None:
                    video_path = stopped.video_path or video_path
                    timeline_md_path = stopped.timeline_md_path or timeline_md_path
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        snap_path = str(snap_info.get("snapshot_path") or "")
        snap_name = str(snap_info.get("snapshot_name") or "phone_live_frame.jpg")
        ocr_lines = [str(x) for x in (snap_info.get("recent_ocr_lines") or []) if str(x).strip()]

        prompt_parts = [instruction, "", "【手机实时投屏/镜头画面上下文】"]
        if snap_path:
            prompt_parts.append(f"- 当前定格画面（请直接用 read_file 查看）：`{snap_path}`")
        if mode == "video" and video_path and Path(video_path).exists():
            prompt_parts.append(f"- 完整连贯演示视频（可用 read_file 观看 MP4）：`{video_path}`")
        if timeline_md_path and Path(timeline_md_path).exists():
            prompt_parts.append(f"- 画面变化文字时间线：`{timeline_md_path}`")
        if ocr_lines:
            prompt_parts.append("- 最近识别到的画面文字：" + " / ".join(ocr_lines[:10]))
        full_prompt = "\n".join(prompt_parts)
        staged_files: List[Tuple[str, bytes]] = [(snap_name, snap_bytes)] if snap_bytes else []

        target_conv_id = conv_id
        if target_conv_id in {"", "__auto__"}:
            try:
                convs_res = await remote_bridge.list_conversations(limit=10)
                convs = convs_res.get("conversations") or []
                if convs:
                    # Prefer a running Antigravity conversation, else the most recently updated conversation
                    running = [c for c in convs if c.get("running")]
                    chosen = running[0] if running else convs[0]
                    target_conv_id = str(chosen.get("id") or "")
            except Exception:
                target_conv_id = ""

        try:
            if target_conv_id and target_conv_id != "__new__":
                res = await remote_bridge.reply_to_conversation(
                    target_conv_id,
                    full_prompt,
                    uploaded_files=staged_files,
                    send_mode=send_mode,
                )
                return {
                    "ok": True,
                    "mode": mode,
                    "conversation_id": target_conv_id,
                    "snapshot_path": snap_path,
                    "video_path": video_path,
                    "timeline_md_path": timeline_md_path,
                    "delivery_mode": res.get("delivery_mode") or res.get("status") or "sent",
                    "result": res,
                }
            job = await remote_bridge.dispatch_task(
                instruction=full_prompt,
                source="mobile_cast",
                task_name=instruction[:28],
                uploaded_files=staged_files,
            )
            return {
                "ok": True,
                "mode": mode,
                "conversation_id": job.conversation_id or "",
                "snapshot_path": snap_path,
                "video_path": video_path,
                "timeline_md_path": timeline_md_path,
                "delivery_mode": "new_task",
                "job": job.to_dict(),
            }
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/cast", response_class=HTMLResponse)
    async def mobile_live_cast_page(
        request: Request,
        session: str = Query(default=""),
        key: str = Query(default=""),
        token: str = Query(default=""),
    ) -> HTMLResponse:
        prefix = (request.headers.get("x-forwarded-prefix") or "").rstrip("/")
        _, smgr = _usb_services()
        sid = session.strip()
        ckey = key.strip()
        if not sid and token:
            try:
                _require_auth(token, None, None)
                active = smgr.active_session
                if active is None or active.status not in {"starting", "streaming"} or active.source != "web_cast":
                    active = await smgr.start_web_cast_session()
                sid = active.session_id
                ckey = active.cast_key
            except HTTPException:
                pass
        esc_prefix = json.dumps(prefix)
        esc_sid = json.dumps(sid)
        esc_key = json.dumps(ckey)
        esc_tok = json.dumps(token)
        page = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover" />
  <title>万物协同 · 手机实时画面推流与指令</title>
  <style>
    :root {{ color-scheme: dark; --bg:#0c0d10; --card:#151820; --line:#262b36; --ink:#f3f5f8; --sub:#9aa3b2; --acc:#4c8dff; --ok:#3fb950; --err:#f85149; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; padding:14px; font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC",sans-serif; background:var(--bg); color:var(--ink); }}
    .wrap {{ max-width:560px; margin:0 auto; display:flex; flex-direction:column; gap:12px; padding-bottom:28px; }}
    .hdr {{ display:flex; align-items:center; justify-content:space-between; gap:8px; }}
    .hdr-l {{ display:flex; align-items:center; gap:8px; min-width:0; }}
    h1 {{ margin:0; font-size:17px; white-space:nowrap; }}
    h2 {{ margin:0; font-size:14px; font-weight:600; color:var(--ink); }}
    .back {{ font-size:12.5px; color:var(--sub); text-decoration:none; padding:4px 9px; border-radius:8px; border:1px solid var(--line); background:#181c26; white-space:nowrap; }}
    .pill {{ font-size:12px; padding:3px 9px; border-radius:999px; background:#1c212c; color:var(--sub); white-space:nowrap; }}
    .pill.live {{ background:rgba(63,185,80,.18); color:var(--ok); }}
    .pill.err {{ background:rgba(248,81,73,.18); color:var(--err); }}
    .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; padding:12px; display:flex; flex-direction:column; gap:10px; }}
    video {{ width:100%; max-height:290px; border-radius:10px; background:#050608; object-fit:contain; }}
    .row {{ display:flex; gap:8px; flex-wrap:wrap; align-items:center; }}
    button, label.btn {{ flex:1; min-width:104px; padding:10px 12px; border-radius:10px; border:1px solid var(--line); background:#1d222e; color:var(--ink); font-size:13.5px; font-weight:600; text-align:center; cursor:pointer; }}
    button.primary, label.btn.primary {{ background:var(--acc); border-color:var(--acc); color:#fff; }}
    button.ok-btn {{ background:#1f4d2c; border-color:#2f7a44; color:#eaffef; }}
    button.danger {{ background:#3a1d20; border-color:#6e2d34; color:#ffb4b0; }}
    button:disabled {{ opacity:.45; }}
    .chips {{ display:flex; gap:6px; flex-wrap:wrap; }}
    .chip {{ flex:0 0 auto; min-width:0; padding:5px 10px; border-radius:999px; font-size:12px; font-weight:500; background:#1b202b; border:1px solid var(--line); color:#d2d8e4; }}
    textarea, select {{ width:100%; background:#0f1218; color:var(--ink); border:1px solid var(--line); border-radius:10px; padding:9px 11px; font-size:14px; font-family:inherit; }}
    textarea {{ resize:vertical; min-height:66px; line-height:1.45; }}
    .sync-bar {{ font-size:12.5px; padding:8px 10px; border-radius:9px; background:#11151d; border:1px solid var(--line); color:var(--sub); line-height:1.45; }}
    .sync-bar.ok {{ border-color:rgba(63,185,80,.4); color:#9de8a9; background:rgba(63,185,80,.08); }}
    .hint {{ font-size:12.5px; color:var(--sub); line-height:1.5; margin:0; }}
    input[type=file] {{ display:none; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="hdr">
      <div class="hdr-l">
        <a id="back-link" class="back" href="/mobile">← 返回</a>
        <h1>手机实时投屏与指令</h1>
      </div>
      <span id="pill" class="pill">就绪</span>
    </div>
    <div class="card">
      <video id="vid" autoplay playsinline muted></video>
      <div class="row">
        <button id="btn-screen" class="primary" type="button">共享屏幕</button>
        <button id="btn-cam" type="button">后置镜头演示</button>
        <button id="btn-front" type="button">前置镜头</button>
        <button id="btn-stop" class="danger" type="button" hidden>停止推流</button>
      </div>
      <div id="stat" class="sync-bar">点「共享屏幕」或「镜头演示」后，画面会实时同步到电脑「万物协同」侧栏，并可直接在下方发指令让 AI 看画面处理。</div>
    </div>

    <div class="card">
      <h2>对当前画面发指令给 AI</h2>
      <div class="row">
        <select id="cast-conv-sel" style="flex:2">
          <option value="__auto__">自动发到当前活跃对话</option>
          <option value="__new__">＋ 新建对话处理</option>
        </select>
        <select id="cast-send-mode" style="flex:1;max-width:130px">
          <option value="auto">智能发送</option>
          <option value="immediate">立刻发送</option>
          <option value="queue">排队发送</option>
        </select>
      </div>
      <div class="chips">
        <button class="chip" type="button" data-q="请看我当前画面里的内容，直接解释并给出建议。">解释画面</button>
        <button class="chip" type="button" data-q="请识别我当前画面里的全部文字并整理成清晰要点。">识别文字</button>
        <button class="chip" type="button" data-q="请排查我画面里出现的报错/问题，直接给出修复方案。">排查报错</button>
        <button class="chip" type="button" data-q="请按我刚才屏幕演示的步骤和需求，直接在电脑上帮我实现。">按演示实现</button>
      </div>
      <textarea id="cast-cmd-input" placeholder="输入你要 AI 对这个画面做的操作（可留空直接点下方按钮）…"></textarea>
      <div class="row">
        <button id="btn-cmd-frame" class="ok-btn" type="button">📸 拍当前画面发指令</button>
        <button id="btn-cmd-video" class="primary" type="button">🎬 停止并发整段视频</button>
      </div>
      <p id="cast-cmd-stat" class="hint">推流不断开：点「拍当前画面发指令」可边演示边提问；点「停止并发整段视频」会把整段 MP4 与 OCR 时间线一并交给 AI。</p>
    </div>

    <div class="card">
      <div class="row">
        <label class="btn" for="file-rec">上传手机录屏 / 照片（离线通用）</label>
        <input id="file-rec" type="file" accept="video/*,image/*" />
      </div>
      <p class="hint">若浏览器限制后台共享屏幕，可先用手机自带录屏录一段视频，点上方按钮上传后直接用上方指令栏让 AI 分析。</p>
    </div>
  </div>
  <canvas id="cvs" hidden></canvas>
  <script>
    const PATH_PREFIX = location.pathname.replace(/\\/cast\\/?$/, '').replace(/\\/$/, '');
    const PREFIX = PATH_PREFIX || {esc_prefix};
    let SESSION = {esc_sid};
    let KEY = {esc_key};
    function resolveToken() {{
      const t = {esc_tok} || new URLSearchParams(location.search).get('token') || '';
      if (t) return t;
      try {{
        const list = JSON.parse(localStorage.getItem('ag_machines_v1') || '[]');
        const active = localStorage.getItem('ag_active_machine_base') || '';
        const selfBase = (location.origin + PREFIX).replace(/\\/$/, '');
        const hit = (Array.isArray(list) ? list : []).find(m => m && m.token && (m.base === active || m.base === selfBase))
          || (Array.isArray(list) ? list : []).find(m => m && m.token);
        return (hit && hit.token) ? String(hit.token) : '';
      }} catch {{ return ''; }}
    }}
    const TOKEN = resolveToken();
    const AUTH_HDR = TOKEN ? {{ 'X-VH-Token': TOKEN }} : {{}};
    const backLink = document.getElementById('back-link');
    if (backLink) backLink.href = PREFIX + '/mobile' + (TOKEN ? ('?token=' + encodeURIComponent(TOKEN)) : '');

    const vid = document.getElementById('vid');
    const cvs = document.getElementById('cvs');
    const pill = document.getElementById('pill');
    const stat = document.getElementById('stat');
    const btnStop = document.getElementById('btn-stop');
    const cmdInput = document.getElementById('cast-cmd-input');
    const cmdStat = document.getElementById('cast-cmd-stat');
    const convSel = document.getElementById('cast-conv-sel');
    const sendModeSel = document.getElementById('cast-send-mode');
    let stream = null, timer = null, sending = false, sent = 0, lastKf = 0;

    function qs() {{
      const p = new URLSearchParams();
      if (SESSION) p.set('session_id', SESSION);
      if (KEY) p.set('key', KEY);
      if (TOKEN) p.set('token', TOKEN);
      return p.toString() ? ('?' + p.toString()) : '';
    }}
    function setState(text, cls) {{
      pill.textContent = text;
      pill.className = 'pill' + (cls ? (' ' + cls) : '');
    }}
    async function loadConvs() {{
      if (!TOKEN) return;
      try {{
        const r = await fetch(PREFIX + '/api/remote/conversations?limit=15', {{ headers: AUTH_HDR }});
        if (!r.ok) return;
        const d = await r.json();
        const list = Array.isArray(d.conversations) ? d.conversations : [];
        if (!list.length) return;
        const opts = [
          `<option value="__auto__">当前活跃对话：${{(list[0].title || '最近对话').slice(0, 26)}}</option>`,
          ...list.slice(0, 12).map(c => `<option value="${{c.id}}">${{c.running ? '● ' : ''}}${{(c.title || c.id).slice(0, 32)}}</option>`),
          '<option value="__new__">＋ 新建对话处理</option>'
        ];
        convSel.innerHTML = opts.join('');
      }} catch {{}}
    }}
    void loadConvs();

    function stopCast() {{
      if (timer) {{ clearInterval(timer); timer = null; }}
      if (stream) {{ stream.getTracks().forEach(t => t.stop()); stream = null; }}
      vid.srcObject = null;
      btnStop.hidden = true;
      setState('已停止', '');
    }}
    async function captureCurrentBlob(maxW = 960, quality = 0.82) {{
      if (!stream || !vid.videoWidth) return null;
      const scale = vid.videoWidth > maxW ? (maxW / vid.videoWidth) : 1;
      cvs.width = Math.max(2, Math.round(vid.videoWidth * scale) & ~1);
      cvs.height = Math.max(2, Math.round(vid.videoHeight * scale) & ~1);
      cvs.getContext('2d').drawImage(vid, 0, 0, cvs.width, cvs.height);
      return await new Promise(r => cvs.toBlob(r, 'image/jpeg', quality));
    }}
    async function startStream(kind, facing) {{
      stopCast();
      if (!navigator.mediaDevices) {{
        setState('需 HTTPS', 'err');
        stat.className = 'sync-bar';
        stat.textContent = '当前为非 HTTPS 地址，浏览器限制调用摄像头/录屏；可直接用下方「上传手机录屏」或通过 HTTPS 地址打开本页。';
        return;
      }}
      try {{
        if (kind === 'screen') {{
          if (!navigator.mediaDevices.getDisplayMedia) throw new Error('当前手机浏览器不支持网页共享屏幕，请改用「后置镜头演示」或下方「上传手机录屏」。');
          stream = await navigator.mediaDevices.getDisplayMedia({{ video: {{ frameRate: 10 }}, audio: false }});
        }} else {{
          stream = await navigator.mediaDevices.getUserMedia({{ video: {{ facingMode: facing || 'environment', width: {{ ideal: 720 }} }}, audio: false }});
        }}
        vid.srcObject = stream;
        await vid.play();
        btnStop.hidden = false;
        sent = 0;
        setState('电脑同步中', 'live');
        stream.getVideoTracks()[0].onended = () => stopCast();
        void pushFrame();
        timer = setInterval(pushFrame, 180);
      }} catch (err) {{
        setState('启动失败', 'err');
        stat.className = 'sync-bar';
        stat.textContent = String(err && err.message || err);
      }}
    }}
    async function pushFrame() {{
      if (sending || !stream || !vid.videoWidth) return;
      sending = true;
      try {{
        const blob = await captureCurrentBlob(640, 0.72);
        if (blob) {{
          const resp = await fetch(PREFIX + '/api/usb/stream/frame' + qs(), {{
            method: 'POST',
            headers: {{ 'Content-Type': 'image/jpeg', ...AUTH_HDR }},
            body: blob
          }});
          if (resp.ok) {{
            const ev = await resp.json().catch(() => ({{}}));
            if (ev.session_id) SESSION = ev.session_id;
            sent += 1;
            lastKf = ev.keyframe_count || lastKf;
            stat.className = 'sync-bar ok';
            stat.textContent = `✓ 电脑已实时同步：第 ${{sent}} 帧（${{cvs.width}}×${{cvs.height}}，关键变化 ${{lastKf}} 次）· 电脑侧栏「万物协同」自动显示`;
          }} else {{
            const t = await resp.text();
            setState('推流拒绝', 'err');
            stat.className = 'sync-bar';
            stat.textContent = '推流失败：' + t.slice(0, 140);
          }}
        }}
      }} catch (e) {{
        stat.textContent = '网络波动：' + String(e);
      }} finally {{
        sending = false;
      }}
    }}
    async function sendCastCommand(mode) {{
      const btnF = document.getElementById('btn-cmd-frame');
      const btnV = document.getElementById('btn-cmd-video');
      btnF.disabled = true;
      btnV.disabled = true;
      const text = cmdInput.value.trim();
      cmdStat.textContent = mode === 'video' ? '正在封存整段演示视频并发送给 AI…' : '正在抓取高清当前画面并发送指令给 AI…';
      try {{
        const fd = new FormData();
        fd.append('instruction', text);
        fd.append('mode', mode);
        fd.append('conv_id', convSel.value || '__auto__');
        fd.append('send_mode', sendModeSel.value || 'auto');
        if (SESSION) fd.append('session_id', SESSION);
        const snapBlob = await captureCurrentBlob(1080, 0.85);
        if (snapBlob) fd.append('frame', snapBlob, 'phone_live_frame.jpg');
        if (mode === 'video') stopCast();
        const resp = await fetch(PREFIX + '/api/usb/stream/command' + qs(), {{
          method: 'POST',
          headers: AUTH_HDR,
          body: fd
        }});
        const data = await resp.json().catch(() => ({{}}));
        if (!resp.ok || !data.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
        cmdInput.value = '';
        cmdStat.textContent = mode === 'video'
          ? '✓ 整段演示视频与指令已送达电脑 AI！点左上角「← 返回」即可查看回复。'
          : '✓ 当前画面与指令已送达电脑 AI（直播继续中），点左上角「← 返回」即可查看回复！';
      }} catch (err) {{
        cmdStat.textContent = '发送失败：' + String(err && err.message || err);
      }} finally {{
        btnF.disabled = false;
        btnV.disabled = false;
      }}
    }}
    document.getElementById('btn-screen').onclick = () => startStream('screen');
    document.getElementById('btn-cam').onclick = () => startStream('cam', 'environment');
    document.getElementById('btn-front').onclick = () => startStream('cam', 'user');
    btnStop.onclick = () => stopCast();
    document.getElementById('btn-cmd-frame').onclick = () => sendCastCommand('frame');
    document.getElementById('btn-cmd-video').onclick = () => sendCastCommand('video');
    document.querySelectorAll('[data-q]').forEach(b => {{
      b.onclick = () => {{ cmdInput.value = b.dataset.q || ''; cmdInput.focus(); }};
    }});
    document.getElementById('file-rec').onchange = async (ev) => {{
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      setState('解析导入中…', 'live');
      stat.className = 'sync-bar';
      stat.textContent = '正在上传并提取关键帧与 OCR 时间线：' + f.name;
      const fd = new FormData();
      fd.append('file', f, f.name);
      try {{
        const resp = await fetch(PREFIX + '/api/usb/stream/video' + qs(), {{ method: 'POST', headers: AUTH_HDR, body: fd }});
        const data = await resp.json();
        if (!resp.ok || !data.ok) throw new Error(data.detail || '导入失败');
        if (data.session_id) SESSION = data.session_id;
        setState('已同步至电脑', 'live');
        stat.className = 'sync-bar ok';
        stat.textContent = '✓ 已同步到电脑！提取 ' + data.frames_imported + ' 帧（' + data.keyframe_count + ' 个画面变化节点），可直接在上方输入指令让 AI 分析。';
      }} catch (err) {{
        setState('导入失败', 'err');
        stat.textContent = String(err && err.message || err);
      }}
      ev.target.value = '';
    }};
  </script>
</body>
</html>"""
        return HTMLResponse(page)

    @app.get("/api/usb/stream.mjpeg")
    async def usb_stream_mjpeg(
        session_id: Optional[str] = Query(default=None),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> StreamingResponse:
        _require_auth(token, authorization, x_vh_token)
        _, smgr = _usb_services()
        if not smgr.get_status(session_id).get("active"):
            raise HTTPException(status_code=404, detail="当前未启动 Type-C 实时视频流")
        return StreamingResponse(
            smgr.iter_mjpeg(session_id),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store, no-cache"},
        )

    @app.get("/api/usb/inspect")
    async def usb_inspect_device(
        sections: str = Query(default="hardware,memory,storage,battery,processes,foreground,network"),
        log_lines: int = Query(default=60, ge=10, le=300),
        log_filter: str = Query(default=""),
        serial: Optional[str] = Query(default=None),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        ub, _ = _usb_services()
        sec_list = [s.strip() for s in sections.split(",") if s.strip()]
        try:
            data = await ub.inspect_device_data(serial=serial, sections=sec_list, log_lines=log_lines, log_filter=log_filter)
            return {"ok": True, **data}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/usb/storage")
    async def usb_browse_storage_api(
        path: str = Query(default=""),
        sort_by: str = Query(default="size"),
        limit: int = Query(default=60, ge=1, le=200),
        bundle_id: Optional[str] = Query(default=None),
        serial: Optional[str] = Query(default=None),
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        ub, _ = _usb_services()
        try:
            data = await ub.browse_storage(path=path, serial=serial, bundle_id=bundle_id, sort_by=sort_by, limit=limit)
            return {"ok": True, **data}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/remote/jobs/{job_id}/audio")
    async def get_remote_job_audio(
        job_id: str,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Response:
        _require_auth(token, authorization, x_vh_token)
        try:
            job = await remote_bridge.refresh_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        spoken = job.summary or f"任务 {job.task_rel_path} 当前状态为 {job.antigravity_run_state}。"
        wav = await asyncio.to_thread(synthesize_chinese_wav, spoken)
        if not wav:
            raise HTTPException(status_code=503, detail="语音合成不可用")
        return Response(content=wav, media_type="audio/wav")

    @app.post("/api/remote/shortcut")
    async def shortcut_dispatch(
        request: Request,
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        _invalidate_health_cache()
        body = await request.json()
        text = str(body.get("text") or body.get("instruction") or "").strip()
        uploaded: List[Tuple[str, bytes]] = []
        raw_b64 = str(body.get("file_base64") or "").strip()
        if raw_b64:
            try:
                fbytes = base64.b64decode(raw_b64)
                fname = str(body.get("file_name") or "iphone_shared").strip() or "iphone_shared"
                fext = str(body.get("file_ext") or "").strip().lstrip(".")
                if fext and not fname.lower().endswith(f".{fext.lower()}"):
                    fname = f"{fname}.{fext}"
                if fbytes:
                    uploaded.append((fname, fbytes))
            except Exception:
                pass

        if not text and not uploaded:
            return {"ok": False, "spoken_ack": "没有收到指令或文件，请再试一次。"}
        model = str(body.get("model") or "default").strip()
        thinking_effort = str(body.get("thinking_effort") or "medium").strip()
        security_level = str(body.get("security_level") or "proceed-in-sandbox").strip()
        harness = str(body.get("harness") or "").strip()
        target_folder = str(body.get("target_folder") or "").strip()
        source = str(body.get("source") or "iphone_shortcut_voice").strip()
        wait_seconds = min(20, max(0, int(body.get("wait_seconds") or 0)))
        background = wait_seconds == 0 and str(body.get("background") or "").strip().lower() in {"1", "true", "yes"}

        try:
            job = await remote_bridge.dispatch_task(
                instruction=text or f"请处理从 iPhone 分享过来的文件 {uploaded[0][0]}",
                source=source,
                model=model,
                thinking_effort=thinking_effort,
                security_level=security_level,
                uploaded_files=uploaded,
                background=background,
                target_folder=target_folder,
                harness=harness,
            )
        except ValueError as exc:
            return {"ok": False, "spoken_ack": f"派发失败：{exc}"}
        if job.error:
            return {"ok": False, "job": job.to_dict(), "spoken_ack": f"派发失败，{job.error[:80]}"}

        if wait_seconds > 0 and job.conversation_id:
            for _ in range(max(1, wait_seconds // 2)):
                await asyncio.sleep(2.0)
                job = await remote_bridge.refresh_job(job.job_id)
                if job.antigravity_run_state == "RUN_STATE_IDLE":
                    break

        adapter = remote_bridge.harness_registry.get(job.harness)
        h_label = adapter.short_name if adapter else "Antigravity"
        if job.antigravity_run_state == "RUN_STATE_IDLE" and job.summary:
            ack = f"电脑上的 {h_label} 已经完成啦！结果如下：{job.summary}"
        elif uploaded:
            ack = f"收到！已把文件「{uploaded[0][0]}」传给电脑上的 {h_label}，正在独立沙盘处理中。"
        else:
            ack = f"收到！已把指令「{text[:24]}」发给电脑上的 {h_label}，正在独立沙盘执行。"
        return {"ok": True, "job": job.to_dict(), "spoken_ack": ack}

    @app.get("/api/remote/shortcut/latest")
    async def shortcut_latest(
        token: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None),
        x_vh_token: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        _require_auth(token, authorization, x_vh_token)
        jobs = await remote_bridge.list_jobs(refresh_active=True, limit=1)
        if not jobs:
            return {"ok": True, "has_job": False, "spoken_report": "电脑上目前还没有来自手机的远程任务记录。"}
        top = jobs[0]
        if top.antigravity_run_state == "RUN_STATE_RUNNING":
            report = f"最近的任务「{top.user_text[:24] or top.task_rel_path}」正在电脑上运行中，请稍后再查。"
        elif top.error:
            report = f"最近的任务执行遇到问题：{top.error[:100]}"
        else:
            report = f"最近的任务「{top.user_text[:24] or top.task_rel_path}」已经完成。汇报如下：{top.summary or '产物已保存到沙盘目录。'}"
        return {"ok": True, "has_job": True, "job": top.to_dict(), "spoken_report": report}

    shortcuts_dir = (remote_bridge.state_dir / "shortcuts_cache").resolve()
    shortcuts_sign_lock = asyncio.Lock()

    def _proxy_prefix_and_base(request: Request, override_base: Optional[str]) -> Tuple[str, str]:
        raw_prefix = (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")
        prefix = raw_prefix if (raw_prefix.startswith("/") and "://" not in raw_prefix and ".." not in raw_prefix) else ""
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip() or "http"
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
        default_base = f"{proto}://{host}{prefix}".rstrip("/")
        effective_base = (override_base or default_base).rstrip("/")
        return prefix, effective_base

    @app.get("/shortcuts", response_class=HTMLResponse)
    async def shortcuts_installer_page(
        request: Request,
        token: Optional[str] = Query(default=None),
        base_url: Optional[str] = Query(default=None),
    ) -> HTMLResponse:
        if not remote_bridge.verify_token(token):
            raise HTTPException(status_code=401, detail="请在链接中携带有效 ?token=... 访问快捷指令安装页")
        prefix, effective_base = _proxy_prefix_and_base(request, base_url)
        tok = remote_bridge.pairing_token
        q_base = urllib.parse.quote(effective_base, safe="")
        q_tok = urllib.parse.quote(tok, safe="")
        html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>安装 iPhone 快捷指令</title>
  <style>
    /* hallmark v2.0.0 | scope: mobile-installer | theme: obsidian-studio */
    :root {{
      --surface-0: #111317; --surface-1: #181b21; --surface-2: #22262f;
      --ink-1: #eceef2; --ink-2: #8e96a3; --ink-inv: #111317;
      --line: #282d37; --accent: #eceef2; --focus-ring: #58a6ff;
      --font-body: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif;
      --font-code: ui-monospace, SFMono-Regular, Menlo, monospace;
    }}
    *, *::before, *::after {{ box-sizing: border-box; }}
    html, body {{ margin: 0; padding: 0; overflow-x: clip; background: var(--surface-0); color: var(--ink-1); font-family: var(--font-body); font-size: 15px; line-height: 1.5; }}
    main {{ max-width: 540px; margin-inline: auto; padding: 20px 16px 36px; display: flex; flex-direction: column; gap: 20px; }}
    h1 {{ margin: 0; font-size: 20px; font-weight: 600; }}
    h2 {{ margin: 0 0 6px; font-size: 15px; font-weight: 600; }}
    p {{ margin: 0; font-size: 13px; color: var(--ink-2); }}
    code {{ font-family: var(--font-code); font-size: 12px; color: var(--ink-1); background: var(--surface-2); padding: 2px 6px; border-radius: 5px; }}
    .item {{ border-top: 1px solid var(--line); padding-top: 16px; display: flex; flex-direction: column; gap: 10px; }}
    a.btn, button {{ display: block; width: 100%; text-align: center; text-decoration: none; background: var(--accent); color: var(--ink-inv); font-weight: 600; padding: 11px 14px; border-radius: 8px; border: 1px solid transparent; font-size: 14px; cursor: pointer; font-family: var(--font-body); transition: transform 150ms cubic-bezier(0.22,1,0.36,1), background-color 150ms ease, opacity 150ms ease; }}
    a.btn:active, button:active {{ transform: scale(0.975); opacity: 0.88; }}
    a.btn-sec {{ background: var(--surface-1); color: var(--ink-1); border-color: var(--line); }}
    input {{ width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--line); background: var(--surface-1); color: var(--ink-1); font-size: 14px; font-family: var(--font-body); transition: border-color 150ms ease, box-shadow 150ms ease; }}
    a:focus-visible, button:focus-visible, input:focus-visible {{ outline: 2px solid var(--focus-ring); outline-offset: 2px; }}
    .nav-bar {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; font-size: 13px; }}
    .nav-bar a {{ color: var(--ink-2); text-decoration: none; border-bottom: 1px solid var(--line); padding-bottom: 1px; transition: color 150ms ease, transform 150ms cubic-bezier(0.22,1,0.36,1); }}
    .nav-bar a:active {{ transform: scale(0.95); }}
    main {{ animation: pageIn 240ms cubic-bezier(0.32,0.72,0,1) both; }}
    @keyframes pageIn {{ from {{ opacity: 0; transform: translate3d(0, 8px, 0); }} to {{ opacity: 1; transform: translate3d(0, 0, 0); }} }}
    @media (prefers-reduced-motion: reduce) {{ *, *::before, *::after {{ animation: none !important; transition: none !important; }} }}
  </style>
</head>
<body>
  <main>
    <nav class="nav-bar">
      <a href="{prefix}/mobile?token={q_tok}">← 返回手机控制台</a>
      <a href="{prefix}/android?token={q_tok}">Android 插件与命令行</a>
    </nav>
    <header>
      <h1>iPhone 快捷指令</h1>
      <p style="margin-top:6px">绑定地址 <code>{effective_base}</code>，在 iPhone Safari 点击下方按钮即可添加到 Apple 快捷指令。</p>
    </header>

    <section class="item">
      <h2>打开万物协同（推荐放到 iPhone 下拉控制中心）</h2>
      <p>在任意 App 或锁屏下拉控制中心，点一下圆形按钮立刻秒开「万物协同」控制台开始使用。</p>
      <a class="btn" href="{prefix}/shortcuts/download/open.shortcut?token={q_tok}&base_url={q_base}">添加「打开万物协同」快捷指令</a>
      <p><strong>放到下拉屏（控制中心）方法（iOS 18+）：</strong><br/>1. 先点上方按钮添加到「快捷指令」；<br/>2. 从屏幕右上角下滑打开<strong>控制中心</strong>，点左上角 <strong>+</strong> → 底部<strong>「添加控制」</strong>；<br/>3. 搜索 <strong>快捷指令</strong> → 选<strong>「运行快捷指令」</strong> → 选取<strong>「打开万物协同」</strong>，摆到顺手的位置即可。</p>
    </section>

    <section class="item">
      <h2>截屏发给 Antigravity（推荐绑定「轻点背面两下」）</h2>
      <p>在看微信聊天、小说、B站、抖音或游戏时，轻敲 iPhone 背面两下立即截屏并由电脑自动做高精度中文 OCR，让 Antigravity 直接看懂你当前屏幕。</p>
      <a class="btn" href="{prefix}/shortcuts/download/screen.shortcut?token={q_tok}&base_url={q_base}">添加「截屏发给 Antigravity」</a>
    </section>

    <section class="item">
      <h2>语音指挥 Antigravity</h2>
      <p>支持 Siri、操作按钮或蓝牙耳机免提口述中文，直接推送到电脑独立沙盘执行并朗读回复。</p>
      <a class="btn" href="{prefix}/shortcuts/download/voice.shortcut?token={q_tok}&base_url={q_base}">添加「语音指挥 Antigravity」</a>
    </section>

    <section class="item">
      <h2>发送文件到 Antigravity</h2>
      <p>自动加入 iOS 共享表单：在微信、相册、文件、B站或抖音里点分享即可传到电脑处理。</p>
      <a class="btn" href="{prefix}/shortcuts/download/share.shortcut?token={q_tok}&base_url={q_base}">添加「发送文件到 Antigravity」</a>
    </section>

    <section class="item">
      <h2>查 Antigravity 进度</h2>
      <p>随时通过 Siri 或桌面快捷方式获取电脑最新任务总结，并在蓝牙耳机中朗读。</p>
      <a class="btn" href="{prefix}/shortcuts/download/status.shortcut?token={q_tok}&base_url={q_base}">添加「查 Antigravity 进度」</a>
    </section>

    <section class="item">
      <h2>切换外网地址（服务器域名 / Tailscale / Cloudflare）</h2>
      <p>外出用 5G 连回 Mac 时，将新地址填在下方重新生成即可。</p>
      <form method="get" action="{prefix}/shortcuts" style="display:flex;flex-direction:column;gap:8px">
        <input type="hidden" name="token" value="{tok}" />
        <input name="base_url" value="{effective_base}" placeholder="https://your-domain/ag-phone 或 http://100.x.x.x:8787" />
        <button type="submit">按新地址更新安装链接</button>
      </form>
      <a class="btn btn-sec" href="{prefix}/mobile?token={q_tok}">打开手机网页控制台</a>
    </section>
  </main>
</body>
</html>"""
        return HTMLResponse(html)

    @app.get("/shortcuts/download/{key}.shortcut")
    async def download_signed_shortcut(
        key: str,
        request: Request,
        token: Optional[str] = Query(default=None),
        base_url: Optional[str] = Query(default=None),
    ) -> Response:
        if not remote_bridge.verify_token(token):
            raise HTTPException(status_code=401, detail="Invalid token")
        if key not in {"open", "screen", "voice", "share", "status"}:
            raise HTTPException(status_code=404, detail="Unknown shortcut key")
        _, effective_base = _proxy_prefix_and_base(request, base_url)
        sub = hashlib.sha256(f"{effective_base}|{remote_bridge.pairing_token}".encode("utf-8")).hexdigest()[:10]
        target_dir = shortcuts_dir / sub
        key_to_file = {
            "open": "打开万物协同.shortcut",
            "screen": "截屏发给Antigravity.shortcut",
            "voice": "语音指挥Antigravity.shortcut",
            "share": "发送文件到Antigravity.shortcut",
            "status": "查Antigravity进度.shortcut",
        }
        cached_path = target_dir / key_to_file[key]
        if is_apple_signed_shortcut(cached_path):
            raw = cached_path.read_bytes()
            fname = cached_path.name
        else:
            async with shortcuts_sign_lock:
                if is_apple_signed_shortcut(cached_path):
                    raw = cached_path.read_bytes()
                    fname = cached_path.name
                else:
                    built = await asyncio.to_thread(
                        generate_all_iphone_shortcuts,
                        effective_base,
                        remote_bridge.pairing_token,
                        target_dir,
                        True,
                        True,
                    )
                    match = next(it for it in built if it.key == key)
                    if not match.signed:
                        raise HTTPException(
                            status_code=503,
                            detail="Apple 快捷指令签名服务暂时不可用，请稍后重试（避免下发未签名文件）。",
                        )
                    raw = match.path.read_bytes()
                    fname = match.filename
        encoded_name = urllib.parse.quote(fname)
        return Response(
            content=raw,
            media_type="application/x-apple-shortcut",
            headers={"Content-Disposition": f'attachment; filename="{key}.shortcut"; filename*=UTF-8\'\'{encoded_name}'},
        )

    # ------------------------------------------------------------------
    # Android Client Plugin & PWA Endpoints (/android, /manifest.webmanifest, /sw.js)
    # ------------------------------------------------------------------
    @app.get("/manifest.webmanifest")
    async def pwa_manifest(
        request: Request,
        token: Optional[str] = Query(default=None),
    ) -> Response:
        import json as _json

        prefix, _ = _proxy_prefix_and_base(request, None)
        q_tok = f"?token={urllib.parse.quote(token, safe='')}" if token else ""
        manifest = {
            "name": "万物协同",
            "short_name": "万物协同",
            "start_url": f"{prefix}/mobile{q_tok}",
            "scope": f"{prefix}/" if prefix else "/",
            "display": "standalone",
            "background_color": "#111317",
            "theme_color": "#111317",
            "share_target": {
                "action": f"{prefix}/api/remote/dispatch{q_tok}",
                "method": "POST",
                "enctype": "multipart/form-data",
                "params": {
                    "title": "task_name",
                    "text": "text",
                    "files": [{"name": "files", "accept": ["*/*"]}],
                },
            },
        }
        return Response(content=_json.dumps(manifest, ensure_ascii=False), media_type="application/manifest+json")

    @app.get("/sw.js")
    async def pwa_service_worker() -> Response:
        js = "self.addEventListener('install',()=>self.skipWaiting());self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));"
        return Response(content=js, media_type="application/javascript")

    @app.get("/android", response_class=HTMLResponse)
    async def android_installer_page(
        request: Request,
        token: Optional[str] = Query(default=None),
        base_url: Optional[str] = Query(default=None),
    ) -> HTMLResponse:
        if not remote_bridge.verify_token(token):
            raise HTTPException(status_code=401, detail="请在链接中携带有效 ?token=... 访问安卓安装页")
        prefix, effective_base = _proxy_prefix_and_base(request, base_url)
        tok = remote_bridge.pairing_token
        q_base = urllib.parse.quote(effective_base, safe="")
        q_tok = urllib.parse.quote(tok, safe="")
        html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>安卓手机配置 · Antigravity</title>
  <style>
    /* hallmark v2.0.0 | scope: android-installer | theme: obsidian-studio */
    :root {{
      --surface-0: #111317; --surface-1: #181b21; --surface-2: #22262f;
      --ink-1: #eceef2; --ink-2: #8e96a3; --ink-inv: #111317;
      --line: #282d37; --accent: #eceef2; --focus-ring: #58a6ff;
      --font-body: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif;
      --font-code: ui-monospace, SFMono-Regular, Menlo, monospace;
    }}
    *, *::before, *::after {{ box-sizing: border-box; }}
    html, body {{ margin: 0; padding: 0; overflow-x: clip; background: var(--surface-0); color: var(--ink-1); font-family: var(--font-body); font-size: 15px; line-height: 1.5; }}
    main {{ max-width: 540px; margin-inline: auto; padding: 20px 16px 36px; display: flex; flex-direction: column; gap: 20px; }}
    h1 {{ margin: 0; font-size: 20px; font-weight: 600; }}
    h2 {{ margin: 0 0 6px; font-size: 15px; font-weight: 600; }}
    p {{ margin: 0; font-size: 13px; color: var(--ink-2); }}
    code {{ font-family: var(--font-code); font-size: 12px; color: var(--ink-1); background: var(--surface-2); padding: 2px 6px; border-radius: 5px; }}
    .item {{ border-top: 1px solid var(--line); padding-top: 16px; display: flex; flex-direction: column; gap: 10px; }}
    a.btn, button {{ display: block; width: 100%; text-align: center; text-decoration: none; background: var(--accent); color: var(--ink-inv); font-weight: 600; padding: 11px 14px; border-radius: 8px; border: 1px solid transparent; font-size: 14px; cursor: pointer; font-family: var(--font-body); transition: transform 150ms cubic-bezier(0.22,1,0.36,1), background-color 150ms ease, opacity 150ms ease; }}
    a.btn:active, button:active {{ transform: scale(0.975); opacity: 0.88; }}
    a.btn-sec {{ background: var(--surface-1); color: var(--ink-1); border-color: var(--line); }}
    input {{ width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--line); background: var(--surface-1); color: var(--ink-1); font-size: 14px; font-family: var(--font-body); transition: border-color 150ms ease, box-shadow 150ms ease; }}
    a:focus-visible, button:focus-visible, input:focus-visible {{ outline: 2px solid var(--focus-ring); outline-offset: 2px; }}
    .nav-bar {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; font-size: 13px; }}
    .nav-bar a {{ color: var(--ink-2); text-decoration: none; border-bottom: 1px solid var(--line); padding-bottom: 1px; transition: color 150ms ease, transform 150ms cubic-bezier(0.22,1,0.36,1); }}
    .nav-bar a:active {{ transform: scale(0.95); }}
    main {{ animation: pageIn 240ms cubic-bezier(0.32,0.72,0,1) both; }}
    @keyframes pageIn {{ from {{ opacity: 0; transform: translate3d(0, 8px, 0); }} to {{ opacity: 1; transform: translate3d(0, 0, 0); }} }}
    @media (prefers-reduced-motion: reduce) {{ *, *::before, *::after {{ animation: none !important; transition: none !important; }} }}
  </style>
</head>
<body>
  <main>
    <nav class="nav-bar">
      <a href="{prefix}/mobile?token={q_tok}">← 返回手机控制台</a>
      <a href="{prefix}/shortcuts?token={q_tok}">iPhone 快捷指令</a>
    </nav>
    <header>
      <h1>Android 命令行与快捷指令</h1>
      <p style="margin-top:6px">绑定电脑地址 <code>{effective_base}</code>，以下三种方式任选其一即可远程指挥电脑上的 Antigravity。</p>
    </header>

    <section class="item">
      <h2>方式 1：免装 App · 安装桌面 PWA 应用（推荐）</h2>
      <p>点击下方打开手机控制台，在 Chrome / Edge 菜单点「添加到主屏幕 / 安装应用」，即可生成桌面独立图标，支持语音输入、蓝牙耳机播放汇报与多文件上传。</p>
      <a class="btn" href="{prefix}/mobile?token={q_tok}">打开并安装桌面 PWA 控制台</a>
    </section>

    <section class="item">
      <h2>方式 2：开源「HTTP Shortcuts」一键导入（对标 iPhone 快捷指令）</h2>
      <p>安装免费开源的 <strong>HTTP Shortcuts</strong>（支持微信/相册/文件「系统分享菜单」、桌面小组件、下拉控制中心磁贴与语音朗读），下载下方配置包后在 App 内「导入 / 导出 → 从文件导入」即可自动装好 3 条快捷指令。</p>
      <a class="btn" href="{prefix}/android/download/antigravity-android-shortcuts.json?token={q_tok}&base_url={q_base}">下载安卓快捷指令配置包 (.json)</a>
      <a class="btn btn-sec" href="https://http-shortcuts.rmy.ch/" target="_blank" rel="noopener">获取开源 HTTP Shortcuts App (F-Droid / Play)</a>
    </section>

    <section class="item">
      <h2>方式 3：Termux 命令行脚本（进阶用户）</h2>
      <p>已配好电脑地址与密钥，在 Termux 中可直接执行 <code>bash ag-android-helper.sh say "指令"</code> 或 <code>send 文件路径</code>。</p>
      <a class="btn btn-sec" href="{prefix}/android/download/ag-android-helper.sh?token={q_tok}&base_url={q_base}">下载 Termux 伴侣脚本 (.sh)</a>
    </section>

    <section class="item">
      <h2>切换外网远程地址（服务器域名 / Tailscale / Cloudflare）</h2>
      <form method="get" action="{prefix}/android" style="display:flex;flex-direction:column;gap:8px">
        <input type="hidden" name="token" value="{tok}" />
        <input name="base_url" value="{effective_base}" placeholder="https://your-domain/ag-phone 或 http://100.x.x.x:8787" />
        <button type="submit">按新地址重新生成配置包</button>
      </form>
    </section>
  </main>
</body>
</html>"""
        return HTMLResponse(html)

    @app.get("/android/download/antigravity-android-shortcuts.json")
    async def download_android_shortcuts(
        request: Request,
        token: Optional[str] = Query(default=None),
        base_url: Optional[str] = Query(default=None),
    ) -> Response:
        import json as _json

        if not remote_bridge.verify_token(token):
            raise HTTPException(status_code=401, detail="Invalid token")
        _, effective_base = _proxy_prefix_and_base(request, base_url)
        payload = build_android_http_shortcuts_json(effective_base, remote_bridge.pairing_token)
        return Response(
            content=_json.dumps(payload, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="antigravity-android-shortcuts.json"'},
        )

    @app.get("/android/download/ag-android-helper.sh")
    async def download_android_termux(
        request: Request,
        token: Optional[str] = Query(default=None),
        base_url: Optional[str] = Query(default=None),
    ) -> Response:
        if not remote_bridge.verify_token(token):
            raise HTTPException(status_code=401, detail="Invalid token")
        _, effective_base = _proxy_prefix_and_base(request, base_url)
        script = build_android_termux_helper(effective_base, remote_bridge.pairing_token)
        return Response(
            content=script,
            media_type="text/x-shellscript",
            headers={"Content-Disposition": 'attachment; filename="ag-android-helper.sh"'},
        )

    return app
