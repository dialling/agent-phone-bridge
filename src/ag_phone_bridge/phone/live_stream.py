from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import secrets
import signal
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncIterator, Dict, List, Optional, Tuple

from ag_phone_bridge.phone.ios_screen_ocr import ensure_vision_helper, ocr_image_async
from ag_phone_bridge.phone.usb_bridge import PhoneDeviceInfo, USBPhoneBridge, USBPhoneError

if TYPE_CHECKING:
    from PIL import Image


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    tmp = dest.with_suffix(dest.suffix + f".tmp.{secrets.token_hex(3)}")
    tmp.write_bytes(data)
    os.replace(tmp, dest)


def _compute_luma_grid(img: Any) -> bytes:
    from PIL import Image

    return img.convert("L").resize((16, 16), Image.Resampling.BILINEAR).tobytes()


def _luma_delta(a: bytes, b: bytes) -> float:
    if not a or len(a) != len(b):
        return 1.0
    diff = sum(abs(x - y) for x, y in zip(a, b))
    return diff / (len(a) * 255.0)


def _diff_new_lines(prev_lines: List[str], cur_lines: List[str]) -> List[str]:
    """Return newly appeared text lines compared to previous keyframe while preserving reading order."""
    prev_set = {ln.strip() for ln in prev_lines if ln.strip()}
    out: List[str] = []
    seen_cur: set[str] = set()
    for ln in cur_lines:
        s = ln.strip()
        if not s or s in prev_set or s in seen_cur:
            continue
        seen_cur.add(s)
        out.append(s)
    return out


class FrameStreamRecorder:
    """Writes live JPEG preview frames, perceptual-diff keyframes, and a real H.264/MP4 continuous video."""

    def __init__(
        self,
        out_dir: Path,
        *,
        fps: float = 10.0,
        max_width: int = 720,
        record_video: bool = True,
        keyframe_threshold: float = 0.038,
        min_keyframe_interval: float = 0.65,
    ) -> None:
        self.out_dir = out_dir.expanduser().resolve()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.keyframes_dir = self.out_dir / "keyframes"
        self.keyframes_dir.mkdir(parents=True, exist_ok=True)
        self.latest_path = self.out_dir / "latest.jpg"
        self.video_path = self.out_dir / "live.mp4"
        self.fps = max(1.0, min(30.0, float(fps)))
        self.max_width = max(320, min(1440, int(max_width)))
        self.record_video = bool(record_video)
        self.keyframe_threshold = keyframe_threshold
        self.min_keyframe_interval = min_keyframe_interval

        self.frame_count = 0
        self.keyframe_count = 0
        self.width = 0
        self.height = 0
        self._last_grid: bytes = b""
        self._last_kf_ts: float = 0.0
        self._container: Any = None
        self._stream: Any = None
        self._video_open_failed = False

    def _ensure_encoder(self, width: int, height: int) -> None:
        if not self.record_video or self._container is not None or self._video_open_failed:
            return
        try:
            import av

            container = av.open(str(self.video_path), mode="w")
            stream = None
            for codec_name in ("libx264", "h264_videotoolbox", "mpeg4"):
                try:
                    stream = container.add_stream(codec_name, rate=int(round(self.fps)))
                    stream.width = width
                    stream.height = height
                    stream.pix_fmt = "yuv420p"
                    if codec_name == "libx264":
                        stream.options = {"preset": "ultrafast", "crf": "26", "tune": "zerolatency"}
                    break
                except Exception:
                    stream = None
            if stream is None:
                container.close()
                self._video_open_failed = True
                return
            self._container = container
            self._stream = stream
        except Exception:
            self._video_open_failed = True

    def push_image(self, img: Any, ts: Optional[float] = None) -> Dict[str, Any]:
        from PIL import Image

        now = time.time() if ts is None else ts
        rgb = img.convert("RGB")
        w, h = rgb.size
        if w > self.max_width:
            scale = self.max_width / float(w)
            w = max(2, int(round(w * scale)))
            h = max(2, int(round(h * scale)))
            rgb = rgb.resize((w, h), Image.Resampling.BILINEAR)
        # Ensure even dimensions for yuv420p H.264
        even_w = max(2, w & ~1)
        even_h = max(2, h & ~1)
        if (even_w, even_h) != rgb.size:
            rgb = rgb.crop((0, 0, even_w, even_h))
        self.width, self.height = even_w, even_h

        # Write live preview JPEG atomically
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=74)
        _atomic_write_bytes(self.latest_path, buf.getvalue())

        # Encode into continuous MP4
        if self.record_video:
            self._ensure_encoder(even_w, even_h)
            if self._container is not None and self._stream is not None:
                try:
                    import av

                    vframe = av.VideoFrame.from_image(rgb)
                    for pkt in self._stream.encode(vframe):
                        self._container.mux(pkt)
                except Exception:
                    pass

        self.frame_count += 1
        grid = _compute_luma_grid(rgb)
        delta = _luma_delta(self._last_grid, grid)
        is_kf = (not self._last_grid) or (
            delta >= self.keyframe_threshold and (now - self._last_kf_ts) >= self.min_keyframe_interval
        )
        kf_path = ""
        if is_kf:
            self.keyframe_count += 1
            self._last_grid = grid
            self._last_kf_ts = now
            kf_file = self.keyframes_dir / f"kf_{self.keyframe_count:04d}.jpg"
            kf_buf = io.BytesIO()
            rgb.save(kf_buf, format="JPEG", quality=84)
            _atomic_write_bytes(kf_file, kf_buf.getvalue())
            kf_path = str(kf_file)

        return {
            "seq": self.frame_count,
            "ts": now,
            "width": even_w,
            "height": even_h,
            "delta": round(delta, 3),
            "keyframe": is_kf,
            "kf_index": self.keyframe_count,
            "kf_path": kf_path,
        }

    def close(self) -> Optional[Path]:
        if self._container is not None and self._stream is not None:
            try:
                for pkt in self._stream.encode():
                    self._container.mux(pkt)
            except Exception:
                pass
            try:
                self._container.close()
            except Exception:
                pass
        self._container = None
        self._stream = None
        return self.video_path if self.video_path.exists() and self.video_path.stat().st_size > 0 else None


