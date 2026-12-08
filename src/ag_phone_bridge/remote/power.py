from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


def parse_pmset_sleep_disabled(pmset_output: str) -> bool:
    """Parse `pmset -g` output and return True when `SleepDisabled` is 1."""
    for line in (pmset_output or "").splitlines():
        m = re.match(r"^\s*SleepDisabled\s+(\d+)\s*$", line, flags=re.IGNORECASE)
        if m:
            return m.group(1) == "1"
    return False


def parse_pmset_lowpowermode(pmset_output: str) -> bool:
    """Read-only parser for macOS `pmset -g` `lowpowermode` flag (diagnostic only; bridge never enables it)."""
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
    """Return True on macOS when the built-in main display is asleep via CoreGraphics."""
    if platform.system() != "Darwin":
        return False
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsAsleep.restype = ctypes.c_bool
        return bool(cg.CGDisplayIsAsleep(cg.CGMainDisplayID()))
    except Exception:
        return False


def is_screen_locked() -> bool:
    """Return True on macOS when the user GUI session is currently on the Lock Screen."""
    if platform.system() != "Darwin":
        return False
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        cf.CFBooleanGetValue.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]

        d = cg.CGSessionCopyCurrentDictionary()
        if not d:
            return False
        key = cf.CFStringCreateWithCString(None, b"CGSSessionScreenIsLocked", 0x08000100)
        val = cf.CFDictionaryGetValue(d, key)
        locked = bool(cf.CFBooleanGetValue(val)) if val else False
        cf.CFRelease(key)
        cf.CFRelease(d)
        return locked
    except Exception:
        return False


def get_hid_idle_seconds() -> Optional[float]:
    """Return seconds since last real physical keyboard/trackpad/mouse input (ignores synthetic GUI automation)."""
    if platform.system() != "Darwin":
        return None
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGEventSourceSecondsSinceLastEventType.argtypes = [ctypes.c_int32, ctypes.c_uint32]
        cg.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
        # kCGEventSourceStateHIDSystemState = 1, kCGAnyInputEventType = 0xFFFFFFFF
        val = float(cg.CGEventSourceSecondsSinceLastEventType(1, 0xFFFFFFFF))
        if val >= 0.0:
            return round(val, 2)
    except Exception:
        pass
    ioreg = shutil.which("ioreg") or "/usr/sbin/ioreg"
    if Path(ioreg).exists():
        try:
            proc = subprocess.run([ioreg, "-c", "IOHIDSystem"], capture_output=True, text=True, timeout=1.5)
            m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', proc.stdout or "")
            if m:
                return round(int(m.group(1)) / 1_000_000_000.0, 2)
        except Exception:
            pass
    return None


def get_display_brightness() -> Optional[float]:
    """Read current main display backlight level [0.0, 1.0] via macOS DisplayServices."""
    if platform.system() != "Darwin":
        return None
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        ds = ctypes.CDLL("/System/Library/PrivateFrameworks/DisplayServices.framework/DisplayServices")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        ds.DisplayServicesGetBrightness.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)]
        ds.DisplayServicesGetBrightness.restype = ctypes.c_int
        val = ctypes.c_float(-1.0)
        rc = ds.DisplayServicesGetBrightness(cg.CGMainDisplayID(), ctypes.byref(val))
        if rc == 0 and 0.0 <= val.value <= 1.0:
            return round(float(val.value), 4)
    except Exception:
        pass
    return None


def set_display_brightness(level: float) -> bool:
    """Set main display hardware backlight level [0.0, 1.0] (0.0 = backlight OFF without locking GUI session)."""
    if platform.system() != "Darwin":
        return False
    clamped = max(0.0, min(1.0, float(level)))
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        ds = ctypes.CDLL("/System/Library/PrivateFrameworks/DisplayServices.framework/DisplayServices")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        ds.DisplayServicesSetBrightness.argtypes = [ctypes.c_uint32, ctypes.c_float]
        ds.DisplayServicesSetBrightness.restype = ctypes.c_int
        rc = ds.DisplayServicesSetBrightness(cg.CGMainDisplayID(), ctypes.c_float(clamped))
        return rc == 0
    except Exception:
        return False


def _keyboard_brightness_client() -> tuple[Any, Any, Any, Optional[int]]:
    """Return `(objc, inst, sel_fn, first_kb_id)` if the Mac has a backlit keyboard, else `(None, None, None, None)`."""
    if platform.system() != "Darwin":
        return None, None, None, None
    try:
        objc_lib = ctypes.util.find_library("objc")
        if not objc_lib:
            return None, None, None, None
        objc = ctypes.CDLL(objc_lib)
        ctypes.CDLL("/System/Library/PrivateFrameworks/CoreBrightness.framework/CoreBrightness")
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        cls = objc.objc_getClass(b"KeyboardBrightnessClient")
        if not cls:
            return None, None, None, None
        msg_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        inst = msg_id(msg_id(cls, objc.sel_registerName(b"alloc")), objc.sel_registerName(b"init"))
        if not inst:
            return None, None, None, None
        ids = msg_id(inst, objc.sel_registerName(b"copyKeyboardBacklightIDs"))
        if not ids:
            return None, None, None, None
        msg_cnt = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        if int(msg_cnt(ids, objc.sel_registerName(b"count"))) <= 0:
            return None, None, None, None
        msg_at = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint64)(("objc_msgSend", objc))
        first_num = msg_at(ids, objc.sel_registerName(b"objectAtIndex:"), 0)
        msg_u64 = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        kb_id = int(msg_u64(first_num, objc.sel_registerName(b"unsignedLongLongValue"))) if first_num else 1
        return objc, inst, objc.sel_registerName, kb_id
    except Exception:
        return None, None, None, None


