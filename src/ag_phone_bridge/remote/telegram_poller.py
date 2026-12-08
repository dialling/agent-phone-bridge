from __future__ import annotations

import asyncio
import os
from typing import Optional

import httpx

from ag_phone_bridge.remote.antigravity_bridge import RemoteAntigravityBridge
from ag_phone_bridge.remote.server import decode_audio_to_16k_pcm16, synthesize_chinese_wav
from ag_phone_bridge.remote.asr_optional import OptionalLocalASR


class TelegramRemotePoller:
    """Zero-port-forwarding 5G remote bridge: polls a private Telegram Bot and forwards voice/text/files to Antigravity."""

    def __init__(
        self,
        bridge: RemoteAntigravityBridge,
        bot_token: Optional[str] = None,
        allowed_chat_id: Optional[str] = None,
        asr: Optional[OptionalLocalASR] = None,
    ) -> None:
        self.bridge = bridge
        self.bot_token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
        self.allowed_chat_id = (allowed_chat_id or os.getenv("TELEGRAM_ALLOWED_CHAT_ID") or "").strip()
        self.asr = asr or OptionalLocalASR()
        self._offset = 0

    @property
    def api_base(self) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}"

    async def _download_file(self, client: httpx.AsyncClient, file_id: str) -> tuple[str, bytes]:
        info = (await client.get(f"{self.api_base}/getFile", params={"file_id": file_id})).json()
        fpath = info["result"]["file_path"]
        raw = (await client.get(f"https://api.telegram.org/file/bot{self.bot_token}/{fpath}")).content
        return fpath.split("/")[-1], raw

    async def run_forever(self) -> None:
        if not self.bot_token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is required for TelegramRemotePoller")
        async with httpx.AsyncClient(timeout=45.0) as client:
            while True:
                try:
                    resp = await client.get(
                        f"{self.api_base}/getUpdates",
                        params={"offset": self._offset, "timeout": 25},
                    )
                    data = resp.json()
                    for upd in data.get("result") or []:
                        self._offset = max(self._offset, int(upd["update_id"]) + 1)
                        msg = upd.get("message") or {}
                        chat_id = str((msg.get("chat") or {}).get("id") or "")
                        if not chat_id:
                            continue
                        if self.allowed_chat_id and chat_id != self.allowed_chat_id:
                            continue
                        asyncio.create_task(self._handle_message(client, chat_id, msg))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await asyncio.sleep(3.0)

    async def _handle_message(self, client: httpx.AsyncClient, chat_id: str, msg: dict) -> None:
        text = str(msg.get("text") or msg.get("caption") or "").strip()
        uploaded = []
        if msg.get("voice") or msg.get("audio"):
            fid = (msg.get("voice") or msg.get("audio"))["file_id"]
            fname, raw = await self._download_file(client, fid)
            pcm = await asyncio.to_thread(decode_audio_to_16k_pcm16, raw, fname)
            if pcm:
                spoken = (await self.asr.transcribe_pcm16(pcm, sample_rate=16000)).strip()
                text = "\n".join(x for x in [text, spoken] if x).strip()
        if msg.get("document"):
            doc = msg["document"]
            fname, raw = await self._download_file(client, doc["file_id"])
            uploaded.append((doc.get("file_name") or fname, raw))
        elif msg.get("photo"):
            fid = msg["photo"][-1]["file_id"]
            fname, raw = await self._download_file(client, fid)
            uploaded.append((fname, raw))

        if not text and not uploaded:
            return
        job = await self.bridge.dispatch_task(
            instruction=text,
            source="telegram",
            uploaded_files=uploaded,
        )
        ack = (
            f"已直送 Mac Antigravity 执行！\n"
            f"- 识别内容：{text[:200]}\n"
            f"- 左侧任务目录：`{job.task_rel_path}`\n"
            f"- 对话 ID：`{job.conversation_id}`"
            if not job.error
            else f"派发失败：{job.error}"
        )
        await client.post(f"{self.api_base}/sendMessage", json={"chat_id": chat_id, "text": ack})

        # Poll until Antigravity finishes and push spoken Chinese summary + audio back
        if job.conversation_id:
            for _ in range(90):
                await asyncio.sleep(4.0)
                cur = await self.bridge.refresh_job(job.job_id)
                if cur.antigravity_run_state == "RUN_STATE_IDLE":
                    done_txt = f"Antigravity 已完成任务 `{cur.task_rel_path}`：\n{cur.summary}"
                    await client.post(f"{self.api_base}/sendMessage", json={"chat_id": chat_id, "text": done_txt})
                    wav = await asyncio.to_thread(synthesize_chinese_wav, cur.summary or "任务已完成。")
                    if wav:
                        await client.post(
                            f"{self.api_base}/sendAudio",
                            data={"chat_id": chat_id, "title": cur.task_rel_path},
                            files={"audio": ("reply.wav", wav, "audio/wav")},
                        )
                    break
