from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import tempfile
import threading
import urllib.parse
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

OBJ_PLACEHOLDER = "\ufffc"
_SIGN_LOCK = threading.Lock()


@dataclass
class BuiltShortcut:
    key: str
    filename: str
    title: str
    description: str
    signed: bool
    path: Path
    size_bytes: int


def _token_string_single(attachment: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "Value": {
            "attachmentsByRange": {"{0, 1}": attachment},
            "string": OBJ_PLACEHOLDER,
        },
        "WFSerializationType": "WFTextTokenString",
    }


def _action_output_ref(action_uuid: str, output_name: str) -> Dict[str, Any]:
    return {
        "OutputName": output_name,
        "OutputUUID": action_uuid,
        "Type": "ActionOutput",
    }


def _extension_input_ref() -> Dict[str, Any]:
    return {
        "Type": "ExtensionInput",
    }


def _token_attachment(ref: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "Value": ref,
        "WFSerializationType": "WFTextTokenAttachment",
    }


def _dict_field_value(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "Value": {"WFDictionaryFieldValueItems": items},
        "WFSerializationType": "WFDictionaryFieldValue",
    }


def _kv_text(key: str, val: Any) -> Dict[str, Any]:
    if isinstance(val, str):
        val_obj: Dict[str, Any] = {
            "Value": {"string": val},
            "WFSerializationType": "WFTextTokenString",
        }
    else:
        val_obj = val
    return {
        "WFItemType": 0,  # Text
        "WFKey": {"Value": {"string": key}, "WFSerializationType": "WFTextTokenString"},
        "WFValue": val_obj,
    }


def _kv_file(key: str, attachment_ref: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "WFItemType": 5,  # File
        "WFKey": {"Value": {"string": key}, "WFSerializationType": "WFTextTokenString"},
        "WFValue": _token_attachment(attachment_ref),
    }


def _base_workflow(
    actions: List[Dict[str, Any]],
    glyph: int = 59746,
    color: int = 4282601983,
    workflow_types: List[str] | None = None,
    input_classes: List[str] | None = None,
) -> Dict[str, Any]:
    wf: Dict[str, Any] = {
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowClientVersion": "2605.0.5",
        "WFWorkflowIcon": {
            "WFWorkflowIconStartColor": color,
            "WFWorkflowIconGlyphNumber": glyph,
        },
        "WFWorkflowImportQuestions": [],
        "WFWorkflowTypes": workflow_types or ["NCWidget", "WatchKit"],
        "WFWorkflowInputContentItemClasses": input_classes
        or [
            "WFStringContentItem",
            "WFGenericFileContentItem",
            "WFImageContentItem",
            "WFPDFContentItem",
            "WFURLContentItem",
        ],
        "WFWorkflowActions": actions,
    }
    return wf


def build_open_console_plist(base_url: str, token: str) -> Dict[str, Any]:
    """Shortcut 0: 1-tap open 万物协同 web console directly from iOS 18+ Control Center (下拉屏) / Action Button / Lock Screen."""
    q_tok = urllib.parse.quote(token, safe="")
    url = base_url.rstrip("/") + f"/mobile?token={q_tok}"
    u_url = str(uuid.uuid4()).upper()
    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.url",
            "WFWorkflowActionParameters": {
                "UUID": u_url,
                "WFURLActionURL": url,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
            "WFWorkflowActionParameters": {
                "WFInput": _token_attachment(_action_output_ref(u_url, "URL")),
            },
        },
    ]
    return _base_workflow(actions, glyph=59762, color=463140863)