def get_keyboard_brightness() -> Optional[float]:
    """Read built-in keyboard backlight [0.0, 1.0] on supported MacBooks (returns None if unsupported)."""
    objc, inst, sel, kb_id = _keyboard_brightness_client()
    if not inst or kb_id is None:
        return None
    try:
        msg_f = ctypes.CFUNCTYPE(ctypes.c_float, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint64)(("objc_msgSend", objc))
        val = float(msg_f(inst, sel(b"brightnessForKeyboard:"), kb_id))
        if 0.0 <= val <= 1.0:
            return round(val, 4)
    except Exception:
        pass
    return None


def set_keyboard_brightness(level: float) -> bool:
    """Set built-in keyboard backlight [0.0, 1.0] on supported MacBooks (safe no-op if unsupported)."""
    objc, inst, sel, kb_id = _keyboard_brightness_client()
    if not inst or kb_id is None:
        return False
    clamped = max(0.0, min(1.0, float(level)))
    try:
        msg_set = ctypes.CFUNCTYPE(
            ctypes.c_bool,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_float,
            ctypes.c_uint64,
        )(("objc_msgSend", objc))
        return bool(msg_set(inst, sel(b"setBrightness:forKeyboard:"), ctypes.c_float(clamped), kb_id))
    except Exception:
        return False


def sleep_display_now() -> bool:
    """Force the macOS display asleep immediately (0W panel draw; work keeps running; no admin needed)."""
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


