from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
import time

_LAN_IP_CACHE: tuple[str, float] = ("", 0.0)
_MACHINE_NAME_CACHE: str = ""


def get_machine_name() -> str:
    """Return a clean, human-readable computer name (macOS ComputerName or hostname)."""
    global _MACHINE_NAME_CACHE
    if _MACHINE_NAME_CACHE:
        return _MACHINE_NAME_CACHE
    name = ""
    if platform.system() == "Darwin":
        scutil = shutil.which("scutil") or ("/usr/sbin/scutil" if os.path.exists("/usr/sbin/scutil") else None)
        if scutil:
            try:
                proc = subprocess.run(
                    [scutil, "--get", "ComputerName"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    name = proc.stdout.strip()
            except Exception:
                pass
    if not name:
        raw_host = socket.gethostname().strip()
        if raw_host.endswith(".local"):
            raw_host = raw_host[:-6]
        if raw_host.lower() not in {"", "bogon", "localhost"}:
            name = raw_host
    _MACHINE_NAME_CACHE = name or "My Computer"
    return _MACHINE_NAME_CACHE


def get_lan_ip(ttl_seconds: float = 30.0) -> str:
    """Return the host's primary LAN IPv4 address using stdlib socket with a short TTL cache."""
    global _LAN_IP_CACHE
    now = time.monotonic()
    cached_ip, ts = _LAN_IP_CACHE
    if cached_ip and (now - ts) < ttl_seconds:
        return cached_ip
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        ip = "127.0.0.1"
    _LAN_IP_CACHE = (ip, now)
    return ip
