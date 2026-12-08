from __future__ import annotations

import os
import platform
import re
import shutil
import signal
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional


def parse_pmset_sleep_disabled(pmset_output: str) -> bool:
    """Parse `pmset -g` output and return True when `SleepDisabled` is 1."""
    for line in (pmset_output or "").splitlines():
        m = re.match(r"^\s*SleepDisabled\s+(\d+)\s*$", line, flags=re.IGNORECASE)
        if m:
            return m.group(1) == "1"
    return False


class KeepAwakeManager:
    """Manage macOS screen-off & lid-close stay-awake so MacBooks keep executing remote phone tasks.

    Two layers work together on macOS:
      1. `caffeinate -i -m -s` (no admin needed): prevents idle/disk/system sleep while allowing the screen to lock/turn off.
      2. `pmset -a disablesleep 1` (via native macOS admin/Touch ID sheet): prevents forced clamshell sleep when closing the lid.
    """

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.state_dir = self.workspace_root / ".harness"
        self.pid_path = self.state_dir / "keep_awake.pid"

    @staticmethod
    def _is_macos() -> bool:
        return platform.system() == "Darwin"

    def _read_tracked_pid(self) -> Optional[int]:
        if not self.pid_path.exists():
            return None
        try:
            raw = self.pid_path.read_text(encoding="utf-8").strip()
            pid = int(raw)
        except Exception:
            return None
        if pid <= 1:
            return None
        try:
            os.kill(pid, 0)
        except OSError:
            return None
        # Verify the PID is still caffeinate (or systemd-inhibit) rather than a reused PID
        try:
            proc = subprocess.run(
                ["ps", "-p", str(pid), "-o", "comm="],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            comm = (proc.stdout or "").strip().lower()
            if not comm or ("caffeinate" not in comm and "systemd-inhibit" not in comm and "sleep" not in comm):
                return None
        except Exception:
            pass
        return pid

    def _read_sleep_disabled(self) -> bool:
        if not self._is_macos():
            return False
        pmset = shutil.which("pmset") or "/usr/bin/pmset"
        if not Path(pmset).exists():
            return False
        try:
            proc = subprocess.run([pmset, "-g"], capture_output=True, text=True, timeout=2.0)
            if proc.returncode == 0:
                return parse_pmset_sleep_disabled(proc.stdout)
        except Exception:
            pass
        return False

    def _set_pmset_disablesleep(self, disable_sleep: bool, prompt_admin: bool = True) -> tuple[bool, str]:
        """Set macOS `pmset -a disablesleep 1|0` via native Touch ID / admin prompt (or direct if root)."""
        if not self._is_macos():
            return False, "当前系统非 macOS，合盖电源策略仅适用于 MacBook。"
        val = "1" if disable_sleep else "0"
        if os.geteuid() == 0:
            proc = subprocess.run(["/usr/bin/pmset", "-a", "disablesleep", val], capture_output=True, text=True, timeout=5.0)
            return proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()

        if not prompt_admin:
            return False, "需要本机管理员授权（请在电脑端「手机协同」面板点开启，或终端执行 sudo pmset -a disablesleep 1）。"

        osascript = shutil.which("osascript") or "/usr/bin/osascript"
        if not Path(osascript).exists():
            return False, "未找到 osascript，请在终端运行 sudo pmset -a disablesleep " + val

        prompt_msg = (
            "Agent Phone Bridge 需要授权以开启 MacBook 合盖不休眠（pmset disablesleep 1）"
            if disable_sleep
            else "Agent Phone Bridge 需要授权以恢复 MacBook 正常合盖休眠（pmset disablesleep 0）"
        )
        script = (
            f'do shell script "/usr/bin/pmset -a disablesleep {val}" '
            f'with prompt "{prompt_msg}" with administrator privileges'
        )
        try:
            proc = subprocess.run([osascript, "-e", script], capture_output=True, text=True, timeout=90.0)
            if proc.returncode == 0:
                return True, ""
            err = (proc.stderr or proc.stdout or "").strip()
            if "-128" in err or "User canceled" in err or "用户已取消" in err:
                return False, "cancelled"
            return False, err[:200] or "管理员授权失败"
        except subprocess.TimeoutExpired:
            return False, "授权弹窗超时"
        except Exception as exc:
            return False, str(exc)

    def _start_caffeinate(self) -> Optional[int]:
        existing = self._read_tracked_pid()
        if existing is not None:
            return existing
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self._is_macos():
            caff = shutil.which("caffeinate") or "/usr/bin/caffeinate"
            if not Path(caff).exists():
                return None
            # -i prevent idle sleep, -m prevent disk sleep, -s prevent system sleep on AC; display may turn off!
            proc = subprocess.Popen(
                [caff, "-i", "-m", "-s"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.pid_path.write_text(str(proc.pid), encoding="utf-8")
            return proc.pid
        inhib = shutil.which("systemd-inhibit")
        if inhib:
            proc = subprocess.Popen(
                [inhib, "--what=idle:handle-lid-switch", "--who=agent-phone-bridge", "--why=Remote AI tasks", "sleep", "infinity"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.pid_path.write_text(str(proc.pid), encoding="utf-8")
            return proc.pid
        return None

    def _stop_caffeinate(self) -> bool:
        pid = self._read_tracked_pid()
        stopped = False
        if pid is not None:
            try:
                os.kill(pid, signal.SIGTERM)
                stopped = True
            except OSError:
                pass
        try:
            if self.pid_path.exists():
                self.pid_path.unlink()
        except OSError:
            pass
        return stopped

    def status(self) -> Dict[str, Any]:
        sys_name = platform.system()
        supported = sys_name in {"Darwin", "Linux"}
        pid = self._read_tracked_pid()
        caff_on = pid is not None
        lid_on = self._read_sleep_disabled() if sys_name == "Darwin" else False
        enabled = caff_on or lid_on
        if lid_on:
            mode = "lid_close"
            label = "合盖运行中"
            detail = "已开启息屏与合盖不休眠，合上 MacBook 仍可继续接收手机任务（装包前请关闭防发热）。"
        elif caff_on:
            mode = "screen_off"
            label = "息屏保活中"
            detail = "锁屏/息屏后可继续工作；如需合盖也不休眠，请点「授权合盖」。"
        else:
            mode = "off"
            label = "未开启"
            detail = "开启后 MacBook 息屏或合盖不会休眠断网，可随时接收手机任务。"
        return {
            "ok": True,
            "supported": supported,
            "platform": sys_name,
            "enabled": enabled,
            "caffeinate_running": caff_on,
            "caffeinate_pid": pid,
            "lid_close_awake": lid_on,
            "mode": mode,
            "label": label,
            "detail": detail,
            "warning": "放入密闭电脑包前请务必关闭，避免机身发热。",
        }

    def enable(self, allow_lid_close: bool = True, prompt_admin: bool = True) -> Dict[str, Any]:
        pid = self._start_caffeinate()
        admin_note = ""
        admin_cancelled = False
        if allow_lid_close and self._is_macos() and not self._read_sleep_disabled():
            ok_pm, msg = self._set_pmset_disablesleep(True, prompt_admin=prompt_admin)
            if not ok_pm:
                if msg == "cancelled":
                    admin_cancelled = True
                    admin_note = "已开启息屏保活（未授予合盖权限，锁屏可用，合盖需再授权）。"
                else:
                    admin_note = msg
        st = self.status()
        st["caffeinate_pid"] = pid or st.get("caffeinate_pid")
        st["admin_cancelled"] = admin_cancelled
        if admin_note:
            st["message"] = admin_note
        elif st["lid_close_awake"]:
            st["message"] = "已开启息屏与合盖不关机，合盖后可继续接收手机任务。"
        elif st["caffeinate_running"]:
            st["message"] = "已开启息屏保活，锁屏熄屏后仍可继续接收手机任务。"
        else:
            st["ok"] = False
            st["message"] = "未能启动保活进程，请检查系统权限。"
        return st

    def disable(self, prompt_admin: bool = True) -> Dict[str, Any]:
        self._stop_caffeinate()
        admin_note = ""
        admin_cancelled = False
        if self._is_macos() and self._read_sleep_disabled():
            ok_pm, msg = self._set_pmset_disablesleep(False, prompt_admin=prompt_admin)
            if not ok_pm:
                if msg == "cancelled":
                    admin_cancelled = True
                    admin_note = "已停止息屏保活，但未取消授权恢复系统合盖休眠，请再点一次关闭以恢复默认电源设置。"
                else:
                    admin_note = msg
        st = self.status()
        st["admin_cancelled"] = admin_cancelled
        if admin_note:
            st["message"] = admin_note
            st["ok"] = not st["lid_close_awake"]
        else:
            st["message"] = "已关闭「息屏不关机」，恢复 MacBook 正常合盖休眠。"
        return st