def set_process_eco_qos(pid: int, eco: bool) -> bool:
    """Switch a process between Efficiency-core/background QoS (`eco=True`) and full normal QoS (`eco=False`).

    On macOS Apple Silicon, `/usr/sbin/taskpolicy -b -p <pid>` confines idle bridge threads to
    Efficiency cores with Darwin background I/O throttling & timer coalescing — ZERO admin privileges
    and ZERO modification to macOS system-wide Low Power Mode.
    """
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    sys_name = platform.system()
    if sys_name == "Darwin":
        tp = shutil.which("taskpolicy") or "/usr/sbin/taskpolicy"
        if not Path(tp).exists():
            return False
        flag = "-b" if eco else "-B"
        try:
            proc = subprocess.run(
                [tp, flag, "-p", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
            return proc.returncode == 0
        except Exception:
            return False
    if sys_name == "Linux":
        try:
            os.setpriority(os.PRIO_PROCESS, pid, 10 if eco else 0)
            return True
        except OSError:
            return False
    return False


class KeepAwakeManager:
    """Self-managed low-energy stay-awake manager for MacBook remote AI / AgentHarness workflows.

    NEVER modifies macOS system-wide Low Power Mode (`pmset lowpowermode`). Instead, slashes real
    power draw through its own multi-layer energy strategy while keeping background work 100% active:

      1. **Display & Keyboard Backlight Elimination (屏幕熄灭 / 零背光，工作不停)**:
         - `gui_ready=False` (合盖锁屏): immediately runs `pmset displaysleepnow` on lid close,
           manual `立即息屏`, or idle timeout (`idle_screen_off_seconds`), cutting panel/GPU draw to 0W.
         - `gui_ready=True` (黑屏可用桌面 GUI): drops hardware backlight to 0.0 via
           `DisplayServicesSetBrightness(0.0)` + dims keyboard backlight to 0.0 while keeping
           WindowServer unlocked for `computer-use`/screenshots; auto-restores exact saved brightness
           on lid open or physical keyboard/trackpad input (`kCGEventSourceStateHIDSystemState`).
      2. **Apple Silicon Efficiency-Core Standby (`taskpolicy -b` / `-B`)**:
         - Parks the idle gateway process on Efficiency cores + throttled background I/O when no jobs
           are active; promotes back to full P-core QoS the millisecond a phone task or reply arrives.
      3. **Assertion Shedding (按需释放多余防休眠锁)**:
         - Never uses `caffeinate -u` (never wakes the screen for background tasks).
         - Drops `-m -s` disk/system locks during standby so SSDs & peripherals sleep; restores during work.
      4. **Adaptive Watchdog & Polling Cadence (空闲自动降频轮询)**:
         - Backs off gateway watchdog from `2.0s` -> `6.0s` (3x fewer CPU wakeups) and reports
           `recommended_poll_ms` (`2500ms` standby vs `700ms` active) to sidecar/mobile pollers.
    """

    def __init__(
        self,
        workspace_root: Path,
        work_cooldown_seconds: float = 90.0,
        idle_screen_off_seconds: float = 180.0,
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.state_dir = self.workspace_root / ".harness"
        self.pid_path = self.state_dir / "keep_awake.pid"
        self.state_path = self.state_dir / "power_state.json"
        self.work_cooldown_seconds = float(work_cooldown_seconds)
        self.idle_screen_off_seconds = float(idle_screen_off_seconds)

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

    def register_gateway_pid(self, pid: Optional[int] = None) -> None:
        """Record the long-running gateway process PID so self-eco QoS targets it across processes."""
        target = int(pid or os.getpid())
        if target <= 1:
            return
        st_data = self._load_state()
        if st_data.get("gateway_pid") != target:
            st_data["gateway_pid"] = target
            self._save_state(st_data)

    def recommended_poll_ms_fast(self) -> int:
        """Zero-subprocess polling interval hint for sidecar/mobile pollers (`2500ms` dark standby, `700ms` active)."""
        st_data = self._load_state()
        if not st_data.get("enabled_by_bridge") or not st_data.get("eco_mode", True):
            return 700
        if st_data.get("eco_throttled") and not self._prune_active_jobs(st_data):
            return 2500
        return 700

    def _eco_target_pids(self, st_data: Dict[str, Any]) -> List[int]:
        pids: List[int] = []
        gw_pid = st_data.get("gateway_pid")
        if isinstance(gw_pid, int) and gw_pid > 1:
            pids.append(gw_pid)
        cur = os.getpid()
        if cur > 1 and cur not in pids:
            # Only throttle self if we are the gateway process or no gateway pid is recorded
            if not pids:
                pids.append(cur)
        return pids

    def _apply_eco_qos(self, st_data: Dict[str, Any], eco: bool) -> bool:
        """Apply or release Efficiency-core / background QoS on tracked bridge gateway PIDs."""
        cur_state = bool(st_data.get("eco_throttled", False))
        if cur_state == eco:
            return False
        any_ok = False
        for pid in self._eco_target_pids(st_data):
            if set_process_eco_qos(pid, eco):
                any_ok = True
        st_data["eco_throttled"] = bool(eco and any_ok) if eco else False
        self._save_state(st_data)
        return any_ok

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
        """Return `(sleep_disabled, system_low_power_mode)` from `pmset -g` (read-only)."""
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
        restore_legacy_low_power_off: bool = False,
        prompt_admin: bool = True,
    ) -> tuple[bool, str]:
        """Apply macOS `pmset -a` settings atomically via native Touch ID / admin prompt.

        NOTE: NEVER enables macOS `lowpowermode 1`. Only manages `disablesleep` (and may reset
        `lowpowermode 0` if an earlier version left it enabled).
        """
        if not self._is_macos():
            return False, "当前系统非 macOS，合盖电源策略仅适用于 MacBook。"
        args: list[str] = []
        if disable_sleep is not None:
            args.extend(["disablesleep", "1" if disable_sleep else "0"])
        if restore_legacy_low_power_off:
            args.extend(["lowpowermode", "0"])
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
            prompt_msg = "万物协同需要授权以开启 MacBook 合盖不休眠（由软件自研熄屏与节能核待机，不改动系统低电量模式）"
        elif disable_sleep is False:
            prompt_msg = "万物协同需要授权以关闭合盖不休眠并恢复 MacBook 原厂电源设置"
        else:
            prompt_msg = "万物协同需要授权以恢复 MacBook 原厂系统电量模式（关闭旧版残留低电量模式）"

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
        return self._apply_pmset(disable_sleep=disable_sleep, prompt_admin=prompt_admin)

    def _start_caffeinate(self, *, light_only: bool = False, keep_gui_unlocked: bool = False) -> Optional[int]:
        """Spawn a tracked caffeinate process.

        - `keep_gui_unlocked=True`: adds `-d` so macOS doesn't trigger Screen Lock while hardware
          backlight is kept at 0% by `DisplayServicesSetBrightness(0.0)`.
        - `keep_gui_unlocked=False`: omits `-d` and `-u` so display sleeps & locks cleanly.
        - `light_only=True`: omits `-m -s` so disks & peripherals enter low-power idle states.
        """
        st_data = self._load_state()
        want_flags = (
            ["-d", "-i"] if (keep_gui_unlocked and light_only)
            else ["-d", "-i", "-m", "-s"] if keep_gui_unlocked
            else ["-i"] if light_only
            else ["-i", "-m", "-s"]
        )
        existing = self._read_tracked_pid()
        if existing is not None and st_data.get("caffeinate_flags") == want_flags:
            return existing
        if existing is not None:
            self._stop_caffeinate()

        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self._is_macos():
            caff = shutil.which("caffeinate") or "/usr/bin/caffeinate"
            if not Path(caff).exists():
                return None
            proc = subprocess.Popen(
                [caff, *want_flags],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.pid_path.write_text(str(proc.pid), encoding="utf-8")
            st_data["caffeinate_flags"] = want_flags
            self._save_state(st_data)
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
        st_data = self._load_state()
        if "caffeinate_flags" in st_data:
            st_data.pop("caffeinate_flags", None)
            self._save_state(st_data)
        return stopped

    def _dim_backlight_zero(self, st_data: Dict[str, Any], reason: str = "lid_closed") -> bool:
        """Save current non-zero display & keyboard brightness once and drop both to 0.0 (pitch black, unlocked)."""
        changed = False
        cur = get_display_brightness()
        if cur is not None and cur >= 0.05 and not st_data.get("dimmed_by_bridge"):
            st_data["saved_brightness"] = cur
        if cur is None or cur > 0.005:
            if set_display_brightness(0.0):
                st_data["dimmed_by_bridge"] = True
                changed = True
        elif not st_data.get("dimmed_by_bridge"):
            st_data["dimmed_by_bridge"] = True
            changed = True

        if st_data.get("dimmed_by_bridge") and st_data.get("dim_reason") != reason:
            st_data["dim_reason"] = reason
            changed = True

        # Best-effort keyboard backlight zeroing on supported MacBooks
        kb_cur = get_keyboard_brightness()
        if kb_cur is not None:
            if kb_cur >= 0.02 and not st_data.get("kb_dimmed_by_bridge"):
                st_data["saved_kb_brightness"] = kb_cur
            if kb_cur > 0.005 and set_keyboard_brightness(0.0):
                st_data["kb_dimmed_by_bridge"] = True
                changed = True

        if changed:
            self._save_state(st_data)
        return changed

    def _restore_backlight_if_dimmed(self, st_data: Dict[str, Any]) -> bool:
        """Restore saved display & keyboard brightness cleanly when lid opens, user returns, or eco ends."""
        restored = False
        if st_data.get("dimmed_by_bridge"):
            saved = float(st_data.get("saved_brightness") or 0.55)
            target = saved if saved >= 0.05 else 0.5
            restored = set_display_brightness(target)
            st_data["dimmed_by_bridge"] = False
            st_data["manual_screen_off"] = False
            st_data.pop("dim_reason", None)
        if st_data.get("kb_dimmed_by_bridge"):
            kb_saved = float(st_data.get("saved_kb_brightness") or 0.3)
            set_keyboard_brightness(kb_saved)
            st_data["kb_dimmed_by_bridge"] = False
        if restored or not st_data.get("dimmed_by_bridge"):
            self._save_state(st_data)
        return restored

    def _prune_active_jobs(self, st_data: Dict[str, Any], now: Optional[float] = None) -> Dict[str, float]:
        ts_now = now if now is not None else time.time()
        raw = st_data.get("active_jobs")
        if not isinstance(raw, dict):
            return {}
        out: Dict[str, float] = {}
        for k, v in raw.items():
            key = str(k)
            age = ts_now - float(v)
            # In-session reply markers (`ag_*`) expire faster if not refreshed so cancelled chats don't trap standby
            max_age = 300.0 if key.startswith("ag_") else 1800.0
            if age < max_age:
                out[key] = float(v)
        return out

    def notify_work_started(self, job_id: str) -> Dict[str, Any]:
        """Promote immediately from E-core standby to full-speed work without waking the screen."""
        st_data = self._load_state()
        now = time.time()
        jobs = self._prune_active_jobs(st_data, now)
        jobs[job_id] = now
        st_data["active_jobs"] = jobs
        st_data["last_work_ts"] = now
        self._save_state(st_data)

        # Immediately promote bridge gateway back to normal full-speed QoS
        self._apply_eco_qos(st_data, eco=False)

        lid_on, _ = self._read_pmset_flags()
        gui_ready = bool(st_data.get("gui_ready", False))
        if lid_on or self._read_tracked_pid() is not None:
            # Never pass `-u` — keep display off/0% backlight while work runs at full speed!
            self._start_caffeinate(light_only=False, keep_gui_unlocked=gui_ready)
        return self.status()

    def notify_work_finished(self, job_id: str) -> Dict[str, Any]:
        """Mark a remote task done; `tick()` smoothly transitions back to E-core standby after cooldown."""
        st_data = self._load_state()
        now = time.time()
        jobs = self._prune_active_jobs(st_data, now)
        jobs.pop(job_id, None)
        st_data["active_jobs"] = jobs
        st_data["last_work_ts"] = now
        self._save_state(st_data)
        return self.status()

    def screen_off_now(self, gui_ready: Optional[bool] = None) -> Dict[str, Any]:
        """Turn off or zero-backlight the screen IMMEDIATELY (even with lid open) while work keeps running.

        Requires ZERO admin privileges and NEVER modifies macOS system Low Power Mode.
        """
        st_data = self._load_state()
        if gui_ready is not None:
            st_data["gui_ready"] = bool(gui_ready)
        effective_gui = bool(st_data.get("gui_ready", False))
        st_data["eco_mode"] = True
        st_data["enabled_by_bridge"] = True

        lid_on, _ = self._read_pmset_flags()
        active_jobs = self._prune_active_jobs(st_data)
        # Ensure work continues uninterrupted while display is turned off!
        if not lid_on or effective_gui or active_jobs:
            self._start_caffeinate(light_only=not bool(active_jobs), keep_gui_unlocked=effective_gui)

        screen_action = "none"
        if self._is_macos():
            if effective_gui:
                self._dim_backlight_zero(st_data, reason="lid_closed" if is_lid_closed() else "manual")
                st_data["manual_screen_off"] = True
                st_data["manual_screen_off_ts"] = time.time()
                screen_action = "backlight_zero"
            else:
                if st_data.get("dimmed_by_bridge"):
                    self._restore_backlight_if_dimmed(st_data)
                st_data["manual_screen_off"] = True
                st_data["manual_screen_off_ts"] = time.time()
                if sleep_display_now():
                    screen_action = "display_slept"
        self._save_state(st_data)

        if not active_jobs:
            self._apply_eco_qos(st_data, eco=True)

        st = self.status()
        st["screen_action"] = screen_action
        if effective_gui:
            st["message"] = "已立即归零背光熄屏（桌面保持解锁、后台工作不停；轻触键鼠或开盖自动亮屏，不改动系统低电量模式）。"
        else:
            st["message"] = "已立即熄灭屏幕（后台 AI 工作与远程通道持续运行，不改动系统低电量模式）。"
        return st

    def wake_screen(self) -> Dict[str, Any]:
        """Restore screen & keyboard backlight if dimmed by the bridge."""
        st_data = self._load_state()
        st_data["manual_screen_off"] = False
        if self._is_macos():
            self._restore_backlight_if_dimmed(st_data)
        self._save_state(st_data)
        st = self.status()
        st["message"] = "已恢复屏幕亮度。"
        return st

    def set_eco_mode(self, enabled: bool, *, screen_off: bool = False) -> Dict[str, Any]:
        """Toggle our self-managed low-energy engine WITHOUT touching macOS system Low Power Mode."""
        st_data = self._load_state()
        st_data["eco_mode"] = bool(enabled)
        if not enabled:
            st_data["manual_screen_off"] = False
            self._save_state(st_data)
            self._apply_eco_qos(st_data, eco=False)
            if self._is_macos() and not is_lid_closed():
                self._restore_backlight_if_dimmed(st_data)
            st = self.status()
            st["message"] = "已关闭自研低能耗策略（保持全速轮询与常亮策略，不改动系统设置）。"
            return st

        self._save_state(st_data)
        if screen_off:
            return self.screen_off_now()

        # Activate self-managed eco engine immediately without admin prompt
        lid_on, _ = self._read_pmset_flags()
        caff_on = self._read_tracked_pid() is not None
        effective_gui = bool(st_data.get("gui_ready", False))
        active_jobs = self._prune_active_jobs(st_data)
        if not (lid_on or caff_on):
            self._start_caffeinate(light_only=not bool(active_jobs), keep_gui_unlocked=effective_gui)
        if not active_jobs:
            self._apply_eco_qos(st_data, eco=True)
            if lid_on and not effective_gui:
                self._stop_caffeinate()
            elif effective_gui:
                self._start_caffeinate(light_only=True, keep_gui_unlocked=True)
        if self._is_macos() and is_lid_closed():
            if effective_gui:
                self._dim_backlight_zero(st_data)
            elif not is_display_asleep():
                sleep_display_now()

        st = self.status()
        st["message"] = "已开启自研低能耗：合盖/离席自动熄屏 + 空闲节能核待机 + 降频轮询，任务到达瞬间全速运行，绝不开启系统低电量模式。"
        return st

    def restore_system_low_power_mode(self, prompt_admin: bool = True) -> Dict[str, Any]:
        """Clean up legacy macOS `lowpowermode 1` if an older version of this tool enabled it."""
        st_data = self._load_state()
        _, cur_lpm = self._read_pmset_flags()
        if self._is_macos() and cur_lpm:
            ok_pm, msg = self._apply_pmset(restore_legacy_low_power_off=True, prompt_admin=prompt_admin)
            if not ok_pm:
                st = self.status()
                st["ok"] = False
                st["message"] = msg
                return st
        st_data.pop("orig_lowpowermode", None)
        self._save_state(st_data)
        st = self.status()
        st["message"] = "已恢复 macOS 系统原厂电量模式（关闭旧版残留系统低电量模式）。"
        return st

    def tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Adaptive self-managed power watchdog tick.

        Returns `{"active": bool, "actions": list[str], "next_tick_seconds": float, "recommended_poll_ms": int}`.
        """
        ts_now = now if now is not None else time.time()
        lid_on, _ = self._read_pmset_flags()
        caff_on = self._read_tracked_pid() is not None
        st_data = self._load_state()
        gui_ready = bool(st_data.get("gui_ready", False))
        eco_mode = bool(st_data.get("eco_mode", True))
        idle_threshold = float(st_data.get("idle_screen_off_seconds") or self.idle_screen_off_seconds)
        actions: list[str] = []

        if not (lid_on or caff_on):
            if self._is_macos() and st_data.get("dimmed_by_bridge") and not is_lid_closed():
                if self._restore_backlight_if_dimmed(st_data):
                    actions.append("brightness_restored")
            if st_data.get("eco_throttled"):
                if self._apply_eco_qos(st_data, eco=False):
                    actions.append("eco_qos_released")
            return {
                "active": False,
                "actions": actions,
                "next_tick_seconds": 3.0,
                "recommended_poll_ms": 700,
            }

        lid_closed = False
        disp_asleep = False
        hid_idle: Optional[float] = None
        if self._is_macos():
            lid_closed = is_lid_closed()
            disp_asleep = is_display_asleep()
            hid_idle = get_hid_idle_seconds()

            if gui_ready:
                if lid_closed:
                    if self._dim_backlight_zero(st_data, reason="lid_closed"):
                        actions.append("backlight_zero")
                else:
                    dim_reason = str(st_data.get("dim_reason") or "lid_closed")
                    manual_off = bool(st_data.get("manual_screen_off", False)) or dim_reason == "manual"
                    manual_ts = float(st_data.get("manual_screen_off_ts") or 0.0)
                    if st_data.get("dimmed_by_bridge"):
                        if dim_reason == "lid_closed":
                            # Lid just opened -> restore exact saved brightness immediately!
                            if self._restore_backlight_if_dimmed(st_data):
                                actions.append("brightness_restored")
                        else:
                            # Open-lid manual/idle dim -> wake smoothly on real physical HID input
                            grace_passed = (not manual_off) or ((ts_now - manual_ts) >= 2.5)
                            if grace_passed and hid_idle is not None and hid_idle < 1.8:
                                if self._restore_backlight_if_dimmed(st_data):
                                    actions.append("brightness_restored")
                    elif eco_mode and hid_idle is not None and hid_idle >= idle_threshold:
                        # User stepped away while lid is open -> cut backlight to 0% while desktop GUI stays alive!
                        if self._dim_backlight_zero(st_data, reason="idle"):
                            actions.append("idle_backlight_zero")
            else:
                if st_data.get("dimmed_by_bridge"):
                    if self._restore_backlight_if_dimmed(st_data):
                        actions.append("brightness_restored")
                if lid_closed:
                    if not disp_asleep and sleep_display_now():
                        disp_asleep = True
                        actions.append("display_slept")
                elif eco_mode and hid_idle is not None and hid_idle >= idle_threshold and not disp_asleep:
                    last_auto = float(st_data.get("last_auto_sleep_ts") or 0.0)
                    if (ts_now - last_auto) >= max(30.0, idle_threshold * 0.5):
                        if sleep_display_now():
                            disp_asleep = True
                            st_data["last_auto_sleep_ts"] = ts_now
                            self._save_state(st_data)
                            actions.append("idle_display_slept")

        # Demand-wake & self-managed E-core QoS / assertion shedding
        jobs = self._prune_active_jobs(st_data, ts_now)
        if len(jobs) != len(st_data.get("active_jobs") or {}):
            st_data["active_jobs"] = jobs
            self._save_state(st_data)
        last_work = float(st_data.get("last_work_ts") or 0.0)
        idle_past_cooldown = not jobs and (last_work == 0.0 or (ts_now - last_work) >= self.work_cooldown_seconds)

        if idle_past_cooldown:
            if eco_mode:
                if self._apply_eco_qos(st_data, eco=True):
                    actions.append("eco_qos_enabled")
            elif st_data.get("eco_throttled"):
                if self._apply_eco_qos(st_data, eco=False):
                    actions.append("eco_qos_released")

            if lid_on:
                if gui_ready:
                    # Drop `-m -s` disk/system assertions in standby while keeping unlocked GUI alive
                    if st_data.get("caffeinate_flags") != ["-d", "-i"]:
                        self._start_caffeinate(light_only=True, keep_gui_unlocked=True)
                        actions.append("entered_gui_standby")
                elif caff_on:
                    if self._stop_caffeinate():
                        actions.append("entered_standby")
            elif caff_on:
                want_light = ["-d", "-i"] if gui_ready else ["-i"]
                if st_data.get("caffeinate_flags") != want_light:
                    self._start_caffeinate(light_only=True, keep_gui_unlocked=gui_ready)
                    actions.append("shed_work_assertions")
        else:
            # Active work running: guarantee normal full-speed QoS!
            if st_data.get("eco_throttled"):
                if self._apply_eco_qos(st_data, eco=False):
                    actions.append("eco_qos_released")

        dimmed_now = bool(st_data.get("dimmed_by_bridge", False))
        steady_eco_standby = eco_mode and idle_past_cooldown and (lid_closed or disp_asleep or dimmed_now)
        if not lid_closed and dimmed_now:
            # Fast response when user physically touches trackpad/keyboard while lid is open & dimmed
            next_tick = 1.5
            rec_poll_ms = 2000 if idle_past_cooldown else 700
        elif steady_eco_standby:
            # 3x fewer CPU timer wakeups in steady-state dark standby!
            next_tick = 6.0
            rec_poll_ms = 2500
        else:
            next_tick = 2.0
            rec_poll_ms = 700

        return {
            "active": True,
            "actions": actions,
            "next_tick_seconds": next_tick,
            "recommended_poll_ms": rec_poll_ms,
        }

    def status(self) -> Dict[str, Any]:
        sys_name = platform.system()
        supported = sys_name in {"Darwin", "Linux"}
        pid = self._read_tracked_pid()
        caff_on = pid is not None
        lid_on, sys_lpm = self._read_pmset_flags() if sys_name == "Darwin" else (False, False)
        lid_closed = is_lid_closed() if sys_name == "Darwin" else False
        disp_asleep = is_display_asleep() if sys_name == "Darwin" else False
        screen_locked = is_screen_locked() if sys_name == "Darwin" else False
        brightness = get_display_brightness() if sys_name == "Darwin" else None

        st_data = self._load_state()
        gui_ready = bool(st_data.get("gui_ready", False))
        eco_mode = bool(st_data.get("eco_mode", True))
        eco_throttled = bool(st_data.get("eco_throttled", False))
        dimmed = bool(st_data.get("dimmed_by_bridge", False))
        legacy_sys_lpm_dirty = bool(sys_lpm and st_data.get("orig_lowpowermode") is False)
        idle_threshold = float(st_data.get("idle_screen_off_seconds") or self.idle_screen_off_seconds)

        now = time.time()
        active_jobs = self._prune_active_jobs(st_data, now)
        last_work = float(st_data.get("last_work_ts") or 0.0)
        in_cooldown = last_work > 0.0 and (now - last_work) < self.work_cooldown_seconds
        light_flags = ["-d", "-i"] if gui_ready else ["-i"]
        working = bool(active_jobs) or (caff_on and in_cooldown and st_data.get("caffeinate_flags") != light_flags)

        enabled = caff_on or lid_on
        self_eco_active = bool(enabled and eco_mode)
        display_off = bool(disp_asleep or dimmed or (brightness is not None and brightness <= 0.01))
        steady_eco = self_eco_active and (not working) and (lid_closed or display_off)
        rec_watchdog = 6.0 if steady_eco else 2.0
        rec_poll_ms = 2500 if steady_eco else 700

        strategies: List[str] = []
        if enabled:
            if gui_ready:
                strategies.append("0%硬件背光黑屏（桌面保持解锁）" if display_off else "合盖/离席自动归零背光")
            else:
                strategies.append("屏幕硬件熄灭（0W显示功耗）" if display_off else "合盖/离席自动息屏")
            if self_eco_active:
                strategies.append("节能核待机(E-Core)" if eco_throttled else ("任务全速唤醒中" if working else "空闲切入节能核"))
                strategies.append("释放多余磁盘防休眠锁" if not working else "全速磁盘/网络保活")
                strategies.append("降频轮询(6s/2.5s)" if steady_eco else "动态轮询退避")
                strategies.append("不改动系统低电量模式")

        if lid_on:
            if gui_ready:
                power_phase = "working" if working else "standby"
                mode = "lid_gui_ready"
                if screen_locked:
                    label = "桌面已锁屏（需解锁）"
                    detail = "已选「黑屏可用桌面 GUI」，当前处于锁屏界面；解锁一次后合盖/息屏即 0% 背光运行键鼠与截屏任务（不改系统低电量模式）。"
                elif working:
                    label = "熄屏工作中（GUI 就绪）"
                    detail = f"正在全速处理 {max(1, len(active_jobs))} 个任务（0% 背光黑屏且桌面解锁，支持 computer-use/截屏）；完成后自动切回节能核待机。"
                else:
                    scr_txt = "屏幕背光已归零" if display_off else "合盖或离席自动黑屏"
                    eco_txt = "自研低能耗（节能核待机 + 降频轮询，不改系统电量模式）· " if self_eco_active else ""
                    label = "黑屏低能耗 · GUI 可用" if self_eco_active else "合盖黑屏 · GUI 可用"
                    detail = f"{eco_txt}{scr_txt}且桌面保持解锁，可随时跑键鼠/截屏；轻触键鼠或开盖自动恢复亮度。"
            elif working:
                power_phase = "working"
                mode = "lid_low_power" if self_eco_active else "lid_close"
                label = "熄屏全速工作中"
                detail = f"正在处理 {max(1, len(active_jobs))} 个任务（已切回全速核心，屏幕保持熄灭不亮屏）；完成后自动回落节能核待机。"
            elif self_eco_active:
                power_phase = "standby"
                mode = "lid_low_power"
                label = "自研低能耗待机"
                scr_txt = "屏幕已熄灭" if display_off else "合盖/离席自动熄屏"
                qos_txt = "已切入节能核(E-Core)" if eco_throttled else "空闲自动切入节能核"
                detail = f"{scr_txt} + {qos_txt} + 释放磁盘锁 + 降频轮询（绝不开启系统低电量模式），任务一到毫秒级全速运行。"
            else:
                power_phase = "standby"
                mode = "lid_close"
                label = "合盖运行中"
                detail = "合盖不休眠且合盖自动熄屏；可开启「自研低能耗」叠加节能核待机与离席自动熄屏（不改系统低电量模式）。"
        elif caff_on:
            power_phase = "working" if working else "standby"
            mode = "screen_off"
            label = "熄屏工作中" if working else ("自研低能耗 · 息屏保活" if self_eco_active else "息屏保活中")
            detail = (
                "屏幕熄灭/归零背光后工作照常不停（已启用节能核待机与降频轮询，不改系统低电量模式）；如需合盖运行点「授权合盖」。"
                if self_eco_active
                else "熄屏后工作不停；点「开启低能耗」启用自研熄屏+节能核省电策略，或点「授权合盖」。"
            )
        else:
            power_phase = "off"
            mode = "off"
            label = "未开启"
            detail = "开启后启用自研低能耗（合盖/一键熄屏 + 空闲节能核待机 + 降频轮询，不改系统低电量模式），后台工作不停。"

        return {
            "ok": True,
            "supported": supported,
            "platform": sys_name,
            "enabled": enabled,
            "caffeinate_running": caff_on,
            "caffeinate_pid": pid,
            "lid_close_awake": lid_on,
            "low_power_mode": self_eco_active,
            "self_eco_mode": self_eco_active,
            "system_low_power_mode": sys_lpm,
            "legacy_system_lpm_dirty": legacy_sys_lpm_dirty,
            "eco_throttled": eco_throttled,
            "gui_ready": gui_ready,
            "lid_closed": lid_closed,
            "display_asleep": disp_asleep,
            "display_off": display_off,
            "screen_locked": screen_locked,
            "brightness": brightness,
            "dimmed_by_bridge": dimmed,
            "idle_screen_off_seconds": idle_threshold,
            "recommended_watchdog_seconds": rec_watchdog,
            "recommended_poll_ms": rec_poll_ms,
            "energy_strategies": strategies,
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
        gui_ready: Optional[bool] = None,
        screen_off_now: bool = False,
    ) -> Dict[str, Any]:
        """Enable keep-awake + self-managed low-energy mode (NEVER enables macOS system Low Power Mode)."""
        st_data = self._load_state()
        cur_lid, cur_sys_lpm = self._read_pmset_flags()
        if gui_ready is not None:
            st_data["gui_ready"] = bool(gui_ready)
        effective_gui_ready = bool(st_data.get("gui_ready", False))
        st_data["eco_mode"] = bool(low_power_mode)

        admin_note = ""
        admin_cancelled = False
        legacy_dirty = bool(cur_sys_lpm and st_data.get("orig_lowpowermode") is False)

        if allow_lid_close and self._is_macos():
            need_lid = not cur_lid
            # Only invoke pmset if we need `disablesleep 1` (and opportunistically clean up legacy dirty `lowpowermode 0`)
            if need_lid or legacy_dirty:
                ok_pm, msg = self._apply_pmset(
                    disable_sleep=True if need_lid else None,
                    restore_legacy_low_power_off=legacy_dirty,
                    prompt_admin=prompt_admin,
                )
                if ok_pm and legacy_dirty:
                    st_data.pop("orig_lowpowermode", None)
                elif not ok_pm:
                    if msg == "cancelled":
                        admin_cancelled = True
                        admin_note = "已开启自研低能耗与息屏保活（未授予合盖不休眠权限，再次点击「授权合盖」可授权）。"
                    else:
                        admin_note = msg

        lid_now, _ = self._read_pmset_flags()
        st_data["enabled_by_bridge"] = True
        self._save_state(st_data)

        active_jobs = self._prune_active_jobs(st_data)
        if lid_now:
            if effective_gui_ready:
                self._start_caffeinate(light_only=not bool(active_jobs), keep_gui_unlocked=True)
                if self._is_macos():
                    if is_lid_closed():
                        self._dim_backlight_zero(st_data)
                    elif not st_data.get("manual_screen_off"):
                        self._restore_backlight_if_dimmed(st_data)
            else:
                self._restore_backlight_if_dimmed(st_data)
                if not active_jobs:
                    self._stop_caffeinate()
                if self._is_macos() and is_lid_closed():
                    sleep_display_now()
        else:
            self._start_caffeinate(light_only=not bool(active_jobs), keep_gui_unlocked=effective_gui_ready)

        if st_data.get("eco_mode") and not active_jobs:
            self._apply_eco_qos(st_data, eco=True)
        else:
            self._apply_eco_qos(st_data, eco=False)

        if screen_off_now:
            return self.screen_off_now(gui_ready=effective_gui_ready)

        st = self.status()
        st["admin_cancelled"] = admin_cancelled
        if admin_note:
            st["message"] = admin_note
        elif lid_now and effective_gui_ready:
            st["message"] = "已开启「黑屏低能耗 · GUI 可用」：合盖/离席自动 0% 背光黑屏 + 节能核待机，桌面保持解锁，不改系统低电量模式。"
        elif lid_now and st["self_eco_mode"]:
            st["message"] = "已开启「自研低能耗待机」：合盖/离席自动熄屏 + 空闲节能核(E-Core) + 降频轮询，不改系统低电量模式，工作不停。"
        elif lid_now:
            st["message"] = "已开启合盖不关机（合盖自动熄屏），收到手机任务自动运行。"
        elif st["caffeinate_running"]:
            st["message"] = "已开启自研低能耗息屏保活（熄屏后工作不停，不改系统低电量模式）。"
        else:
            st["ok"] = False
            st["message"] = "未能启动保活状态，请检查系统权限。"
        return st

    def disable(self, prompt_admin: bool = True) -> Dict[str, Any]:
        st_data = self._load_state()
        if self._is_macos():
            self._restore_backlight_if_dimmed(st_data)
        self._apply_eco_qos(st_data, eco=False)
        self._stop_caffeinate()
        cur_lid, cur_sys_lpm = self._read_pmset_flags()
        legacy_dirty = bool(cur_sys_lpm and st_data.get("orig_lowpowermode") is False)

        admin_note = ""
        admin_cancelled = False
        if self._is_macos() and (cur_lid or legacy_dirty):
            ok_pm, msg = self._apply_pmset(
                disable_sleep=False if cur_lid else None,
                restore_legacy_low_power_off=legacy_dirty,
                prompt_admin=prompt_admin,
            )
            if not ok_pm:
                if msg == "cancelled":
                    admin_cancelled = True
                    admin_note = "已停止保活与自研省电策略，但未授权恢复合盖休眠，请再点一次关闭。"
                else:
                    admin_note = msg

        st_data["active_jobs"] = {}
        st_data["last_work_ts"] = 0.0
        st_data["gui_ready"] = False
        st_data["manual_screen_off"] = False
        if not self._read_sleep_disabled():
            st_data["enabled_by_bridge"] = False
            if not self._read_lowpowermode():
                st_data.pop("orig_lowpowermode", None)
        self._save_state(st_data)

        st = self.status()
        st["admin_cancelled"] = admin_cancelled
        if admin_note:
            st["message"] = admin_note
            st["ok"] = not st["lid_close_awake"]
        else:
            st["message"] = "已关闭「息屏不关机」与自研低能耗策略，恢复 MacBook 正常休眠。"
        return st