@dataclass
class LiveStreamSession:
    session_id: str
    device: Dict[str, Any]
    status: str  # "starting" | "streaming" | "stopped" | "error"
    started_at: str
    started_mono: float
    fps: float
    max_width: int
    record_video: bool
    ocr_timeline: bool
    session_dir: str
    video_path: str
    latest_frame_path: str
    timeline_jsonl_path: str
    timeline_md_path: str
    source: str = "usb"  # "usb_ios" | "usb_android" | "wifi_adb" | "web_cast"
    cast_key: str = ""
    stopped_at: str = ""
    elapsed_seconds: float = 0.0
    frame_count: int = 0
    keyframe_count: int = 0
    width: int = 0
    height: int = 0
    error: str = ""
    timeline: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self, *, max_timeline: int = 30) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("started_mono", None)
        if self.status == "streaming":
            d["elapsed_seconds"] = round(max(0.0, time.monotonic() - self.started_mono), 2)
        d["timeline_count"] = len(self.timeline)
        d["timeline"] = self.timeline[-max_timeline:]
        vpath = Path(self.video_path) if self.video_path else None
        d["video_ready"] = bool(vpath and vpath.exists() and vpath.stat().st_size > 0)
        d["video_size_bytes"] = int(vpath.stat().st_size) if d["video_ready"] and vpath else 0
        return d