def build_voice_command_plist(base_url: str, token: str) -> Dict[str, Any]:
    """Shortcut 1: Dictate Chinese via iPhone/AirPods -> POST /api/remote/shortcut -> Speak confirmation."""
    url = base_url.rstrip("/") + "/api/remote/shortcut"
    u_dictate = str(uuid.uuid4()).upper()
    u_http = str(uuid.uuid4()).upper()
    u_val = str(uuid.uuid4()).upper()

    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.dictatetext",
            "WFWorkflowActionParameters": {
                "UUID": u_dictate,
                "WFSpeechLanguage": "zh-CN",
                "WFDictateTextStopListening": "After Short Pause",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "UUID": u_http,
                "WFURL": url,
                "WFHTTPMethod": "POST",
                "WFHTTPBodyType": "JSON",
                "ShowHeaders": True,
                "WFHTTPHeaders": _dict_field_value([_kv_text("X-VH-Token", token)]),
                "WFJSONValues": _dict_field_value(
                    [
                        _kv_text("text", _token_string_single(_action_output_ref(u_dictate, "听写文本"))),
                        _kv_text("source", "iphone_shortcut_voice"),
                        _kv_text("model", "default"),
                        _kv_text("background", "1"),
                    ]
                ),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "UUID": u_val,
                "WFDictionaryKey": "spoken_ack",
                "WFInput": _token_attachment(_action_output_ref(u_http, "URL 的内容")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
            "WFWorkflowActionParameters": {
                "WFText": _token_string_single(_action_output_ref(u_val, "词典值")),
                "WFSpeakTextLanguage": "zh-CN",
                "WFSpeakTextWait": True,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.notification",
            "WFWorkflowActionParameters": {
                "WFNotificationActionTitle": "Antigravity 已接收指令",
                "WFNotificationActionBody": _token_string_single(_action_output_ref(u_val, "词典值")),
            },
        },
    ]
    return _base_workflow(actions, glyph=59829, color=463140863)


def build_share_file_plist(base_url: str, token: str) -> Dict[str, Any]:
    """Shortcut 2: iOS Share Sheet (WeChat/Files/Photos/Safari) -> Base64 encode + filename -> POST /api/remote/shortcut."""
    url = base_url.rstrip("/") + "/api/remote/shortcut"
    u_name = str(uuid.uuid4()).upper()
    u_ext = str(uuid.uuid4()).upper()
    u_b64 = str(uuid.uuid4()).upper()
    u_ask = str(uuid.uuid4()).upper()
    u_http = str(uuid.uuid4()).upper()
    u_val = str(uuid.uuid4()).upper()

    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.properties.files",
            "WFWorkflowActionParameters": {
                "UUID": u_name,
                "WFContentItemPropertyName": "Name",
                "WFInput": _token_attachment(_extension_input_ref()),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.properties.files",
            "WFWorkflowActionParameters": {
                "UUID": u_ext,
                "WFContentItemPropertyName": "File Extension",
                "WFInput": _token_attachment(_extension_input_ref()),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.base64encode",
            "WFWorkflowActionParameters": {
                "UUID": u_b64,
                "WFEncodeMode": "Encode",
                "WFBase64LineBreakMode": "None",
                "WFInput": _token_attachment(_extension_input_ref()),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.ask",
            "WFWorkflowActionParameters": {
                "UUID": u_ask,
                "WFAskActionPrompt": "想让电脑 Antigravity 怎么处理这个文件？（可直接点完成自动整理）",
                "WFAskActionDefaultAnswer": "请整理并分析这份从 iPhone 传来的文件",
                "WFInputType": "Text",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "UUID": u_http,
                "WFURL": url,
                "WFHTTPMethod": "POST",
                "WFHTTPBodyType": "JSON",
                "ShowHeaders": True,
                "WFHTTPHeaders": _dict_field_value([_kv_text("X-VH-Token", token)]),
                "WFJSONValues": _dict_field_value(
                    [
                        _kv_text("text", _token_string_single(_action_output_ref(u_ask, "提供的输入"))),
                        _kv_text("file_name", _token_string_single(_action_output_ref(u_name, "名称"))),
                        _kv_text("file_ext", _token_string_single(_action_output_ref(u_ext, "文件扩展名"))),
                        _kv_text("file_base64", _token_string_single(_action_output_ref(u_b64, "Base64 编码"))),
                        _kv_text("source", "iphone_shortcut_share"),
                        _kv_text("model", "default"),
                        _kv_text("background", "1"),
                    ]
                ),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "UUID": u_val,
                "WFDictionaryKey": "spoken_ack",
                "WFInput": _token_attachment(_action_output_ref(u_http, "URL 的内容")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
            "WFWorkflowActionParameters": {
                "WFText": _token_string_single(_action_output_ref(u_val, "词典值")),
                "WFSpeakTextLanguage": "zh-CN",
                "WFSpeakTextWait": True,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.notification",
            "WFWorkflowActionParameters": {
                "WFNotificationActionTitle": "文件已发送至 Antigravity",
                "WFNotificationActionBody": _token_string_single(_action_output_ref(u_val, "词典值")),
            },
        },
    ]
    return _base_workflow(
        actions,
        glyph=59722,
        color=4292093695,
        workflow_types=["ActionExtension", "NCWidget"],
        input_classes=[
            "WFGenericFileContentItem",
            "WFImageContentItem",
            "WFAVAssetContentItem",
            "WFPDFContentItem",
            "WFStringContentItem",
            "WFURLContentItem",
        ],
    )


def build_screenshot_command_plist(base_url: str, token: str) -> Dict[str, Any]:
    """Shortcut 4: Instant Screenshot (Back Tap / Action Button / Siri) -> JPEG compress -> Base64 -> Antigravity + Vision OCR."""
    url = base_url.rstrip("/") + "/api/remote/shortcut"
    u_shot = str(uuid.uuid4()).upper()
    u_jpg = str(uuid.uuid4()).upper()
    u_b64 = str(uuid.uuid4()).upper()
    u_ask = str(uuid.uuid4()).upper()
    u_http = str(uuid.uuid4()).upper()
    u_val = str(uuid.uuid4()).upper()

    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.takescreenshot",
            "WFWorkflowActionParameters": {
                "UUID": u_shot,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.image.convert",
            "WFWorkflowActionParameters": {
                "UUID": u_jpg,
                "WFImageFormat": "JPEG",
                "WFImageCompressionQuality": 0.78,
                "WFImagePreserveMetadata": False,
                "WFInput": _token_attachment(_action_output_ref(u_shot, "截屏")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.base64encode",
            "WFWorkflowActionParameters": {
                "UUID": u_b64,
                "WFEncodeMode": "Encode",
                "WFBase64LineBreakMode": "None",
                "WFInput": _token_attachment(_action_output_ref(u_jpg, "转换后的图像")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.ask",
            "WFWorkflowActionParameters": {
                "UUID": u_ask,
                "WFAskActionPrompt": "想让电脑 Antigravity 对当前屏幕做什么？（可直接点完成自动解读）",
                "WFAskActionDefaultAnswer": "请读取我当前手机屏幕上的内容并帮我整理分析",
                "WFInputType": "Text",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "UUID": u_http,
                "WFURL": url,
                "WFHTTPMethod": "POST",
                "WFHTTPBodyType": "JSON",
                "ShowHeaders": True,
                "WFHTTPHeaders": _dict_field_value([_kv_text("X-VH-Token", token)]),
                "WFJSONValues": _dict_field_value(
                    [
                        _kv_text("text", _token_string_single(_action_output_ref(u_ask, "提供的输入"))),
                        _kv_text("file_name", "iphone_screen"),
                        _kv_text("file_ext", "jpg"),
                        _kv_text("file_base64", _token_string_single(_action_output_ref(u_b64, "Base64 编码"))),
                        _kv_text("source", "iphone_shortcut_screen"),
                        _kv_text("model", "default"),
                        _kv_text("background", "1"),
                    ]
                ),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "UUID": u_val,
                "WFDictionaryKey": "spoken_ack",
                "WFInput": _token_attachment(_action_output_ref(u_http, "URL 的内容")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
            "WFWorkflowActionParameters": {
                "WFText": _token_string_single(_action_output_ref(u_val, "词典值")),
                "WFSpeakTextLanguage": "zh-CN",
                "WFSpeakTextWait": True,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.notification",
            "WFWorkflowActionParameters": {
                "WFNotificationActionTitle": "当前屏幕已发给 Antigravity",
                "WFNotificationActionBody": _token_string_single(_action_output_ref(u_val, "词典值")),
            },
        },
    ]
    return _base_workflow(actions, glyph=59714, color=2071128575)


def build_check_status_plist(base_url: str, token: str) -> Dict[str, Any]:
    """Shortcut 3: Query latest Antigravity task result & read summary aloud in Bluetooth earbuds."""
    url = base_url.rstrip("/") + "/api/remote/shortcut/latest"
    u_http = str(uuid.uuid4()).upper()
    u_val = str(uuid.uuid4()).upper()

    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "UUID": u_http,
                "WFURL": url,
                "WFHTTPMethod": "GET",
                "ShowHeaders": True,
                "WFHTTPHeaders": _dict_field_value([_kv_text("X-VH-Token", token)]),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "UUID": u_val,
                "WFDictionaryKey": "spoken_report",
                "WFInput": _token_attachment(_action_output_ref(u_http, "URL 的内容")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
            "WFWorkflowActionParameters": {
                "WFText": _token_string_single(_action_output_ref(u_val, "词典值")),
                "WFSpeakTextLanguage": "zh-CN",
                "WFSpeakTextWait": True,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.notification",
            "WFWorkflowActionParameters": {
                "WFNotificationActionTitle": "Antigravity 任务汇报",
                "WFNotificationActionBody": _token_string_single(_action_output_ref(u_val, "词典值")),
            },
        },
    ]
    return _base_workflow(actions, glyph=59761, color=1440408063)


def is_apple_signed_shortcut(path: Path) -> bool:
    """Return True iff `path` is a valid Apple-signed `.shortcut` (AEA1 container, not unsigned bplist00)."""
    try:
        if not path.exists() or path.stat().st_size < 1024:
            return False
        head = path.read_bytes()[:8]
        return head.startswith(b"AEA1") or (not head.startswith(b"bplist00") and head[:4] != b"<?xm")
    except OSError:
        return False


def build_and_sign_shortcut(plist_data: Dict[str, Any], out_path: Path, sign: bool = True, retries: int = 3) -> bool:
    """Write binary plist and sign via macOS `/usr/bin/shortcuts sign --mode anyone` (serialized for siriactionsd)."""
    import time as _time

    out_path.parent.mkdir(parents=True, exist_ok=True)
    shortcuts_bin = shutil.which("shortcuts")
    if sign and shortcuts_bin:
        with _SIGN_LOCK:
            with tempfile.TemporaryDirectory(dir=out_path.parent) as td:
                unsigned_path = Path(td) / "unsigned.shortcut"
                signed_tmp = Path(td) / "signed.shortcut"
                with unsigned_path.open("wb") as f:
                    plistlib.dump(plist_data, f, fmt=plistlib.FMT_BINARY)
                for attempt in range(max(1, retries)):
                    if signed_tmp.exists():
                        signed_tmp.unlink()
                    try:
                        proc = subprocess.run(
                            [shortcuts_bin, "sign", "--mode", "anyone", "--input", str(unsigned_path), "--output", str(signed_tmp)],
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            timeout=25,
                        )
                    except subprocess.TimeoutExpired:
                        proc = None
                    if proc is not None and proc.returncode == 0 and is_apple_signed_shortcut(signed_tmp):
                        os.replace(signed_tmp, out_path)
                        return True
                    if attempt + 1 < retries:
                        _time.sleep(1.0)
        # Never poison cache with an unsigned plist when macOS signing was requested
        return False
    # Unsigned plist (explicitly requested sign=False or non-macOS host)
    with out_path.open("wb") as f:
        plistlib.dump(plist_data, f, fmt=plistlib.FMT_BINARY)
    return False


def _shortcut_specs(base_url: str, token: str) -> List[tuple[str, str, str, str, Dict[str, Any]]]:
    return [
        (
            "open",
            "打开万物协同.shortcut",
            "打开万物协同",
            "放到 iPhone 下拉屏（控制中心）、锁屏或操作按钮上：在任意界面下拉点一下圆形按钮，秒开「万物协同」控制台，直接发指令、传图或查看进行中对话。",
            build_open_console_plist(base_url, token),
        ),
        (
            "screen",
            "截屏发给Antigravity.shortcut",
            "截屏发给 Antigravity",
            "看微信聊天、小说、B站或游戏时，轻点手机背面两下或按操作按钮，立刻截屏并自动做中文 OCR 发给电脑 Antigravity 处理。",
            build_screenshot_command_plist(base_url, token),
        ),
        (
            "voice",
            "语音指挥Antigravity.shortcut",
            "语音指挥 Antigravity",
            "戴着蓝牙耳机喊 Siri、按操作按钮或点桌面图标说话，直接派发给电脑上的 Antigravity 在独立沙盘执行，并语音回复。",
            build_voice_command_plist(base_url, token),
        ),
        (
            "share",
            "发送文件到Antigravity.shortcut",
            "发送文件到 Antigravity",
            "自动出现在 iPhone 共享菜单：在微信/文件/相册/B站/抖音里点「分享」即可把文件传进电脑任务目录并启动处理。",
            build_share_file_plist(base_url, token),
        ),
        (
            "status",
            "查Antigravity进度.shortcut",
            "查 Antigravity 进度",
            "随时查询最近一次手机任务的执行状态与总结，并直接通过蓝牙耳机朗读结果。",
            build_check_status_plist(base_url, token),
        ),
    ]


def generate_single_iphone_shortcut(
    key: str,
    base_url: str,
    token: str,
    out_dir: Path,
    sign: bool = True,
    skip_valid_signed: bool = True,
) -> BuiltShortcut:
    """Generate and Apple-sign a single iPhone Shortcut (`open` | `screen` | `voice` | `share` | `status`)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for k, fname, title, desc, plist_data in _shortcut_specs(base_url, token):
        if k == key:
            out_path = (out_dir / fname).resolve()
            if skip_valid_signed and sign and is_apple_signed_shortcut(out_path):
                is_signed = True
            else:
                is_signed = build_and_sign_shortcut(plist_data, out_path, sign=sign)
            return BuiltShortcut(
                key=k,
                filename=fname,
                title=title,
                description=desc,
                signed=is_signed,
                path=out_path,
                size_bytes=out_path.stat().st_size,
            )
    raise ValueError(f"Unknown shortcut key: {key}")


def generate_all_iphone_shortcuts(
    base_url: str,
    token: str,
    out_dir: Path,
    sign: bool = True,
    skip_valid_signed: bool = False,
) -> List[BuiltShortcut]:
    """Generate and Apple-sign all 5 iPhone Shortcuts (serialized so macOS siriactionsd never throttles)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = _shortcut_specs(base_url, token)
    built: List[BuiltShortcut] = []
    for key, fname, title, desc, plist_data in specs:
        out_path = (out_dir / fname).resolve()
        if skip_valid_signed and sign and is_apple_signed_shortcut(out_path):
            is_signed = True
        else:
            is_signed = build_and_sign_shortcut(plist_data, out_path, sign=sign)
        built.append(
            BuiltShortcut(
                key=key,
                filename=fname,
                title=title,
                description=desc,
                signed=is_signed,
                path=out_path,
                size_bytes=out_path.stat().st_size if out_path.exists() else 0,
            )
        )
    return built
