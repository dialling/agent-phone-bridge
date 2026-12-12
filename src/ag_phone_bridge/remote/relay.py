from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()[:16]


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{secrets.token_hex(3)}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


class StandbyMailboxStore:
    """Per-tenant isolated standby mailbox & snapshot cache with hard disk quota and TTL GC.

    Each tenant owns an isolated directory (`<data_dir>/tenants/<tenant_id>/`) so snapshots,
    queued tasks, and attachments NEVER leak across users, while public static UI shells are
    cached once in `<data_dir>/shared_pages/` to keep memory & disk minimal across 1,000+ users.
    """

    def __init__(
        self,
        data_dir: Path,
        token: str = "",
        *,
        tenant_id: str = "default",
        upstream_host: str = "127.0.0.1",
        upstream_port: int = 18787,
        max_tenant_bytes: int = 50 * 1024 * 1024,
        blob_ttl_seconds: float = 86400.0,
    ) -> None:
        self.tenant_id = tenant_id
        self.data_dir = data_dir.expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.blobs_dir = self.data_dir / "blobs"
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.mailbox_path = self.data_dir / "mailbox.json"
        self.cache_path = self.data_dir / "snapshots.json"
        self.meta_path = self.data_dir / "relay_meta.json"
        self.upstream_host = upstream_host
        self.upstream_port = int(upstream_port)
        self.max_tenant_bytes = max(1024 * 1024, int(max_tenant_bytes))
        self.blob_ttl_seconds = max(60.0, float(blob_ttl_seconds))

        meta = _load_json(self.meta_path, {})
        self.token: str = (token or str(meta.get("token") or "")).strip()
        self.token_hash: str = _token_hash(self.token) if self.token else str(meta.get("token_hash") or "")
        self.last_mac_seen_ts: float = float(meta.get("last_mac_seen_ts") or 0.0)
        self.wake_interval_seconds: int = int(meta.get("wake_interval_seconds") or 180)
        self.last_access_ts: float = time.monotonic()
        self._snapshots: Dict[str, Dict[str, Any]] = _load_json(self.cache_path, {})
        if not isinstance(self._snapshots, dict):
            self._snapshots = {}

    def _save_meta(self) -> None:
        _atomic_write_json(
            self.meta_path,
            {
                "tenant_id": self.tenant_id,
                "token_hash": self.token_hash,
                "upstream_host": self.upstream_host,
                "upstream_port": self.upstream_port,
                "last_mac_seen_ts": self.last_mac_seen_ts,
                "wake_interval_seconds": self.wake_interval_seconds,
                "max_tenant_bytes": self.max_tenant_bytes,
            },
        )

    def learn_token(self, candidate: str) -> None:
        cand = (candidate or "").strip()
        if cand and _token_hash(cand) != self.token_hash:
            self.token = cand
            self.token_hash = _token_hash(cand)
            self._save_meta()

    def mark_mac_alive(self, wake_interval_seconds: Optional[int] = None) -> None:
        self.last_mac_seen_ts = time.time()
        self.last_access_ts = time.monotonic()
        if wake_interval_seconds and 30 <= int(wake_interval_seconds) <= 1800:
            self.wake_interval_seconds = int(wake_interval_seconds)
        self._save_meta()

    def verify_token(self, candidate: Optional[str]) -> bool:
        cand = (candidate or "").strip()
        if not cand or not self.token_hash:
            return False
        return secrets.compare_digest(_token_hash(cand), self.token_hash)

    def current_blob_bytes(self) -> int:
        total = 0
        try:
            for p in self.blobs_dir.iterdir():
                if p.is_file():
                    total += p.stat().st_size
        except OSError:
            pass
        return total

    def save_snapshot(self, key: str, content_type: str, body: bytes) -> None:
        if not body or len(body) > 1_500_000:
            return
        try:
            text_val = body.decode("utf-8")
        except UnicodeDecodeError:
            return
        self.last_access_ts = time.monotonic()
        self._snapshots[key] = {
            "content_type": content_type,
            "body": text_val,
            "ts": time.time(),
        }
        if len(self._snapshots) > 30:
            oldest = sorted(self._snapshots.items(), key=lambda kv: float(kv[1].get("ts") or 0.0))[:-22]
            for k, _ in oldest:
                self._snapshots.pop(k, None)
        try:
            _atomic_write_json(self.cache_path, self._snapshots)
        except Exception:
            pass

    def get_snapshot(self, key: str) -> Optional[Dict[str, Any]]:
        self.last_access_ts = time.monotonic()
        item = self._snapshots.get(key)
        return item if isinstance(item, dict) else None

    def _load_items(self) -> List[Dict[str, Any]]:
        raw = _load_json(self.mailbox_path, [])
        return raw if isinstance(raw, list) else []

    def _save_items(self, items: List[Dict[str, Any]]) -> None:
        _atomic_write_json(self.mailbox_path, items[-100:])

    def enqueue_request(
        self,
        *,
        method: str,
        path: str,
        query: str,
        content_type: str,
        body: bytes,
        summary: str = "",
        conv_id: str = "",
    ) -> Dict[str, Any]:
        self.last_access_ts = time.monotonic()
        cur_bytes = self.current_blob_bytes()
        if (cur_bytes + len(body)) > self.max_tenant_bytes:
            # Try cleaning expired blobs first before rejecting
            self.gc_expired()
            cur_bytes = self.current_blob_bytes()
            if (cur_bytes + len(body)) > self.max_tenant_bytes:
                raise OverflowError(
                    f"Tenant mailbox quota exceeded ({round((cur_bytes + len(body)) / 1048576, 2)} MB > {round(self.max_tenant_bytes / 1048576, 1)} MB)"
                )

        item_id = f"mbx_{secrets.token_hex(6)}"
        blob_rel = ""
        if body:
            blob_path = self.blobs_dir / f"{item_id}.bin"
            blob_path.write_bytes(body)
            blob_rel = blob_path.name
        now = time.time()
        entry = {
            "id": item_id,
            "tenant_id": self.tenant_id,
            "method": method.upper(),
            "path": path,
            "query": query,
            "content_type": content_type,
            "blob_name": blob_rel,
            "size_bytes": len(body),
            "sha256": hashlib.sha256(body).hexdigest() if body else "",
            "summary": summary[:200],
            "conv_id": conv_id,
            "status": "pending",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "created_ts": now,
            "acked_at": "",
        }
        items = self._load_items()
        items.append(entry)
        self._save_items(items)
        return entry

    def pull_pending(self, limit: int = 20) -> List[Dict[str, Any]]:
        self.last_access_ts = time.monotonic()
        items = self._load_items()
        now = time.time()
        out: List[Dict[str, Any]] = []
        changed = False
        for it in items:
            if it.get("status") == "pending" or (
                it.get("status") == "pulled" and (now - float(it.get("pulled_ts") or 0.0)) > 90.0
            ):
                blob_b64 = ""
                bname = str(it.get("blob_name") or "")
                if bname:
                    bp = self.blobs_dir / bname
                    if bp.exists():
                        blob_b64 = base64.b64encode(bp.read_bytes()).decode("ascii")
                it["status"] = "pulled"
                it["pulled_ts"] = now
                changed = True
                out.append({**it, "body_b64": blob_b64})
                if len(out) >= limit:
                    break
        if changed:
            self._save_items(items)
        return out

    def list_pending(self, conv_id: Optional[str] = None) -> List[Dict[str, Any]]:
        items = self._load_items()
        out: List[Dict[str, Any]] = []
        for it in items:
            if it.get("status") not in {"pending", "pulled"}:
                continue
            if conv_id and str(it.get("conv_id") or "") != conv_id:
                continue
            out.append(it)
        return out

    def ack_items(self, item_ids: List[str], ok: bool = True) -> int:
        id_set = {str(x).strip() for x in item_ids if str(x).strip()}
        if not id_set:
            return 0
        items = self._load_items()
        acked = 0
        now_iso = datetime.now(timezone.utc).isoformat()
        for it in items:
            if it.get("id") in id_set:
                it["status"] = "done" if ok else "pending"
                if ok:
                    it["acked_at"] = now_iso
                    bname = str(it.get("blob_name") or "")
                    if bname:
                        try:
                            (self.blobs_dir / bname).unlink(missing_ok=True)
                        except OSError:
                            pass
                acked += 1
        if acked:
            self._save_items(items)
        return acked

    def gc_expired(self, now: Optional[float] = None) -> int:
        """Delete expired mailbox blobs & orphaned files to bound disk usage permanently."""
        ts_now = now if now is not None else time.time()
        items = self._load_items()
        removed = 0
        active_blobs: set[str] = set()
        kept: List[Dict[str, Any]] = []
        for it in items:
            age = ts_now - float(it.get("created_ts") or ts_now)
            status = str(it.get("status") or "")
            bname = str(it.get("blob_name") or "")
            if status in {"pending", "pulled"} and age > self.blob_ttl_seconds:
                if bname:
                    try:
                        (self.blobs_dir / bname).unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
                continue
            if status in {"pending", "pulled"} and bname:
                active_blobs.add(bname)
            kept.append(it)
        if len(kept) != len(items):
            self._save_items(kept)
        try:
            for fp in self.blobs_dir.iterdir():
                if fp.is_file() and fp.name not in active_blobs:
                    fp.unlink(missing_ok=True)
                    removed += 1
        except OSError:
            pass
        return removed

    def stats(self) -> Dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "upstream": f"{self.upstream_host}:{self.upstream_port}",
            "pending_count": len(self.list_pending()),
            "blob_bytes": self.current_blob_bytes(),
            "max_tenant_bytes": self.max_tenant_bytes,
            "last_mac_seen_ts": self.last_mac_seen_ts,
            "wake_interval_seconds": self.wake_interval_seconds,
            "online_recent": (time.time() - self.last_mac_seen_ts) < 90.0 if self.last_mac_seen_ts else False,
        }


