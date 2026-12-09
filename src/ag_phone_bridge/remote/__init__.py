from __future__ import annotations

import importlib
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AntigravityClient": (".antigravity_bridge", "AntigravityClient"),
    "RemoteAntigravityBridge": (".antigravity_bridge", "RemoteAntigravityBridge"),
    "RemoteJobRecord": (".antigravity_bridge", "RemoteJobRecord"),
    "CrossAgentCoordinator": (".collaboration", "CrossAgentCoordinator"),
    "HandoffRecord": (".collaboration", "HandoffRecord"),
    "extract_verbatim_antigravity_turns": (".collaboration", "extract_verbatim_antigravity_turns"),
    "AgentHarness": (".harnesses", "AgentHarness"),
    "ACPHarnessAdapter": (".harnesses", "ACPHarnessAdapter"),
    "HarnessRegistry": (".harnesses", "HarnessRegistry"),
    "HarnessRunRequest": (".harnesses", "HarnessRunRequest"),
    "HarnessRunResult": (".harnesses", "HarnessRunResult"),
    "normalize_harness_id": (".harnesses", "normalize_harness_id"),
    "GitWorktreeManager": (".git_workflow", "GitWorktreeManager"),
    "GitWorkflowError": (".git_workflow", "GitWorkflowError"),
    "RemoteApprovalManager": (".approvals", "RemoteApprovalManager"),
    "OptionalLocalASR": (".asr_optional", "OptionalLocalASR"),
    "create_remote_app": (".server", "create_remote_app"),
    "decode_audio_to_16k_pcm16": (".server", "decode_audio_to_16k_pcm16"),
    "get_lan_ip": (".net", "get_lan_ip"),
    "get_machine_name": (".net", "get_machine_name"),
    "KeepAwakeManager": (".power", "KeepAwakeManager"),
    "build_android_http_shortcuts_json": (".android_builder", "build_android_http_shortcuts_json"),
    "build_android_termux_helper": (".android_builder", "build_android_termux_helper"),
    "make_qr_svg": (".android_builder", "make_qr_svg"),
    "push_android_bundle_via_adb": (".android_builder", "push_android_bundle_via_adb"),
    "BuiltShortcut": (".shortcuts_builder", "BuiltShortcut"),
    "build_and_sign_shortcut": (".shortcuts_builder", "build_and_sign_shortcut"),
    "build_open_console_plist": (".shortcuts_builder", "build_open_console_plist"),
    "build_check_status_plist": (".shortcuts_builder", "build_check_status_plist"),
    "build_share_file_plist": (".shortcuts_builder", "build_share_file_plist"),
    "build_voice_command_plist": (".shortcuts_builder", "build_voice_command_plist"),
    "generate_all_iphone_shortcuts": (".shortcuts_builder", "generate_all_iphone_shortcuts"),
}

__all__ = sorted(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    mod = importlib.import_module(mod_name, __name__)
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val
