from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


class RemoteApprovalManager:
    """Cross-process atomic Remote Command/Action Approval Center.

    Allows any desktop AgentHarness (Antigravity, Claude Code, Codex, WorkBuddy, DeepSeek dsh,
    or ACP agents) to pause before executing risky shell commands / deployments / destructive edits,
    push an interactive Approve/Deny card directly to the user's phone, and resume within ~35ms
    once tapped.
    """

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir.expanduser().resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.store_path = self.state_dir / "approvals.json"

    def _load(self) -> List[Dict[str, Any]]:
        if not self.store_path.exists():
            return []
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, list) else []
        except Exception:
            return []

    def _save(self, items: List[Dict[str, Any]]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(f".tmp.{secrets.token_hex(3)}")
        tmp.write_text(json.dumps(items[-120:], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.store_path)

    def create_request(
        self,
        *,
        title: str,
        command: str = "",
        detail: str = "",
        risk_level: str = "medium",
        conv_id: str = "",
        agent: str = "agent",
        workdir: str = "",
        timeout_seconds: float = 300.0,
    ) -> Dict[str, Any]:
        req_id = f"apr_{secrets.token_hex(5)}"
        now = time.time()
        risk = (risk_level or "medium").strip().lower()
        if risk not in {"low", "medium", "high"}:
            risk = "medium"
        entry: Dict[str, Any] = {
            "id": req_id,
            "title": (title or command or "待审批操作").strip()[:140],
            "command": (command or "").strip()[:1200],
            "detail": (detail or "").strip()[:2000],
            "risk_level": risk,
            "conv_id": (conv_id or "").strip(),
            "agent": (agent or "agent").strip(),
            "workdir": (workdir or "").strip(),
            "status": "pending",
            "decision_note": "",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "created_ts": now,
            "expires_ts": now + max(15.0, float(timeout_seconds)),
            "decided_at": "",
        }
        items = self._load()
        items.append(entry)
        self._save(items)
        return entry

    def _expire_stale(self, items: List[Dict[str, Any]]) -> bool:
        now = time.time()
        changed = False
        for it in items:
            if it.get("status") == "pending" and float(it.get("expires_ts") or 0.0) < now:
                it["status"] = "expired"
                it["decided_at"] = datetime.now(timezone.utc).isoformat()
                changed = True
        return changed

    def list_requests(self, *, status: Optional[str] = None, conv_id: Optional[str] = None, limit: int = 30) -> List[Dict[str, Any]]:
        items = self._load()
        if self._expire_stale(items):
            self._save(items)
        out: List[Dict[str, Any]] = []
        for it in reversed(items):
            if status and it.get("status") != status:
                continue
            if conv_id and str(it.get("conv_id") or "") != conv_id:
                continue
            out.append(it)
            if len(out) >= limit:
                break
        return out

    def get_request(self, approval_id: str) -> Optional[Dict[str, Any]]:
        items = self._load()
        if self._expire_stale(items):
            self._save(items)
        for it in items:
            if it.get("id") == approval_id:
                return it
        return None

    def decide(self, approval_id: str, decision: str, *, note: str = "") -> Dict[str, Any]:
        dec = (decision or "").strip().lower()
        if dec in {"approve", "approved", "allow", "yes", "ok"}:
            next_status = "approved"
        elif dec in {"deny", "denied", "reject", "no", "cancel"}:
            next_status = "denied"
        else:
            raise ValueError("decision 必须为 approve 或 deny")

        items = self._load()
        for it in items:
            if it.get("id") == approval_id:
                if it.get("status") != "pending":
                    return it
                it["status"] = next_status
                it["decision_note"] = (note or "").strip()[:400]
                it["decided_at"] = datetime.now(timezone.utc).isoformat()
                self._save(items)
                return it
        raise KeyError(f"未找到审批请求：{approval_id}")

    async def wait_for_decision(self, approval_id: str, *, timeout_seconds: float = 300.0) -> Dict[str, Any]:
        """Wait asynchronously (35ms file-mtime wakeup) until the user approves/denies on their phone."""
        deadline = time.monotonic() + max(1.0, float(timeout_seconds))
        last_mt = -1
        while True:
            try:
                cur_mt = int(self.store_path.stat().st_mtime_ns) if self.store_path.exists() else 0
            except OSError:
                cur_mt = 0
            if cur_mt != last_mt:
                last_mt = cur_mt
                cur = self.get_request(approval_id)
                if cur is None:
                    return {"id": approval_id, "status": "not_found"}
                if cur.get("status") != "pending":
                    return cur
            if time.monotonic() >= deadline:
                items = self._load()
                for it in items:
                    if it.get("id") == approval_id and it.get("status") == "pending":
                        it["status"] = "expired"
                        it["decided_at"] = datetime.now(timezone.utc).isoformat()
                        self._save(items)
                        return it
                return {"id": approval_id, "status": "expired"}
            await asyncio.sleep(0.035)
