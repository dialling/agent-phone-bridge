from __future__ import annotations

import socket
import time

_LAN_IP_CACHE: tuple[str, float] = ("", 0.0)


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
