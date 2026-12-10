from __future__ import annotations

import json
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from ag_phone_bridge.phone.usb_bridge import USBPhoneBridge, USBPhoneError


def make_qr_svg(content: str) -> str:
    """Generate a crisp, responsive inline SVG QR code with viewBox and 4-module quiet zone."""
    import segno

    qr = segno.make(content, error="M")
    return qr.svg_inline(omitsize=True, border=4, dark="#111317", light="#ffffff")


def make_qr_png(content: str, scale: int = 12) -> bytes:
    """Generate a high-resolution white-bordered PNG QR code suitable for saving or clipboard paste."""
    import io
    import segno

    buf = io.BytesIO()
    qr = segno.make(content, error="M")
    qr.save(buf, kind="png", scale=scale, border=4, dark="#111317", light="#ffffff")
    return buf.getvalue()


def build_android_http_shortcuts_json(base_url: str, token: str) -> Dict[str, Any]:
    """Build a ready-to-import JSON package for Android open-source 'HTTP Shortcuts' (ch.rmy.android.http_shortcuts).

    Includes 3 shortcuts matching iPhone Shortcuts 1:1:
      1. 语音/文字指挥 Antigravity (Home widget / Quick tile)
      2. 发送文件到 Antigravity (Android System Share Sheet for WeChat/Files/Photos/Bilibili/Douyin)
      3. 查 Antigravity 进度 (Query latest sandbox summary)
    """
    clean_base = base_url.rstrip("/")
    cat_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "ag-phone-bridge-android-cat"))
    var_text_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "ag-phone-bridge-var-text"))
    var_note_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "ag-phone-bridge-var-note"))

    sc_voice_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "ag-phone-bridge-sc-voice"))
    sc_share_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "ag-phone-bridge-sc-share"))
    sc_status_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "ag-phone-bridge-sc-status"))

    return {
        "version": 72,
        "title": "Antigravity Phone Bridge",
        "categories": [
            {
                "id": cat_id,
                "name": "万物协同",
                "layoutType": "linear_list",
                "shortcuts": [
                    {
                        "id": sc_voice_id,
                        "name": "语音/文字指挥 Antigravity",
                        "description": "输入或使用安卓语音键盘口述指令，直发 Mac Antigravity 独立沙盘执行",
                        "iconName": "flat_color_microphone",
                        "method": "POST",
                        "url": f"{clean_base}/api/remote/shortcut",
                        "requestBodyType": "custom_text",
                        "contentType": "application/json",
                        "bodyContent": json.dumps(
                            {
                                "text": f"{{{{{var_text_id}}}}}",
                                "source": "android_http_shortcut",
                                "model": "flash",
                            },
                            ensure_ascii=False,
                        ),
                        "headers": [
                            {"id": "h1", "key": "X-VH-Token", "value": token},
                        ],
                        "responseHandling": {
                            "uiType": "dialog",
                            "successOutput": "response",
                            "failureOutput": "detailed",
                        },
                        "codeOnSuccess": (
                            "try { const j = JSON.parse(response.body); "
                            "if (j.spoken_ack) { speak(j.spoken_ack, 'zh-CN'); showToast(j.spoken_ack); } } catch (e) {}"
                        ),
                    },
                    {
                        "id": sc_share_id,
                        "name": "发送文件到 Antigravity",
                        "description": "在微信/文件/相册/B站/抖音点「分享」选此项，把文件直接传进电脑沙盘处理",
                        "iconName": "flat_color_upload",
                        "method": "POST",
                        "url": f"{clean_base}/api/remote/dispatch",
                        "requestBodyType": "form_data",
                        "headers": [
                            {"id": "h2", "key": "X-VH-Token", "value": token},
                        ],
                        "parameters": [
                            {"id": "p1", "key": "text", "value": f"{{{{{var_note_id}}}}}", "type": "string"},
                            {"id": "p2", "key": "source", "value": "android_share_shortcut", "type": "string"},
                            {"id": "p3", "key": "model", "value": "flash", "type": "string"},
                            {"id": "p4", "key": "file", "value": "", "type": "file", "fileUploadOptions": {"type": "file"}},
                        ],
                        "responseHandling": {
                            "uiType": "dialog",
                            "successOutput": "response",
                            "failureOutput": "detailed",
                        },
                        "codeOnSuccess": (
                            "try { const j = JSON.parse(response.body); "
                            "if (j.spoken_ack) { speak(j.spoken_ack, 'zh-CN'); showToast(j.spoken_ack); } } catch (e) {}"
                        ),
                    },
                    {
                        "id": sc_status_id,
                        "name": "查 Antigravity 进度",
                        "description": "获取电脑最新任务状态并用手机/蓝牙耳机朗读结果",
                        "iconName": "flat_color_check",
                        "method": "GET",
                        "url": f"{clean_base}/api/remote/shortcut/latest",
                        "headers": [
                            {"id": "h3", "key": "X-VH-Token", "value": token},
                        ],
                        "responseHandling": {
                            "uiType": "dialog",
                            "successOutput": "response",
                            "failureOutput": "detailed",
                        },
                        "codeOnSuccess": (
                            "try { const j = JSON.parse(response.body); "
                            "if (j.spoken_report) { speak(j.spoken_report, 'zh-CN'); showToast(j.spoken_report); } } catch (e) {}"
                        ),
                    },
                ],
            }
        ],
        "variables": [
            {
                "id": var_text_id,
                "key": "ag_instruction",
                "type": "text",
                "title": "对电脑 Antigravity 说什么？（可点键盘麦克风语音输入）",
                "flags": 1,
            },
            {
                "id": var_note_id,
                "key": "ag_file_note",
                "type": "text",
                "title": "想让电脑怎么处理这份文件？（可留空自动整理）",
                "value": "请整理并分析这份从安卓手机传来的文件",
                "flags": 0,
            },
        ],
    }


