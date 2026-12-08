from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional


def parse_pmset_sleep_disabled(pmset_output: str) -> bool:
    """Parse `pmset -g` output and return True when `SleepDisabled` is 1."""
    for line in (pmset_output or "").splitlines():
        m = re.match(r"^\s*SleepDisabled\s+(\d+)\s*$", line, flags=re.IGNORECASE)
        if m:
            return m.group(1) == "1"
    return False


def parse_pmset_lowpowermode(pmset_output: str) -> bool:
    """Parse `pmset -g` output and return True when `lowpowermode` is 1."""
    for line in (pmset_output or "").splitlines():
        m = re.match(r"^\s*lowpowermode\s+(\d+)\s*$", line, flags=re.IGNORECASE)
        if m:
            return m.group(1) == "1"
    return False


def is_lid_closed() -> bool:
    """Return True on macOS MacBooks when the physical lid is closed (`AppleClamshellState = Yes`)."""
    if platform.system() != "Darwin":
        return False
    ioreg = shutil.which("ioreg") or "/usr/sbin/ioreg"
    if not Path(ioreg).exists():
        return False
    try:
        proc = subprocess.run(
            [ioreg, "-r", "-k", "AppleClamshellState", "-d", "4"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        return '"AppleClamshellState" = Yes' in (proc.stdout or "")
    except Exception:
        return False


def is_display_asleep() -> bool:
    """Return True on macOS when the built-in main display is asleep (backlight OFF) via CoreGraphics."""
    if platform.system() != "Darwin":
        return False
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsAsleep.restype = ctypes.c_bool
        did = cg.CGMainDisplayID()
        return bool(cg.CGDisplayIsAsleep(did))
    except Exception:
        return False


def sleep_display_now() -> bool:
    """Force the macOS display backlight OFF immediately (no admin privileges needed)."""
    if platform.system() != "Darwin":
        return False
    pmset = shutil.which("pmset") or "/usr/bin/pmset"
    if not Path(pmset).exists():
        return False
    try:
        proc = subprocess.run([pmset, "displaysleepnow"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3.0)
        return proc.returncode == 0
    except Exception:
        return False


class KeepAwakeManager:
    """3-state low-power MacBook clamshell manager for remote phone-to-AgentHarness tasks.

    States:
      - `off`: normal macOS lid-close sleep restored.
      - `standby` (合盖低能耗待机): `pmset -a disablesleep 1 lowpowermode 1`, display forced OFF via
        `pmset displaysleepnow` whenever lid is closed (`AppleClamshellState = Yes`), and NO idle
        `caffeinate` assertion held so CPU/disk drop to minimal standby draw while Wi-Fi/SSH stay alive.
      - `working` (收到手机任务自动唤醒工作): scoped `caffeinate -i -m -s` (never `-d`/`-u`, so closed
        lid screen stays pitch black!) keeps CPU/SSD/network responsive while tasks run, then drops
        back to `standby` automatically after `work_cooldown_seconds` of inactivity.
    """

    def __init__(self, workspace_root: Path, work_cooldown_seconds: float = 90.0) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.state_dir = self.workspace_root / ".harness"
        self.pid_path = self.state_dir / "keep_awake.pid"
        self.state_path = self.state_dir / "power_state.json"
        self.work_cooldown_seconds = float(work_cooldown_seconds)

    @staticmethod
    def _is_macos() -> bool:
        return platform.system() == "Darwin"

    def _load_state(self) -> Dict[str, Any]:
        if not self.state_path.exists():
            return {}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_state(self, data: Dict[str, Any]) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _read_tracked_pid(self) -> Optional[int]:
        if not self.pid_path.exists():
            return None
        try:
            pid = int(self.pid_path.read_text(encoding="utf-8").strip())
        except Exception:
            return None
        if pid <= 1:
            return None
        try:
            os.kill(pid, 0)
        except OSError:
            return None
        try:
            proc = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, timeout=1.5)
            comm = (proc.stdout or "").strip().lower()
            if not comm or ("caffeinate" not in comm and "systemd-inhibit" not in comm and "sleep" not in comm):
                return None
        except Exception:
            pass
        return pid

    def _read_pmset_flags(self) -> tuple[bool, bool]:
        """Return `(sleep_disabled, low_power_mode)` from `pmset -g`."""
        if not self._is_macos():
            return False, False
        pmset = shutil.which("pmset") or "/usr/bin/pmset"
        if not Path(pmset).exists():
            return False, False
        try:
            proc = subprocess.run([pmset, "-g"], capture_output=True, text=True, timeout=2.0)
            if proc.returncode == 0:
                return parse_pmset_sleep_disabled(proc.stdout), parse_pmset_lowpowermode(proc.stdout)
        except Exception:
            pass
        return False, False

    def _read_sleep_disabled(self) -> bool:
        return self._read_pmset_flags()[0]

    def _read_lowpowermode(self) -> bool:
        return self._read_pmset_flags()[1]

    def _apply_pmset(
        self,
        *,
        disable_sleep: Optional[bool] = None,
        low_power_mode: Optional[bool] = None,
        prompt_admin: bool = True,
    ) -> tuple[bool, str]:
        """Apply macOS `pmset -a` settings atomically via native Touch ID / admin prompt."""
        if not self._is_macos():
            return False, "当前系统非 macOS，合盖电源策略仅适用于 MacBook。"
        args: list[str] = []
        if disable_sleep is not None:
            args.extend(["disablesleep", "1" if disable_sleep else "0"])
        if low_power_mode is not None:
            args.extend(["lowpowermode", "1" if low_power_mode else "0"])
        if not args:
            return True, ""

        cmd_str = "/usr/bin/pmset -a " + " ".join(args)
        if os.geteuid() == 0:
            proc = subprocess.run(["/usr/bin/pmset", "-a", *args], capture_output=True, text=True, timeout=5.0)
            return proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()

        if not prompt_admin:
            return False, f"需要本机管理员授权（请在电脑端面板开启，或终端运行 sudo {cmd_str}）。"

        osascript = shutil.which("osascript") or "/usr/bin/osascript"
        if not Path(osascript).exists():
            return False, f"未找到 osascript，请在终端运行 sudo {cmd_str}"

        if disable_sleep is True:
            prompt_msg = "Agent Phone Bridge 需要授权以开启 MacBook 合盖低能耗待机（息屏不休眠 + 低电量模式）"
        elif disable_sleep is False:
            prompt_msg = "Agent Phone Bridge 需要授权以关闭合盖待机并恢复 MacBook 原厂电源设置"
        else:
            prompt_msg = "Agent Phone Bridge 需要授权以更新 MacBook 低电量待机模式"

        script = f'do shell script "{cmd_str}" with prompt "{prompt_msg}" with administrator privileges'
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

    def _set_pmset_disablesleep(self, disable_sleep: bool, prompt_admin: bool = True) -> tuple[bool, str]:
        """Backward-compatible helper delegating to `_apply_pmset`."""
        return self._apply_pmset(disable_sleep=disable_sleep, prompt_admin=prompt_admin)

    def _start_caffeinate(self, *, light_only: bool = False) -> Optional[int]:
        """Spawn a tracked caffeinate process WITHOUT `-d` or `-u` so the display can stay pitch black."""
        existing = self._read_tracked_pid()
        if existing is not None:
            return existing
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self._is_macos():
            caff = shutil.which("caffeinate") or "/usr/bin/caffeinate"
            if not Path(caff).exists():
                return None
            flags = ["-i"] if light_only else ["-i", "-m", "-s"]
            proc = subprocess.Popen(
                [caff, *flags],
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

    def _prune_active_jobs(self, st_data: Dict[str, Any], now: Optional[float] = None) -> Dict[str, float]:
        ts_now = now if now is not None else time.time()
        raw = st_data.get("active_jobs")
        if not isinstance(raw, dict):
            return {}
        # Drop any stale job older than 45 minutes so a crashed process never locks working mode forever
        return {str(k): float(v) for k, v in raw.items() if (ts_now - float(v)) < 2700.0}

    def notify_work_started(self, job_id: str) -> Dict[str, Any]:
        """Transition from low-power standby to active working state when a remote phone task arrives."""
        st_data = self._load_state()
        now = time.time()
        jobs = self._prune_active_jobs(st_data, now)
        jobs[job_id] = now
        st_data["active_jobs"] = jobs
        st_data["last_work_ts"] = now
        self._save_state(st_data)

        lid_on, _ = self._read_pmset_flags()
        if lid_on or self._read_tracked_pid() is not None:
            # Hold full CPU/disk/network work assertion (still NO -d/-u so closed lid screen stays OFF)
            self._start_caffeinate(light_only=False)
        return self.status()

    def notify_work_finished(self, job_id: str) -> Dict[str, Any]:
        """Mark a remote task done; `tick()` returns the Mac to low-power standby after cooldown."""
        st_data = self._load_state()
        now = time.time()
        jobs = self._prune_active_jobs(st_data, now)
        jobs.pop(job_id, None)
        st_data["active_jobs"] = jobs
        st_data["last_work_ts"] = now
        self._save_state(st_data)
        return self.status()

    def tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Periodic lightweight watchdog tick (~2.5s):
        1. If keep-awake is active and MacBook lid is CLOSED while display is lit, force display OFF.
        2. If in lid-close mode with 0 active remote jobs past cooldown, release `caffeinate` -> low-power standby.
        """
        ts_now = now if now is not None else time.time()
        lid_on, _ = self._read_pmset_flags()
        caff_on = self._read_tracked_pid() is not None
        actions: list[str] = []

        if not (lid_on or caff_on):
            return {"active": False, "actions": actions}

        # 1. Force built-in display OFF whenever lid is closed & screen is still awake
        if self._is_macos() and is_lid_closed() and not is_display_asleep():
            if sleep_display_now():
                actions.append("display_slept")

        # 2. Release heavy caffeinate assertion when idle past cooldown in lid-close standby mode
        if lid_on and caff_on:
            st_data = self._load_state()
            jobs = self._prune_active_jobs(st_data, ts_now)
            last_work = float(st_data.get("last_work_ts") or 0.0)
            if not jobs and (last_work == 0.0 or (ts_now - last_work) >= self.work_cooldown_seconds):
                if self._stop_caffeinate():
                    actions.append("entered_standby")
                if st_data.get("active_jobs"):
                    st_data["active_jobs"] = {}
                    self._save_state(st_data)

        return {"active": True, "actions": actions}

    def status(self) -> Dict[str, Any]:
        sys_name = platform.system()
        supported = sys_name in {"Darwin", "Linux"}
        pid = self._read_tracked_pid()
        caff_on = pid is not None
        lid_on, low_pwr = self._read_pmset_flags() if sys_name == "Darwin" else (False, False)
        lid_closed = is_lid_closed() if sys_name == "Darwin" else False
        disp_asleep = is_display_asleep() if sys_name == "Darwin" else False

        st_data = self._load_state()
        now = time.time()
        active_jobs = self._prune_active_jobs(st_data, now)
        last_work = float(st_data.get("last_work_ts") or 0.0)
        in_cooldown = last_work > 0.0 and (now - last_work) < self.work_cooldown_seconds
        working = bool(active_jobs) or (lid_on and caff_on and in_cooldown)

        enabled = caff_on or lid_on
        if lid_on:
            if working:
                power_phase = "working"
                mode = "lid_low_power" if low_pwr else "lid_close"
                label = "合盖工作中"
                detail = (
                    f"正在处理 {max(1, len(active_jobs))} 个手机任务（保持全速网络与磁盘响应，合盖屏幕自动保持熄灭）；完成后自动回落低能耗待机。"
                )
            elif low_pwr:
                power_phase = "standby"
                mode = "lid_low_power"
                label = "合盖低能耗待机"
                scr_txt = "屏幕已熄灭" if disp_asleep else ("合盖后自动灭屏" if not lid_closed else "正在灭屏")
                detail = f"已开启低电量模式 + {scr_txt}，极低功耗等待手机消息，收到任务自动唤醒工作（装包前请关闭）。"
            else:
                power_phase = "standby"
                mode = "lid_close"
                label = "合盖运行中"
                detail = "合盖不会休眠且合盖自动灭屏；点「开启低能耗」可叠加 Apple 低电量模式进一步省电。"
        elif caff_on:
            power_phase = "working" if active_jobs else "standby"
            mode = "screen_off"
            label = "息屏保活中"
            detail = "锁屏/息屏后可继续工作；如需合盖低能耗待机，请点「授权合盖」。"
        else:
            power_phase = "off"
            mode = "off"
            label = "未开启"
            detail = "开启后合盖自动熄屏进入低能耗待机，收到手机任务自动唤醒工作。"

        return {
            "ok": True,
            "supported": supported,
            "platform": sys_name,
            "enabled": enabled,
            "caffeinate_running": caff_on,
            "caffeinate_pid": pid,
            "lid_close_awake": lid_on,
            "low_power_mode": low_pwr,
            "lid_closed": lid_closed,
            "display_asleep": disp_asleep,
            "power_phase": power_phase,
            "active_work_jobs": len(active_jobs),
            "mode": mode,
            "label": label,
            "detail": detail,
            "warning": "放入密闭电脑包前请务必关闭，避免机身发热。",
        }

    def enable(
        self,
        allow_lid_close: bool = True,
        prompt_admin: bool = True,
        low_power_mode: bool = True,
    ) -> Dict[str, Any]:
        st_data = self._load_state()
        cur_lid, cur_lpm = self._read_pmset_flags()
        if "orig_lowpowermode" not in st_data:
            st_data["orig_lowpowermode"] = bool(cur_lpm)

        admin_note = ""
        admin_cancelled = False

        if allow_lid_close and self._is_macos():
            need_lid = not cur_lid
            need_lpm = low_power_mode and not cur_lpm
            if need_lid or need_lpm:
                ok_pm, msg = self._apply_pmset(
                    disable_sleep=True if need_lid else None,
                    low_power_mode=True if need_lpm else None,
                    prompt_admin=prompt_admin,
                )
                if not ok_pm:
                    if msg == "cancelled":
                        admin_cancelled = True
                        admin_note = "已开启息屏保活（未授予合盖/低能耗权限，再次点击可授权）。"
                    else:
                        admin_note = msg

        lid_now, lpm_now = self._read_pmset_flags()
        st_data["enabled_by_bridge"] = True
        self._save_state(st_data)

        if lid_now:
            # In lid-close mode, only hold caffeinate when a task is active; idle = ultra-low-power standby!
            active_jobs = self._prune_active_jobs(st_data)
            if not active_jobs:
                self._stop_caffeinate()
            if self._is_macos() and is_lid_closed():
                sleep_display_now()
        else:
            # Without pmset disablesleep, fall back to light idle caffeinate (no -d/-u so screen sleeps)
            self._start_caffeinate(light_only=True)

        st = self.status()
        st["admin_cancelled"] = admin_cancelled
        if admin_note:
            st["message"] = admin_note
        elif lid_now and lpm_now:
            st["message"] = "已开启合盖低能耗待机（自动灭屏 + 低电量模式），收到手机任务将自动唤醒工作。"
        elif lid_now:
            st["message"] = "已开启合盖不关机（合盖自动灭屏），收到手机任务将自动工作。"
        elif st["caffeinate_running"]:
            st["message"] = "已开启息屏保活，锁屏熄屏后仍可继续接收手机任务。"
        else:
            st["ok"] = False
            st["message"] = "未能启动保活状态，请检查系统权限。"
        return st

    def disable(self, prompt_admin: bool = True) -> Dict[str, Any]:
        self._stop_caffeinate()
        st_data = self._load_state()
        orig_lpm = bool(st_data.get("orig_lowpowermode", False))
        cur_lid, cur_lpm = self._read_pmset_flags()

        admin_note = ""
        admin_cancelled = False
        if self._is_macos() and (cur_lid or (cur_lpm != orig_lpm and st_data.get("enabled_by_bridge"))):
            ok_pm, msg = self._apply_pmset(
                disable_sleep=False if cur_lid else None,
                low_power_mode=orig_lpm if (cur_lpm != orig_lpm) else None,
                prompt_admin=prompt_admin,
            )
            if not ok_pm:
                if msg == "cancelled":
                    admin_cancelled = True
                    admin_note = "已停止保活进程，但未授权恢复系统电源设置，请再点一次关闭以恢复正常合盖休眠。"
                else:
                    admin_note = msg

        st_data["active_jobs"] = {}
        st_data["last_work_ts"] = 0.0
        if not self._read_sleep_disabled():
            st_data["enabled_by_bridge"] = False
            st_data.pop("orig_lowpowermode", None)
        self._save_state(st_data)

        st = self.status()
        st["admin_cancelled"] = admin_cancelled
        if admin_note:
            st["message"] = admin_note
            st["ok"] = not st["lid_close_awake"]
        else:
            st["message"] = "已关闭「息屏不关机」，恢复 MacBook 正常合盖休眠与原厂电量模式。"
        return st
