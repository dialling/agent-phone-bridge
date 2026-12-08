from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import List, Optional

import pytest

from ag_phone_bridge.phone import USBPhoneBridge, USBPhoneError
from ag_phone_bridge.sandbox import TaskFolderError, TaskFolderManager


def test_sandbox_folder_lifecycle_and_path_jail(tmp_path: Path) -> None:
    mgr = TaskFolderManager(tmp_path, tasks_dir_name="")
    info = mgr.open_task_folder(task_name="整理周报", requirement="整理手机传来的资料")
    folder = Path(info.folder_path)
    assert folder.exists()
    assert (folder / "inbound").is_dir()
    assert (folder / "output").is_dir()
    assert (folder / "TASK.md").exists()

    mgr.record_imported_file(folder, {"remote_path": "/sdcard/Download/a.pdf", "sha256": "abc"})
    assert len(mgr.list_task_folders()) == 1

    with pytest.raises(TaskFolderError):
        mgr.finalize_task_folder(tmp_path, action="discard")

    (folder / "output" / "report.md").write_text("# Report\n", encoding="utf-8")
    res = mgr.finalize_task_folder(folder, action="commit", final_name="weekly-report", summary="Done")
    assert res["ok"] is True
    final_dir = Path(res["receipt"]["final_path"])
    assert final_dir.name == "weekly-report"
    assert (final_dir / "RECEIPT.json").exists()

    info2 = mgr.open_task_folder(task_name="temp", requirement="drop")
    assert mgr.finalize_task_folder(Path(info2.folder_path), action="discard")["ok"] is True
    assert not Path(info2.folder_path).exists()


class _MockAndroidBridge(USBPhoneBridge):
    def __init__(self, connected: bool = True) -> None:
        super().__init__(adb_path="adb")
        self.connected = connected
        self.adb_calls: List[List[str]] = []

    async def _detect_ios(self):
        return []

    async def _run_adb(self, args: List[str], serial: Optional[str] = None, timeout: float = 15.0):
        self.adb_calls.append(list(args))
        if not self.connected:
            return 0, b"List of devices attached\n\n", b""
        if args[:2] == ["devices", "-l"]:
            return 0, b"List of devices attached\nPIXEL9USB device usb:1-1 model:Pixel_9\n", b""
        if args == ["shell", "getprop", "ro.build.version.release"]:
            return 0, b"15\n", b""
        if args == ["shell", "pm", "list", "packages", "-3"]:
            return 0, b"package:tv.danmaku.bili\npackage:com.miHoYo.Yuanshen\n", b""
        if args[0] == "shell" and "find" in args[1]:
            cmd = args[1]
            if "tv.danmaku.bili" in cmd:
                return (
                    0,
                    b"1765170100|300|/sdcard/Android/data/tv.danmaku.bili/download/1/c_1/entry.json\n"
                    b"1765170099|4096|/sdcard/Android/data/tv.danmaku.bili/download/1/c_1/80/video.m4s\n",
                    b"",
                )
            if "/sdcard/Books" in cmd:
                return 0, "1765170200|10240|/sdcard/Books/三体.epub\n1765170190|512|/sdcard/Download/x.apk\n".encode("utf-8"), b""
            return 0, b"1765170300|2048|/sdcard/Download/WeiXin/budget.xlsx\n", b""
        if args[:2] == ["shell", "cat"] and "entry.json" in args[2]:
            return 0, json.dumps({"title": "架构精讲", "bvid": "BV1xx411c7mD"}, ensure_ascii=False).encode("utf-8"), b""
        if args[0] == "pull":
            Path(args[2]).write_bytes(b"PAYLOAD")
            return 0, b"1 file pulled.\n", b""
        return 0, b"", b""


@pytest.mark.asyncio
async def test_usb_bridge_categories_bilibili_novels_and_sha256_pull(tmp_path: Path) -> None:
    b = _MockAndroidBridge(connected=True)
    devs = await b.detect_devices()
    assert len(devs) == 1 and devs[0].state == "ready"

    apps = await b.list_apps(query="bili")
    assert apps["count"] == 1

    _, bili = await b.list_files(category="bilibili")
    v = next(x for x in bili if x.name == "video.m4s")
    assert v.metadata["title"] == "架构精讲"

    _, novels = await b.list_files(category="novels")
    assert [x.name for x in novels] == ["三体.epub"]

    inbound = tmp_path / "inbound"
    p1 = await b.pull_file("/sdcard/Download/WeiXin/budget.xlsx", inbound)
    p2 = await b.pull_file("/sdcard/Download/WeiXin/budget.xlsx", inbound)
    assert p1.sha256 == hashlib.sha256(b"PAYLOAD").hexdigest()
    assert Path(p1.local_path).name == "budget.xlsx"
    assert Path(p2.local_path).name == "budget_1.xlsx"

    b.connected = False
    with pytest.raises(USBPhoneError):
        await b.list_files()


def test_ios_system_junk_filter() -> None:
    from ag_phone_bridge.phone.usb_bridge import _is_ios_system_junk

    assert _is_ios_system_junk("downloads.28.sqlitedb", "/Downloads/downloads.28.sqlitedb") is True
    assert _is_ios_system_junk("downloads.28.sqlitedb-wal", "/Downloads/downloads.28.sqlitedb-wal") is True
    assert _is_ios_system_junk("meta.plist", "/PhotoData/meta.plist") is True
    assert _is_ios_system_junk("IMG_9663.HEIC", "/DCIM/109APPLE/IMG_9663.HEIC") is False
    assert _is_ios_system_junk("合同扫描件.pdf", "/Documents/合同扫描件.pdf") is False


@pytest.mark.asyncio
async def test_push_android_bundle_via_adb() -> None:
    from ag_phone_bridge.remote import push_android_bundle_via_adb

    b = _MockAndroidBridge(connected=True)
    res = await push_android_bundle_via_adb(
        bridge=b,
        base_url="http://192.168.1.9:8787",
        token="tok_android_1",
        open_browser=True,
    )
    assert res["ok"] is True
    assert res["remote_dir"] == "/sdcard/Download/Antigravity"
    assert len(res["pushed_files"]) == 2
    assert res["opened_url"] == "http://192.168.1.9:8787/android?token=tok_android_1"
    push_cmds = [c for c in b.adb_calls if c and c[0] == "push"]
    assert len(push_cmds) == 2
    assert any(c[:3] == ["shell", "am", "start"] for c in b.adb_calls)
