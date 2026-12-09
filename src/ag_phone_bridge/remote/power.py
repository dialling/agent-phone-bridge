from __future__ import annotations

import ctypes
import ctypes.util
import getpass
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


POWER_HELPER_PATH = Path("/usr/local/libexec/ag-phone-pmset")
SUDOERS_HELPER_PATH = Path("/etc/sudoers.d/ag-phone-pmset")

POWER_HELPER_SCRIPT = """#!/bin/bash
set -euo pipefail
CMD="${1:-}"
ARG="${2:-}"
case "$CMD" in
  disablesleep-on)
    exec /usr/bin/pmset -a disablesleep 1
    ;;
  disablesleep-off)
    exec /usr/bin/pmset -a disablesleep 0
    ;;
  enable-wake-network)
    exec /usr/bin/pmset -a womp 1 tcpkeepalive 1
    ;;
  schedule-wake)
    if [[ ! "$ARG" =~ ^[0-9]{2,4}$ ]]; then
      echo "invalid wake seconds" >&2
      exit 2
    fi
    SEC="$ARG"
    if (( SEC < 30 )); then SEC=30; fi
    if (( SEC > 1800 )); then SEC=1800; fi
    TARGET=$(/bin/date -v+"${SEC}"S '+%m/%d/%y %H:%M:%S')
    /usr/bin/pmset schedule cancelall >/dev/null 2>&1 || true
    exec /usr/bin/pmset schedule wake "$TARGET"
    ;;
  cancel-wake)
    exec /usr/bin/pmset schedule cancelall
    ;;
  clear-legacy-lpm)
    exec /usr/bin/pmset -a lowpowermode 0
    ;;
  *)
    echo "unknown command: $CMD" >&2
    exit 2
    ;;
esac
"""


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


def parse_pmset_battery(batt_output: str) -> Dict[str, Any]:
    """Parse `pmset -g batt` output into `{on_battery, battery_percent, charging}`."""
    txt = batt_output or ""
    on_battery = "Battery Power" in txt
    charging = ("charging;" in txt.lower() and "discharging;" not in txt.lower()) or "AC Power" in txt
    pct: Optional[int] = None
    m = re.search(r"(\d{1,3})%", txt)
    if m:
        pct = max(0, min(100, int(m.group(1))))
    return {"on_battery": on_battery, "battery_percent": pct, "charging": charging}


def get_battery_info() -> Dict[str, Any]:
    """Read live AC vs Battery power source and battery percentage on macOS."""
    if platform.system() != "Darwin":
        return {"on_battery": False, "battery_percent": None, "charging": True}
    pmset = shutil.which("pmset") or "/usr/bin/pmset"
    if not Path(pmset).exists():
        return {"on_battery": False, "battery_percent": None, "charging": True}
    try:
        proc = subprocess.run([pmset, "-g", "batt"], capture_output=True, text=True, timeout=1.5)
        if proc.returncode == 0:
            return parse_pmset_battery(proc.stdout)
    except Exception:
        pass
    return {"on_battery": False, "battery_percent": None, "charging": True}


def detect_energy_hogs(ignore_pids: Optional[set[int]] = None) -> List[Dict[str, Any]]:
    """Inspect `pmset -g assertions` to detect third-party apps blocking sleep/display sleep."""
    if platform.system() != "Darwin":
        return []
    pmset = shutil.which("pmset") or "/usr/bin/pmset"
    if not Path(pmset).exists():
        return []
    skip_procs = {"powerd", "windowserver", "kernel", "bluetoothd", "mds_stores", "backupd", "corebrightnessd"}
    skip_pids = ignore_pids or set()
    hogs: List[Dict[str, Any]] = []
    seen: set[Tuple[int, str]] = set()
    try:
        proc = subprocess.run([pmset, "-g", "assertions"], capture_output=True, text=True, timeout=1.5)
        if proc.returncode != 0:
            return []
        for line in proc.stdout.splitlines():
            m = re.match(
                r"^\s*pid\s+(\d+)\(([^)]+)\):\s+\[[^\]]+\]\s+(\d+:\d+:\d+)\s+(\S+)\s+named:\s+\"([^\"]*)\"",
                line,
            )
            if not m:
                continue
            pid = int(m.group(1))
            name = m.group(2).strip()
            duration = m.group(3).strip()
            atype = m.group(4).strip()
            reason = m.group(5).strip()
            if pid in skip_pids or name.lower() in skip_procs:
                continue
            if atype not in {
                "NoIdleSleepAssertion",
                "NoDisplaySleepAssertion",
                "PreventUserIdleSystemSleep",
                "PreventUserIdleDisplaySleep",
                "PreventSystemSleep",
            }:
                continue
            key = (pid, atype)
            if key in seen:
                continue
            seen.add(key)
            hogs.append({"pid": pid, "name": name, "type": atype, "duration": duration, "reason": reason})
    except Exception:
        pass
    return hogs[:12]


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
    """Force the macOS display asleep immediately (0W panel draw; no admin needed)."""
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