def build_android_termux_helper(base_url: str, token: str) -> str:
    """Build a zero-config Termux / Android shell helper script for power users."""
    clean_base = base_url.rstrip("/")
    return f"""#!/usr/bin/env bash
# Antigravity Phone Bridge — Android Termux Helper
# Usage:
#   bash ag-android-helper.sh say "帮我检查部署脚本"
#   bash ag-android-helper.sh send /sdcard/Download/report.pdf "整理成摘要"
#   bash ag-android-helper.sh status
set -euo pipefail

AG_URL="{clean_base}"
AG_TOKEN="{token}"
CMD="${{1:-status}}"
shift || true

case "$CMD" in
  say)
    TEXT="${{*:-}}"
    curl -sS -X POST "$AG_URL/api/remote/shortcut" \\
      -H "Content-Type: application/json" \\
      -H "X-VH-Token: $AG_TOKEN" \\
      -d "{{\\"text\\": \\"${{TEXT//\\"/\\\\\\"}}\\", \\"source\\": \\"android_termux\\", \\"model\\": \\"flash\\"}}"
    echo ""
    ;;
  send)
    FILE_PATH="${{1:?请传入本地文件路径}}"
    NOTE="${{2:-请分析并整理这份从安卓手机传来的文件}}"
    curl -sS -X POST "$AG_URL/api/remote/dispatch" \\
      -H "X-VH-Token: $AG_TOKEN" \\
      -F "text=$NOTE" \\
      -F "source=android_termux" \\
      -F "file=@$FILE_PATH"
    echo ""
    ;;
  status)
    curl -sS "$AG_URL/api/remote/shortcut/latest" -H "X-VH-Token: $AG_TOKEN"
    echo ""
    ;;
  *)
    echo "Usage: $0 {{say <text> | send <file> [note] | status}}"
    exit 1
    ;;
esac
"""


async def push_android_bundle_via_adb(
    bridge: USBPhoneBridge,
    base_url: str,
    token: str,
    serial: Optional[str] = None,
    open_browser: bool = True,
) -> Dict[str, Any]:
    """Push Android HTTP Shortcuts JSON & Termux helper over USB Type-C ADB and optionally open /android page."""
    dev = await bridge.resolve_device(serial)
    if dev.platform != "android":
        raise USBPhoneError(
            f"当前连接的设备是 {dev.model} ({dev.platform})，不是 Android 手机。"
            "iPhone 请直接扫描左侧二维码安装 Apple 快捷指令。"
        )

    remote_dir = "/sdcard/Download/Antigravity"
    sc_json = json.dumps(build_android_http_shortcuts_json(base_url, token), ensure_ascii=False, indent=2)
    termux_sh = build_android_termux_helper(base_url, token)

    if dev.connection == "usb_mtp":
        from ag_phone_bridge.phone.mtp_bridge import MTPProtocolError

        try:
            r1 = await bridge.mtp.push_file(
                serial=dev.serial,
                remote_dir="Download/Antigravity",
                filename="antigravity-android-shortcuts.json",
                content=sc_json.encode("utf-8"),
            )
            r2 = await bridge.mtp.push_file(
                serial=dev.serial,
                remote_dir="Download/Antigravity",
                filename="ag-android-helper.sh",
                content=termux_sh.encode("utf-8"),
            )
        except MTPProtocolError as exc:
            raise USBPhoneError(f"经 USB MTP 推送安卓快捷包失败：{exc}") from exc
        return {
            "ok": True,
            "device": dev.to_dict(),
            "remote_dir": "/Download/Antigravity",
            "pushed_files": [r1["remote_path"], r2["remote_path"]],
            "opened_url": "",
        }

    await bridge._run_adb(["shell", "mkdir", "-p", remote_dir], serial=dev.serial, timeout=6.0)

    with tempfile.TemporaryDirectory() as td:
        p_json = Path(td) / "antigravity-android-shortcuts.json"
        p_sh = Path(td) / "ag-android-helper.sh"
        p_json.write_text(sc_json, encoding="utf-8")
        p_sh.write_text(termux_sh, encoding="utf-8")

        rc1, _, err1 = await bridge._run_adb(
            ["push", str(p_json), f"{remote_dir}/antigravity-android-shortcuts.json"], serial=dev.serial, timeout=15.0
        )
        rc2, _, err2 = await bridge._run_adb(
            ["push", str(p_sh), f"{remote_dir}/ag-android-helper.sh"], serial=dev.serial, timeout=15.0
        )
        if rc1 != 0 or rc2 != 0:
            raise USBPhoneError(
                f"推送安卓快捷包失败：{err1.decode('utf-8', errors='replace')} {err2.decode('utf-8', errors='replace')}".strip()
            )

    opened_url = ""
    if open_browser:
        import urllib.parse

        opened_url = f"{base_url.rstrip('/')}/android?token={urllib.parse.quote(token, safe='')}"
        await bridge._run_adb(
            ["shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", opened_url],
            serial=dev.serial,
            timeout=6.0,
        )

    return {
        "ok": True,
        "device": dev.to_dict(),
        "remote_dir": remote_dir,
        "pushed_files": [
            f"{remote_dir}/antigravity-android-shortcuts.json",
            f"{remote_dir}/ag-android-helper.sh",
        ],
        "opened_url": opened_url,
    }