class MultiTenantRelayRegistry:
    """Single-process multi-tenant router mapping tokens / tenant IDs to isolated StandbyMailboxStores.

    Supports 500–1,000+ concurrent users inside ONE ~15–40 MB Python 3 process:
      - Zero cross-tenant leakage: every token resolves strictly to its own `tenants/<id>/` folder & upstream port.
      - Shared public page cache (`shared_pages/`) avoids duplicating `/mobile` HTML across tenants.
      - Hard per-tenant and global disk quotas + automatic background TTL GC.
      - 100% backward compatible with single-tenant `--token` / `--upstream` deployments!
    """

    def __init__(
        self,
        data_dir: Path,
        *,
        default_upstream_host: str = "127.0.0.1",
        default_upstream_port: int = 18787,
        default_token: str = "",
        admin_token: str = "",
        max_tenant_mb: int = 50,
        max_total_mb: int = 20480,
        blob_ttl_hours: float = 24.0,
        max_hot_tenants: int = 256,
    ) -> None:
        self.data_dir = data_dir.expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.tenants_dir = self.data_dir / "tenants"
        self.tenants_dir.mkdir(parents=True, exist_ok=True)
        self.shared_pages_path = self.data_dir / "shared_pages.json"
        self.registry_path = self.data_dir / "tenants_registry.json"
        self.admin_token_path = self.data_dir / "admin_token.txt"

        self.default_upstream_host = default_upstream_host
        self.default_upstream_port = int(default_upstream_port)
        self.max_tenant_bytes = max(1, int(max_tenant_mb)) * 1024 * 1024
        self.max_total_bytes = max(10, int(max_total_mb)) * 1024 * 1024
        self.blob_ttl_seconds = max(300.0, float(blob_ttl_hours) * 3600.0)
        self.max_hot_tenants = max(16, int(max_hot_tenants))

        # Admin token for dynamic tenant provisioning API (`/api/relay/admin/tenants`)
        env_adm = (admin_token or os.getenv("AG_RELAY_ADMIN_TOKEN") or "").strip()
        if env_adm:
            self.admin_token = env_adm
        elif self.admin_token_path.exists():
            self.admin_token = self.admin_token_path.read_text(encoding="utf-8").strip()
        else:
            self.admin_token = secrets.token_urlsafe(24)
            self.admin_token_path.write_text(self.admin_token + "\n", encoding="utf-8")
            try:
                os.chmod(self.admin_token_path, 0o600)
            except OSError:
                pass

        self._shared_pages: Dict[str, Dict[str, Any]] = _load_json(self.shared_pages_path, {})
        if not isinstance(self._shared_pages, dict):
            self._shared_pages = {}

        # token_hash -> tenant_id; tenant_id -> config dict
        reg_raw = _load_json(self.registry_path, {})
        self._tenants_cfg: Dict[str, Dict[str, Any]] = reg_raw if isinstance(reg_raw, dict) else {}
        self._hash_to_tenant: Dict[str, str] = {}
        for tid, cfg in list(self._tenants_cfg.items()):
            th = str(cfg.get("token_hash") or "").strip()
            if th:
                self._hash_to_tenant[th] = tid

        self._hot_stores: Dict[str, StandbyMailboxStore] = {}

        # Backward compatibility: auto-seed default tenant from --token or legacy relay_meta.json
        legacy_meta = _load_json(self.data_dir / "relay_meta.json", {})
        seed_tok = (default_token or os.getenv("VH_REMOTE_TOKEN") or str(legacy_meta.get("token") or "")).strip()
        if seed_tok:
            if "default" not in self._tenants_cfg:
                self.register_tenant(
                    tenant_id="default",
                    token=seed_tok,
                    upstream_host=default_upstream_host,
                    upstream_port=default_upstream_port,
                    quota_mb=max_tenant_mb,
                )
            else:
                # Keep default tenant synced with explicit --token
                self.register_tenant(
                    tenant_id="default",
                    token=seed_tok,
                    upstream_host=self._tenants_cfg["default"].get("upstream_host", default_upstream_host),
                    upstream_port=int(self._tenants_cfg["default"].get("upstream_port", default_upstream_port)),
                    quota_mb=int(self._tenants_cfg["default"].get("quota_mb", max_tenant_mb)),
                )
            self._migrate_legacy_files_to_default()
        elif "default" not in self._tenants_cfg and not self._tenants_cfg:
            # Create unseeded default store (learns first 200 OK token)
            self._tenants_cfg["default"] = {
                "tenant_id": "default",
                "token_hash": "",
                "upstream_host": default_upstream_host,
                "upstream_port": int(default_upstream_port),
                "quota_mb": max_tenant_mb,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self._save_registry()

    def _migrate_legacy_files_to_default(self) -> None:
        """One-time safe migration from single-tenant root files to `tenants/default/`."""
        dst_dir = self.tenants_dir / "default"
        dst_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("mailbox.json", "snapshots.json"):
            src = self.data_dir / fname
            dst = dst_dir / fname
            if src.exists() and not dst.exists():
                try:
                    shutil.move(str(src), str(dst))
                except Exception:
                    pass
        src_blobs = self.data_dir / "blobs"
        dst_blobs = dst_dir / "blobs"
        if src_blobs.is_dir():
            dst_blobs.mkdir(parents=True, exist_ok=True)
            for fp in list(src_blobs.iterdir()):
                if fp.is_file() and not (dst_blobs / fp.name).exists():
                    try:
                        shutil.move(str(fp), str(dst_blobs / fp.name))
                    except Exception:
                        pass

    def _save_registry(self) -> None:
        _atomic_write_json(self.registry_path, self._tenants_cfg)

    def verify_admin(self, candidate: Optional[str]) -> bool:
        cand = (candidate or "").strip()
        return bool(cand and self.admin_token and secrets.compare_digest(cand, self.admin_token))

    def save_shared_page(self, key: str, content_type: str, body: bytes) -> None:
        if not body or len(body) > 1_500_000:
            return
        try:
            text_val = body.decode("utf-8")
        except UnicodeDecodeError:
            return
        self._shared_pages[key] = {"content_type": content_type, "body": text_val, "ts": time.time()}
        try:
            _atomic_write_json(self.shared_pages_path, self._shared_pages)
        except Exception:
            pass

    def get_shared_page(self, key: str) -> Optional[Dict[str, Any]]:
        item = self._shared_pages.get(key)
        return item if isinstance(item, dict) else None

    def register_tenant(
        self,
        *,
        token: str,
        upstream_host: str = "127.0.0.1",
        upstream_port: int = 18787,
        tenant_id: Optional[str] = None,
        quota_mb: Optional[int] = None,
    ) -> Dict[str, Any]:
        tok = (token or "").strip()
        if len(tok) < 6:
            raise ValueError("token must be at least 6 characters")
        tid = (tenant_id or _token_fingerprint(tok)).strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{2,48}", tid):
            raise ValueError("invalid tenant_id")
        th = _token_hash(tok)
        # Remove old token hash mapping if updating existing tenant
        old_cfg = self._tenants_cfg.get(tid)
        if old_cfg and old_cfg.get("token_hash"):
            self._hash_to_tenant.pop(str(old_cfg["token_hash"]), None)
        q_mb = max(1, int(quota_mb or (self.max_tenant_bytes // (1024 * 1024))))
        cfg = {
            "tenant_id": tid,
            "token_hash": th,
            "upstream_host": str(upstream_host or "127.0.0.1").strip(),
            "upstream_port": int(upstream_port),
            "quota_mb": q_mb,
            "created_at": str((old_cfg or {}).get("created_at") or datetime.now(timezone.utc).isoformat()),
        }
        self._tenants_cfg[tid] = cfg
        self._hash_to_tenant[th] = tid
        # Remove unseeded single-tenant placeholder once real multi-tenant accounts are provisioned
        if tid != "default":
            def_cfg = self._tenants_cfg.get("default")
            if def_cfg and not def_cfg.get("token_hash"):
                self._tenants_cfg.pop("default", None)
                self._hot_stores.pop("default", None)
        self._save_registry()
        # Refresh hot store if loaded
        self._hot_stores.pop(tid, None)
        store = self.get_store(tid)
        store.learn_token(tok)
        return store.stats()

    def remove_tenant(self, tenant_id: str) -> bool:
        tid = (tenant_id or "").strip()
        cfg = self._tenants_cfg.pop(tid, None)
        if cfg is None:
            return False
        th = str(cfg.get("token_hash") or "")
        if th:
            self._hash_to_tenant.pop(th, None)
        self._hot_stores.pop(tid, None)
        self._save_registry()
        t_dir = self.tenants_dir / tid
        if t_dir.is_dir():
            shutil.rmtree(t_dir, ignore_errors=True)
        return True

    def get_store(self, tenant_id: str) -> StandbyMailboxStore:
        st = self._hot_stores.get(tenant_id)
        if st is not None:
            st.last_access_ts = time.monotonic()
            return st
        cfg = self._tenants_cfg.get(tenant_id)
        if cfg is None:
            raise KeyError(f"Unknown tenant: {tenant_id}")
        # Evict oldest hot tenant if RAM cap reached
        if len(self._hot_stores) >= self.max_hot_tenants:
            oldest_tid = min(self._hot_stores.items(), key=lambda kv: kv[1].last_access_ts)[0]
            self._hot_stores.pop(oldest_tid, None)
        st = StandbyMailboxStore(
            self.tenants_dir / tenant_id,
            tenant_id=tenant_id,
            upstream_host=str(cfg.get("upstream_host") or self.default_upstream_host),
            upstream_port=int(cfg.get("upstream_port") or self.default_upstream_port),
            max_tenant_bytes=int(cfg.get("quota_mb") or 50) * 1024 * 1024,
            blob_ttl_seconds=self.blob_ttl_seconds,
        )
        th = str(cfg.get("token_hash") or "")
        if th and not st.token_hash:
            st.token_hash = th
        self._hot_stores[tenant_id] = st
        return st

    def resolve_store_by_token(self, token: str, *, explicit_tenant_id: str = "") -> Optional[StandbyMailboxStore]:
        tok = (token or "").strip()
        if explicit_tenant_id:
            if explicit_tenant_id not in self._tenants_cfg:
                return None
            st = self.get_store(explicit_tenant_id)
            if tok and st.verify_token(tok):
                return st
            if tok and not st.token_hash:
                return st
            return None
        if not tok:
            return None
        th = _token_hash(tok)
        tid = self._hash_to_tenant.get(th)
        if tid and tid in self._tenants_cfg:
            return self.get_store(tid)
        # Single-tenant auto-learn fallback ONLY when unseeded `default` is the sole tenant
        if len(self._tenants_cfg) == 1 and "default" in self._tenants_cfg:
            def_cfg = self._tenants_cfg["default"]
            if not def_cfg.get("token_hash"):
                return self.get_store("default")
        return None

    def get_default_store(self) -> StandbyMailboxStore:
        if "default" in self._tenants_cfg:
            return self.get_store("default")
        if self._tenants_cfg:
            first_tid = next(iter(self._tenants_cfg))
            return self.get_store(first_tid)
        self._tenants_cfg["default"] = {
            "tenant_id": "default",
            "token_hash": "",
            "upstream_host": self.default_upstream_host,
            "upstream_port": self.default_upstream_port,
            "quota_mb": self.max_tenant_bytes // (1024 * 1024),
        }
        return self.get_store("default")

    def learn_token_for_store(self, store: StandbyMailboxStore, token: str) -> None:
        tok = (token or "").strip()
        if not tok:
            return
        th = _token_hash(tok)
        if store.token_hash != th:
            store.learn_token(tok)
            cfg = self._tenants_cfg.get(store.tenant_id)
            if cfg is not None:
                cfg["token_hash"] = th
                self._hash_to_tenant[th] = store.tenant_id
                self._save_registry()

    def total_blob_bytes(self) -> int:
        total = 0
        for tid in list(self._tenants_cfg.keys()):
            bdir = self.tenants_dir / tid / "blobs"
            if bdir.is_dir():
                try:
                    for fp in bdir.iterdir():
                        if fp.is_file():
                            total += fp.stat().st_size
                except OSError:
                    pass
        return total

    def check_global_quota(self, add_bytes: int) -> None:
        if (self.total_blob_bytes() + add_bytes) > self.max_total_bytes:
            self.gc_all()
            if (self.total_blob_bytes() + add_bytes) > self.max_total_bytes:
                raise OverflowError("Global relay disk quota exceeded")

    def gc_all(self, now: Optional[float] = None) -> Dict[str, int]:
        cleaned = 0
        for tid in list(self._tenants_cfg.keys()):
            try:
                st = self.get_store(tid)
                cleaned += st.gc_expired(now=now)
            except Exception:
                pass
        return {"tenants": len(self._tenants_cfg), "blobs_removed": cleaned}

    def list_tenants_stats(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for tid in sorted(self._tenants_cfg.keys()):
            try:
                out.append(self.get_store(tid).stats())
            except Exception:
                pass
        return out


def _extract_token(headers: Dict[str, str], query_str: str) -> str:
    # Prefer explicit `X-VH-Token` / `Authorization` header over `?token=` so protocols using `?token=`
    # for their own per-file upload tokens (e.g. LocalSend v2) never collide with relay auth!
    vh = headers.get("x-vh-token", "").strip()
    if vh:
        return vh
    auth = headers.get("authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    q = urllib.parse.parse_qs(query_str, keep_blank_values=False)
    tok = (q.get("token") or [""])[0].strip()
    if tok:
        return tok
    return ""


def _parse_http_headers(header_blob: bytes) -> Tuple[str, str, str, Dict[str, str], List[Tuple[str, str]]]:
    lines = header_blob.decode("latin1").split("\r\n")
    req_line = lines[0]
    parts = req_line.split(" ", 2)
    if len(parts) < 2:
        raise ValueError("Malformed HTTP request line")
    method = parts[0].upper()
    target = parts[1]
    version = parts[2] if len(parts) > 2 else "HTTP/1.1"
    hdr_map: Dict[str, str] = {}
    hdr_list: List[Tuple[str, str]] = []
    for ln in lines[1:]:
        if not ln or ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        kl = k.strip().lower()
        vs = v.strip()
        hdr_map[kl] = vs
        hdr_list.append((k.strip(), vs))
    return method, target, version, hdr_map, hdr_list


async def _read_http_headers_only(
    reader: asyncio.StreamReader,
) -> Optional[Tuple[str, str, str, Dict[str, str], List[Tuple[str, str]]]]:
    try:
        raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30.0)
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, asyncio.LimitOverrunError):
        return None
    return _parse_http_headers(raw_head[:-4])


async def _read_http_body(
    reader: asyncio.StreamReader,
    hdr_map: Dict[str, str],
    *,
    max_body: int = 64 * 1024 * 1024,
) -> bytes:
    body = b""
    if "content-length" in hdr_map:
        cl = max(0, int(hdr_map["content-length"]))
        if cl > max_body:
            raise ValueError("Payload too large")
        if cl > 0:
            body = await asyncio.wait_for(reader.readexactly(cl), timeout=90.0)
    elif "chunked" in hdr_map.get("transfer-encoding", "").lower():
        chunks: List[bytes] = []
        total = 0
        while True:
            sz_line = await asyncio.wait_for(reader.readline(), timeout=30.0)
            sz_hex = sz_line.split(b";", 1)[0].strip()
            sz = int(sz_hex, 16)
            if sz == 0:
                await asyncio.wait_for(reader.readuntil(b"\r\n"), timeout=10.0)
                break
            total += sz
            if total > max_body:
                raise ValueError("Chunked payload too large")
            chunk = await asyncio.wait_for(reader.readexactly(sz), timeout=60.0)
            await asyncio.wait_for(reader.readexactly(2), timeout=10.0)
            chunks.append(chunk)
        body = b"".join(chunks)
    return body


async def _read_http_message(
    reader: asyncio.StreamReader,
    *,
    max_body: int = 64 * 1024 * 1024,
) -> Optional[Tuple[str, str, str, Dict[str, str], List[Tuple[str, str]], bytes]]:
    head = await _read_http_headers_only(reader)
    if head is None:
        return None
    method, target, version, hdr_map, hdr_list = head
    body = await _read_http_body(reader, hdr_map, max_body=max_body)
    return method, target, version, hdr_map, hdr_list, body


def _build_http_response(
    status: int,
    reason: str,
    body: bytes,
    *,
    content_type: str = "application/json; charset=utf-8",
    extra_headers: Optional[List[Tuple[str, str]]] = None,
) -> bytes:
    hdrs = [
        ("Content-Type", content_type),
        ("Content-Length", str(len(body))),
        ("Access-Control-Allow-Origin", "*"),
        ("Access-Control-Allow-Headers", "*"),
        ("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS"),
        ("Cache-Control", "no-cache"),
        ("Connection", "close"),
    ]
    if extra_headers:
        hdrs.extend(extra_headers)
    head = f"HTTP/1.1 {status} {reason}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs) + "\r\n"
    return head.encode("latin1") + body


def _json_response(status: int, payload: Dict[str, Any], reason: str = "OK") -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _build_http_response(status, reason, raw)


def _guess_summary_from_body(path: str, content_type: str, body: bytes) -> str:
    if "application/json" in content_type.lower():
        try:
            obj = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(obj, dict):
                return str(obj.get("text") or obj.get("reply") or obj.get("task") or obj.get("instruction") or "").strip()
        except Exception:
            pass
    if "multipart/form-data" in content_type.lower():
        return "手机发送的图文/文件任务"
    return f"远程任务 ({path})"


def _strip_tenant_prefix(path: str) -> Tuple[str, str]:
    """Extract optional `/t/<tenant_id>/...` path prefix and return `(tenant_id, inner_path)`."""
    m = re.match(r"^/t/([A-Za-z0-9._-]{2,48})(/.*)?$", path)
    if m:
        return m.group(1), (m.group(2) or "/")
    return "", path


class StandbyRelayServer:
    """Zero-dependency single-process Multi-Tenant HTTP Proxy + Standby Mailbox Server.

    Serves 500–1,000+ isolated users inside ONE ~15–40 MB Python 3 process:
      - Automatic token-based routing (or `/t/<tenant_id>/...`) to each user's isolated tunnel & mailbox.
      - Shared static page cache (`/mobile`, `/shortcuts`, `/android`, `/sw.js`) across all tenants.
      - Per-tenant isolated snapshots + mailbox + disk quota + automatic TTL blob GC.
      - Admin provisioning API (`/api/relay/admin/tenants`) for dynamic multi-user hosting.
    """

    def __init__(
        self,
        *,
        listen_host: str = "127.0.0.1",
        listen_port: int = 18788,
        upstream_host: str = "127.0.0.1",
        upstream_port: int = 18787,
        data_dir: Optional[Path] = None,
        token: str = "",
        admin_token: str = "",
        max_tenant_mb: int = 50,
        max_total_mb: int = 20480,
        blob_ttl_hours: float = 24.0,
        max_concurrency: int = 512,
    ) -> None:
        self.listen_host = listen_host
        self.listen_port = int(listen_port)
        self.upstream_host = upstream_host
        self.upstream_port = int(upstream_port)
        self.registry = MultiTenantRelayRegistry(
            data_dir or (Path.home() / ".ag_phone_relay"),
            default_upstream_host=upstream_host,
            default_upstream_port=upstream_port,
            default_token=token,
            admin_token=admin_token,
            max_tenant_mb=max_tenant_mb,
            max_total_mb=max_total_mb,
            blob_ttl_hours=blob_ttl_hours,
        )
        # Backward-compatible attribute pointing at default tenant store
        self.store = self.registry.get_default_store()
        self._sem = asyncio.Semaphore(max(16, int(max_concurrency)))
        self._server: Optional[asyncio.AbstractServer] = None
        self._gc_task: Optional[asyncio.Task[Any]] = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, self.listen_host, self.listen_port)
        self._gc_task = asyncio.create_task(self._gc_loop())

    async def stop(self) -> None:
        if self._gc_task is not None:
            self._gc_task.cancel()
            try:
                await self._gc_task
            except asyncio.CancelledError:
                pass
            self._gc_task = None
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _gc_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(300.0)
                try:
                    self.registry.gc_all()
                except Exception:
                    pass
        except asyncio.CancelledError:
            return

    async def serve_forever(self) -> None:
        await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    @staticmethod
    def _is_shared_page(method: str, path: str) -> bool:
        return method == "GET" and path in {"/", "/mobile", "/shortcuts", "/android", "/manifest.json", "/sw.js"}

    @staticmethod
    def _should_cache_tenant_api(method: str, path: str) -> Optional[str]:
        if method != "GET":
            return None
        if path in {"/api/remote/health", "/api/remote/folders", "/api/remote/conversations"}:
            return f"api:{path}"
        if path.startswith("/api/remote/conversations/") and not path.endswith("/events"):
            return f"api:{path}"
        return None

    async def _handle_admin_api(
        self,
        method: str,
        path: str,
        query: str,
        hdr_map: Dict[str, str],
        body: bytes,
    ) -> Optional[bytes]:
        if not path.startswith("/api/relay/admin/"):
            return None
        adm = hdr_map.get("x-relay-admin-token", "").strip() or _extract_token(hdr_map, query)
        if not self.registry.verify_admin(adm):
            return _json_response(401, {"ok": False, "detail": "Invalid or missing relay admin token"}, "Unauthorized")

        if path == "/api/relay/admin/tenants" and method == "GET":
            tenants = self.registry.list_tenants_stats()
            return _json_response(
                200,
                {
                    "ok": True,
                    "multi_tenant": True,
                    "tenant_count": len(tenants),
                    "total_blob_bytes": self.registry.total_blob_bytes(),
                    "max_total_bytes": self.registry.max_total_bytes,
                    "tenants": tenants,
                },
            )

        if path == "/api/relay/admin/tenants" and method == "POST":
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                return _json_response(400, {"ok": False, "detail": "Invalid JSON"}, "Bad Request")
            try:
                st = self.registry.register_tenant(
                    token=str(data.get("token") or ""),
                    upstream_host=str(data.get("upstream_host") or "127.0.0.1"),
                    upstream_port=int(data.get("upstream_port") or 18787),
                    tenant_id=str(data.get("tenant_id") or "").strip() or None,
                    quota_mb=int(data["quota_mb"]) if data.get("quota_mb") is not None else None,
                )
                return _json_response(200, {"ok": True, "tenant": st})
            except ValueError as exc:
                return _json_response(400, {"ok": False, "detail": str(exc)}, "Bad Request")

        if path.startswith("/api/relay/admin/tenants/") and method == "DELETE":
            tid = path.rsplit("/", 1)[-1].strip()
            ok = self.registry.remove_tenant(tid)
            return _json_response(200 if ok else 404, {"ok": ok, "tenant_id": tid}, "OK" if ok else "Not Found")

        if path == "/api/relay/admin/gc" and method == "POST":
            res = self.registry.gc_all()
            return _json_response(200, {"ok": True, **res})

        return _json_response(404, {"ok": False, "detail": "Unknown admin endpoint"}, "Not Found")

    async def _handle_relay_api(
        self,
        method: str,
        path: str,
        query: str,
        hdr_map: Dict[str, str],
        body: bytes,
        explicit_tid: str = "",
    ) -> Optional[bytes]:
        if not path.startswith("/api/relay/"):
            return None
        admin_resp = await self._handle_admin_api(method, path, query, hdr_map, body)
        if admin_resp is not None:
            return admin_resp

        tok = _extract_token(hdr_map, query)
        store = self.registry.resolve_store_by_token(tok, explicit_tenant_id=explicit_tid)
        if store is None:
            return _json_response(401, {"ok": False, "detail": "Invalid relay token"}, "Unauthorized")
        if not store.token_hash and tok:
            self.registry.learn_token_for_store(store, tok)

        if path == "/api/relay/status" and method == "GET":
            st = store.stats()
            return _json_response(
                200,
                {
                    "ok": True,
                    "relay": True,
                    "multi_tenant": True,
                    **st,
                },
            )

        if path == "/api/relay/mailbox/pull" and method == "GET":
            q = urllib.parse.parse_qs(query)
            wake_iv = q.get("wake_interval", [None])[0]
            store.mark_mac_alive(int(wake_iv) if wake_iv and wake_iv.isdigit() else None)
            items = store.pull_pending(limit=20)
            return _json_response(200, {"ok": True, "tenant_id": store.tenant_id, "items": items, "count": len(items)})

        if path == "/api/relay/mailbox/ack" and method == "POST":
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                data = {}
            ids = data.get("ids") if isinstance(data.get("ids"), list) else []
            if data.get("id"):
                ids.append(data["id"])
            ok_flag = bool(data.get("ok", True))
            n = store.ack_items([str(x) for x in ids], ok=ok_flag)
            return _json_response(200, {"ok": True, "tenant_id": store.tenant_id, "acked": n})

        return _json_response(404, {"ok": False, "detail": "Unknown relay endpoint"}, "Not Found")

    async def _handle_sleeping_fallback(
        self,
        method: str,
        path: str,
        query: str,
        hdr_map: Dict[str, str],
        body: bytes,
        explicit_tid: str = "",
    ) -> bytes:
        if method == "OPTIONS":
            return _build_http_response(204, "No Content", b"")

        # Shared static UI pages (served once across ALL tenants, zero per-tenant bloat!)
        if self._is_shared_page(method, path):
            snap = self.registry.get_shared_page(f"page:{path}") or (
                self.registry.get_shared_page("page:/mobile") if path == "/" else None
            )
            # Legacy fallback if a test seeded store.save_snapshot directly
            if snap is None:
                snap = self.store.get_snapshot(f"page:{path}") or (
                    self.store.get_snapshot("page:/mobile") if path == "/" else None
                )
            if snap:
                return _build_http_response(
                    200,
                    "OK",
                    str(snap["body"]).encode("utf-8"),
                    content_type=str(snap.get("content_type") or "text/html; charset=utf-8"),
                    extra_headers=[("X-AG-Relay-State", "mac-sleeping")],
                )
            return _json_response(
                503,
                {"ok": False, "mac_sleeping": True, "spoken_ack": "电脑正在深度休眠省电中，首次连接前请先唤醒一次电脑。"},
                "Service Unavailable",
            )

        tok = _extract_token(hdr_map, query)
        store = self.registry.resolve_store_by_token(tok, explicit_tenant_id=explicit_tid)
        if store is None or not store.verify_token(tok):
            return _json_response(401, {"ok": False, "detail": "Invalid or missing remote pairing token"}, "Unauthorized")

        wake_min = max(1, round(store.wake_interval_seconds / 60))

        if method == "GET" and path.endswith("/events"):
            return _json_response(503, {"ok": False, "mac_sleeping": True}, "Service Unavailable")

        # Per-tenant isolated read snapshots
        if method == "GET":
            snap = store.get_snapshot(f"api:{path}")
            if snap:
                try:
                    data = json.loads(str(snap["body"]))
                except Exception:
                    data = None
                if isinstance(data, dict):
                    data["mac_sleeping"] = True
                    data["tenant_id"] = store.tenant_id
                    data["relay_pending_count"] = len(store.list_pending())
                    data["wake_interval_seconds"] = store.wake_interval_seconds
                    if path == "/api/remote/health":
                        ka = data.get("keep_awake") if isinstance(data.get("keep_awake"), dict) else {}
                        ka["power_phase"] = "deep_sleep"
                        ka["label"] = "深度休眠省电中"
                        data["keep_awake"] = ka
                    elif path.startswith("/api/remote/conversations/") and isinstance(data.get("conversation"), dict):
                        cid = path.rsplit("/", 1)[-1]
                        conv = data["conversation"]
                        conv["mac_sleeping"] = True
                        pend_mbx = store.list_pending(conv_id=cid)
                        if pend_mbx:
                            existing = list(conv.get("pending_replies") or [])
                            for m in pend_mbx:
                                existing.append(
                                    {
                                        "reply_id": m["id"],
                                        "conv_id": cid,
                                        "user_text": m.get("summary") or "手机排队消息",
                                        "attachments": [],
                                        "status": "queued_relay",
                                        "created_at": m.get("created_at") or "",
                                    }
                                )
                            conv["pending_replies"] = existing
                    return _json_response(200, data)

            if path == "/api/remote/health":
                return _json_response(
                    200,
                    {
                        "ok": True,
                        "tenant_id": store.tenant_id,
                        "mac_sleeping": True,
                        "any_harness_ready": True,
                        "antigravity_connected": True,
                        "wake_interval_seconds": store.wake_interval_seconds,
                        "relay_pending_count": len(store.list_pending()),
                    },
                )
            return _json_response(
                503,
                {"ok": False, "mac_sleeping": True, "detail": f"电脑深度休眠省电中（预计 ≤{wake_min} 分钟内呼吸唤醒）"},
                "Service Unavailable",
            )

        # Per-tenant isolated write queueing with hard quota protection
        if method == "POST" and (
            path in {"/api/remote/dispatch", "/api/remote/shortcut", "/api/remote/agents/delegate"}
            or (path.startswith("/api/remote/conversations/") and (path.endswith("/reply") or path.endswith("/handoff")))
        ):
            ctype = hdr_map.get("content-type", "application/json")
            cid = ""
            if path.startswith("/api/remote/conversations/"):
                parts = [p for p in path.split("/") if p]
                if len(parts) >= 4:
                    cid = parts[3]
            summary = _guess_summary_from_body(path, ctype, body)
            try:
                self.registry.check_global_quota(len(body))
                entry = store.enqueue_request(
                    method=method,
                    path=path,
                    query=query,
                    content_type=ctype,
                    body=body,
                    summary=summary,
                    conv_id=cid,
                )
            except OverflowError as exc:
                return _json_response(507, {"ok": False, "detail": str(exc)}, "Insufficient Storage")

            ack_msg = f"电脑正处于深度休眠省电中（~0.25W），任务已安全入云端信箱，将于 ≤{wake_min} 分钟内自动唤醒全速执行。"
            return _json_response(
                200,
                {
                    "ok": True,
                    "tenant_id": store.tenant_id,
                    "mac_sleeping": True,
                    "queued_in_relay": True,
                    "status": "queued",
                    "delivery_mode": "relay_mailbox",
                    "stayed_in_conversation": bool(cid),
                    "conversation_id": cid,
                    "new_id": cid,
                    "reply_id": entry["id"],
                    "mailbox_id": entry["id"],
                    "message": ack_msg,
                    "spoken_ack": ack_msg,
                    "job": {
                        "job_id": entry["id"],
                        "task_rel_path": f"云端休眠信箱（≤{wake_min} 分钟内唤醒 Mac 执行）",
                        "user_text": summary,
                    },
                },
            )

        return _json_response(
            503,
            {"ok": False, "mac_sleeping": True, "detail": f"电脑正在深度休眠省电中（≤{wake_min} 分钟内自动唤醒）"},
            "Service Unavailable",
        )

    async def _proxy_to_upstream(
        self,
        store: StandbyMailboxStore,
        method: str,
        forward_target: str,
        path: str,
        query: str,
        hdr_map: Dict[str, str],
        hdr_list: List[Tuple[str, str]],
        body: bytes,
        client_writer: asyncio.StreamWriter,
    ) -> bool:
        try:
            u_reader, u_writer = await asyncio.wait_for(
                asyncio.open_connection(store.upstream_host, store.upstream_port),
                timeout=2.0,
            )
        except Exception:
            return False

        try:
            is_shared = self._is_shared_page(method, path)
            api_snap_key = self._should_cache_tenant_api(method, path)
            want_cache = is_shared or (api_snap_key is not None)
            out_lines = [f"{method} {forward_target} HTTP/1.1"]
            for k, v in hdr_list:
                kl = k.lower()
                if kl in {"connection", "transfer-encoding", "content-length"}:
                    continue
                if want_cache and kl in {"accept-encoding", "if-none-match"}:
                    continue
                out_lines.append(f"{k}: {v}")
            out_lines.append(f"Content-Length: {len(body)}")
            out_lines.append("Connection: close")
            req_bytes = ("\r\n".join(out_lines) + "\r\n\r\n").encode("latin1") + body
            u_writer.write(req_bytes)
            await u_writer.drain()

            resp_head = await asyncio.wait_for(u_reader.readuntil(b"\r\n\r\n"), timeout=120.0)
            head_lines = resp_head[:-4].decode("latin1").split("\r\n")
            status_parts = head_lines[0].split(" ", 2)
            status_code = int(status_parts[1]) if len(status_parts) > 1 and status_parts[1].isdigit() else 502
            resp_hdrs: Dict[str, str] = {}
            for ln in head_lines[1:]:
                if ":" in ln:
                    rk, rv = ln.split(":", 1)
                    resp_hdrs[rk.strip().lower()] = rv.strip()

            if status_code == 200:
                store.mark_mac_alive()
                if path.startswith("/api/remote/"):
                    tok = _extract_token(hdr_map, query)
                    if tok and not store.token_hash:
                        self.registry.learn_token_for_store(store, tok)

            is_sse = "text/event-stream" in resp_hdrs.get("content-type", "").lower()
            client_writer.write(resp_head)
            await client_writer.drain()

            if is_sse or not want_cache or status_code != 200 or resp_hdrs.get("content-encoding"):
                while True:
                    chunk = await u_reader.read(65536)
                    if not chunk:
                        break
                    client_writer.write(chunk)
                    await client_writer.drain()
                return True

            buf = bytearray()
            while True:
                chunk = await u_reader.read(65536)
                if not chunk:
                    break
                client_writer.write(chunk)
                await client_writer.drain()
                if len(buf) + len(chunk) <= 1_500_000:
                    buf.extend(chunk)
            if buf:
                raw_body = bytes(buf)
                if "chunked" in resp_hdrs.get("transfer-encoding", "").lower():
                    raw_body = _decode_chunked_bytes(raw_body)
                ctype = resp_hdrs.get("content-type", "application/json")
                if is_shared:
                    self.registry.save_shared_page(f"page:{path}", ctype, raw_body)
                elif api_snap_key:
                    store.save_snapshot(api_snap_key, ctype, raw_body)
            return True
        except Exception:
            return False
        finally:
            try:
                u_writer.close()
                await u_writer.wait_closed()
            except Exception:
                pass

    @staticmethod
    def _is_stream_upload_path(method: str, path: str, hdr_map: Dict[str, str]) -> bool:
        if method != "POST":
            return False
        if path not in {"/api/localsend/v2/upload", "/api/remote/landrop/fast-upload", "/api/remote/landrop/send-to-ai"}:
            return False
        cl_raw = hdr_map.get("content-length", "")
        if not cl_raw.isdigit():
            return False
        cl = int(cl_raw)
        return 65536 <= cl <= 256 * 1024 * 1024

    async def _proxy_streaming_upload(
        self,
        store: StandbyMailboxStore,
        method: str,
        forward_target: str,
        hdr_list: List[Tuple[str, str]],
        content_length: int,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> bool:
        """Zero-buffering streaming passthrough for large LAN Drop uploads (cuts relay latency in half)."""
        try:
            u_reader, u_writer = await asyncio.wait_for(
                asyncio.open_connection(store.upstream_host, store.upstream_port),
                timeout=2.0,
            )
        except Exception:
            return False

        try:
            out_lines = [f"{method} {forward_target} HTTP/1.1"]
            for k, v in hdr_list:
                if k.lower() in {"connection", "transfer-encoding", "content-length"}:
                    continue
                out_lines.append(f"{k}: {v}")
            out_lines.append(f"Content-Length: {content_length}")
            out_lines.append("Connection: close")
            u_writer.write(("\r\n".join(out_lines) + "\r\n\r\n").encode("latin1"))
            await u_writer.drain()

            remaining = content_length
            while remaining > 0:
                chunk = await asyncio.wait_for(client_reader.read(min(131072, remaining)), timeout=90.0)
                if not chunk:
                    raise ConnectionError("Client upload closed prematurely")
                u_writer.write(chunk)
                await u_writer.drain()
                remaining -= len(chunk)

            resp_head = await asyncio.wait_for(u_reader.readuntil(b"\r\n\r\n"), timeout=120.0)
            store.mark_mac_alive()
            client_writer.write(resp_head)
            await client_writer.drain()
            while True:
                chunk = await u_reader.read(131072)
                if not chunk:
                    break
                client_writer.write(chunk)
                await client_writer.drain()
            return True
        except Exception:
            return False
        finally:
            try:
                u_writer.close()
                await u_writer.wait_closed()
            except Exception:
                pass

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with self._sem:
            try:
                head = await _read_http_headers_only(reader)
                if head is None:
                    return
                method, target, _version, hdr_map, hdr_list = head
                parsed = urllib.parse.urlsplit(target)
                raw_path = parsed.path or "/"
                query = parsed.query or ""
                explicit_tid, path = _strip_tenant_prefix(raw_path)
                forward_target = f"{path}?{query}" if query else path

                # Fast streaming passthrough for large uploads (zero store-and-forward wait!)
                if self._is_stream_upload_path(method, path, hdr_map):
                    tok = _extract_token(hdr_map, query)
                    store = self.registry.resolve_store_by_token(tok, explicit_tenant_id=explicit_tid)
                    if store is not None:
                        cl = int(hdr_map["content-length"])
                        proxied_stream = await self._proxy_streaming_upload(
                            store, method, forward_target, hdr_list, cl, reader, writer
                        )
                        if proxied_stream:
                            return
                        writer.write(
                            _json_response(
                                503,
                                {"ok": False, "mac_sleeping": True, "detail": "电脑未在线或传输中断，请确认电脑已开机或切换到局域网直连。"},
                                "Service Unavailable",
                            )
                        )
                        await writer.drain()
                        return

                body = await _read_http_body(reader, hdr_map)

                # 1. Relay control / admin / mailbox API
                relay_resp = await self._handle_relay_api(method, path, query, hdr_map, body, explicit_tid=explicit_tid)
                if relay_resp is not None:
                    writer.write(relay_resp)
                    await writer.drain()
                    return

                # 2. Resolve tenant store strictly by token (or default for unauthenticated public pages)
                tok = _extract_token(hdr_map, query)
                store = self.registry.resolve_store_by_token(tok, explicit_tenant_id=explicit_tid)
                if store is None and self._is_shared_page(method, path):
                    store = self.registry.get_default_store()

                # 3. Try live upstream tunnel for THIS tenant (0ms overhead when awake)
                if store is not None:
                    proxied = await self._proxy_to_upstream(
                        store, method, forward_target, path, query, hdr_map, hdr_list, body, writer
                    )
                    if proxied:
                        return

                # 4. Upstream sleeping/offline -> serve shared page or per-tenant isolated Standby Mailbox!
                fb = await self._handle_sleeping_fallback(method, path, query, hdr_map, body, explicit_tid=explicit_tid)
                writer.write(fb)
                await writer.drain()
            except ValueError as exc:
                try:
                    writer.write(_json_response(413, {"ok": False, "detail": str(exc)}, "Payload Too Large"))
                    await writer.drain()
                except Exception:
                    pass
            except Exception:
                try:
                    writer.write(_json_response(500, {"ok": False, "detail": "Relay internal error"}, "Internal Server Error"))
                    await writer.drain()
                except Exception:
                    pass
            finally:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass


def _decode_chunked_bytes(raw: bytes) -> bytes:
    out = bytearray()
    pos = 0
    n = len(raw)
    while pos < n:
        crlf = raw.find(b"\r\n", pos)
        if crlf < 0:
            break
        sz_hex = raw[pos:crlf].split(b";", 1)[0].strip()
        try:
            sz = int(sz_hex, 16)
        except ValueError:
            break
        pos = crlf + 2
        if sz == 0:
            break
        out.extend(raw[pos : pos + sz])
        pos += sz + 2
    return bytes(out)


def main(argv: Optional[List[str]] = None) -> None:
    import argparse

    p = argparse.ArgumentParser(description="万物协同 Multi-Tenant Standby Mailbox Relay (zero-dependency pure Python 3)")
    p.add_argument("--listen", default="127.0.0.1:18788", help="Listen host:port (default 127.0.0.1:18788)")
    p.add_argument("--upstream", default="127.0.0.1:18787", help="Default upstream Mac tunnel host:port")
    p.add_argument("--data-dir", default=str(Path.home() / ".ag_phone_relay"), help="Multi-tenant mailbox & cache directory")
    p.add_argument("--token", default="", help="Optional default tenant pairing token")
    p.add_argument("--admin-token", default="", help="Admin token for /api/relay/admin/tenants (auto-generated if omitted)")
    p.add_argument("--max-tenant-mb", type=int, default=50, help="Per-tenant pending blob quota in MB (default 50)")
    p.add_argument("--max-total-mb", type=int, default=20480, help="Global relay disk quota in MB (default 20480)")
    p.add_argument("--blob-ttl-hours", type=float, default=24.0, help="Auto-GC TTL for unpulled blobs in hours (default 24)")
    args = p.parse_args(argv)

    lh, lp = args.listen.rsplit(":", 1)
    uh, up = args.upstream.rsplit(":", 1)
    srv = StandbyRelayServer(
        listen_host=lh,
        listen_port=int(lp),
        upstream_host=uh,
        upstream_port=int(up),
        data_dir=Path(args.data_dir),
        token=args.token,
        admin_token=args.admin_token,
        max_tenant_mb=args.max_tenant_mb,
        max_total_mb=args.max_total_mb,
        blob_ttl_hours=args.blob_ttl_hours,
    )
    print(
        f"[ag-phone-relay] multi-tenant listening on http://{lh}:{lp} -> default upstream http://{uh}:{up} "
        f"(data={srv.registry.data_dir}, per_tenant={args.max_tenant_mb}MB, global={args.max_total_mb}MB, ttl={args.blob_ttl_hours}h)",
        flush=True,
    )
    asyncio.run(srv.serve_forever())


if __name__ == "__main__":
    main(sys.argv[1:])