def sleep_system_now() -> bool:
    """Enter TRUE macOS Hardware Deep Sleep (~0.22W; freezes GPU/Electron/games in RAM; no admin needed!)."""
    if platform.system() != "Darwin":
        return False
    pmset = shutil.which("pmset") or "/usr/bin/pmset"
    if not Path(pmset).exists():
        return False
    try:
        proc = subprocess.run([pmset, "sleepnow"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4.0)
        return proc.returncode == 0
    except Exception:
        return False


def set_process_eco_qos(pid: int, eco: bool) -> bool:
    """Switch a process between Apple Silicon Efficiency-core QoS (`eco=True`) and full P-core QoS (`eco=False`)."""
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


def estimate_standby_ratio(standby_mode: str, wake_interval_seconds: int, on_battery: bool = True) -> float:
    """Estimate standby battery life ratio vs native macOS sleep (0.25W baseline, 2.5W x 2.5s DarkWake pulse)."""
    if standby_mode == "deep_sleep":
        iv = max(30, int(wake_interval_seconds))
        avg_w = (iv * 0.25 + 2.5 * 2.5) / (iv + 2.5)
        return round(min(0.98, 0.25 / avg_w), 2)
    return 0.12 if on_battery else 1.0


class KeepAwakeManager:
    """True Hardware Deep-Sleep + On-Demand Wake manager for MacBook remote AI workflows.

    Achieves >= 85%–93% of original MacBook standby battery life (~0.28W average, ~4–5% drain over
    an 8-hour night!) while NEVER enabling macOS system Low Power Mode (`pmset lowpowermode 1`):

      - **When IDLE on Battery (`standby_mode="deep_sleep"`, default)**:
          1. Releases ALL `caffeinate` assertions (zero zombies: active work always uses `caffeinate -w <gw_pid>`).
          2. Keeps `SleepDisabled = 0` so macOS genuinely freezes GPU, WindowServer, Electron, and games in RAM (~0.22W!).
          3. Schedules periodic headless `DarkWake` mailbox checks (every `wake_interval_seconds`, default 180s -> 91% native standby)
             via a strictly-scoped user-authorized helper `/usr/local/libexec/ag-phone-pmset`, AND enables `womp=1 tcpkeepalive=1`.
          4. Calls `pmset sleepnow` to enter real hardware deep sleep!
      - **When a Phone Task Arrives (via DarkWake Cloud Mailbox pull or LAN/WoL)**:
          1. Immediately breaks out of deep sleep -> `disablesleep-on` (ONLY for the active task!) + `caffeinate -i -m -s -w <gw_pid>`
             + full P-core performance (`taskpolicy -B`). Display stays OFF (or 0% backlight in `gui_ready` mode).
          2. Runs the AI task to 100% completion and returns results to the phone.
          3. After `work_cooldown_seconds` idle -> releases `caffeinate`, sets `disablesleep-off`, schedules next DarkWake,
             and returns right back to ~0.22W hardware deep sleep!
      - **On AC Power (plugged in)**:
          Automatically keeps 0-second instant responsiveness (screen off / 0% backlight when lid closed).
      - **Battery Guard (`instant` mode safety net)**:
          Even if user explicitly selects `instant` (0s awake standby) on battery, automatically transitions to
          `deep_sleep` when battery <= 25% or idle > 60 minutes so the MacBook NEVER drains dead overnight.
    """

    def __init__(
        self,
        workspace_root: Path,
        work_cooldown_seconds: float = 60.0,
        idle_screen_off_seconds: float = 180.0,
        wake_interval_seconds: int = 180,
        sleep_after_idle_seconds: float = 120.0,
        battery_guard_percent: int = 25,
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.state_dir = self.workspace_root / ".harness"
        self.pid_path = self.state_dir / "keep_awake.pid"
        self.state_path = self.state_dir / "power_state.json"
        self.work_cooldown_seconds = float(work_cooldown_seconds)
        self.idle_screen_off_seconds = float(idle_screen_off_seconds)
        self.default_wake_interval_seconds = max(30, min(1800, int(wake_interval_seconds)))
        self.sleep_after_idle_seconds = float(sleep_after_idle_seconds)
        self.battery_guard_percent = int(battery_guard_percent)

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
        """Record the long-running gateway PID so caffeinate `-w` auto-exits & QoS targets it."""
        target = int(pid or os.getpid())
        if target <= 1:
            return
        st_data = self._load_state()
        if st_data.get("gateway_pid") != target:
            st_data["gateway_pid"] = target
            self._save_state(st_data)

    def recommended_poll_ms_fast(self) -> int:
        st_data = self._load_state()
        if not st_data.get("enabled_by_bridge") or not st_data.get("eco_mode", True):
            return 700
        if st_data.get("eco_throttled") and not self._prune_active_jobs(st_data):
            return 2500
        return 700

    # ------------------------------------------------------------------
    # Strictly-Scoped User-Authorized Power Helper (`/usr/local/libexec/ag-phone-pmset`)
    # ------------------------------------------------------------------
    def is_deep_sleep_helper_installed(self) -> bool:
        if not self._is_macos():
            return False
        return POWER_HELPER_PATH.exists() and SUDOERS_HELPER_PATH.exists()

    def install_deep_sleep_helper(self, prompt_admin: bool = True) -> Tuple[bool, str]:
        """Install root-owned strictly-scoped power helper via ONE native macOS Touch ID admin prompt."""
        if not self._is_macos():
            return False, "当前系统非 macOS，硬件深度休眠调度仅适用于 MacBook。"
        if self.is_deep_sleep_helper_installed():
            return True, ""
        if not prompt_admin:
            return False, "需要一次本机 Touch ID 管理员授权以启用硬件深度休眠按需唤醒。"

        user = getpass.getuser()
        if not re.fullmatch(r"[A-Za-z0-9._-]+", user):
            return False, "无法识别当前系统用户名。"

        import base64

        script_b64 = base64.b64encode(POWER_HELPER_SCRIPT.encode("utf-8")).decode("ascii")
        sudoers_line = f"{user} ALL=(root) NOPASSWD: {POWER_HELPER_PATH}\n"
        sudoers_b64 = base64.b64encode(sudoers_line.encode("utf-8")).decode("ascii")

        shell_cmd = (
            f"mkdir -p /usr/local/libexec /etc/sudoers.d && "
            f"printf '%s' '{script_b64}' | /usr/bin/base64 -d > {POWER_HELPER_PATH} && "
            f"chown root:wheel {POWER_HELPER_PATH} && chmod 755 {POWER_HELPER_PATH} && "
            f"printf '%s' '{sudoers_b64}' | /usr/bin/base64 -d > {SUDOERS_HELPER_PATH}.tmp && "
            f"chown root:wheel {SUDOERS_HELPER_PATH}.tmp && chmod 440 {SUDOERS_HELPER_PATH}.tmp && "
            f"/usr/sbin/visudo -cf {SUDOERS_HELPER_PATH}.tmp && "
            f"mv {SUDOERS_HELPER_PATH}.tmp {SUDOERS_HELPER_PATH} && "
            f"{POWER_HELPER_PATH} enable-wake-network"
        )
        if os.geteuid() == 0:
            proc = subprocess.run(["/bin/bash", "-c", shell_cmd], capture_output=True, text=True, timeout=15.0)
            return proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()

        osascript = shutil.which("osascript") or "/usr/bin/osascript"
        if not Path(osascript).exists():
            return False, "未找到 osascript。"
        prompt_msg = "万物协同需要一次授权以安装深度休眠唤醒助手（空闲自动进 ~0.25W 真休眠，有手机任务自动唤醒，不改系统低电量模式）"
        escaped_cmd = shell_cmd.replace("\\", "\\\\").replace('"', '\\"')
        osa_script = f'do shell script "{escaped_cmd}" with prompt "{prompt_msg}" with administrator privileges'
        try:
            proc = subprocess.run([osascript, "-e", osa_script], capture_output=True, text=True, timeout=90.0)
            if proc.returncode == 0:
                return True, ""
            err = (proc.stderr or proc.stdout or "").strip()
            if "-128" in err or "User canceled" in err or "用户已取消" in err:
                return False, "cancelled"
            return False, err[:240] or "管理员授权失败"
        except subprocess.TimeoutExpired:
            return False, "授权弹窗超时"
        except Exception as exc:
            return False, str(exc)

    def _run_power_helper(self, subcmd: str, arg: Optional[str] = None) -> Tuple[bool, str]:
        """Run one of the 6 strictly-scoped subcommands via passwordless sudo helper (if installed)."""
        if not self._is_macos():
            return False, "non-macos"
        if not self.is_deep_sleep_helper_installed():
            return False, "helper_not_installed"
        cmd = ["/usr/bin/sudo", "-n", str(POWER_HELPER_PATH), subcmd]
        if arg is not None:
            cmd.append(str(arg))
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5.0)
            return proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()
        except Exception as exc:
            return False, str(exc)

    def _schedule_darkwake(self, seconds: int) -> bool:
        sec = max(30, min(1800, int(seconds)))
        ok, _ = self._run_power_helper("schedule-wake", str(sec))
        return ok

    def _cancel_darkwake(self) -> bool:
        ok, _ = self._run_power_helper("cancel-wake")
        return ok

    # ------------------------------------------------------------------
    # Eco QoS & Zero-Leak Caffeinate Management
    # ------------------------------------------------------------------
    def _eco_target_pids(self, st_data: Dict[str, Any]) -> List[int]:
        pids: List[int] = []
        gw_pid = st_data.get("gateway_pid")
        if isinstance(gw_pid, int) and gw_pid > 1:
            pids.append(gw_pid)
        cur = os.getpid()
        if cur > 1 and not pids:
            pids.append(cur)
        return pids

    def _apply_eco_qos(self, st_data: Dict[str, Any], eco: bool) -> bool:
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
        """Apply macOS `pmset` changes safely; prefers installed helper (0 prompts) and NEVER enables `lowpowermode 1`."""
        if not self._is_macos():
            return False, "当前系统非 macOS，合盖电源策略仅适用于 MacBook。"

        # Fast path: use strictly-scoped passwordless helper if already authorized!
        if self.is_deep_sleep_helper_installed():
            ok_all = True
            err_msg = ""
            if disable_sleep is not None:
                ok_d, msg_d = self._run_power_helper("disablesleep-on" if disable_sleep else "disablesleep-off")
                if not ok_d:
                    ok_all, err_msg = False, msg_d
            if restore_legacy_low_power_off and ok_all:
                ok_l, msg_l = self._run_power_helper("clear-legacy-lpm")
                if not ok_l:
                    ok_all, err_msg = False, msg_l
            if ok_all:
                return True, ""
            if not prompt_admin:
                return False, err_msg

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
            prompt_msg = "万物协同需要授权以在执行任务期间保持合盖不休眠（空闲时自动释放进入深度休眠，不改系统低电量模式）"
        elif disable_sleep is False:
            prompt_msg = "万物协同需要授权以恢复 MacBook 原厂合盖休眠设置"
        else:
            prompt_msg = "万物协同需要授权以关闭旧版残留的系统低电量模式"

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

    def _start_caffeinate(self, *, light_only: bool = False, keep_gui_unlocked: bool = False) -> Optional[int]:
        """Spawn a single-slot zero-leak `caffeinate` process bound to `gateway_pid` via `-w`."""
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
            # Bind caffeinate lifecycle to live gateway/self PID via `-w` so zombies can NEVER leak!
            watch_pid = int(st_data.get("gateway_pid") or os.getpid())
            try:
                os.kill(watch_pid, 0)
            except OSError:
                watch_pid = os.getpid()
            cmd = [caff, *want_flags, "-w", str(watch_pid)]
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.pid_path.write_text(str(proc.pid), encoding="utf-8")
            st_data["caffeinate_flags"] = want_flags
            prev_pids = [int(p) for p in (st_data.get("tracked_caff_pids") or []) if isinstance(p, int)]
            prev_pids.append(proc.pid)
            st_data["tracked_caff_pids"] = prev_pids[-8:]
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
        """Stop tracked caffeinate AND sweep any previously tracked PIDs so zero assertions leak."""
        st_data = self._load_state()
        pids_to_kill: set[int] = set()
        cur = self._read_tracked_pid()
        if cur is not None:
            pids_to_kill.add(cur)
        for p in st_data.get("tracked_caff_pids") or []:
            if isinstance(p, int) and p > 1:
                pids_to_kill.add(p)

        stopped = False
        for pid in pids_to_kill:
            try:
                proc_chk = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, timeout=1.0)
                comm = (proc_chk.stdout or "").strip().lower()
                if comm and ("caffeinate" in comm or "systemd-inhibit" in comm or "sleep" in comm):
                    os.kill(pid, signal.SIGTERM)
                    stopped = True
            except Exception:
                pass
        try:
            if self.pid_path.exists():
                self.pid_path.unlink()
        except OSError:
            pass
        if "caffeinate_flags" in st_data or st_data.get("tracked_caff_pids"):
            st_data.pop("caffeinate_flags", None)
            st_data["tracked_caff_pids"] = []
            self._save_state(st_data)
        return stopped

    def _dim_backlight_zero(self, st_data: Dict[str, Any], reason: str = "lid_closed") -> bool:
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
            max_age = 300.0 if key.startswith("ag_") else 1800.0
            if age < max_age:
                out[key] = float(v)
        return out

    # ------------------------------------------------------------------
    # Active Work Escalation & True Hardware Deep Sleep Transitions
    # ------------------------------------------------------------------
    def notify_work_started(self, job_id: str) -> Dict[str, Any]:
        """Break out of Deep Sleep / E-core standby immediately to full performance without waking screen."""
        st_data = self._load_state()
        now = time.time()
        jobs = self._prune_active_jobs(st_data, now)
        jobs[job_id] = now
        st_data["active_jobs"] = jobs
        st_data["last_work_ts"] = now
        st_data["in_deep_sleep"] = False
        self._save_state(st_data)

        # Immediately promote bridge back to full P-core performance!
        self._apply_eco_qos(st_data, eco=False)

        gui_ready = bool(st_data.get("gui_ready", False))
        enabled_by_bridge = bool(st_data.get("enabled_by_bridge", False))
        lid_on, _ = self._read_pmset_flags()

        # In deep_sleep mode, temporarily assert disablesleep=1 ONLY while this work executes!
        if enabled_by_bridge and not lid_on and self.is_deep_sleep_helper_installed():
            self._cancel_darkwake()
            ok_d, _ = self._run_power_helper("disablesleep-on")
            if ok_d:
                lid_on = True

        if lid_on or enabled_by_bridge or self._read_tracked_pid() is not None:
            # Never pass `-u` — keep display dark while work runs at 100% performance!
            self._start_caffeinate(light_only=False, keep_gui_unlocked=gui_ready)
        return self.status()

    def notify_work_finished(self, job_id: str) -> Dict[str, Any]:
        """Mark a remote task done; `tick()` returns to True Hardware Deep Sleep after cooldown."""
        st_data = self._load_state()
        now = time.time()
        jobs = self._prune_active_jobs(st_data, now)
        jobs.pop(job_id, None)
        st_data["active_jobs"] = jobs
        st_data["last_work_ts"] = now
        self._save_state(st_data)
        return self.status()

    def enter_deep_sleep_now(self, *, manual: bool = True, wake_interval_seconds: Optional[int] = None) -> Dict[str, Any]:
        """Enter TRUE macOS Hardware Deep Sleep (~0.22W, freezes all heavy apps/GPU) with scheduled DarkWake."""
        st_data = self._load_state()
        now = time.time()
        wake_iv = max(30, min(1800, int(wake_interval_seconds or st_data.get("wake_interval_seconds") or self.default_wake_interval_seconds)))
        st_data["wake_interval_seconds"] = wake_iv
        st_data["standby_mode"] = "deep_sleep"
        st_data["enabled_by_bridge"] = True
        st_data["eco_mode"] = True
        st_data["in_deep_sleep"] = True
        st_data["manual_deep_sleep"] = bool(manual)
        st_data["last_sleep_enter_ts"] = now

        # 1. Release ALL caffeinate assertions & park gateway on E-cores
        self._stop_caffeinate()
        self._apply_eco_qos(st_data, eco=True)
        if st_data.get("dimmed_by_bridge"):
            # Restore saved brightness value BEFORE hardware sleep so display wakes normally later
            self._restore_backlight_if_dimmed(st_data)

        # 2. Ensure SleepDisabled = 0 so macOS ACTUALLY enters hardware S0ix sleep!
        scheduled = False
        if self._is_macos():
            if self.is_deep_sleep_helper_installed():
                self._run_power_helper("disablesleep-off")
                scheduled = self._schedule_darkwake(wake_iv)
                if scheduled:
                    st_data["last_darkwake_arm_ts"] = now
            elif self._read_sleep_disabled():
                self._apply_pmset(disable_sleep=False, prompt_admin=False)
            self._save_state(st_data)
            slept = sleep_system_now()
        else:
            self._save_state(st_data)
            slept = False

        st = self.status()
        st["entered_deep_sleep"] = slept
        st["darkwake_scheduled"] = scheduled
        st["message"] = (
            f"已进入真·硬件深度休眠（~0.25W，约原待机时长 {int(st['estimated_standby_ratio'] * 100)}%）；每 {wake_iv} 秒静默呼吸查收任务，有任务立即全速唤醒。"
            if scheduled
            else "已进入真·硬件休眠（~0.25W）；点「授权深度唤醒」可启用定时静默呼吸查收手机任务。"
        )
        return st

    def on_system_wake_check(self, *, has_pending_work: bool, now: Optional[float] = None) -> Dict[str, Any]:
        """Called by gateway immediately after waking from Hardware Deep Sleep & checking Cloud/Local mailbox."""
        ts_now = now if now is not None else time.time()
        st_data = self._load_state()
        if not st_data.get("enabled_by_bridge") or st_data.get("standby_mode", "deep_sleep") != "deep_sleep":
            return {"action": "noop"}

        if has_pending_work:
            st_data["in_deep_sleep"] = False
            st_data["manual_deep_sleep"] = False
            self._save_state(st_data)
            return {"action": "woke_for_work"}

        # No tasks found on this DarkWake pulse! If lid is closed (even from physical lid shut!) or manual sleep, re-arm & go RIGHT BACK to sleep!
        batt = get_battery_info() if self._is_macos() else {"on_battery": False}
        lid_closed = is_lid_closed() if self._is_macos() else False
        jobs = self._prune_active_jobs(st_data, ts_now)
        if not jobs and (lid_closed or st_data.get("in_deep_sleep") or st_data.get("manual_deep_sleep")):
            if lid_closed or (batt.get("on_battery") and st_data.get("manual_deep_sleep")):
                wake_iv = int(st_data.get("wake_interval_seconds") or self.default_wake_interval_seconds)
                self.enter_deep_sleep_now(manual=bool(st_data.get("manual_deep_sleep")), wake_interval_seconds=wake_iv)
                return {"action": "returned_to_deep_sleep", "next_wake_seconds": wake_iv}

        # User physically opened the lid! Exit deep sleep cleanly.
        if not lid_closed:
            st_data["in_deep_sleep"] = False
            st_data["manual_deep_sleep"] = False
            self._save_state(st_data)
            self._cancel_darkwake()
            return {"action": "user_opened_lid"}
        return {"action": "stay_awake"}

    def screen_off_now(self, gui_ready: Optional[bool] = None) -> Dict[str, Any]:
        """Turn off or zero-backlight the screen IMMEDIATELY while work keeps running (no admin needed)."""
        st_data = self._load_state()
        if gui_ready is not None:
            st_data["gui_ready"] = bool(gui_ready)
        effective_gui = bool(st_data.get("gui_ready", False))
        st_data["eco_mode"] = True
        st_data["enabled_by_bridge"] = True

        lid_on, _ = self._read_pmset_flags()
        active_jobs = self._prune_active_jobs(st_data)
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
        st["message"] = (
            "已立即归零背光熄屏（桌面保持解锁、后台工作不停；轻触键鼠或开盖自动亮屏）。"
            if effective_gui
            else "已立即熄灭屏幕（后台工作不停；空闲后电池模式下将自动转入 ~0.25W 真·硬件深度休眠）。"
        )
        return st

    def wake_screen(self) -> Dict[str, Any]:
        st_data = self._load_state()
        st_data["manual_screen_off"] = False
        if self._is_macos():
            self._restore_backlight_if_dimmed(st_data)
        self._save_state(st_data)
        st = self.status()
        st["message"] = "已恢复屏幕亮度。"
        return st

    def set_eco_mode(
        self,
        enabled: bool,
        *,
        screen_off: bool = False,
        standby_mode: Optional[str] = None,
        wake_interval_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Configure self-managed standby strategy (`deep_sleep` vs `instant`) without touching system LPM."""
        st_data = self._load_state()
        st_data["eco_mode"] = bool(enabled)
        if standby_mode in {"deep_sleep", "instant"}:
            st_data["standby_mode"] = standby_mode
        if wake_interval_seconds is not None:
            st_data["wake_interval_seconds"] = max(30, min(1800, int(wake_interval_seconds)))

        if not enabled:
            st_data["manual_screen_off"] = False
            st_data["in_deep_sleep"] = False
            self._save_state(st_data)
            self._cancel_darkwake()
            self._apply_eco_qos(st_data, eco=False)
            if self._is_macos() and not is_lid_closed():
                self._restore_backlight_if_dimmed(st_data)
            st = self.status()
            st["message"] = "已暂停自研低能耗策略。"
            return st

        self._save_state(st_data)
        if screen_off:
            return self.screen_off_now()

        eff_mode = str(st_data.get("standby_mode") or "deep_sleep")
        wake_iv = int(st_data.get("wake_interval_seconds") or self.default_wake_interval_seconds)
        gui_ready = bool(st_data.get("gui_ready", False))
        active_jobs = self._prune_active_jobs(st_data)
        batt = get_battery_info() if self._is_macos() else {"on_battery": False}
        on_battery = bool(batt.get("on_battery", False))

        # Apply REAL macOS pmset transitions IMMEDIATELY on mode switch!
        if self._is_macos() and st_data.get("enabled_by_bridge"):
            if eff_mode == "instant":
                st_data["in_deep_sleep"] = False
                st_data["manual_deep_sleep"] = False
                self._cancel_darkwake()
                st_data.pop("last_darkwake_arm_ts", None)
                self._apply_pmset(disable_sleep=True, prompt_admin=False)
                self._start_caffeinate(light_only=not bool(active_jobs), keep_gui_unlocked=gui_ready)
                self._save_state(st_data)
            else:
                if on_battery and not active_jobs:
                    self._stop_caffeinate()
                    self._apply_pmset(disable_sleep=False, prompt_admin=False)
                    if self.is_deep_sleep_helper_installed() and self._schedule_darkwake(wake_iv):
                        st_data["last_darkwake_arm_ts"] = time.time()
                    self._save_state(st_data)
                else:
                    self._apply_pmset(disable_sleep=True, prompt_admin=False)

        if not active_jobs:
            self._apply_eco_qos(st_data, eco=True)
        st = self.status()
        if st["standby_mode"] == "deep_sleep":
            st["message"] = f"已开启真·深度休眠待机（合盖自动进 ~0.25W 真休眠，每 {wake_iv}s 硬件呼吸查收手机任务，约 {int(st['estimated_standby_ratio'] * 100)}% 原续航）。"
        elif st.get("disablesleep_active"):
            st["message"] = "已切换为极速合盖模式（合盖不断网、不断音乐、0 秒收消息；电量 ≤25% 自动转真休眠防关机）。"
        else:
            st["message"] = "已切换为极速模式（需点「授权合盖」才能合盖不断网/不断音乐）。"
        return st

    def restore_system_low_power_mode(self, prompt_admin: bool = True) -> Dict[str, Any]:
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
        st["message"] = "已恢复 macOS 系统原厂电量模式。"
        return st

    def tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Adaptive watchdog tick managing display off, E-core QoS, assertion shedding, and Hardware Deep Sleep."""
        ts_now = now if now is not None else time.time()
        lid_on, _ = self._read_pmset_flags()
        caff_on = self._read_tracked_pid() is not None
        st_data = self._load_state()
        enabled_by_bridge = bool(st_data.get("enabled_by_bridge", False))
        gui_ready = bool(st_data.get("gui_ready", False))
        eco_mode = bool(st_data.get("eco_mode", True))
        standby_mode = str(st_data.get("standby_mode") or "deep_sleep")
        wake_iv = int(st_data.get("wake_interval_seconds") or self.default_wake_interval_seconds)
        idle_threshold = float(st_data.get("idle_screen_off_seconds") or self.idle_screen_off_seconds)
        actions: list[str] = []

        if not (lid_on or caff_on or enabled_by_bridge):
            if self._is_macos() and st_data.get("dimmed_by_bridge") and not is_lid_closed():
                if self._restore_backlight_if_dimmed(st_data):
                    actions.append("brightness_restored")
            if st_data.get("eco_throttled"):
                if self._apply_eco_qos(st_data, eco=False):
                    actions.append("eco_qos_released")
            return {"active": False, "actions": actions, "next_tick_seconds": 3.0, "recommended_poll_ms": 700}

        lid_closed = False
        disp_asleep = False
        hid_idle: Optional[float] = None
        batt: Dict[str, Any] = {"on_battery": False, "battery_percent": None, "charging": True}
        if self._is_macos():
            lid_closed = is_lid_closed()
            disp_asleep = is_display_asleep()
            hid_idle = get_hid_idle_seconds()
            batt = get_battery_info()

            # Track lid-close timestamp for clean battery idle-to-deep-sleep transition
            if lid_closed:
                if not st_data.get("lid_closed_since_ts"):
                    st_data["lid_closed_since_ts"] = ts_now
                    self._save_state(st_data)
            else:
                if st_data.get("lid_closed_since_ts") or st_data.get("in_deep_sleep"):
                    st_data.pop("lid_closed_since_ts", None)
                    st_data["in_deep_sleep"] = False
                    st_data["manual_deep_sleep"] = False
                    self._save_state(st_data)

        jobs = self._prune_active_jobs(st_data, ts_now)
        if len(jobs) != len(st_data.get("active_jobs") or {}):
            st_data["active_jobs"] = jobs
            self._save_state(st_data)
        last_work = float(st_data.get("last_work_ts") or 0.0)
        idle_past_cooldown = not jobs and (last_work == 0.0 or (ts_now - last_work) >= self.work_cooldown_seconds)
        on_battery = bool(batt.get("on_battery", False))
        batt_pct = batt.get("battery_percent")

        # ------------------------------------------------------------------
        # TRUE HARDWARE DEEP SLEEP TRANSITION (when idle on Battery Power!)
        # ------------------------------------------------------------------
        lid_idle_sec = (ts_now - float(st_data.get("lid_closed_since_ts") or ts_now)) if lid_closed else 0.0
        battery_guard_triggered = (
            on_battery
            and standby_mode == "instant"
            and (
                (batt_pct is not None and batt_pct <= self.battery_guard_percent)
                or (lid_closed and lid_idle_sec >= 3600.0)
            )
        )
        should_deep_sleep = (
            self._is_macos()
            and eco_mode
            and on_battery
            and idle_past_cooldown
            and (standby_mode == "deep_sleep" or battery_guard_triggered)
            and (
                (lid_closed and lid_idle_sec >= min(30.0, self.sleep_after_idle_seconds))
                or (not lid_closed and hid_idle is not None and hid_idle >= max(idle_threshold, self.sleep_after_idle_seconds) and bool(st_data.get("manual_screen_off")))
            )
        )
        if should_deep_sleep:
            # Avoid rapid sleep loops (<15s since last sleep attempt)
            last_slp = float(st_data.get("last_sleep_enter_ts") or 0.0)
            if (ts_now - last_slp) >= 15.0:
                if battery_guard_triggered:
                    actions.append("battery_guard_deep_sleep")
                self._stop_caffeinate()
                self._apply_eco_qos(st_data, eco=True)
                if st_data.get("dimmed_by_bridge"):
                    self._restore_backlight_if_dimmed(st_data)
                if self.is_deep_sleep_helper_installed():
                    if lid_on:
                        self._run_power_helper("disablesleep-off")
                    if self._schedule_darkwake(wake_iv):
                        actions.append("darkwake_scheduled")
                elif lid_on:
                    self._apply_pmset(disable_sleep=False, prompt_admin=False)
                st_data["in_deep_sleep"] = True
                st_data["last_sleep_enter_ts"] = ts_now
                self._save_state(st_data)
                if sleep_system_now():
                    actions.append("entered_deep_sleep")
                return {
                    "active": True,
                    "actions": actions,
                    "next_tick_seconds": 6.0,
                    "recommended_poll_ms": 2500,
                }

        # ------------------------------------------------------------------
        # Display & Backlight Control (AC Power / Active Work / Instant Mode)
        # ------------------------------------------------------------------
        if self._is_macos():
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
                            if self._restore_backlight_if_dimmed(st_data):
                                actions.append("brightness_restored")
                        else:
                            grace_passed = (not manual_off) or ((ts_now - manual_ts) >= 2.5)
                            if grace_passed and hid_idle is not None and hid_idle < 1.8:
                                if self._restore_backlight_if_dimmed(st_data):
                                    actions.append("brightness_restored")
                    elif eco_mode and hid_idle is not None and hid_idle >= idle_threshold:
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

        # ------------------------------------------------------------------
        # E-Core QoS & Assertion Shedding (NEVER hold idle disablesleep/caffeinate in deep_sleep on battery!)
        # ------------------------------------------------------------------
        if idle_past_cooldown:
            if eco_mode:
                if self._apply_eco_qos(st_data, eco=True):
                    actions.append("eco_qos_enabled")
            elif st_data.get("eco_throttled"):
                if self._apply_eco_qos(st_data, eco=False):
                    actions.append("eco_qos_released")

            # In deep_sleep mode on battery: ensure disablesleep=0, 0 caffeinate, AND pre-arm rolling RTC DarkWake BEFORE lid-close!
            if standby_mode == "deep_sleep" and on_battery:
                if caff_on and self._stop_caffeinate():
                    actions.append("entered_standby")
                if lid_on and self.is_deep_sleep_helper_installed():
                    if self._run_power_helper("disablesleep-off")[0]:
                        actions.append("released_disablesleep")
                if self._is_macos() and self.is_deep_sleep_helper_installed():
                    last_arm = float(st_data.get("last_darkwake_arm_ts") or 0.0)
                    if (ts_now - last_arm) >= max(45.0, wake_iv * 0.55):
                        if self._schedule_darkwake(wake_iv):
                            st_data["last_darkwake_arm_ts"] = ts_now
                            self._save_state(st_data)
                            actions.append("darkwake_prearmed")
            elif standby_mode == "instant" and not battery_guard_triggered and not lid_on and self._is_macos() and self.is_deep_sleep_helper_installed():
                if self._run_power_helper("disablesleep-on")[0]:
                    lid_on = True
                    actions.append("enforced_instant_disablesleep")
            elif lid_on:
                if gui_ready:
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
            if st_data.get("eco_throttled"):
                if self._apply_eco_qos(st_data, eco=False):
                    actions.append("eco_qos_released")

        dimmed_now = bool(st_data.get("dimmed_by_bridge", False))
        steady_eco_standby = eco_mode and idle_past_cooldown and (lid_closed or disp_asleep or dimmed_now)
        if not lid_closed and dimmed_now:
            next_tick = 1.5
            rec_poll_ms = 2000 if idle_past_cooldown else 700
        elif steady_eco_standby:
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
        batt = get_battery_info() if sys_name == "Darwin" else {"on_battery": False, "battery_percent": None, "charging": True}
        helper_ok = self.is_deep_sleep_helper_installed()

        st_data = self._load_state()
        gui_ready = bool(st_data.get("gui_ready", False))
        eco_mode = bool(st_data.get("eco_mode", True))
        eco_throttled = bool(st_data.get("eco_throttled", False))
        standby_mode = str(st_data.get("standby_mode") or "deep_sleep")
        wake_iv = int(st_data.get("wake_interval_seconds") or self.default_wake_interval_seconds)
        dimmed = bool(st_data.get("dimmed_by_bridge", False))
        enabled_by_bridge = bool(st_data.get("enabled_by_bridge", False))
        legacy_sys_lpm_dirty = bool(sys_lpm and st_data.get("orig_lowpowermode") is False)
        idle_threshold = float(st_data.get("idle_screen_off_seconds") or self.idle_screen_off_seconds)
        on_battery = bool(batt.get("on_battery", False))
        batt_pct = batt.get("battery_percent")

        now = time.time()
        active_jobs = self._prune_active_jobs(st_data, now)
        last_work = float(st_data.get("last_work_ts") or 0.0)
        in_cooldown = last_work > 0.0 and (now - last_work) < self.work_cooldown_seconds
        light_flags = ["-d", "-i"] if gui_ready else ["-i"]
        working = bool(active_jobs) or (caff_on and in_cooldown and st_data.get("caffeinate_flags") != light_flags)

        enabled = enabled_by_bridge or caff_on or lid_on
        self_eco_active = bool(enabled and eco_mode)
        display_off = bool(disp_asleep or dimmed or (brightness is not None and brightness <= 0.01))
        steady_eco = self_eco_active and (not working) and (lid_closed or display_off)
        est_ratio = estimate_standby_ratio(standby_mode if self_eco_active else "instant", wake_iv, on_battery=on_battery)
        hogs = detect_energy_hogs({pid} if pid else set()) if (sys_name == "Darwin" and enabled) else []

        strategies: List[str] = []
        if enabled:
            if standby_mode == "deep_sleep" and self_eco_active:
                strategies.append(f"真·硬件深度休眠(~{int(est_ratio * 100)}%原续航)")
                strategies.append(f"每{wake_iv}s静默呼吸查任务")
                strategies.append("有任务秒切全速执行")
                strategies.append("空闲零caffeinate/冻结后台耗电应用")
            else:
                strategies.append("0%背光黑屏(GUI解锁)" if gui_ready else "屏幕熄灭(0W显示)")
                strategies.append("节能核待机(E-Core)" if eco_throttled else "极速秒醒待机")
                strategies.append("低电量≤25%自动转真休眠")
            strategies.append("不改动系统低电量模式")

        if enabled:
            if working:
                power_phase = "working"
                mode = "lid_gui_ready" if gui_ready else "lid_low_power"
                label = "唤醒全速工作中"
                detail = f"正在全速处理 {max(1, len(active_jobs))} 个任务（屏幕熄灭、已解除节能限频）；完成后自动回落 ~0.25W 硬件深度休眠。"
            elif standby_mode == "deep_sleep" and self_eco_active:
                power_phase = "deep_sleep" if st_data.get("in_deep_sleep") else "standby"
                mode = "lid_gui_ready" if gui_ready else "lid_low_power"
                if on_battery:
                    label = f"深度休眠待机 · ~{int(est_ratio * 100)}%原续航"
                    detail = (
                        f"电池模式空闲自动进 ~0.25W 真·硬件休眠（冻结所有高耗电应用与 GPU），"
                        f"每 {wake_iv} 秒静默呼吸查收手机任务，有任务立即全速唤醒执行，绝不改系统低电量模式。"
                    )
                else:
                    label = f"插电极速 · 拔电自动深度休眠"
                    detail = (
                        f"当前外接电源保持 0 秒极速响应；拔掉电源合盖后自动转入 ~0.25W 硬件深度休眠（约 {int(est_ratio * 100)}% 原待机时长）。"
                    )
            elif lid_on:
                power_phase = "standby"
                mode = "lid_gui_ready" if gui_ready else ("lid_low_power" if self_eco_active else "lid_close")
                label = "合盖黑屏 · GUI 可用" if gui_ready else "极速秒醒待机"
                detail = "合盖不休眠且屏幕熄灭（0 秒响应）；电池电量 ≤25% 或空闲超 1 小时将自动转真·深度休眠防止掉电关机。"
            else:
                power_phase = "standby"
                mode = "screen_off"
                label = "息屏保活中"
                detail = "息屏期间工作不停；授权「深度休眠助手」可实现合盖真休眠 + 定时静默呼吸唤醒。"
        else:
            power_phase = "off"
            mode = "off"
            label = "未开启"
            detail = "开启后空闲自动进真·硬件深度休眠（≥85% 原待机时长），收到手机任务自动全速唤醒执行，不改系统低电量模式。"

        return {
            "ok": True,
            "supported": supported,
            "platform": sys_name,
            "enabled": enabled,
            "caffeinate_running": caff_on,
            "caffeinate_pid": pid,
            "lid_close_awake": lid_on or (enabled and helper_ok),
            "disablesleep_active": lid_on,
            "deep_sleep_helper_installed": helper_ok,
            "darkwake_armed": bool(
                helper_ok
                and standby_mode == "deep_sleep"
                and float(st_data.get("last_darkwake_arm_ts") or 0.0) > 0.0
                and (now - float(st_data.get("last_darkwake_arm_ts") or 0.0)) < (wake_iv + 60)
            ),
            "standby_mode": standby_mode,
            "wake_interval_seconds": wake_iv,
            "estimated_standby_ratio": est_ratio,
            "on_battery": on_battery,
            "battery_percent": batt_pct,
            "energy_hogs": hogs,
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
            "recommended_watchdog_seconds": 6.0 if steady_eco else 2.0,
            "recommended_poll_ms": 2500 if steady_eco else 700,
            "energy_strategies": strategies,
            "power_phase": power_phase,
            "active_work_jobs": len(active_jobs),
            "mode": mode,
            "label": label,
            "detail": detail,
            "warning": "放入密闭电脑包前请务必关闭，避免任务唤醒时机身发热。",
        }

    def enable(
        self,
        allow_lid_close: bool = True,
        prompt_admin: bool = True,
        low_power_mode: bool = True,
        gui_ready: Optional[bool] = None,
        screen_off_now: bool = False,
        standby_mode: Optional[str] = None,
        wake_interval_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Enable True Deep-Sleep On-Demand Wake (default) or Instant Awake; NEVER enables system Low Power Mode."""
        st_data = self._load_state()
        cur_lid, cur_sys_lpm = self._read_pmset_flags()
        if gui_ready is not None:
            st_data["gui_ready"] = bool(gui_ready)
        effective_gui_ready = bool(st_data.get("gui_ready", False))
        st_data["eco_mode"] = bool(low_power_mode)
        if standby_mode in {"deep_sleep", "instant"}:
            st_data["standby_mode"] = standby_mode
        elif "standby_mode" not in st_data:
            st_data["standby_mode"] = "deep_sleep"
        eff_mode = str(st_data["standby_mode"])
        if wake_interval_seconds is not None:
            st_data["wake_interval_seconds"] = max(30, min(1800, int(wake_interval_seconds)))
        elif "wake_interval_seconds" not in st_data:
            st_data["wake_interval_seconds"] = self.default_wake_interval_seconds

        admin_note = ""
        admin_cancelled = False
        legacy_dirty = bool(cur_sys_lpm and st_data.get("orig_lowpowermode") is False)
        batt = get_battery_info() if self._is_macos() else {"on_battery": False}
        on_battery = bool(batt.get("on_battery", False))

        if allow_lid_close and self._is_macos():
            # For deep_sleep: install our one-time scoped helper (and keep SleepDisabled=0 on battery when idle!)
            if eff_mode == "deep_sleep" and not self.is_deep_sleep_helper_installed():
                ok_h, msg_h = self.install_deep_sleep_helper(prompt_admin=prompt_admin)
                if not ok_h:
                    if msg_h == "cancelled":
                        admin_cancelled = True
                        admin_note = "已开启本地省电保活（未授权深度休眠唤醒助手，再次点击可授权）。"
                    else:
                        admin_note = msg_h

            # Decide whether disablesleep should be 1 right now:
            # - In `deep_sleep` on battery with NO active jobs: keep `disablesleep = 0` so Mac truly sleeps!
            # - In `instant` mode OR on AC power: set `disablesleep = 1` for 0-second lid-closed responsiveness!
            active_jobs_now = self._prune_active_jobs(st_data)
            want_disablesleep = bool(active_jobs_now) or eff_mode == "instant" or (not on_battery)
            need_lid_change = (want_disablesleep and not cur_lid) or ((not want_disablesleep) and cur_lid)
            if need_lid_change or legacy_dirty:
                ok_pm, msg = self._apply_pmset(
                    disable_sleep=want_disablesleep if need_lid_change else None,
                    restore_legacy_low_power_off=legacy_dirty,
                    prompt_admin=prompt_admin and (not admin_cancelled),
                )
                if ok_pm and legacy_dirty:
                    st_data.pop("orig_lowpowermode", None)
                elif not ok_pm and not admin_note:
                    if msg == "cancelled":
                        admin_cancelled = True
                        admin_note = "已开启息屏低能耗（未授予系统合盖权限，再次点击可授权）。"
                    else:
                        admin_note = msg

        lid_now, _ = self._read_pmset_flags()
        st_data["enabled_by_bridge"] = True
        self._save_state(st_data)

        active_jobs = self._prune_active_jobs(st_data)
        if eff_mode == "deep_sleep" and on_battery and not active_jobs:
            # CRITICAL: Zero caffeinate assertions in deep_sleep standby on battery + pre-arm RTC DarkWake before lid-close!
            self._stop_caffeinate()
            if self._is_macos() and self.is_deep_sleep_helper_installed():
                if self._schedule_darkwake(int(st_data.get("wake_interval_seconds") or self.default_wake_interval_seconds)):
                    st_data["last_darkwake_arm_ts"] = time.time()
                    self._save_state(st_data)
        elif lid_now:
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
            if not (eff_mode == "deep_sleep" and on_battery):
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
        elif eff_mode == "deep_sleep":
            st["message"] = f"已开启「真·深度休眠待机」：空闲自动进 ~0.25W 真休眠（约 {int(st['estimated_standby_ratio'] * 100)}% 原待机时长），收到手机任务自动全速唤醒。"
        elif lid_now and effective_gui_ready:
            st["message"] = "已开启「合盖黑屏 · GUI 可用」（低电量 ≤25% 自动转真休眠防关机）。"
        elif lid_now:
            st["message"] = "已开启「极速秒醒待机」（0 秒响应，低电量 ≤25% 自动转真休眠防关机）。"
        else:
            st["message"] = "已开启息屏省电待机。"
        return st

    def disable(self, prompt_admin: bool = True) -> Dict[str, Any]:
        st_data = self._load_state()
        if self._is_macos():
            self._restore_backlight_if_dimmed(st_data)
            if self.is_deep_sleep_helper_installed():
                self._cancel_darkwake()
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
                    admin_note = "已停止保活与省电策略，但未授权恢复合盖休眠，请再点一次关闭。"
                else:
                    admin_note = msg

        st_data["active_jobs"] = {}
        st_data["last_work_ts"] = 0.0
        st_data["gui_ready"] = False
        st_data["manual_screen_off"] = False
        st_data["in_deep_sleep"] = False
        st_data["manual_deep_sleep"] = False
        st_data.pop("lid_closed_since_ts", None)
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
            st["message"] = "已关闭「息屏不关机」，恢复 MacBook 100% 原厂休眠策略。"
        return st