class PhoneLiveStreamManager:
    """Manages real-time continuous USB Type-C phone video streaming, MP4 recording, and continuous OCR timelines."""

    def __init__(self, usb_bridge: USBPhoneBridge, base_dir: Optional[Path] = None) -> None:
        self.usb_bridge = usb_bridge
        self.base_dir = (
            base_dir.expanduser().resolve()
            if base_dir is not None
            else (Path.home() / ".cache" / "antigravity-phone-bridge" / "live_streams").resolve()
        )
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._sessions: Dict[str, LiveStreamSession] = {}
        self._active_id: Optional[str] = None
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._runner_task: Optional[asyncio.Task[Any]] = None
        self._ocr_task: Optional[asyncio.Task[Any]] = None
        self._ocr_queue: Optional[asyncio.Queue[Optional[Dict[str, Any]]]] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._web_recorder: Optional[FrameStreamRecorder] = None
        self._web_ingest_lock: asyncio.Lock = asyncio.Lock()

    @property
    def active_session(self) -> Optional[LiveStreamSession]:
        if self._active_id and self._active_id in self._sessions:
            return self._sessions[self._active_id]
        return None

    def _append_timeline_entry(self, session: LiveStreamSession, entry: Dict[str, Any]) -> None:
        session.timeline.append(entry)
        try:
            with open(session.timeline_jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass
        self._rewrite_timeline_md(session)

    @staticmethod
    def _rewrite_timeline_md(session: LiveStreamSession) -> None:
        dev = session.device
        lines = [
            f"# Type-C 手机实时演示视频时间线（{dev.get('model') or dev.get('serial')}）",
            "",
            f"- **会话 ID**：`{session.session_id}`",
            f"- **设备**：`{dev.get('model')}` ({dev.get('platform')} / {dev.get('os_version')})",
            f"- **开始时间**：`{session.started_at}`",
            f"- **录制帧率**：{session.fps} FPS（总帧数 {session.frame_count}，画面变化关键帧 {session.keyframe_count}）",
            f"- **连续演示视频**：`{session.video_path}`",
            "",
            "---",
            "",
        ]
        for item in session.timeline:
            t_off = item.get("offset_sec", 0.0)
            fg = item.get("foreground") or ""
            fg_note = f" · 前台 `{fg}`" if fg else ""
            lines.append(
                f"### [{t_off:05.1f}s] 关键帧 #{item.get('index')}（变化度 {item.get('delta', 0)}）{fg_note}"
            )
            if item.get("keyframe_path"):
                lines.append(f"- 关键帧图像：`{item['keyframe_path']}`")
            new_lns = item.get("new_lines") or []
            if new_lns:
                lines.append("- **本画面新增/变化文字**：")
                for ln in new_lns[:40]:
                    lines.append(f"  - {ln}")
            elif item.get("full_text"):
                snippet = str(item["full_text"]).replace("\n", " / ")[:240]
                lines.append(f"- 画面文字：{snippet}")
            lines.append("")
        try:
            Path(session.timeline_md_path).write_text("\n".join(lines), encoding="utf-8")
        except Exception:
            pass

    async def _ocr_worker(self, session: LiveStreamSession, queue: asyncio.Queue[Optional[Dict[str, Any]]]) -> None:
        prev_lines: List[str] = []
        while True:
            item = await queue.get()
            if item is None:
                break
            kf_path = str(item.get("kf_path") or "")
            if not kf_path or not Path(kf_path).exists():
                continue
            try:
                ocr = await ocr_image_async(Path(kf_path))
                cur_lines = [str(x).strip() for x in (ocr.get("lines") or []) if str(x).strip()]
                new_lines = _diff_new_lines(prev_lines, cur_lines)
                if cur_lines:
                    prev_lines = cur_lines
                entry = {
                    "index": int(item.get("kf_index") or len(session.timeline) + 1),
                    "offset_sec": round(max(0.0, time.monotonic() - session.started_mono), 2),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "keyframe_path": kf_path,
                    "delta": float(item.get("delta") or 0.0),
                    "foreground": str(item.get("foreground") or ""),
                    "new_lines": new_lines[:80],
                    "line_count": len(cur_lines),
                    "full_text": "\n".join(cur_lines)[:3000],
                }
                self._append_timeline_entry(session, entry)
            except Exception:
                continue

    async def start_stream(
        self,
        *,
        serial: Optional[str] = None,
        fps: float = 10.0,
        max_width: int = 720,
        record_video: bool = True,
        ocr_timeline: bool = True,
        duration_seconds: float = 0.0,
        out_dir: Optional[Path] = None,
        mode: str = "auto",
    ) -> LiveStreamSession:
        # Stop any existing live session cleanly before starting a new one
        if self.active_session and self.active_session.status in {"starting", "streaming"}:
            await self.stop_stream()

        mode_clean = (mode or "auto").strip().lower()
        if mode_clean == "web_cast":
            return await self.start_web_cast_session(
                fps=fps,
                max_width=max_width,
                record_video=record_video,
                ocr_timeline=ocr_timeline,
                out_dir=out_dir,
            )

        dev = await self.usb_bridge.resolve_device(serial)
        if dev.platform == "android" and dev.connection == "usb_mtp":
            raise USBPhoneError(
                f"当前 {dev.model} 处于免开发者模式（USB MTP），仅支持读取文件与存储，无法直接抓取屏幕帧。"
                "如需实时演示视频，可任选其一："
                "1) 在手机「开发者选项」开启「USB 调试」（或使用「无线调试」配对），即可 60fps 全速录屏；"
                "2) 直接使用免 USB 调试的「手机无线推流 / 录屏导入」。"
            )

        sid = f"live_{secrets.token_hex(4)}"
        ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        sess_dir = (
            out_dir.expanduser().resolve()
            if out_dir is not None
            else (self.base_dir / f"{ts_tag}_{sid}").resolve()
        )
        sess_dir.mkdir(parents=True, exist_ok=True)
        (sess_dir / "keyframes").mkdir(exist_ok=True)

        src_kind = (
            "usb_ios"
            if dev.platform == "ios"
            else ("wifi_adb" if dev.connection == "wifi_adb" else "usb_android")
        )
        session = LiveStreamSession(
            session_id=sid,
            device=dev.to_dict(),
            status="starting",
            started_at=datetime.now(timezone.utc).isoformat(),
            started_mono=time.monotonic(),
            fps=max(1.0, min(30.0, float(fps))),
            max_width=max(320, min(1440, int(max_width))),
            record_video=bool(record_video),
            ocr_timeline=bool(ocr_timeline),
            session_dir=str(sess_dir),
            video_path=str(sess_dir / "live.mp4") if record_video else "",
            latest_frame_path=str(sess_dir / "latest.jpg"),
            timeline_jsonl_path=str(sess_dir / "timeline.jsonl"),
            timeline_md_path=str(sess_dir / "TIMELINE.md"),
            source=src_kind,
        )
        self._sessions[sid] = session
        self._active_id = sid
        self._stop_event = asyncio.Event()
        self._ocr_queue = asyncio.Queue(maxsize=64) if ocr_timeline else None
        if self._ocr_queue is not None:
            self._ocr_task = asyncio.create_task(self._ocr_worker(session, self._ocr_queue))

        ready_evt = asyncio.Event()
        if dev.platform == "ios":
            self._runner_task = asyncio.create_task(
                self._run_ios_stream(session, duration_seconds=duration_seconds, ready_evt=ready_evt)
            )
        else:
            self._runner_task = asyncio.create_task(
                self._run_android_stream(session, dev, duration_seconds=duration_seconds, ready_evt=ready_evt)
            )

        try:
            await asyncio.wait_for(ready_evt.wait(), timeout=8.0)
        except asyncio.TimeoutError:
            pass

        if session.status == "error":
            raise USBPhoneError(session.error or "启动 Type-C 实时视频流失败。")
        return session

    async def start_web_cast_session(
        self,
        *,
        fps: float = 8.0,
        max_width: int = 720,
        record_video: bool = True,
        ocr_timeline: bool = True,
        label: str = "手机无线实时推流",
        out_dir: Optional[Path] = None,
    ) -> LiveStreamSession:
        """Start a zero-ADB wireless live stream session accepting pushed JPEG frames or screen-recording video."""
        if self.active_session and self.active_session.status in {"starting", "streaming"}:
            await self.stop_stream()

        sid = f"cast_{secrets.token_hex(4)}"
        ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        sess_dir = (
            out_dir.expanduser().resolve()
            if out_dir is not None
            else (self.base_dir / f"{ts_tag}_{sid}").resolve()
        )
        sess_dir.mkdir(parents=True, exist_ok=True)
        (sess_dir / "keyframes").mkdir(exist_ok=True)

        session = LiveStreamSession(
            session_id=sid,
            device={
                "serial": sid,
                "platform": "web",
                "state": "ready",
                "model": label,
                "os_version": "免 USB 调试 · 无线实时推流",
                "connection": "web_cast",
                "hint": "用手机扫码打开 /cast 实时推送画面或导入系统录屏。",
            },
            status="streaming",
            started_at=datetime.now(timezone.utc).isoformat(),
            started_mono=time.monotonic(),
            fps=max(1.0, min(20.0, float(fps))),
            max_width=max(320, min(1440, int(max_width))),
            record_video=bool(record_video),
            ocr_timeline=bool(ocr_timeline),
            session_dir=str(sess_dir),
            video_path=str(sess_dir / "live.mp4") if record_video else "",
            latest_frame_path=str(sess_dir / "latest.jpg"),
            timeline_jsonl_path=str(sess_dir / "timeline.jsonl"),
            timeline_md_path=str(sess_dir / "TIMELINE.md"),
            source="web_cast",
            cast_key=secrets.token_urlsafe(12),
        )
        self._web_recorder = FrameStreamRecorder(
            sess_dir,
            fps=session.fps,
            max_width=session.max_width,
            record_video=session.record_video,
        )
        self._sessions[sid] = session
        self._active_id = sid
        self._stop_event = asyncio.Event()
        self._ocr_queue = asyncio.Queue(maxsize=64) if ocr_timeline else None
        if self._ocr_queue is not None:
            self._ocr_task = asyncio.create_task(self._ocr_worker(session, self._ocr_queue))
        self._rewrite_timeline_md(session)
        return session

    async def ingest_frame_bytes(
        self,
        raw_bytes: bytes,
        *,
        session_id: Optional[str] = None,
        foreground: str = "",
    ) -> Dict[str, Any]:
        """Push a single JPEG/PNG/WebP frame from phone browser `/cast` into the active live stream recorder."""
        if not raw_bytes:
            raise USBPhoneError("空帧数据")
        sess = self._sessions.get(session_id) if session_id else self.active_session
        if sess is None or sess.status not in {"starting", "streaming"} or self._web_recorder is None:
            sess = await self.start_web_cast_session()
        assert self._web_recorder is not None

        def _decode_and_push() -> Dict[str, Any]:
            from PIL import Image

            img = Image.open(io.BytesIO(raw_bytes))
            return self._web_recorder.push_image(img)  # type: ignore[union-attr]

        async with self._web_ingest_lock:
            ev = await asyncio.to_thread(_decode_and_push)
            sess.frame_count = ev["seq"]
            sess.keyframe_count = ev["kf_index"]
            sess.width = ev["width"]
            sess.height = ev["height"]
            if foreground:
                ev["foreground"] = foreground
            if ev["keyframe"] and ev["kf_path"] and self._ocr_queue is not None:
                try:
                    self._ocr_queue.put_nowait(ev)
                except asyncio.QueueFull:
                    pass
        ev["session_id"] = sess.session_id
        ev["latest_frame_path"] = sess.latest_frame_path
        ev["frame_count"] = sess.frame_count
        ev["keyframe_count"] = sess.keyframe_count
        return ev

    async def snapshot_latest_frame(
        self,
        session_id: Optional[str] = None,
        *,
        raw_bytes: Optional[bytes] = None,
    ) -> Dict[str, Any]:
        """Save an immutable JPEG snapshot of the current live stream frame so AI can inspect it while streaming continues."""
        sess = self._sessions.get(session_id) if session_id else self.active_session
        snap_bytes: bytes = b""
        if raw_bytes:
            # Also feed into active web_cast session if none exists or active, so desktop & timeline stay in sync
            if sess is None or (sess.source == "web_cast" and sess.status in {"starting", "streaming"} and self._web_recorder is not None):
                try:
                    await self.ingest_frame_bytes(raw_bytes, session_id=sess.session_id if sess else None)
                    sess = self.active_session
                except Exception:
                    pass
            snap_bytes = raw_bytes

        if not snap_bytes:
            if sess is None:
                raise USBPhoneError("当前没有正在同步的手机画面，请先在手机开启共享屏幕或镜头演示。")
            lp = Path(sess.latest_frame_path) if sess.latest_frame_path else None
            if lp is not None and lp.exists() and lp.stat().st_size > 0:
                snap_bytes = lp.read_bytes()
            elif sess.timeline:
                for item in reversed(sess.timeline):
                    kp = Path(str(item.get("keyframe_path") or ""))
                    if kp.exists() and kp.stat().st_size > 0:
                        snap_bytes = kp.read_bytes()
                        break
        if not snap_bytes:
            raise USBPhoneError("尚未收到手机画面帧，请确认手机已开始共享屏幕或打开摄像头。")

        snap_dir = (Path(sess.session_dir) / "snapshots") if sess is not None else (self.base_dir / "snapshots")
        snap_dir.mkdir(parents=True, exist_ok=True)
        ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        snap_path = (snap_dir / f"snap_{ts_tag}_{secrets.token_hex(2)}.jpg").resolve()
        # Normalize to JPEG if needed
        try:
            from PIL import Image

            img = Image.open(io.BytesIO(snap_bytes))
            if img.mode != "RGB":
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=86, optimize=True)
            snap_bytes = buf.getvalue()
        except Exception:
            pass
        snap_path.write_bytes(snap_bytes)

        recent_ocr: List[str] = []
        if sess is not None and sess.timeline:
            for item in sess.timeline[-4:]:
                for ln in (item.get("new_lines") or [])[:8]:
                    s_ln = str(ln).strip()
                    if s_ln and s_ln not in recent_ocr:
                        recent_ocr.append(s_ln)
                if not recent_ocr and item.get("full_text"):
                    for ln in str(item["full_text"]).splitlines()[:10]:
                        s_ln = ln.strip()
                        if s_ln and s_ln not in recent_ocr:
                            recent_ocr.append(s_ln)

        return {
            "ok": True,
            "session_id": sess.session_id if sess else "",
            "snapshot_path": str(snap_path),
            "snapshot_name": snap_path.name,
            "snapshot_bytes": snap_bytes,
            "size_bytes": len(snap_bytes),
            "frame_count": sess.frame_count if sess else 1,
            "keyframe_count": sess.keyframe_count if sess else 1,
            "video_path": sess.video_path if sess else "",
            "timeline_md_path": sess.timeline_md_path if sess else "",
            "recent_ocr_lines": recent_ocr[:24],
            "active": bool(sess and sess.status in {"starting", "streaming"}),
        }

    async def ingest_video_file(
        self,
        raw_bytes: bytes,
        *,
        filename: str = "recording.mp4",
        session_id: Optional[str] = None,
        max_frames: int = 180,
    ) -> Dict[str, Any]:
        """Decode an uploaded phone screen-recording MP4/MOV directly into live keyframes, MP4, and OCR timeline."""
        if not raw_bytes:
            raise USBPhoneError("空视频文件")
        sess = self._sessions.get(session_id) if session_id else self.active_session
        if sess is None or sess.status not in {"starting", "streaming"} or self._web_recorder is None:
            sess = await self.start_web_cast_session(label=f"手机录屏 · {Path(filename).name[:24]}")
        assert self._web_recorder is not None

        tmp_vid = Path(sess.session_dir) / f"upload_{secrets.token_hex(4)}{Path(filename).suffix or '.mp4'}"
        tmp_vid.write_bytes(raw_bytes)

        def _extract_frames() -> List[Dict[str, Any]]:
            import av

            events: List[Dict[str, Any]] = []
            container = av.open(str(tmp_vid))
            try:
                vstream = container.streams.video[0]
                fps_est = float(vstream.average_rate or 30)
                step = max(1, int(round(fps_est / max(1.0, min(6.0, sess.fps)))))
                idx = 0
                pushed = 0
                for frame in container.decode(video=0):
                    if idx % step == 0:
                        ev = self._web_recorder.push_image(frame.to_image())  # type: ignore[union-attr]
                        events.append(ev)
                        pushed += 1
                        if pushed >= max_frames:
                            break
                    idx += 1
            finally:
                container.close()
            return events

        async with self._web_ingest_lock:
            try:
                events = await asyncio.to_thread(_extract_frames)
            except Exception as exc:
                raise USBPhoneError(f"解析手机录屏失败：{exc}") from exc
            for ev in events:
                sess.frame_count = ev["seq"]
                sess.keyframe_count = ev["kf_index"]
                sess.width = ev["width"]
                sess.height = ev["height"]
                if ev["keyframe"] and ev["kf_path"] and self._ocr_queue is not None:
                    try:
                        self._ocr_queue.put_nowait(ev)
                    except asyncio.QueueFull:
                        pass
        return {
            "session_id": sess.session_id,
            "frames_imported": len(events),
            "frame_count": sess.frame_count,
            "keyframe_count": sess.keyframe_count,
        }

    async def _run_ios_stream(
        self,
        session: LiveStreamSession,
        *,
        duration_seconds: float,
        ready_evt: asyncio.Event,
    ) -> None:
        helper = await asyncio.to_thread(ensure_vision_helper)
        if helper is None:
            session.status = "error"
            session.error = "macOS swiftc 不可用，无法启动 CoreMediaIO iPhone USB 实时视频流。"
            ready_evt.set()
            return

        cmd = [
            str(helper),
            "stream",
            session.session_dir,
            str(session.fps),
            str(session.max_width),
            str(max(0.0, float(duration_seconds))),
            "1" if session.record_video else "0",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self._proc = proc
            assert proc.stdout is not None
            while True:
                line_b = await proc.stdout.readline()
                if not line_b:
                    break
                raw = line_b.decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                try:
                    ev = json.loads(raw)
                except Exception:
                    continue
                etype = ev.get("event")
                if etype == "started":
                    session.status = "streaming"
                    ready_evt.set()
                elif etype == "error":
                    session.status = "error"
                    session.error = str(ev.get("error") or "iPhone USB 视频流启动失败")
                    ready_evt.set()
                elif etype == "frame":
                    session.frame_count = int(ev.get("seq") or session.frame_count)
                    session.keyframe_count = int(ev.get("kf_index") or session.keyframe_count)
                    session.width = int(ev.get("width") or session.width)
                    session.height = int(ev.get("height") or session.height)
                    if ev.get("keyframe") and ev.get("kf_path") and self._ocr_queue is not None:
                        try:
                            self._ocr_queue.put_nowait(ev)
                        except asyncio.QueueFull:
                            pass
                elif etype == "stopped":
                    session.frame_count = int(ev.get("frames") or session.frame_count)
                    session.keyframe_count = int(ev.get("keyframes") or session.keyframe_count)
                    session.elapsed_seconds = float(ev.get("elapsed_seconds") or session.elapsed_seconds)
                    if ev.get("video_path"):
                        session.video_path = str(ev["video_path"])
            await proc.wait()
            if session.status == "starting":
                err_b = await proc.stderr.read() if proc.stderr else b""
                session.status = "error"
                session.error = err_b.decode("utf-8", errors="replace").strip()[:300] or "iPhone USB 实时流意外退出"
        except Exception as exc:
            session.status = "error"
            session.error = str(exc)
        finally:
            self._proc = None
            ready_evt.set()
            if session.status != "error":
                session.status = "stopped"
                session.stopped_at = datetime.now(timezone.utc).isoformat()
                session.elapsed_seconds = round(max(0.0, time.monotonic() - session.started_mono), 2)
            self._rewrite_timeline_md(session)

    async def _push_pil_frame(
        self,
        session: LiveStreamSession,
        recorder: FrameStreamRecorder,
        pil_img: Any,
    ) -> Dict[str, Any]:
        ev = await asyncio.to_thread(recorder.push_image, pil_img)
        session.frame_count = ev["seq"]
        session.keyframe_count = ev["kf_index"]
        session.width = ev["width"]
        session.height = ev["height"]
        if ev["keyframe"] and ev["kf_path"] and self._ocr_queue is not None:
            try:
                self._ocr_queue.put_nowait(ev)
            except asyncio.QueueFull:
                pass
        return ev

    async def _probe_android_scaled_size(self, dev: PhoneDeviceInfo, max_width: int) -> str:
        """Return an even `WxH` string capped at `max_width` so Xiaomi/HyperOS 1.5K/2K screens don't reject screenrecord."""
        rc, out, _ = await self.usb_bridge._run_adb(["shell", "wm", "size"], serial=dev.serial, timeout=2.5)
        if rc != 0:
            return ""
        text = out.decode("utf-8", errors="replace")
        import re as _re

        matches = _re.findall(r"(\d{3,4})x(\d{3,4})", text)
        if not matches:
            return ""
        w, h = int(matches[-1][0]), int(matches[-1][1])
        if w <= 0 or h <= 0:
            return ""
        if w > max_width:
            scale = max_width / float(w)
            w = max(240, int(round(w * scale)) & ~1)
            h = max(240, int(round(h * scale)) & ~1)
        else:
            w = max(240, w & ~1)
            h = max(240, h & ~1)
        return f"{w}x{h}"

    async def _run_android_stream(
        self,
        session: LiveStreamSession,
        dev: PhoneDeviceInfo,
        *,
        duration_seconds: float,
        ready_evt: asyncio.Event,
    ) -> None:
        recorder = FrameStreamRecorder(
            Path(session.session_dir),
            fps=session.fps,
            max_width=session.max_width,
            record_video=session.record_video,
        )
        stop_evt = self._stop_event or asyncio.Event()
        started = time.monotonic()
        min_period = 1.0 / max(1.0, session.fps)

        # Grab frame #1 immediately via `screencap -p` BEFORE signaling ready_evt:
        # 1) Fails fast with a real error if ADB is offline/unauthorized instead of returning fake 0-frame success;
        # 2) Guarantees instant preview frame even when the phone screen is static (screenrecord only emits on change).
        rc0, png0, err0 = await self.usb_bridge._run_adb(
            ["exec-out", "screencap", "-p"], serial=dev.serial, timeout=5.0
        )
        if rc0 == 0 and png0.startswith(b"\x89PNG"):
            try:
                from PIL import Image

                await self._push_pil_frame(session, recorder, Image.open(io.BytesIO(png0)))
                session.status = "streaming"
                ready_evt.set()
            except Exception as exc:
                session.status = "error"
                session.error = f"Android 首帧图像解析失败：{exc}"
                ready_evt.set()
        else:
            err_msg = err0.decode("utf-8", errors="replace").strip()[:180]
            session.status = "error"
            session.error = f"Android 屏幕采集失败：{err_msg or '请确认手机已开启「USB 调试」并点击「允许」'}"
            ready_evt.set()

        if session.status == "streaming" and not stop_evt.is_set():
            # Primary high-FPS path: `adb exec-out screenrecord --output-format=h264 --size WxH -` decoded via PyAV;
            # gracefully falls back to continuous `screencap -p` loop when device doesn't support stdout H.264.
            scaled_size = await self._probe_android_scaled_size(dev, session.max_width)
            used_h264 = await self._try_android_h264_pipe(
                session, dev, recorder, stop_evt, duration_seconds, started, scaled_size=scaled_size
            )
            if not used_h264:
                while not stop_evt.is_set():
                    if duration_seconds > 0 and (time.monotonic() - started) >= duration_seconds:
                        break
                    t0 = time.monotonic()
                    rc, png_bytes, err = await self.usb_bridge._run_adb(
                        ["exec-out", "screencap", "-p"], serial=dev.serial, timeout=6.0
                    )
                    if rc == 0 and png_bytes.startswith(b"\x89PNG"):
                        try:
                            from PIL import Image

                            await self._push_pil_frame(session, recorder, Image.open(io.BytesIO(png_bytes)))
                        except Exception:
                            pass
                    elif session.frame_count == 0:
                        session.status = "error"
                        session.error = f"Android 连续屏幕采集失败：{err.decode('utf-8', errors='replace').strip()[:160]}"
                        break
                    wait_left = min_period - (time.monotonic() - t0)
                    if wait_left > 0.01:
                        try:
                            await asyncio.wait_for(stop_evt.wait(), timeout=wait_left)
                        except asyncio.TimeoutError:
                            pass

        final_mp4 = await asyncio.to_thread(recorder.close)
        if final_mp4:
            session.video_path = str(final_mp4)
        if session.status != "error":
            session.status = "stopped"
            session.stopped_at = datetime.now(timezone.utc).isoformat()
            session.elapsed_seconds = round(max(0.0, time.monotonic() - session.started_mono), 2)
        self._rewrite_timeline_md(session)

    async def _try_android_h264_pipe(
        self,
        session: LiveStreamSession,
        dev: PhoneDeviceInfo,
        recorder: FrameStreamRecorder,
        stop_evt: asyncio.Event,
        duration_seconds: float,
        started: float,
        *,
        scaled_size: str = "",
    ) -> bool:
        try:
            import av
        except Exception:
            return False

        cmd = [
            self.usb_bridge.adb_path,
            "-s",
            dev.serial,
            "exec-out",
            "screenrecord",
            "--output-format=h264",
            "--bit-rate",
            "3000000",
        ]
        if scaled_size:
            cmd.extend(["--size", scaled_size])
        cmd.append("-")

        got_any_frame = False
        min_period = 1.0 / max(1.0, session.fps)
        last_push = 0.0

        # Android screenrecord has a 180s cap; auto-restart seamlessly if stream is still active.
        while not stop_evt.is_set():
            if duration_seconds > 0 and (time.monotonic() - started) >= duration_seconds:
                break
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except Exception:
                return got_any_frame
            self._proc = proc
            assert proc.stdout is not None
            codec = av.CodecContext.create("h264", "r")
            seg_got_frame = False
            seg_start = time.monotonic()

            try:
                while not stop_evt.is_set():
                    if duration_seconds > 0 and (time.monotonic() - started) >= duration_seconds:
                        break
                    try:
                        chunk = await asyncio.wait_for(proc.stdout.read(65536), timeout=3.5 if not seg_got_frame else 1.2)
                    except asyncio.TimeoutError:
                        if not seg_got_frame and (proc.returncode is not None or (time.monotonic() - seg_start) > 4.0):
                            break
                        continue
                    if not chunk:
                        break
                    for packet in codec.parse(chunk):
                        for vframe in codec.decode(packet):
                            now = time.monotonic()
                            if last_push and (now - last_push) < min_period:
                                continue
                            last_push = now
                            got_any_frame = True
                            seg_got_frame = True
                            await self._push_pil_frame(session, recorder, vframe.to_image())
            except Exception:
                pass
            finally:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                self._proc = None

            if not seg_got_frame:
                break
        return got_any_frame

    async def stop_stream(self) -> Optional[LiveStreamSession]:
        sess = self.active_session
        if self._stop_event is not None:
            self._stop_event.set()
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.send_signal(signal.SIGINT)
            except Exception:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
        if self._runner_task is not None and not self._runner_task.done():
            try:
                await asyncio.wait_for(self._runner_task, timeout=6.0)
            except asyncio.TimeoutError:
                if self._proc is not None:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
                self._runner_task.cancel()
        if self._ocr_queue is not None and self._ocr_task is not None and not self._ocr_task.done():
            try:
                await self._ocr_queue.put(None)
                await asyncio.wait_for(self._ocr_task, timeout=8.0)
            except Exception:
                self._ocr_task.cancel()
        if self._web_recorder is not None:
            final_mp4 = await asyncio.to_thread(self._web_recorder.close)
            if sess is not None:
                if final_mp4:
                    sess.video_path = str(final_mp4)
                if sess.status != "error":
                    sess.status = "stopped"
                    sess.stopped_at = datetime.now(timezone.utc).isoformat()
                    sess.elapsed_seconds = round(max(0.0, time.monotonic() - sess.started_mono), 2)
                self._rewrite_timeline_md(sess)
            self._web_recorder = None
        self._runner_task = None
        self._ocr_task = None
        self._ocr_queue = None
        return sess

    async def watch_video(
        self,
        *,
        duration_seconds: float = 10.0,
        fps: float = 10.0,
        max_width: int = 720,
        ocr_timeline: bool = True,
        serial: Optional[str] = None,
        out_dir: Optional[Path] = None,
    ) -> LiveStreamSession:
        """Continuously watch and record the USB Type-C phone screen as a real MP4 video + deduplicated timeline."""
        dur = max(2.0, min(120.0, float(duration_seconds)))
        sess = await self.start_stream(
            serial=serial,
            fps=fps,
            max_width=max_width,
            record_video=True,
            ocr_timeline=ocr_timeline,
            duration_seconds=dur,
            out_dir=out_dir,
        )
        if self._runner_task is not None:
            try:
                await asyncio.wait_for(self._runner_task, timeout=dur + 10.0)
            except asyncio.TimeoutError:
                await self.stop_stream()
        # Drain remaining OCR timeline items cleanly
        if self._ocr_queue is not None and self._ocr_task is not None and not self._ocr_task.done():
            try:
                await self._ocr_queue.put(None)
                await asyncio.wait_for(self._ocr_task, timeout=10.0)
            except Exception:
                self._ocr_task.cancel()
        self._runner_task = None
        self._ocr_task = None
        self._ocr_queue = None
        return sess

    def get_status(
        self,
        session_id: Optional[str] = None,
        *,
        include_preview_b64: bool = False,
        max_timeline: int = 25,
    ) -> Dict[str, Any]:
        sess = self._sessions.get(session_id) if session_id else self.active_session
        if sess is None:
            return {
                "active": False,
                "status": "idle",
                "session": None,
                "preview_data_uri": "",
            }
        payload = sess.to_dict(max_timeline=max_timeline)
        preview_uri = ""
        if include_preview_b64 and sess.latest_frame_path:
            lp = Path(sess.latest_frame_path)
            if lp.exists():
                try:
                    raw = lp.read_bytes()
                    if raw:
                        preview_uri = "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
                except Exception:
                    pass
        return {
            "active": sess.status in {"starting", "streaming"},
            "status": sess.status,
            "session": payload,
            "preview_data_uri": preview_uri,
        }

    async def iter_mjpeg(self, session_id: Optional[str] = None) -> AsyncIterator[bytes]:
        """Yield continuous multipart/x-mixed-replace MJPEG frames for live browser / video viewing."""
        last_mtime = 0
        while True:
            sess = self._sessions.get(session_id) if session_id else self.active_session
            if sess is None or sess.status in {"stopped", "error"}:
                break
            lp = Path(sess.latest_frame_path)
            if lp.exists():
                try:
                    st = lp.stat()
                    if st.st_mtime_ns != last_mtime and st.st_size > 0:
                        last_mtime = st.st_mtime_ns
                        jpg = lp.read_bytes()
                        header = (
                            b"--frame\r\n"
                            b"Content-Type: image/jpeg\r\n"
                            + f"Content-Length: {len(jpg)}\r\n\r\n".encode("ascii")
                        )
                        yield header + jpg + b"\r\n"
                except OSError:
                    pass
            await asyncio.sleep(max(0.03, 0.8 / max(1.0, sess.fps)))
