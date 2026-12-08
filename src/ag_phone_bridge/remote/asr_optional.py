from __future__ import annotations

import asyncio
import re
from typing import Optional

_HALLUCINATION_PAT = re.compile(
    r"^(字幕|请不吝点赞|谢谢观看|感谢观看|订阅|转发|打赏|明镜|优优独播剧场|Amara\.org)",
    re.I,
)


class OptionalLocalASR:
    """Optional offline Chinese/English ASR via faster-whisper (used for Mobile Web / Telegram audio notes)."""

    name = "faster_whisper"

    def __init__(self, model_size: str = "small", device: str = "auto", language: str = "zh") -> None:
        self.model_size = model_size
        self.device = device
        self.language = language
        self._model = None
        self._lock = asyncio.Lock()

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError(
                "未安装可选依赖 faster-whisper（运行 `pip install 'antigravity-phone-bridge[asr]'` 开启音频转写；"
                "iPhone 快捷指令自带系统听写，无需此依赖）。"
            ) from exc

        candidates = [("mps", "float16"), ("cpu", "int8")] if self.device in {"auto", "mps"} else [(self.device, "int8")]
        for dev, ctype in candidates:
            try:
                self._model = WhisperModel(self.model_size, device=dev, compute_type=ctype, local_files_only=True)
                return self._model
            except Exception:
                continue
        self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
        return self._model

    def _transcribe_sync(self, pcm16: bytes, sample_rate: int) -> str:
        import numpy as np

        if not pcm16:
            return ""
        model = self._ensure_model()
        audio = np.frombuffer(pcm16[: (len(pcm16) // 2) * 2], dtype=np.int16).astype(np.float32) / 32768.0
        if sample_rate != 16000 and len(audio) > 0:
            out_len = max(1, int(round(len(audio) * 16000 / float(sample_rate))))
            x_old = np.linspace(0.0, 1.0, len(audio), endpoint=False)
            x_new = np.linspace(0.0, 1.0, out_len, endpoint=False)
            audio = np.interp(x_new, x_old, audio).astype(np.float32)
        segs, _ = model.transcribe(
            audio,
            language=self.language,
            beam_size=1,
            vad_filter=False,
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            initial_prompt="以下是普通话对话，使用简体中文输出。",
        )
        text = "".join(s.text for s in segs).strip()
        return "" if (not text or _HALLUCINATION_PAT.search(text)) else text

    async def transcribe_pcm16(self, pcm16: bytes, sample_rate: int = 16000) -> str:
        async with self._lock:
            return await asyncio.to_thread(self._transcribe_sync, pcm16, sample_rate)
