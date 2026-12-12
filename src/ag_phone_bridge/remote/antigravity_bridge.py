from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ag_phone_bridge.remote.approvals import RemoteApprovalManager
from ag_phone_bridge.remote.desktop_sender import AntigravityDesktopSender
from ag_phone_bridge.remote.git_workflow import GitWorkflowError, GitWorktreeManager
from ag_phone_bridge.remote.harnesses import (
    AgentHarness,
    HarnessRegistry,
    HarnessRunRequest,
    normalize_harness_id,
)
from ag_phone_bridge.remote.power import KeepAwakeManager
from ag_phone_bridge.sandbox import TaskFolderManager


@dataclass
class RemoteJobRecord:
    job_id: str
    created_at: str
    user_text: str
    source: str  # "mobile_web" | "mobile_voice" | "shortcut" | "telegram"
    model: str
    task_id: str
    task_folder: str
    task_rel_path: str
    conversation_id: str
    antigravity_run_state: str
    summary: str = ""
    uploaded_files: List[Dict[str, Any]] = field(default_factory=list)
    error: str = ""
    thinking_effort: str = "medium"
    security_level: str = "proceed-in-sandbox"
    harness: str = "antigravity"
    response_file: str = ""
    updated_at: str = ""
    turns: List[Dict[str, Any]] = field(default_factory=list)
    pending_queue: List[Dict[str, Any]] = field(default_factory=list)
    worktree_branch: str = ""
    worktree_repo_root: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


THINKING_EFFORT_DIRECTIVES: Dict[str, str] = {
    "xhigh": "极高（请充分拆解需求、核查边界条件与潜在风险后再给出严谨方案）",
    "high": "高（请先理清步骤并仔细验证关键细节）",
    "medium": "中（保持思考深度与响应速度平衡）",
    "low": "低（直接高效执行，回答精炼）",
    "off": "关闭（无需冗长推理，直接给出结果）",
}

SECURITY_LEVEL_DIRECTIVES: Dict[str, str] = {
    "always-proceed": "极速自动（在电脑端既有权限范围内，直接连续完成沙盘内读写与命令执行）",
    "proceed-in-sandbox": "沙盘自动（所有文件读写与命令执行严格限定在本次沙盘目录内）",
    "request-review": "询问审核（执行修改、终端命令或外网访问前，先在回复中列出计划等待确认）",
    "strict": "严格只读（只做阅读分析并在沙盘 output/ 写报告，禁止改动外部文件或运行写操作命令）",
}

PRIVACY_GUARANTEE: Dict[str, Any] = {
    "zero_data_collection": True,
    "title": "隐私与零数据收集承诺",
    "summary": (
        "我们不会拿取、收集、查看、保存、训练或向任何第三方共享你的对话、代码、图片、文件或 Token。"
        "你可随时一键切换为「局域网直连（零服务器经过）」或「自有服务器（100% 自托管）」；"
        "即使选择托管中继，开源中继（relay.py）也仅做加密透传与休眠期临时投递，电脑取走即刻物理删除，最长 24 小时自动彻底清除。"
    ),
    "guarantees": [
        "零数据收集：不采集任何对话内容、源代码、附件、行为埋点或设备标识",
        "零强制绑定：随时在电脑或手机端一键切到局域网直连或你自己的服务器，切走后与我们服务器零通信",
        "凭证仅存本机：随机配对 Token 仅保存在你的电脑本地（0600 权限），绝不上传到任何第三方",
        "中继完全开源：休眠信箱 relay.py 全部开源（MIT）可审计，按 Token 隔离，电脑取走即刻物理擦除，超时自动销毁",
    ],
}

SERVER_MODE_ALIASES: Dict[str, str] = {
    "lan": "lan",
    "local": "lan",
    "direct": "lan",
    "official": "official_relay",
    "official_relay": "official_relay",
    "hosted": "official_relay",
    "ours": "official_relay",
    "relay": "official_relay",
    "custom": "custom_server",
    "custom_server": "custom_server",
    "self": "custom_server",
    "self_hosted": "custom_server",
    "own": "custom_server",
}


def normalize_server_url(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if not re.match(r"^https?://", val, flags=re.IGNORECASE):
        val = "https://" + val
    parsed = urllib.parse.urlparse(val)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"服务器地址格式无效：{raw}（示例：https://your-domain.com/ag-phone 或 http://100.x.x.x:8787）")
    clean_path = re.sub(r"/(mobile|shortcuts|android)/?$", "", parsed.path or "", flags=re.IGNORECASE).rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{clean_path}".rstrip("/")


class AntigravityClient:
    """Client for Antigravity's documented local Connect HTTP+JSON `ConversationService` API."""

    def __init__(
        self,
        ls_address: Optional[str] = None,
        csrf_token: Optional[str] = None,
        project_id: Optional[str] = None,
        config_path: Optional[Path] = None,
    ) -> None:
        self.ls_address = (ls_address or os.getenv("ANTIGRAVITY_LS_ADDRESS") or "").strip()
        self.csrf_token = (csrf_token or os.getenv("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
        self.project_id = (project_id or os.getenv("ANTIGRAVITY_PROJECT_ID") or "").strip()
        self._config_path = config_path
        self._config_mtime_ns: int = 0
        self._http_client: Optional[httpx.AsyncClient] = None
        self._http_loop: Any = None

    def _get_http_client(self, timeout: float) -> httpx.AsyncClient:
        import asyncio as _asyncio

        loop = _asyncio.get_running_loop()
        if self._http_client is None or self._http_client.is_closed or self._http_loop is not loop:
            self._http_client = httpx.AsyncClient(
                timeout=timeout,
                trust_env=False,
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8, keepalive_expiry=60.0),
            )
            self._http_loop = loop
        return self._http_client

    def _reload_from_config(self) -> bool:
        if not self._config_path or not self._config_path.exists():
            return False
        try:
            st_mt = int(self._config_path.stat().st_mtime_ns)
            self._config_mtime_ns = st_mt
            data = json.loads(self._config_path.read_text(encoding="utf-8"))
            new_addr = str(data.get("ls_address") or "").strip()
            new_csrf = str(data.get("csrf_token") or "").strip()
            if new_addr and new_csrf and (new_addr != self.ls_address or new_csrf != self.csrf_token):
                self.ls_address = new_addr
                self.csrf_token = new_csrf
                return True
        except Exception:
            pass
        return False

    def _reload_if_config_changed(self) -> None:
        if not self._config_path:
            return
        try:
            mt = int(self._config_path.stat().st_mtime_ns)
            if mt != self._config_mtime_ns:
                self._reload_from_config()
        except OSError:
            pass

    @property
    def is_configured(self) -> bool:
        return bool(self.ls_address and self.csrf_token)

    def _headers(self) -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": self.csrf_token,
        }

    async def _call(self, method: str, body: Dict[str, Any], timeout: float = 15.0) -> Dict[str, Any]:
        self._reload_if_config_changed()
        if not self.is_configured:
            self._reload_from_config()
        if not self.is_configured:
            raise RuntimeError(
                "未检测到 Antigravity 连接参数（ANTIGRAVITY_LS_ADDRESS / ANTIGRAVITY_CSRF_TOKEN）。"
                "请从 Antigravity 内启动远程网关，或在 `.harness/remote_bridge.json` 中配置。"
            )
        for attempt in range(2):
            url = f"http://{self.ls_address}/product.v1.ConversationService/{method}"
            try:
                client = self._get_http_client(timeout)
                resp = await client.post(url, headers=self._headers(), json=body, timeout=timeout)
                if resp.status_code in (401, 403) and attempt == 0 and self._reload_from_config():
                    continue
                if resp.status_code >= 400:
                    raise RuntimeError(f"Antigravity {method} HTTP {resp.status_code}: {resp.text[:300]}")
                return resp.json()
            except httpx.HTTPError:
                if attempt == 0 and self._reload_from_config():
                    continue
                raise
        raise RuntimeError(f"Antigravity {method} failed after retry")

    async def create_conversation(
        self,
        prompt_text: str,
        title: Optional[str] = None,
        model: str = "flash",
        tags: Optional[List[str]] = None,
        project_id: Optional[str] = None,
        environment_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "tags": tags or ["remote-phone"],
            "prompt": [{"text": prompt_text}],
        }
        clean_model = (model or "").strip()
        if clean_model and clean_model != "default":
            body["model"] = clean_model
        pid = (project_id if project_id is not None else self.project_id).strip()
        if pid:
            body["projectId"] = pid
            eid = (environment_id or "").strip()
            if eid:
                body["environmentId"] = eid
        if title:
            body["title"] = title[:80]
        res = await self._call("CreateConversation", body)
        return res.get("conversation") or res

    async def get_conversation(self, conversation_id: str) -> Dict[str, Any]:
        res = await self._call("GetConversation", {"conversationId": conversation_id})
        return res.get("conversation") or res

    async def list_conversations(
        self,
        page_size: int = 20,
        project_id: Optional[str] = None,
        include_archived: bool = False,
        all_projects: bool = False,
    ) -> List[Dict[str, Any]]:
        body: Dict[str, Any] = {"pageSize": page_size, "includeArchived": include_archived}
        if not all_projects:
            pid = (project_id if project_id is not None else self.project_id).strip()
            if pid:
                body["projectId"] = pid
        res = await self._call("ListConversations", body)
        return list(res.get("conversations") or [])

    async def update_conversation(
        self,
        conversation_id: str,
        annotations: Dict[str, Any],
    ) -> Dict[str, Any]:
        res = await self._call(
            "UpdateConversation",
            {"conversationId": conversation_id, "annotations": annotations},
        )
        return res.get("conversation") or res


def _clean_user_transcript_text(raw: str) -> str:
    txt = str(raw or "")
    m = re.search(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", txt)
    if m:
        return m.group(1).strip()
    txt = re.sub(r"<SYSTEM_MESSAGE>[\s\S]*?</SYSTEM_MESSAGE>", "", txt)
    txt = re.sub(r"<ADDITIONAL_METADATA>[\s\S]*?</ADDITIONAL_METADATA>", "", txt)
    txt = re.sub(r"<CONTEXT_SUMMARY>[\s\S]*?</CONTEXT_SUMMARY>", "", txt)
    return txt.strip()


_TRANSCRIPT_CACHE: Dict[Tuple[str, int, int, int], Dict[str, Any]] = {}


def read_antigravity_transcript(
    conversation_id: str,
    *,
    brain_root: Optional[Path] = None,
    limit: int = 40,
) -> Dict[str, Any]:
    """Read documented Antigravity `transcript.jsonl` into clean user/assistant messages and live tool activity."""
    cid = (conversation_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,96}", cid):
        return {"messages": [], "latest_activity": "", "transcript_path": ""}

    base = (
        brain_root.expanduser().resolve()
        if brain_root is not None
        else (Path.home() / ".gemini" / "antigravity" / "brain").resolve()
    )
    t_path = (base / cid / ".system_generated" / "logs" / "transcript.jsonl").resolve()
    if not str(t_path).startswith(str(base) + os.sep) or not t_path.exists():
        return {"messages": [], "latest_activity": "", "transcript_path": ""}

    messages: List[Dict[str, Any]] = []
    latest_activity = ""
    cache_key: Optional[Tuple[str, int, int, int]] = None
    try:
        st = t_path.stat()
        size = st.st_size
        cache_key = (str(t_path), int(st.st_mtime_ns), int(size), int(limit))
        cached = _TRANSCRIPT_CACHE.get(cache_key)
        if cached is not None:
            return cached
        # Read tail bounded to ~2MB for fast <5ms mobile refresh even on long sessions
        with open(t_path, "rb") as f:
            if size > 2_000_000:
                f.seek(size - 2_000_000)
                f.readline()
            raw_text = f.read().decode("utf-8", errors="replace")
    except Exception:
        return {"messages": [], "latest_activity": "", "transcript_path": str(t_path)}

    for ln in raw_text.splitlines():
        if not ln.strip():
            continue
        try:
            row = json.loads(ln)
        except Exception:
            continue
        rtype = row.get("type")
        ts = str(row.get("created_at") or "")
        if rtype == "USER_INPUT" and row.get("source") == "USER_EXPLICIT":
            clean = _clean_user_transcript_text(str(row.get("content") or ""))
            if clean:
                messages.append({"role": "user", "text": clean[:4000], "created_at": ts, "step_index": row.get("step_index")})
                latest_activity = ""
        elif rtype == "PLANNER_RESPONSE":
            content = str(row.get("content") or "").strip()
            tcalls = row.get("tool_calls") or []
            if content:
                messages.append(
                    {
                        "role": "assistant",
                        "text": content[:6000],
                        "created_at": ts,
                        "model": str(row.get("model") or ""),
                        "step_index": row.get("step_index"),
                    }
                )
                latest_activity = ""
            elif isinstance(tcalls, list) and tcalls:
                names = [str(tc.get("name") or "") for tc in tcalls if isinstance(tc, dict) and tc.get("name")]
                if names:
                    latest_activity = "正在调用：" + "、".join(names[:4])
        elif rtype == "GENERIC" and row.get("status") == "RUNNING":
            latest_activity = latest_activity or "后台工具执行中…"

    result = {
        "messages": messages[-limit:],
        "latest_activity": latest_activity,
        "transcript_path": str(t_path),
    }
    if cache_key is not None:
        if len(_TRANSCRIPT_CACHE) > 96:
            _TRANSCRIPT_CACHE.clear()
        _TRANSCRIPT_CACHE[cache_key] = result
    return result


class RemoteAntigravityBridge:
    """Function 2: Bridges remote phone commands/voice/files straight into the running Antigravity instance on this Mac."""

    def __init__(
        self,
        workspace_root: Path,
        ag_client: Optional[AntigravityClient] = None,
        pairing_token: Optional[str] = None,
        sandbox_root: Optional[Path] = None,
        target_project_id: Optional[str] = None,
        default_harness: Optional[str] = None,
        desktop_sender: Optional[AntigravityDesktopSender] = None,
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.desktop_sender = desktop_sender if desktop_sender is not None else AntigravityDesktopSender()
        self.state_dir = (self.workspace_root / ".harness").resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.state_dir / "remote_bridge.json"
        self.jobs_path = self.state_dir / "remote_jobs.json"
        self.reply_queue_path = self.state_dir / "in_session_replies.json"
        self.aux_panes_path = self.state_dir / "aux_panes.json"
        self.desktop_bridge_path = self.state_dir / "desktop_bridge.json"
        self.ag_convs_snapshot_path = self.state_dir / "ag_convs_snapshot.json"
        self._ag_reachable: Optional[bool] = None
        self._ag_last_error: str = ""
        self._job_reply_locks: Dict[str, Any] = {}
        self._proj_maps_cache: Optional[Tuple[float, Dict[str, str], Dict[str, str]]] = None
        self._conv_list_cache: Dict[Tuple[int, bool], Tuple[float, Dict[str, Any]]] = {}
        self._conv_meta_cache: Dict[str, Dict[str, Any]] = {}
        self._conv_rpc_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._conv_refresh_inflight: Dict[Tuple[int, bool], Any] = {}

        persisted = self._load_config()
        resolved_sandbox = sandbox_root
        if resolved_sandbox is None:
            env_sb = (os.getenv("AG_PHONE_SANDBOX_ROOT") or os.getenv("VH_SANDBOX_ROOT") or "").strip()
            if env_sb:
                resolved_sandbox = Path(env_sb)
            elif persisted.get("sandbox_root"):
                resolved_sandbox = Path(str(persisted["sandbox_root"]))
            else:
                resolved_sandbox = Path.home() / "Antigravity-Phone-Sandbox"
        self.sandbox_root = resolved_sandbox.expanduser().resolve()
        self.sandbox_root.mkdir(parents=True, exist_ok=True)
        readme = self.sandbox_root / "README.md"
        if not readme.exists():
            try:
                readme.write_text(
                    "# 万物协同独立沙盘\n\n"
                    "所有来自手机远程遥控、快捷指令、安卓插件及 Type-C 传输的任务都会在此目录下创建独立子文件夹执行，不污染其他代码仓库。\n",
                    encoding="utf-8",
                )
            except Exception:
                pass
        self.folder_mgr = TaskFolderManager(self.sandbox_root, tasks_dir_name="")

        self.pairing_token = (
            (pairing_token or os.getenv("VH_REMOTE_TOKEN") or persisted.get("pairing_token") or "").strip()
            or secrets.token_urlsafe(18)
        )
        chosen_project_id = (
            (target_project_id if target_project_id is not None else "")
            or os.getenv("VH_TARGET_PROJECT_ID")
            or persisted.get("target_project_id")
            or persisted.get("project_id")
            or ""
        ).strip()
        self.public_base_url = (
            os.getenv("AG_PHONE_PUBLIC_URL") or persisted.get("public_base_url") or ""
        ).strip().rstrip("/")
        self.official_relay_url = (
            os.getenv("AG_PHONE_OFFICIAL_RELAY_URL") or str(persisted.get("official_relay_url") or "")
        ).strip().rstrip("/")
        self.custom_server_url = (
            os.getenv("AG_PHONE_CUSTOM_SERVER_URL") or str(persisted.get("custom_server_url") or "")
        ).strip().rstrip("/")
        raw_mode = (os.getenv("AG_PHONE_SERVER_MODE") or str(persisted.get("server_mode") or "")).strip().lower()
        if raw_mode in SERVER_MODE_ALIASES:
            self.server_mode = SERVER_MODE_ALIASES[raw_mode]
        elif self.public_base_url:
            if self.official_relay_url and self.public_base_url == self.official_relay_url:
                self.server_mode = "official_relay"
            else:
                self.server_mode = "custom_server"
                if not self.custom_server_url:
                    self.custom_server_url = self.public_base_url
        else:
            self.server_mode = "lan"
        if self.server_mode == "lan":
            self.public_base_url = ""
        elif self.server_mode == "official_relay" and self.official_relay_url:
            self.public_base_url = self.official_relay_url
        elif self.server_mode == "custom_server" and self.custom_server_url:
            self.public_base_url = self.custom_server_url
        self._cfg_mtime_ns: int = 0
        self.registered_projects: List[Dict[str, str]] = self._normalize_projects(persisted.get("projects"))
        self.custom_harness_cmd: str = (
            os.getenv("AG_PHONE_CUSTOM_HARNESS_CMD") or str(persisted.get("custom_harness_cmd") or "")
        ).strip()
        self.ag_client = ag_client or AntigravityClient(
            ls_address=os.getenv("ANTIGRAVITY_LS_ADDRESS") or persisted.get("ls_address"),
            csrf_token=os.getenv("ANTIGRAVITY_CSRF_TOKEN") or persisted.get("csrf_token"),
            project_id=chosen_project_id,
            config_path=self.cfg_path,
        )
        if target_project_id is not None and ag_client is not None and target_project_id.strip():
            self.ag_client.project_id = target_project_id.strip()
        self.approval_mgr = RemoteApprovalManager(self.state_dir)
        self.git_mgr = GitWorktreeManager()
        self.harness_registry = HarnessRegistry(
            ag_client=self.ag_client,
            get_custom_cmd=lambda: self.custom_harness_cmd,
            approval_mgr=self.approval_mgr,
            workbuddy_desktop_dispatch=self.send_to_workbuddy_desktop,
        )
        self.power_mgr = KeepAwakeManager(self.workspace_root)
        preferred_harness = (
            default_harness
            or os.getenv("AG_PHONE_DEFAULT_HARNESS")
            or str(persisted.get("default_harness") or "")
        ).strip()
        self.default_harness: str = self.harness_registry.resolve_default(preferred_harness)
        self._save_config()
        self._jobs: Dict[str, RemoteJobRecord] = self._load_jobs()
        self._coordinator: Any = None

    @property
    def coordinator(self) -> Any:
        if self._coordinator is None:
            from ag_phone_bridge.remote.collaboration import CrossAgentCoordinator

            self._coordinator = CrossAgentCoordinator(self)
        return self._coordinator

    def _load_config(self) -> Dict[str, Any]:
        if not self.cfg_path.exists():
            return {}
        try:
            return json.loads(self.cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_config(self) -> None:
        existing = self._load_config()
        payload = {
            **existing,
            "pairing_token": self.pairing_token,
            "ls_address": self.ag_client.ls_address,
            "csrf_token": self.ag_client.csrf_token,
            "project_id": self.ag_client.project_id,
            "target_project_id": self.ag_client.project_id,
            "sandbox_root": str(self.sandbox_root),
            "workspace_root": str(self.workspace_root),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        payload["server_mode"] = self.server_mode
        payload["official_relay_url"] = self.official_relay_url
        payload["custom_server_url"] = self.custom_server_url
        if self.public_base_url:
            payload["public_base_url"] = self.public_base_url
        else:
            payload.pop("public_base_url", None)
        if self.registered_projects:
            payload["projects"] = self.registered_projects
        payload["default_harness"] = self.default_harness
        if self.custom_harness_cmd:
            payload["custom_harness_cmd"] = self.custom_harness_cmd
        self.cfg_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            self._cfg_mtime_ns = int(self.cfg_path.stat().st_mtime_ns)
        except OSError:
            pass
        self._proj_maps_cache = None
        self._conv_list_cache.clear()
        try:
            os.chmod(self.cfg_path, 0o600)
        except Exception:
            pass

    def reload_server_config_if_changed(self) -> None:
        """Hot-reload `server_mode` / relay URLs when updated by the desktop MCP sidecar panel."""
        if not self.cfg_path.exists():
            return
        try:
            mt = int(self.cfg_path.stat().st_mtime_ns)
            if mt == self._cfg_mtime_ns:
                return
            self._cfg_mtime_ns = mt
            data = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return
        raw_mode = str(data.get("server_mode") or "").strip().lower()
        if raw_mode in SERVER_MODE_ALIASES:
            self.server_mode = SERVER_MODE_ALIASES[raw_mode]
        if "official_relay_url" in data:
            self.official_relay_url = str(data.get("official_relay_url") or "").strip().rstrip("/")
        if "custom_server_url" in data:
            self.custom_server_url = str(data.get("custom_server_url") or "").strip().rstrip("/")
        if self.server_mode == "lan":
            self.public_base_url = ""
        elif self.server_mode == "official_relay":
            self.public_base_url = self.official_relay_url or str(data.get("public_base_url") or "").strip().rstrip("/")
        else:
            self.public_base_url = self.custom_server_url or str(data.get("public_base_url") or "").strip().rstrip("/")

    def get_active_relay_url(self) -> str:
        """Return the active relay server URL for standby mailbox polling, or empty string in LAN-only mode."""
        self.reload_server_config_if_changed()
        if self.server_mode == "lan":
            return ""
        if self.public_base_url:
            return self.public_base_url
        return (os.getenv("AG_PHONE_RELAY_URL") or "").strip().rstrip("/")

    def get_server_config(self, port: int = 8787) -> Dict[str, Any]:
        """Return current server mode, URLs, and zero-data-collection privacy guarantee."""
        from ag_phone_bridge.remote.net import get_lan_ip

        self.reload_server_config_if_changed()
        lan_url = f"http://{get_lan_ip()}:{port}"
        if self.server_mode == "lan":
            active_url = lan_url
            mode_label = "局域网直连（零服务器经过）"
        elif self.server_mode == "official_relay":
            active_url = self.official_relay_url or self.public_base_url or lan_url
            mode_label = "托管中继服务器（零数据留存）"
        else:
            active_url = self.custom_server_url or self.public_base_url or lan_url
            mode_label = "自有服务器（100% 自托管）"
        return {
            "mode": self.server_mode,
            "mode_label": mode_label,
            "active_base_url": active_url,
            "lan_url": lan_url,
            "official_relay_url": self.official_relay_url,
            "custom_server_url": self.custom_server_url,
            "uses_our_server": self.server_mode == "official_relay",
            "zero_external_server": self.server_mode == "lan",
            "relay_poll_enabled": bool(self.get_active_relay_url()),
            "privacy": PRIVACY_GUARANTEE,
        }

    def set_server_config(
        self,
        mode: str,
        *,
        custom_server_url: Optional[str] = None,
        official_relay_url: Optional[str] = None,
        port: int = 8787,
    ) -> Dict[str, Any]:
        """Switch between LAN direct, hosted/official relay, or user's own self-hosted server."""
        norm_mode = SERVER_MODE_ALIASES.get((mode or "").strip().lower())
        if not norm_mode:
            raise ValueError("不支持的服务器模式（可选：lan / official_relay / custom_server）。")

        if custom_server_url is not None:
            self.custom_server_url = normalize_server_url(custom_server_url)
        if official_relay_url is not None:
            self.official_relay_url = normalize_server_url(official_relay_url)

        if norm_mode == "lan":
            self.server_mode = "lan"
            self.public_base_url = ""
        elif norm_mode == "official_relay":
            if not self.official_relay_url:
                raise ValueError("尚未配置托管中继服务器地址，请填写托管中继地址，或直接切回「局域网直连」/「自有服务器」。")
            self.server_mode = "official_relay"
            self.public_base_url = self.official_relay_url
        else:
            if not self.custom_server_url:
                raise ValueError("请填写你自己的服务器地址（如 https://your-domain.com/ag-phone 或 Tailscale 地址）。")
            self.server_mode = "custom_server"
            self.public_base_url = self.custom_server_url

        self._save_config()
        return self.get_server_config(port=port)

    def set_target_project(self, project_id: str, sandbox_root: Optional[Path] = None) -> Dict[str, Any]:
        """Update the target Antigravity projectId and optional sandbox directory at runtime."""
        self.ag_client.project_id = project_id.strip()
        if sandbox_root is not None:
            self.sandbox_root = sandbox_root.expanduser().resolve()
            self.sandbox_root.mkdir(parents=True, exist_ok=True)
            self.folder_mgr = TaskFolderManager(self.sandbox_root, tasks_dir_name="")
        self._save_config()
        return {"project_id": self.ag_client.project_id, "sandbox_root": str(self.sandbox_root)}

    def list_harnesses(self) -> Dict[str, Any]:
        """Return status, availability, and model presets for all supported AgentHarnesses."""
        items = self.harness_registry.list_statuses()
        return {
            "default_harness": self.default_harness,
            "custom_harness_cmd": self.custom_harness_cmd,
            "harnesses": items,
        }

    def set_default_harness(self, harness_id: str, custom_cmd: Optional[str] = None) -> Dict[str, Any]:
        """Switch the default dispatch AgentHarness and optionally save a custom CLI template."""
        if custom_cmd is not None:
            self.custom_harness_cmd = custom_cmd.strip()
        if harness_id.strip():
            adapter = self.harness_registry.get(harness_id)
            if adapter is None:
                raise ValueError(f"不支持的 AgentHarness：{harness_id}（可选：{', '.join(self.harness_registry.ids())}）")
            self.default_harness = adapter.harness_id
        self._save_config()
        return self.list_harnesses()

    @staticmethod
    def _build_short_label(task_name: str, instruction: str) -> str:
        raw = (task_name or instruction or "手机任务").strip().splitlines()[0]
        cleaned = re.sub(r"^(请|帮我|麻烦|给我|我现在|现在|想让你)+", "", raw).strip(" ，。！？：:,.")
        short = (cleaned or raw)[:12].strip()
        return short or "手机任务"

    def _load_jobs(self) -> Dict[str, RemoteJobRecord]:
        if not self.jobs_path.exists():
            return {}
        try:
            raw = json.loads(self.jobs_path.read_text(encoding="utf-8"))
            valid_fields = set(RemoteJobRecord.__dataclass_fields__.keys())
            return {k: RemoteJobRecord(**{fk: fv for fk, fv in v.items() if fk in valid_fields}) for k, v in raw.items()}
        except Exception:
            return {}

    def _save_jobs(self) -> None:
        data = {k: v.to_dict() for k, v in self._jobs.items()}
        self.jobs_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def verify_token(self, token: Optional[str]) -> bool:
        if not token:
            return False
        return secrets.compare_digest(token.strip(), self.pairing_token)

    @staticmethod
    def _sanitize_folder_name(raw_name: str) -> str:
        name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (raw_name or "").strip())
        name = re.sub(r"\s+", " ", name).strip(" ._-")
        return name[:60]

    def _resolve_sandbox_folder(self, folder_name: str) -> Path:
        safe = self._sanitize_folder_name(folder_name)
        if not safe or safe in {".", ".."}:
            raise ValueError("文件夹名称不能为空或包含非法字符。")
        candidate = (self.sandbox_root / safe).resolve()
        if candidate.parent != self.sandbox_root.resolve():
            raise ValueError("文件夹必须位于独立沙盘根目录内。")
        return candidate

    @staticmethod
    def _normalize_projects(raw: Any) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        if not isinstance(raw, list):
            return out
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            p_raw = str(item.get("path") or "").strip()
            if not p_raw:
                continue
            p = Path(p_raw).expanduser().resolve()
            if not p.exists() or not p.is_dir():
                continue
            key = str(p)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "name": str(item.get("name") or p.name).strip() or p.name,
                    "path": key,
                    "project_id": str(item.get("project_id") or "").strip(),
                    "pinned": "1" if item.get("pinned", True) else "0",
                }
            )
        return out

    def list_computer_projects(self, limit: int = 40) -> List[Dict[str, Any]]:
        """List registered Antigravity projects plus auto-discovered local project directories (safe allowlist)."""
        persisted = self._load_config()
        registered = self._normalize_projects(persisted.get("projects")) or list(self.registered_projects)
        self.registered_projects = registered

        results: List[Dict[str, Any]] = []
        seen: set[str] = {str(self.sandbox_root.resolve())}

        for item in registered:
            p_str = item["path"]
            if p_str in seen:
                continue
            seen.add(p_str)
            results.append(
                {
                    "id": f"project:{p_str}",
                    "name": item["name"],
                    "path": p_str,
                    "project_id": item.get("project_id", ""),
                    "pinned": True,
                }
            )

        # Cross-machine auto-discovery of common workspace roots (only when not isolated in a test tmp_path)
        home = Path.home().resolve()
        if str(self.sandbox_root.resolve()).startswith(str(home)):
            candidate_roots = [
                home / "Projects",
                home / "Workspace",
                home / "Code",
                home / "WeChatProjects",
            ]
            discovered: List[Tuple[float, Dict[str, Any]]] = []
            for root in candidate_roots:
                if not root.exists() or not root.is_dir():
                    continue
                r_str = str(root.resolve())
                if r_str not in seen:
                    seen.add(r_str)
                    try:
                        mt = root.stat().st_mtime
                    except OSError:
                        mt = 0.0
                    discovered.append((mt, {"id": f"project:{r_str}", "name": root.name, "path": r_str, "project_id": "", "pinned": False}))
                try:
                    for child in root.iterdir():
                        if not child.is_dir() or child.name.startswith("."):
                            continue
                        c_str = str(child.resolve())
                        if c_str in seen:
                            continue
                        seen.add(c_str)
                        try:
                            mt = child.stat().st_mtime
                        except OSError:
                            mt = 0.0
                        discovered.append(
                            (mt, {"id": f"project:{c_str}", "name": child.name, "path": c_str, "project_id": "", "pinned": False})
                        )
                except OSError:
                    pass
            discovered.sort(key=lambda x: x[0], reverse=True)
            results.extend(d[1] for d in discovered)

        return results[:limit]

    def _resolve_allowed_project(self, target_spec: str) -> Optional[Dict[str, Any]]:
        """Resolve `project:<path>` strictly against the computer's allowlisted/discovered project list."""
        raw_path = target_spec[len("project:") :].strip()
        if not raw_path:
            return None
        wanted = str(Path(raw_path).expanduser().resolve())
        for proj in self.list_computer_projects(limit=200):
            if proj["path"] == wanted:
                return proj
        return None

    def list_work_folders(self, limit: int = 50) -> List[Dict[str, Any]]:
        """List selectable work folders inside `self.sandbox_root` (newest modified first)."""
        self.sandbox_root.mkdir(parents=True, exist_ok=True)
        items: List[Tuple[float, Dict[str, Any]]] = []
        for entry in self.sandbox_root.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                mtime = 0.0
            items.append(
                (
                    mtime,
                    {
                        "name": entry.name,
                        "path": str(entry.resolve()),
                        "updated_at": datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(),
                    },
                )
            )
        items.sort(key=lambda x: x[0], reverse=True)
        return [it[1] for it in items[:limit]]

    def create_work_folder(self, folder_name: str) -> Dict[str, Any]:
        """Create (or ensure) a named work folder inside `self.sandbox_root` with `inbound/` & `output/`."""
        target = self._resolve_sandbox_folder(folder_name)
        target.mkdir(parents=True, exist_ok=True)
        (target / "inbound").mkdir(exist_ok=True)
        (target / "output").mkdir(exist_ok=True)
        task_md = target / "TASK.md"
        if not task_md.exists():
            task_md.write_text(
                f"# {target.name}\n\n"
                f"- 工作目录：`{target}`\n"
                f"- 手机附件：`inbound/`\n"
                f"- 结果产物：`output/`\n",
                encoding="utf-8",
            )
        return {
            "name": target.name,
            "path": str(target),
            "inbound_path": str(target / "inbound"),
            "output_path": str(target / "output"),
        }

    def _is_path_allowlisted(self, candidate: Path) -> bool:
        resolved = candidate.expanduser().resolve()
        allowed_roots: List[Path] = [self.sandbox_root.resolve(), self.workspace_root.resolve()]
        for proj in self.list_computer_projects(limit=200):
            p = str(proj.get("path") or "").strip()
            if p:
                allowed_roots.append(Path(p).expanduser().resolve())
        for p in self._project_maps()[1].values():
            if p:
                allowed_roots.append(Path(p).expanduser().resolve())
        for job in self._jobs.values():
            if job.task_folder:
                allowed_roots.append(Path(job.task_folder).expanduser().resolve())
            if job.worktree_repo_root:
                allowed_roots.append(Path(job.worktree_repo_root).expanduser().resolve())
        r_str = str(resolved)
        for root in allowed_roots:
            root_str = str(root)
            if r_str == root_str or r_str.startswith(root_str + os.sep):
                return True
        return False

    async def resolve_git_workdir(self, conv_id: str = "", workdir: str = "") -> Path:
        """Resolve and validate a Git working directory for a conversation or explicit allowlisted path."""
        raw_dir = (workdir or "").strip()
        if raw_dir:
            if raw_dir.startswith("project:"):
                raw_dir = raw_dir[len("project:") :].strip()
            cand = Path(raw_dir).expanduser().resolve()
            if not self._is_path_allowlisted(cand):
                raise ValueError("目标目录不在允许的电脑项目或沙盘目录列表中。")
            if not cand.is_dir():
                raise ValueError(f"目录不存在：{cand}")
            return cand

        raw_cid = (conv_id or "").strip()
        if raw_cid:
            if raw_cid.startswith("job:") or raw_cid in self._jobs:
                jid = raw_cid[4:] if raw_cid.startswith("job:") else raw_cid
                rec = self._jobs.get(jid)
                if rec is None:
                    raise KeyError(f"未找到任务对话：{raw_cid}")
                cand = Path(rec.task_folder).expanduser().resolve()
                if not cand.is_dir():
                    raise ValueError(f"任务目录不存在：{cand}")
                return cand
            meta = self._conv_meta_cache.get(raw_cid)
            p_path = str((meta or {}).get("folder_path") or "").strip()
            if not p_path:
                try:
                    detail = await self.get_conversation_detail(raw_cid, limit=1)
                    p_path = str(detail.get("project_path") or "").strip()
                except Exception:
                    p_path = ""
            if p_path and Path(p_path).is_dir():
                return Path(p_path).expanduser().resolve()
            raise ValueError("当前会话未绑定本地项目目录，无法读取 Git Diff。")

        return self.workspace_root.resolve()

    async def dispatch_task(
        self,
        instruction: str,
        source: str = "mobile_web",
        task_name: str = "",
        model: str = "default",
        thinking_effort: str = "medium",
        security_level: str = "proceed-in-sandbox",
        uploaded_files: Optional[List[Tuple[str, bytes]]] = None,
        background: bool = False,
        target_folder: str = "",
        harness: str = "",
        use_worktree: bool = False,
        worktree_branch: str = "",
    ) -> RemoteJobRecord:
        """Create or reuse a sandbox/project work folder, stage uploaded phone files, and dispatch to the chosen AgentHarness.

        Supports Antigravity, DeepSeek Harness (`dsh`), WorkBuddy AI / CodeBuddy, OpenAI Codex,
        Claude Code, DeepSeek API, and custom CLI AgentHarnesses.
        When `background=True`, stages files and returns immediately (<5ms) while Vision OCR and
        harness execution run asynchronously in the background.
        """
        import asyncio as _asyncio

        clean_text = instruction.strip()
        if not clean_text and not uploaded_files:
            raise ValueError("指令文本与上传文件不能同时为空。")

        chosen_harness_id = normalize_harness_id(harness) if harness.strip() else self.default_harness
        adapter: Optional[AgentHarness] = self.harness_registry.get(chosen_harness_id)
        if adapter is None:
            raise ValueError(f"不支持的 AgentHarness：{harness}（可选：{', '.join(self.harness_registry.ids())}）")

        effort_key = (thinking_effort or "medium").strip().lower()
        if effort_key not in THINKING_EFFORT_DIRECTIVES:
            effort_key = "medium"
        sec_key = (security_level or "proceed-in-sandbox").strip().lower()
        if sec_key not in SECURITY_LEVEL_DIRECTIVES:
            sec_key = "proceed-in-sandbox"
        clean_model = (model or "default").strip() or "default"

        short_title = self._build_short_label(task_name, clean_text)
        chosen_folder = (target_folder or "").strip()
        explicit_project_id: Optional[str] = None
        is_existing_project = False

        if chosen_folder.startswith("project:"):
            proj = self._resolve_allowed_project(chosen_folder)
            if proj is None:
                raise ValueError("所选项目文件夹不在允许的电脑项目列表中。")
            folder_path = Path(proj["path"])
            ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
            inbound_dir = folder_path / ".ag_phone_inbox" / ts_tag
            folder_rel_path = proj["name"]
            task_id = f"proj_{proj['name']}"
            explicit_project_id = proj.get("project_id") or None
            use_folder_manifest = False
            is_existing_project = True
        elif chosen_folder and chosen_folder != "__auto__":
            created = self.create_work_folder(chosen_folder)
            folder_path = Path(created["path"])
            inbound_dir = Path(created["inbound_path"])
            folder_rel_path = created["name"]
            task_id = f"dir_{created['name']}"
            use_folder_manifest = (folder_path / ".task_meta.json").exists()
        else:
            folder_info = self.folder_mgr.open_task_folder(
                task_name=short_title,
                requirement=clean_text or "处理手机远程上传的文件",
                phone_context=f"来源：{source}（手机远程推送）",
            )
            folder_path = Path(folder_info.folder_path)
            inbound_dir = Path(folder_info.inbound_path)
            folder_rel_path = folder_info.rel_path
            task_id = folder_info.task_id
            use_folder_manifest = True

        active_wt_branch = ""
        active_wt_repo_root = ""
        if use_worktree:
            if not self.git_mgr.is_git_repo(folder_path):
                raise ValueError(f"所选目录不是 Git 仓库，无法启用独立 Git Worktree：{folder_path}")
            wt_info = self.git_mgr.create_worktree(
                folder_path,
                branch_name=(worktree_branch or "").strip(),
                label=short_title,
            )
            folder_path = Path(wt_info["worktree_path"])
            active_wt_branch = str(wt_info["branch"])
            active_wt_repo_root = str(wt_info["repo_root"])
            ts_tag_wt = datetime.now().strftime("%Y%m%d_%H%M%S")
            inbound_dir = folder_path / ".ag_phone_inbox" / ts_tag_wt
            folder_rel_path = f"{folder_rel_path} [{active_wt_branch}]"
            is_existing_project = True
            use_folder_manifest = False

        staged: List[Dict[str, Any]] = []
        staged_paths: List[Path] = []
        if uploaded_files:
            inbound_dir.mkdir(parents=True, exist_ok=True)
        for fname, content in uploaded_files or []:
            safe_name = Path(fname).name or "upload.bin"
            dest = inbound_dir / safe_name
            idx = 1
            while dest.exists():
                dest = inbound_dir / f"{dest.stem}_{idx}{dest.suffix}"
                idx += 1
            dest.write_bytes(content)
            rec_file: Dict[str, Any] = {
                "filename": dest.name,
                "local_path": str(dest.resolve()),
                "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
            staged.append(rec_file)
            staged_paths.append(dest)
            if use_folder_manifest:
                try:
                    self.folder_mgr.record_imported_file(folder_path, rec_file)
                except Exception:
                    pass

        job_id = f"rjob_{secrets.token_hex(5)}"
        rec = RemoteJobRecord(
            job_id=job_id,
            created_at=datetime.now(timezone.utc).isoformat(),
            user_text=clean_text,
            source=source,
            model=clean_model,
            task_id=task_id,
            task_folder=str(folder_path),
            task_rel_path=folder_rel_path,
            conversation_id="",
            antigravity_run_state="RUN_STATE_RUNNING",
            summary=f"已接收，正在目录 {folder_rel_path} 启动 {adapter.short_name}…",
            uploaded_files=staged,
            error="",
            thinking_effort=effort_key,
            security_level=sec_key,
            harness=adapter.harness_id,
            worktree_branch=active_wt_branch,
            worktree_repo_root=active_wt_repo_root,
        )
        self._jobs[job_id] = rec
        self._save_jobs()
        self.invalidate_conv_cache()
        try:
            self.power_mgr.notify_work_started(job_id)
        except Exception:
            pass

        async def _finish_dispatch() -> None:
            ocr_blocks: List[str] = []
            img_exts = {".png", ".jpg", ".jpeg", ".heic", ".webp"}
            for dest, rec_file in zip(staged_paths, staged):
                if dest.suffix.lower() in img_exts:
                    try:
                        from ag_phone_bridge.phone.ios_screen_ocr import ocr_image_async

                        ocr_res = await _asyncio.wait_for(ocr_image_async(dest), timeout=8.0)
                        ocr_txt = str(ocr_res.get("text") or "").strip()
                        if ocr_txt:
                            ocr_file = dest.with_suffix(dest.suffix + ".ocr.txt")
                            ocr_file.write_text(ocr_txt, encoding="utf-8")
                            rec_file["ocr_path"] = str(ocr_file.resolve())
                            rec_file["ocr_lines"] = int(ocr_res.get("line_count") or 0)
                            ocr_blocks.append(f"### 屏幕/图片文字识别（{dest.name}）\n{ocr_txt[:2200]}")
                    except Exception:
                        pass

            user_body = clean_text or "请整理并分析手机传来的内容。"
            if ocr_blocks:
                user_body = f"{user_body}\n\n" + "\n\n".join(ocr_blocks)
            dir_label = "目标项目目录" if is_existing_project else "独立工作目录"
            meta_lines = [
                f"> {dir_label}：`{folder_path}`（请在此目录内工作；完成后在目录内 `RESULT_SUMMARY.txt` 写 1–2 句中文结果摘要供手机语音播报）",
                f"> 执行策略：思考强度={THINKING_EFFORT_DIRECTIVES[effort_key]}；安全级别={SECURITY_LEVEL_DIRECTIVES[sec_key]}",
            ]
            if active_wt_branch:
                meta_lines.insert(
                    0,
                    f"> Git Worktree 隔离分支：`{active_wt_branch}`（独立工作树 `{folder_path}`，不会污染主工作树；可直接修改/提交）",
                )
            if staged:
                names_joined = "、".join(f"`{f['filename']}`" for f in staged)
                meta_lines.insert(0, f"> 手机附件：{names_joined}（已存入 `{inbound_dir}`，可直接读取原图或文件）")
            ag_prompt = f"{user_body}\n\n" + "\n".join(meta_lines)

            req = HarnessRunRequest(
                prompt=ag_prompt,
                short_title=short_title,
                folder_path=folder_path,
                folder_rel_path=folder_rel_path,
                inbound_dir=inbound_dir,
                is_existing_project=is_existing_project,
                model=clean_model,
                thinking_effort=effort_key,
                security_level=sec_key,
                source=source,
                explicit_project_id=explicit_project_id,
            )
            try:
                res = await adapter.execute(req)
                rec.conversation_id = res.conversation_id
                rec.antigravity_run_state = res.run_state
                rec.response_file = res.response_file
                if res.summary:
                    rec.summary = res.summary
                elif res.ok:
                    rec.summary = f"已派发到 {adapter.short_name}（目录：{folder_rel_path}）"
                rec.error = res.error
            except Exception as exc:
                rec.antigravity_run_state = "DISPATCH_FAILED"
                rec.error = str(exc)
            self._jobs[job_id] = rec
            self._save_jobs()
            if rec.antigravity_run_state != "RUN_STATE_RUNNING":
                try:
                    self.power_mgr.notify_work_finished(job_id)
                except Exception:
                    pass

        if background:
            _asyncio.create_task(_finish_dispatch())
            return rec

        await _finish_dispatch()
        return rec

    async def refresh_job(self, job_id: str) -> RemoteJobRecord:
        rec = self._jobs.get(job_id)
        if rec is None:
            raise KeyError(f"Unknown remote job_id: {job_id}")
        adapter = self.harness_registry.get(rec.harness or "antigravity")
        if rec.conversation_id and adapter is not None and adapter.supports_native_conversation:
            try:
                polled = await adapter.poll(rec.conversation_id)
                if polled is not None:
                    rec.antigravity_run_state = polled.run_state or rec.antigravity_run_state
                    if polled.summary:
                        rec.summary = polled.summary
            except Exception as exc:
                rec.error = str(exc)

        summary_file = Path(rec.task_folder) / "RESULT_SUMMARY.txt"
        if summary_file.exists():
            txt = summary_file.read_text(encoding="utf-8", errors="replace").strip()
            if txt:
                rec.summary = txt
        if rec.antigravity_run_state in {"RUN_STATE_IDLE", "DISPATCH_FAILED"}:
            try:
                self.power_mgr.notify_work_finished(job_id)
            except Exception:
                pass
        self._save_jobs()
        return rec

    async def list_jobs(self, refresh_active: bool = True, limit: int = 20) -> List[RemoteJobRecord]:
        ordered = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)[:limit]
        if refresh_active:
            for j in ordered:
                if j.conversation_id and j.antigravity_run_state in {"RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"}:
                    try:
                        await self.refresh_job(j.job_id)
                    except Exception:
                        pass
        return ordered

    def _load_antigravity_projects(self) -> List[Dict[str, str]]:
        """Auto-discover Antigravity desktop project ID -> folder name & path from ~/.gemini/config/projects/*.json."""
        # Skip scanning real ~/.gemini when running inside an isolated test tmp_path
        home = Path.home().resolve()
        if not str(self.sandbox_root.resolve()).startswith(str(home)):
            return []
        proj_dir = home / ".gemini" / "config" / "projects"
        if not proj_dir.is_dir():
            return []
        found: List[Dict[str, str]] = []
        try:
            for fp in sorted(proj_dir.glob("*.json")):
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                pid = str(data.get("id") or fp.stem).strip()
                name = str(data.get("name") or "").strip()
                folder_path = ""
                resources = (data.get("projectResources") or {}).get("resources") or []
                for res in resources:
                    if isinstance(res, dict) and res.get("folderUri"):
                        uri = str(res["folderUri"]).strip()
                        if uri.startswith("file://"):
                            folder_path = urllib.parse.unquote(uri[len("file://") :])
                            break
                if not name and folder_path:
                    name = Path(folder_path).name
                if pid and (name or folder_path):
                    found.append({"project_id": pid, "name": name or pid[:8], "path": folder_path})
        except OSError:
            pass
        return found

    def _project_maps(self) -> Tuple[Dict[str, str], Dict[str, str]]:
        now = time.monotonic()
        if self._proj_maps_cache is not None and (now - self._proj_maps_cache[0]) < 30.0:
            return self._proj_maps_cache[1], self._proj_maps_cache[2]
        name_map: Dict[str, str] = {}
        path_map: Dict[str, str] = {}
        for item in self._load_antigravity_projects():
            pid = item["project_id"]
            if item["name"]:
                name_map[pid] = item["name"]
            if item["path"]:
                path_map[pid] = item["path"]
        for p in self.list_computer_projects(limit=100):
            pid = str(p.get("project_id") or "").strip()
            if pid:
                if p.get("name"):
                    name_map[pid] = str(p["name"])
                if p.get("path"):
                    path_map[pid] = str(p["path"])
        self._proj_maps_cache = (now, name_map, path_map)
        return name_map, path_map

    def invalidate_conv_cache(self) -> None:
        self._conv_list_cache.clear()
        self._conv_rpc_cache.clear()
        self._proj_maps_cache = None

    def _project_name_map(self) -> Dict[str, str]:
        return self._project_maps()[0]

    # ------------------------------------------------------------------
    # Cross-Process In-Session Reply Queue & Live MCP Aux-Pane Registry
    # ------------------------------------------------------------------
    @staticmethod
    def _atomic_write_json(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + f".tmp.{secrets.token_hex(3)}")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _load_json_safe(self, path: Path, default: Any) -> Any:
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def register_aux_pane(self, pane_id: str, bound_conv_id: str = "", can_send: bool = True) -> Dict[str, Any]:
        """Record a live heartbeat from an Antigravity `aux_pane` MCP App instance capable of `app.sendMessage()`."""
        pid = (pane_id or "").strip() or "default"
        now = time.time()
        panes = self._load_json_safe(self.aux_panes_path, {})
        if not isinstance(panes, dict):
            panes = {}
        # Prune stale panes older than 30s
        panes = {k: v for k, v in panes.items() if isinstance(v, dict) and (now - float(v.get("ts") or 0)) < 30.0}
        entry = {
            "pane_id": pid,
            "bound_conv_id": (bound_conv_id or "").strip(),
            "can_send": bool(can_send),
            "ts": now,
        }
        panes[pid] = entry
        self._atomic_write_json(self.aux_panes_path, panes)
        return entry

    def get_connected_pane_convs(self, max_age_sec: float = 8.0) -> set[str]:
        now = time.time()
        panes = self._load_json_safe(self.aux_panes_path, {})
        if not isinstance(panes, dict):
            return set()
        out: set[str] = set()
        for v in panes.values():
            if not isinstance(v, dict):
                continue
            if v.get("can_send") and (now - float(v.get("ts") or 0)) <= max_age_sec:
                cid = str(v.get("bound_conv_id") or "").strip()
                if cid:
                    out.add(cid)
        return out

    def is_aux_pane_connected(self, conv_id: str, max_age_sec: float = 8.0) -> bool:
        cid = (conv_id or "").strip()
        if not cid:
            return False
        return cid in self.get_connected_pane_convs(max_age_sec=max_age_sec)

    def register_desktop_bridge(
        self,
        *,
        available: bool = True,
        pid: int = 0,
        capabilities: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Record a live heartbeat from an Antigravity-hosted MCP worker that holds macOS Accessibility trust."""
        entry = {
            "available": bool(available),
            "pid": int(pid or os.getpid()),
            "capabilities": list(capabilities or ["antigravity"]),
            "ts": time.time(),
        }
        self._atomic_write_json(self.desktop_bridge_path, entry)
        return entry

    def is_desktop_bridge_alive(self, max_age_sec: float = 25.0, capability: Optional[str] = None) -> bool:
        if os.getenv("PYTEST_CURRENT_TEST"):
            return False
        data = self._load_json_safe(self.desktop_bridge_path, {})
        if not isinstance(data, dict) or not data.get("available"):
            return False
        if (time.time() - float(data.get("ts") or 0.0)) > max_age_sec:
            return False
        if capability:
            caps = data.get("capabilities")
            if not isinstance(caps, list) or capability not in caps:
                return False
        return True

    def is_desktop_direct_available(self) -> bool:
        return self.desktop_sender.is_available() or self.is_desktop_bridge_alive()

    def can_direct_deliver(self, conv_id: str) -> bool:
        return self.is_aux_pane_connected(conv_id) or self.is_desktop_direct_available()

    async def send_to_workbuddy_desktop(
        self,
        *,
        prompt: str,
        new_chat: bool = True,
        title: str = "",
        timeout: float = 14.0,
    ) -> Dict[str, Any]:
        """Deliver a prompt straight into the native macOS WorkBuddy AI.app window (direct AX or via Antigravity MCP worker)."""
        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            return {"ok": False, "error": "empty_prompt"}
        if self.desktop_sender.is_available():
            return await self.desktop_sender.send_to_workbuddy(
                text=clean_prompt,
                new_chat=new_chat,
                title=title,
                timeout=timeout,
            )
        if not self.is_desktop_bridge_alive(capability="workbuddy"):
            return {"ok": False, "error": "workbuddy_desktop_bridge_not_ready"}

        item = self.enqueue_pending_reply(
            conv_id="wb:new" if new_chat else f"wb:{title or 'current'}",
            user_text=clean_prompt[:120],
            delivery_text=clean_prompt,
            title="" if new_chat else title,
            send_mode="new" if new_chat else "continue",
            action="workbuddy_send",
        )
        rid = str(item.get("reply_id") or "")
        deadline = time.monotonic() + max(4.0, float(timeout))
        while time.monotonic() < deadline:
            await asyncio.sleep(0.08)
            st = self.get_reply_status(rid)
            if not st:
                break
            status = str(st.get("status") or "")
            if status == "delivered":
                return {"ok": True, "method": st.get("delivery_via") or "workbuddy_ax_bridge"}
            if status == "failed":
                return {"ok": False, "error": str(st.get("error") or "workbuddy_desktop_failed")}
        return {"ok": False, "error": "workbuddy_desktop_bridge_timeout"}

    def _load_reply_queue(self) -> List[Dict[str, Any]]:
        raw = self._load_json_safe(self.reply_queue_path, [])
        return raw if isinstance(raw, list) else []

    def _save_reply_queue(self, items: List[Dict[str, Any]]) -> None:
        # Keep recent 200 items max (all queued/delivering + recent delivered/cancelled)
        active = [x for x in items if x.get("status") in {"queued", "delivering"}]
        history = [x for x in items if x.get("status") not in {"queued", "delivering"}][-80:]
        self._atomic_write_json(self.reply_queue_path, history + active)

    def list_pending_replies(self, conv_id: Optional[str] = None) -> List[Dict[str, Any]]:
        items = self._load_reply_queue()
        now = time.time()
        out: List[Dict[str, Any]] = []
        changed = False
        for it in items:
            # Recover stuck "delivering" items after 15s
            if it.get("status") == "delivering" and (now - float(it.get("claimed_ts") or 0)) > 15.0:
                it["status"] = "queued"
                changed = True
            if it.get("status") not in {"queued", "delivering"}:
                continue
            if conv_id is not None and it.get("conv_id") != conv_id:
                continue
            out.append(it)
        if changed:
            self._save_reply_queue(items)
        return out

    def enqueue_in_session_reply(
        self,
        conv_id: str,
        user_text: str,
        delivery_text: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
        *,
        send_mode: str = "auto",
        title: str = "",
        action: str = "send",
    ) -> Dict[str, Any]:
        items = self._load_reply_queue()
        item = {
            "reply_id": f"rep_{secrets.token_hex(5)}",
            "conv_id": conv_id,
            "user_text": user_text,
            "delivery_text": delivery_text,
            "attachments": attachments or [],
            "send_mode": (send_mode or "auto").strip().lower(),
            "title": (title or "").strip(),
            "action": (action or "send").strip().lower(),
            "status": "queued",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "created_ts": time.time(),
            "claimed_ts": 0.0,
            "delivered_at": "",
            "delivery_via": "",
            "queued_with_send_now": False,
            "send_now_triggered": False,
            "error": "",
        }
        items.append(item)
        self._save_reply_queue(items)
        return item

    def claim_next_desktop_reply(self, worker_id: str = "mcp_desktop") -> Optional[Dict[str, Any]]:
        """Atomically claim the oldest queued reply eligible for native macOS Accessibility delivery."""
        items = self._load_reply_queue()
        now = time.time()
        connected = self.get_connected_pane_convs()
        for it in items:
            if it.get("status") == "delivering" and (now - float(it.get("claimed_ts") or 0)) > 15.0:
                it["status"] = "queued"
            if it.get("status") != "queued":
                continue
            cid = str(it.get("conv_id") or "")
            act = str(it.get("action") or "send").lower()
            sm = str(it.get("send_mode") or "auto").lower()
            # Give connected aux_pane 0.5s first chance for normal messages; claim immediately otherwise!
            age = now - float(it.get("created_ts") or now)
            # Safety guard: NEVER replay old abandoned queue items (>60s) on server restart!
            if age > 60.0:
                continue
            if cid in connected and act != "send_now" and sm != "immediate" and age < 0.5:
                continue
            # Do not repeatedly hammer permanently-failed stale items older than 60s
            if it.get("desktop_attempts", 0) >= 2:
                continue
            it["status"] = "delivering"
            it["claimed_by"] = worker_id
            it["claimed_ts"] = now
            it["desktop_attempts"] = int(it.get("desktop_attempts") or 0) + 1
            self._save_reply_queue(items)
            return dict(it)
        return None

    def claim_pending_reply(self, pane_id: str, bound_conv_id: str = "") -> Optional[Dict[str, Any]]:
        """Atomically claim the oldest queued mobile reply matching `bound_conv_id` for `app.sendMessage()`."""
        self.register_aux_pane(pane_id=pane_id, bound_conv_id=bound_conv_id, can_send=True)
        cid = (bound_conv_id or "").strip()
        if not cid:
            return None
        items = self._load_reply_queue()
        now = time.time()
        for it in items:
            if it.get("status") == "delivering" and (now - float(it.get("claimed_ts") or 0)) > 15.0:
                it["status"] = "queued"
            if it.get("conv_id") == cid and it.get("status") == "queued":
                it["status"] = "delivering"
                it["claimed_by"] = pane_id
                it["claimed_ts"] = now
                self._save_reply_queue(items)
                return dict(it)
        return None

    def ack_pending_reply(
        self,
        reply_id: str,
        ok: bool,
        error: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        items = self._load_reply_queue()
        for it in items:
            if it.get("reply_id") == reply_id:
                if ok:
                    it["status"] = "delivered"
                    it["delivered_at"] = datetime.now(timezone.utc).isoformat()
                    it["error"] = ""
                    if isinstance(meta, dict):
                        if meta.get("method"):
                            it["delivery_via"] = str(meta["method"])
                        if "queued_with_send_now" in meta:
                            it["queued_with_send_now"] = bool(meta["queued_with_send_now"])
                        if "send_now_triggered" in meta:
                            it["send_now_triggered"] = bool(meta["send_now_triggered"])
                else:
                    it["status"] = "failed" if str(it.get("action") or "").lower() == "workbuddy_send" else "queued"
                    it["error"] = str(error or "")[:240]
                self._save_reply_queue(items)
                return dict(it)
        return None

    def get_reply_status(self, reply_id: str) -> Optional[Dict[str, Any]]:
        for it in self._load_reply_queue():
            if it.get("reply_id") == reply_id:
                return dict(it)
        return None

    def cancel_pending_reply(self, conv_id: str, reply_id: str) -> bool:
        raw_id = (conv_id or "").strip()
        if raw_id.startswith("job:") or raw_id in self._jobs:
            jid = raw_id[4:] if raw_id.startswith("job:") else raw_id
            rec = self._jobs.get(jid)
            if rec is None:
                return False
            before = len(rec.pending_queue)
            rec.pending_queue = [q for q in rec.pending_queue if q.get("reply_id") != reply_id]
            if len(rec.pending_queue) != before:
                self._save_jobs()
                return True
            return False

        items = self._load_reply_queue()
        for it in items:
            if it.get("conv_id") == raw_id and it.get("reply_id") == reply_id and it.get("status") in {"queued", "delivering"}:
                it["status"] = "cancelled"
                self._save_reply_queue(items)
                return True
        return False

    async def _stage_reply_files(
        self,
        target_dir: Path,
        uploaded_files: Optional[List[Tuple[str, bytes]]],
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Stage uploaded phone images/files with SHA-256 and offline Apple Vision OCR for screenshots."""
        import asyncio as _asyncio

        staged: List[Dict[str, Any]] = []
        ocr_blocks: List[str] = []
        if not uploaded_files:
            return staged, ocr_blocks
        target_dir.mkdir(parents=True, exist_ok=True)
        img_exts = {".png", ".jpg", ".jpeg", ".heic", ".webp"}
        for fname, content in uploaded_files:
            safe_name = Path(fname).name or "upload.bin"
            dest = target_dir / safe_name
            idx = 1
            while dest.exists():
                dest = target_dir / f"{dest.stem}_{idx}{dest.suffix}"
                idx += 1
            dest.write_bytes(content)
            rec_file: Dict[str, Any] = {
                "filename": dest.name,
                "local_path": str(dest.resolve()),
                "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
            if dest.suffix.lower() in img_exts:
                try:
                    from ag_phone_bridge.phone.ios_screen_ocr import ocr_image_async

                    ocr_res = await _asyncio.wait_for(ocr_image_async(dest), timeout=8.0)
                    ocr_txt = str(ocr_res.get("text") or "").strip()
                    if ocr_txt:
                        ocr_file = dest.with_suffix(dest.suffix + ".ocr.txt")
                        ocr_file.write_text(ocr_txt, encoding="utf-8")
                        rec_file["ocr_path"] = str(ocr_file.resolve())
                        rec_file["ocr_lines"] = int(ocr_res.get("line_count") or 0)
                        ocr_blocks.append(f"### 图片文字识别（{dest.name}）\n{ocr_txt[:2000]}")
                except Exception:
                    pass
            staged.append(rec_file)
        return staged, ocr_blocks

    def _overlay_live_queue_meta(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Overlay zero-latency live `pane_connected` & `pending_count` onto a cached conversation list."""
        connected_convs = self.get_connected_pane_convs()
        pending_by_conv: Dict[str, int] = {}
        for p_it in self.list_pending_replies():
            c_key = str(p_it.get("conv_id") or "")
            pending_by_conv[c_key] = pending_by_conv.get(c_key, 0) + 1
        for it in payload.get("conversations") or []:
            cid = str(it.get("id") or "")
            if it.get("kind") == "antigravity":
                it["pane_connected"] = cid in connected_convs
                it["pending_count"] = pending_by_conv.get(cid, 0)
        return payload

    async def list_live_conversations(
        self,
        limit: int = 50,
        include_archived: bool = False,
        brain_root: Optional[Path] = None,
        fresh: bool = False,
    ) -> Dict[str, Any]:
        """List active & recent conversations grouped by desktop project/folder with sub-ms SWR caching."""
        import asyncio as _asyncio

        cache_key = (int(limit), bool(include_archived))
        now = time.monotonic()
        cached_entry = self._conv_list_cache.get(cache_key)
        if not fresh and brain_root is None and cached_entry is not None:
            age = now - cached_entry[0]
            if age < 2.0:
                return self._overlay_live_queue_meta(cached_entry[1])
            if age < 20.0:
                # Stale-while-revalidate: serve instantly in <0.5ms and refresh asynchronously!
                if cache_key not in self._conv_refresh_inflight or self._conv_refresh_inflight[cache_key].done():
                    self._conv_refresh_inflight[cache_key] = _asyncio.create_task(
                        self.list_live_conversations(limit=limit, include_archived=include_archived, fresh=True)
                    )
                return self._overlay_live_queue_meta(cached_entry[1])

        proj_names, proj_paths = self._project_maps()
        connected_convs = self.get_connected_pane_convs()
        pending_all = self.list_pending_replies()
        pending_by_conv: Dict[str, int] = {}
        for p_it in pending_all:
            c_key = str(p_it.get("conv_id") or "")
            pending_by_conv[c_key] = pending_by_conv.get(c_key, 0) + 1

        items: List[Dict[str, Any]] = []
        seen_ag_ids: set[str] = set()
        ag_items: List[Dict[str, Any]] = []

        if self.ag_client.is_configured or self.ag_client._reload_from_config():
            try:
                convs = await self.ag_client.list_conversations(
                    page_size=min(80, max(20, limit)),
                    include_archived=include_archived,
                    all_projects=True,
                )
                self._ag_reachable = True
                self._ag_last_error = ""
                for c in convs:
                    cid = str(c.get("id") or "").strip()
                    if not cid:
                        continue
                    seen_ag_ids.add(cid)
                    meta = c.get("metadata") or {}
                    ann = c.get("annotations") or {}
                    st = c.get("state") or {}
                    pid = str(meta.get("projectId") or "").strip()
                    run_state = str(st.get("runState") or "RUN_STATE_IDLE")
                    title = str(ann.get("title") or st.get("summary") or f"对话 {cid[:8]}").strip()
                    updated_at = str(st.get("updateTime") or meta.get("createTime") or "")
                    if not pid or pid == "outside-of-project":
                        folder_key = "__outside__"
                        folder_name = "独立会话"
                        folder_path = ""
                    else:
                        folder_key = f"proj:{pid}"
                        folder_name = proj_names.get(pid) or f"项目 {pid[:8]}"
                        folder_path = proj_paths.get(pid, "")
                    ag_entry = {
                        "id": cid,
                        "kind": "antigravity",
                        "harness": "antigravity",
                        "harness_name": "Antigravity",
                        "title": title,
                        "summary": str(st.get("summary") or ""),
                        "run_state": run_state,
                        "running": run_state in {"RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"},
                        "project_id": pid,
                        "project_name": folder_name,
                        "folder_key": folder_key,
                        "folder_name": folder_name,
                        "folder_path": folder_path,
                        "pinned": bool(ann.get("pinned")),
                        "starred": bool(ann.get("starred")),
                        "archived": bool(ann.get("archived")),
                        "tags": list(ann.get("tags") or meta.get("tags") or []),
                        "updated_at": updated_at,
                        "can_annotate": True,
                        "pane_connected": (cid in connected_convs) or self.is_desktop_direct_available(),
                        "desktop_direct": self.is_desktop_direct_available(),
                        "pending_count": pending_by_conv.get(cid, 0),
                    }
                    ag_items.append(ag_entry)
                    items.append(ag_entry)
                if not include_archived and brain_root is None and ag_items:
                    try:
                        self._atomic_write_json(self.ag_convs_snapshot_path, ag_items[:80])
                    except Exception:
                        pass
            except Exception:
                self._ag_reachable = False
                self._ag_last_error = (
                    f"本地 Antigravity 端口（{self.ag_client.ls_address}）暂不可达，可能已重启换端口；"
                    "以下先展示最近缓存对话，电脑端 Antigravity 任意对话活动后将自动恢复实时同步。"
                )
                cached_snap = self._load_json_safe(self.ag_convs_snapshot_path, [])
                if isinstance(cached_snap, list):
                    for snap_it in cached_snap:
                        if not isinstance(snap_it, dict):
                            continue
                        scid = str(snap_it.get("id") or "").strip()
                        if not scid or scid in seen_ag_ids:
                            continue
                        seen_ag_ids.add(scid)
                        copy_it = dict(snap_it)
                        copy_it["running"] = False
                        copy_it["run_state"] = "RUN_STATE_IDLE"
                        copy_it["stale"] = True
                        copy_it["pane_connected"] = scid in connected_convs
                        copy_it["pending_count"] = pending_by_conv.get(scid, 0)
                        items.append(copy_it)

        # Include non-Antigravity CLI/API harness jobs
        for j in sorted(self._jobs.values(), key=lambda x: x.updated_at or x.created_at, reverse=True)[:limit]:
            if j.conversation_id and j.conversation_id in seen_ag_ids:
                continue
            adapter = self.harness_registry.get(j.harness or "antigravity")
            h_name = adapter.short_name if adapter else (j.harness or "Agent")
            run_state = j.antigravity_run_state or "RUN_STATE_IDLE"
            folder_label = Path(j.task_folder).name if j.task_folder else (j.task_rel_path or "独立沙盘")
            # Match known Antigravity project folder if job ran inside one
            matched_key = f"dir:{j.task_folder or folder_label}"
            for pid_k, p_path in proj_paths.items():
                if p_path and j.task_folder and str(Path(j.task_folder).resolve()) == str(Path(p_path).resolve()):
                    matched_key = f"proj:{pid_k}"
                    folder_label = proj_names.get(pid_k) or folder_label
                    break
            items.append(
                {
                    "id": f"job:{j.job_id}",
                    "kind": "job",
                    "harness": j.harness or "antigravity",
                    "harness_name": h_name,
                    "title": (j.user_text.splitlines()[0][:48] if j.user_text else j.task_rel_path) or j.job_id,
                    "summary": j.summary or j.error or "",
                    "run_state": run_state,
                    "running": run_state in {"RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"},
                    "project_id": "",
                    "project_name": folder_label,
                    "folder_key": matched_key,
                    "folder_name": folder_label,
                    "folder_path": j.task_folder,
                    "pinned": False,
                    "starred": False,
                    "archived": False,
                    "tags": [j.source],
                    "updated_at": j.updated_at or j.created_at,
                    "can_annotate": False,
                    "pane_connected": True,
                    "pending_count": len(j.pending_queue),
                    "model": j.model or "default",
                    "worktree_branch": j.worktree_branch,
                    "worktree_repo_root": j.worktree_repo_root,
                }
            )

        # Sort chronologically by most recent chat time descending (matching desktop sidebar)
        items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        sliced = items[:limit]

        # Build desktop-style folder groups, ordered by each folder's most recent conversation time
        group_map: Dict[str, Dict[str, Any]] = {}
        for it in sliced:
            gk = str(it.get("folder_key") or "__outside__")
            g = group_map.get(gk)
            if g is None:
                g = {
                    "folder_key": gk,
                    "folder_name": str(it.get("folder_name") or "独立会话"),
                    "folder_path": str(it.get("folder_path") or ""),
                    "latest_updated_at": str(it.get("updated_at") or ""),
                    "running_count": 0,
                    "conversations": [],
                }
                group_map[gk] = g
            g["conversations"].append(it)
            if it.get("running"):
                g["running_count"] += 1
            if str(it.get("updated_at") or "") > g["latest_updated_at"]:
                g["latest_updated_at"] = str(it.get("updated_at") or "")

        groups = list(group_map.values())
        for g in groups:
            g["conversations"].sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        groups.sort(key=lambda g: (0 if g["folder_key"] == "__outside__" else 1, g["latest_updated_at"]), reverse=True)

        running_count = sum(1 for x in sliced if x["running"])
        result = {
            "conversations": sliced,
            "groups": groups,
            "running_count": running_count,
            "total": len(sliced),
            "antigravity_reachable": self._ag_reachable is not False,
            "antigravity_error": self._ag_last_error,
        }
        for it in sliced:
            if it.get("kind") == "antigravity":
                self._conv_meta_cache[str(it["id"])] = dict(it)
        if brain_root is None:
            self._conv_list_cache[cache_key] = (time.monotonic(), result)
        return result

    async def get_conversation_detail(
        self,
        conv_id: str,
        *,
        limit: int = 40,
        brain_root: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Return live status, metadata, chronological messages, and pending queued replies for a conversation."""
        raw_id = (conv_id or "").strip()
        if raw_id.startswith("job:") or raw_id in self._jobs:
            jid = raw_id[4:] if raw_id.startswith("job:") else raw_id
            rec = self._jobs.get(jid)
            if rec is None:
                raise KeyError(f"未找到任务对话：{raw_id}")
            rec = await self.refresh_job(jid)
            adapter = self.harness_registry.get(rec.harness or "antigravity")
            msgs: List[Dict[str, Any]] = []
            if rec.turns:
                msgs = list(rec.turns)
            else:
                if rec.user_text:
                    msgs.append({"role": "user", "text": rec.user_text, "created_at": rec.created_at})
                resp_txt = ""
                if rec.response_file and Path(rec.response_file).exists():
                    resp_txt = Path(rec.response_file).read_text(encoding="utf-8", errors="replace").strip()
                elif rec.summary or rec.error:
                    resp_txt = rec.summary or f"错误：{rec.error}"
                if resp_txt:
                    msgs.append({"role": "assistant", "text": resp_txt[:8000], "created_at": rec.updated_at or rec.created_at})
            return {
                "id": f"job:{rec.job_id}",
                "kind": "job",
                "harness": rec.harness,
                "harness_name": adapter.short_name if adapter else rec.harness,
                "title": (rec.user_text.splitlines()[0][:48] if rec.user_text else rec.task_rel_path),
                "summary": rec.summary,
                "run_state": rec.antigravity_run_state,
                "running": rec.antigravity_run_state in {"RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"},
                "project_name": rec.task_rel_path,
                "task_folder": rec.task_folder,
                "project_path": rec.task_folder,
                "model": rec.model or "default",
                "worktree_branch": rec.worktree_branch,
                "worktree_repo_root": rec.worktree_repo_root,
                "pinned": False,
                "starred": False,
                "archived": False,
                "can_annotate": False,
                "pane_connected": True,
                "pending_replies": list(rec.pending_queue),
                "latest_activity": "后台执行中…" if rec.antigravity_run_state == "RUN_STATE_RUNNING" else "",
                "messages": msgs[-limit:],
            }

        # Antigravity conversation: cache GetConversation RPC for 1.5s while ALWAYS reading mtime-cached transcript + live queue/pane!
        if not (self.ag_client.is_configured or self.ag_client._reload_from_config()):
            raise RuntimeError("未连接到本地 Antigravity。")
        now_m = time.monotonic()
        rpc_hit = self._conv_rpc_cache.get(raw_id) if brain_root is None else None
        if rpc_hit is not None and (now_m - rpc_hit[0]) < 1.5:
            conv = rpc_hit[1]
        else:
            conv = await self.ag_client.get_conversation(raw_id)
            if brain_root is None:
                if len(self._conv_rpc_cache) > 64:
                    self._conv_rpc_cache.clear()
                self._conv_rpc_cache[raw_id] = (now_m, conv)
        meta = conv.get("metadata") or {}
        ann = conv.get("annotations") or {}
        st = conv.get("state") or {}
        pid = str(meta.get("projectId") or "")
        proj_names, proj_paths = self._project_maps()
        run_state = str(st.get("runState") or "RUN_STATE_IDLE")
        tr = read_antigravity_transcript(raw_id, brain_root=brain_root, limit=limit)
        cid_norm = str(conv.get("id") or raw_id)
        return {
            "id": cid_norm,
            "kind": "antigravity",
            "harness": "antigravity",
            "harness_name": "Antigravity",
            "title": str(ann.get("title") or st.get("summary") or f"对话 {raw_id[:8]}").strip(),
            "summary": str(st.get("summary") or ""),
            "run_state": run_state,
            "running": run_state in {"RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"},
            "project_id": pid,
            "environment_id": str(meta.get("environmentId") or ""),
            "project_name": proj_names.get(pid, "独立会话" if pid == "outside-of-project" else ""),
            "project_path": proj_paths.get(pid, ""),
            "pinned": bool(ann.get("pinned")),
            "starred": bool(ann.get("starred")),
            "archived": bool(ann.get("archived")),
            "tags": list(ann.get("tags") or meta.get("tags") or []),
            "updated_at": str(st.get("updateTime") or meta.get("createTime") or ""),
            "can_annotate": True,
            "pane_connected": self.can_direct_deliver(cid_norm),
            "desktop_direct": self.is_desktop_direct_available(),
            "pending_replies": self.list_pending_replies(cid_norm),
            "latest_activity": tr["latest_activity"] if run_state == "RUN_STATE_RUNNING" else "",
            "messages": tr["messages"],
        }

    async def _drain_job_queue(self, job_id: str) -> None:
        import asyncio as _asyncio

        lock = self._job_reply_locks.get(job_id)
        if lock is None:
            lock = _asyncio.Lock()
            self._job_reply_locks[job_id] = lock
        if lock.locked():
            return
        async with lock:
            while True:
                rec = self._jobs.get(job_id)
                if rec is None or not rec.pending_queue:
                    break
                # Wait briefly if initial dispatch is still running
                if rec.antigravity_run_state == "RUN_STATE_RUNNING":
                    await _asyncio.sleep(0.3)
                    continue
                item = rec.pending_queue.pop(0)
                rec.antigravity_run_state = "RUN_STATE_RUNNING"
                rec.updated_at = datetime.now(timezone.utc).isoformat()
                if not rec.turns and rec.user_text:
                    rec.turns.append({"role": "user", "text": rec.user_text, "created_at": rec.created_at})
                    if rec.response_file and Path(rec.response_file).exists():
                        rec.turns.append(
                            {
                                "role": "assistant",
                                "text": Path(rec.response_file).read_text(encoding="utf-8", errors="replace").strip()[:8000],
                                "created_at": rec.created_at,
                            }
                        )
                rec.turns.append(
                    {
                        "role": "user",
                        "text": item["user_text"],
                        "created_at": item["created_at"],
                        "attachments": item.get("attachments") or [],
                    }
                )
                self._save_jobs()

                target_harness_id = str(item.get("harness") or rec.harness or "antigravity")
                if target_harness_id and target_harness_id != rec.harness:
                    rec.harness = target_harness_id
                if item.get("model") and item.get("model") != "default":
                    rec.model = str(item["model"])
                adapter = self.harness_registry.get(rec.harness or "antigravity")
                if adapter is None:
                    rec.antigravity_run_state = "DISPATCH_FAILED"
                    rec.error = f"未知引擎：{rec.harness}"
                    self._save_jobs()
                    break

                folder_path = Path(rec.task_folder)
                ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
                is_sb = str(folder_path.resolve()).startswith(str(self.sandbox_root.resolve()) + os.sep)
                inbound_dir = (folder_path / "inbound") if is_sb else (folder_path / ".ag_phone_inbox" / ts_tag)
                history_lines: List[str] = []
                for t in rec.turns[-8:-1]:
                    r_lbl = "用户" if t.get("role") == "user" else "助手"
                    history_lines.append(f"- **{r_lbl}**：{str(t.get('text') or '')[:600]}")
                prompt = item["delivery_text"]
                if history_lines:
                    prompt += "\n\n### 本会话上文\n" + "\n".join(history_lines)

                req = HarnessRunRequest(
                    prompt=prompt,
                    short_title=rec.task_rel_path[:20],
                    folder_path=folder_path,
                    folder_rel_path=rec.task_rel_path,
                    inbound_dir=inbound_dir,
                    is_existing_project=not is_sb,
                    model=item.get("model") or rec.model or "default",
                    thinking_effort=item.get("thinking_effort") or rec.thinking_effort,
                    security_level=item.get("security_level") or rec.security_level,
                    source="mobile_reply",
                )
                try:
                    self.power_mgr.notify_work_started(f"job_{job_id}")
                except Exception:
                    pass
                try:
                    res = await adapter.execute(req)
                    rec.antigravity_run_state = res.run_state
                    rec.response_file = res.response_file or rec.response_file
                    rec.summary = res.summary or rec.summary
                    rec.error = res.error
                    reply_body = ""
                    if res.response_file and Path(res.response_file).exists():
                        reply_body = Path(res.response_file).read_text(encoding="utf-8", errors="replace").strip()
                    elif res.summary or res.error:
                        reply_body = res.summary or f"错误：{res.error}"
                    if reply_body:
                        rec.turns.append(
                            {
                                "role": "assistant",
                                "text": reply_body[:8000],
                                "created_at": datetime.now(timezone.utc).isoformat(),
                            }
                        )
                except Exception as exc:
                    rec.antigravity_run_state = "DISPATCH_FAILED"
                    rec.error = str(exc)
                finally:
                    rec.updated_at = datetime.now(timezone.utc).isoformat()
                    self._save_jobs()
                    try:
                        self.power_mgr.notify_work_finished(f"job_{job_id}")
                    except Exception:
                        pass

    async def reply_to_conversation(
        self,
        conv_id: str,
        reply_text: str,
        *,
        model: str = "default",
        thinking_effort: str = "medium",
        security_level: str = "proceed-in-sandbox",
        uploaded_files: Optional[List[Tuple[str, bytes]]] = None,
        wait_delivery_seconds: float = 2.6,
        force_new_conversation: bool = False,
        brain_root: Optional[Path] = None,
        harness: str = "",
        send_mode: str = "auto",
    ) -> Dict[str, Any]:
        """Send or queue a follow-up message (with optional images & files) directly inside the existing conversation."""
        import asyncio as _asyncio

        clean_reply = (reply_text or "").strip()
        if not clean_reply and not uploaded_files:
            raise ValueError("回复内容与附件不能同时为空。")

        raw_id = (conv_id or "").strip()
        ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")

        # 1. CLI / API Harness job conversation: append in-place into the SAME job session (queue if running!)
        if raw_id.startswith("job:") or raw_id in self._jobs:
            jid = raw_id[4:] if raw_id.startswith("job:") else raw_id
            prev = self._jobs.get(jid)
            if prev is None:
                raise KeyError(f"未找到任务对话：{raw_id}")
            folder_path = Path(prev.task_folder)
            is_sb = str(folder_path.resolve()).startswith(str(self.sandbox_root.resolve()) + os.sep)
            upload_dir = (folder_path / "inbound") if is_sb else (folder_path / ".ag_phone_inbox" / ts_tag)
            staged, ocr_blocks = await self._stage_reply_files(upload_dir, uploaded_files)

            user_visible = clean_reply or f"发送了 {len(staged)} 个文件：" + "、".join(f["filename"] for f in staged)
            delivery_parts = [clean_reply or "请查看并处理刚上传的图片/文件。"]
            if staged:
                att_lines = "\n".join(f"- `{f['filename']}` -> `{f['local_path']}`" for f in staged)
                delivery_parts.append(f"### 手机端新增附件\n{att_lines}")
            if ocr_blocks:
                delivery_parts.extend(ocr_blocks)
            delivery_text = "\n\n".join(delivery_parts)

            next_harness = normalize_harness_id(harness) if harness.strip() else prev.harness
            if next_harness and self.harness_registry.get(next_harness) is None:
                raise ValueError(f"不支持的 AgentHarness：{harness}")
            q_item = {
                "reply_id": f"rep_{secrets.token_hex(5)}",
                "conv_id": f"job:{prev.job_id}",
                "user_text": user_visible,
                "delivery_text": delivery_text,
                "attachments": staged,
                "harness": next_harness or prev.harness,
                "model": model or prev.model or "default",
                "thinking_effort": thinking_effort or prev.thinking_effort,
                "security_level": security_level or prev.security_level,
                "status": "queued",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            was_running = prev.antigravity_run_state == "RUN_STATE_RUNNING"
            if (send_mode or "").strip().lower() == "immediate":
                prev.pending_queue.insert(0, q_item)
            else:
                prev.pending_queue.append(q_item)
            self._save_jobs()
            _asyncio.create_task(self._drain_job_queue(prev.job_id))
            return {
                "ok": True,
                "kind": "job",
                "delivery_mode": "in_session_queued" if was_running else "in_session",
                "status": "queued" if was_running else "delivered",
                "stayed_in_conversation": True,
                "conversation_id": f"job:{prev.job_id}",
                "new_id": f"job:{prev.job_id}",
                "original_id": f"job:{prev.job_id}",
                "reply_id": q_item["reply_id"],
                "attachments": staged,
                "run_state": "RUN_STATE_RUNNING",
            }

        # 2. Antigravity conversation: stage files cleanly + deliver DIRECTLY into THIS conversation (queue if running, publish if idle!)
        cached_meta = self._conv_meta_cache.get(raw_id)
        if cached_meta is not None and not force_new_conversation and brain_root is None:
            detail: Dict[str, Any] = {
                "id": str(cached_meta.get("id") or raw_id),
                "title": str(cached_meta.get("title") or raw_id[:8]),
                "project_id": str(cached_meta.get("project_id") or ""),
                "environment_id": str(cached_meta.get("environment_id") or ""),
                "project_path": str(cached_meta.get("folder_path") or ""),
                "running": bool(cached_meta.get("running")),
                "run_state": str(cached_meta.get("run_state") or "RUN_STATE_RUNNING"),
            }
        else:
            detail = await self.get_conversation_detail(raw_id, limit=8, brain_root=brain_root)
        cid = str(detail.get("id") or raw_id)
        proj_path = str(detail.get("project_path") or "").strip()
        if proj_path and Path(proj_path).is_dir():
            upload_dir = Path(proj_path) / ".ag_phone_inbox" / ts_tag
        else:
            upload_dir = self.sandbox_root / "_conv_uploads" / cid[:12] / ts_tag
        staged, ocr_blocks = await self._stage_reply_files(upload_dir, uploaded_files)

        user_visible = clean_reply or f"发送了 {len(staged)} 个文件：" + "、".join(f["filename"] for f in staged)
        delivery_parts = [clean_reply or "请查看并处理我刚从手机发来的图片/文件。"]
        if staged:
            att_lines = "\n".join(f"- `{f['filename']}` -> `{f['local_path']}`" for f in staged)
            delivery_parts.append(f"### 手机端新增附件（请用 read_file 查看）\n{att_lines}")
        if ocr_blocks:
            delivery_parts.extend(ocr_blocks)
        delivery_text = "\n\n".join(delivery_parts)

        # Explicit opt-in only: create a separate branched conversation ONLY when caller sets force_new_conversation=True
        if force_new_conversation:
            orig_title = detail.get("title") or cid[:8]
            prompt = (
                f"{delivery_text}\n\n"
                f"> 承接原对话：[{orig_title}](conversation://{cid})（ID: `{cid}`）\n"
            )
            conv = await self.ag_client.create_conversation(
                prompt_text=prompt,
                title=f"💬 续：{orig_title}"[:60],
                model=model or "default",
                tags=["remote-phone", "mobile-reply", f"reply-to:{cid}"],
                project_id=detail.get("project_id") or None,
                environment_id=detail.get("environment_id") or None,
            )
            new_cid = str(conv.get("id") or "")
            st = conv.get("state") or {}
            self.invalidate_conv_cache()
            return {
                "ok": True,
                "kind": "antigravity",
                "delivery_mode": "new_conversation",
                "status": "delivered",
                "stayed_in_conversation": False,
                "conversation_id": new_cid,
                "new_id": new_cid,
                "original_id": cid,
                "attachments": staged,
                "run_state": str(st.get("runState") or "RUN_STATE_RUNNING"),
            }

        # Default behavior: NEVER spawn a new conversation!
        # Priority 1: Official aux_pane `app.sendMessage()` when open in THIS conversation (and not requesting immediate interrupt).
        # Priority 2: Native macOS Accessibility direct delivery into THIS exact original conversation (no sidebar needed!).
        # Priority 3: Graceful queue fallback (`in_session_replies.json`) when desktop window / AX isn't available.
        norm_send_mode = (send_mode or "auto").strip().lower()
        if norm_send_mode not in {"auto", "queue", "immediate"}:
            norm_send_mode = "auto"

        was_running = bool(detail.get("running"))
        delivered = False
        delivered_via = ""
        queued_with_send_now = False
        send_now_triggered = False
        desktop_error = ""
        queued_item: Optional[Dict[str, Any]] = None

        self.invalidate_conv_cache()
        try:
            self.power_mgr.notify_work_started(f"ag_{cid}")
        except Exception:
            pass

        if self.is_aux_pane_connected(cid) and norm_send_mode != "immediate":
            queued_item = self.enqueue_in_session_reply(
                conv_id=cid,
                user_text=user_visible,
                delivery_text=delivery_text,
                attachments=staged,
            )
            if wait_delivery_seconds > 0:
                deadline = time.monotonic() + min(0.8, max(0.0, float(wait_delivery_seconds)))
                while time.monotonic() < deadline:
                    cur = self.get_reply_status(queued_item["reply_id"])
                    if cur and cur.get("status") == "delivered":
                        delivered = True
                        delivered_via = "aux_pane"
                        break
                    await _asyncio.sleep(0.02)

        if not delivered and self.desktop_sender.is_available():
            res_ax = await self.desktop_sender.send_to_conversation(
                conv_id=cid,
                text=delivery_text,
                title=str(detail.get("title") or ""),
                send_mode=norm_send_mode,
            )
            if res_ax.get("ok"):
                delivered = True
                delivered_via = str(res_ax.get("method") or "desktop_direct")
                queued_with_send_now = bool(res_ax.get("queued_with_send_now"))
                send_now_triggered = bool(res_ax.get("send_now_triggered"))
                if queued_item is not None:
                    self.ack_pending_reply(queued_item["reply_id"], ok=True)
            else:
                desktop_error = str(res_ax.get("error") or "")

        if not delivered and queued_item is None:
            queued_item = self.enqueue_in_session_reply(
                conv_id=cid,
                user_text=user_visible,
                delivery_text=delivery_text,
                attachments=staged,
                send_mode=norm_send_mode,
                title=str(detail.get("title") or ""),
                action="send",
            )

        # Priority 2b: Delegate via Antigravity-hosted MCP desktop bridge worker (holds macOS Accessibility trust!)
        if not delivered and queued_item is not None and self.is_desktop_bridge_alive():
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = self.get_reply_status(queued_item["reply_id"])
                if cur:
                    if cur.get("status") == "delivered":
                        delivered = True
                        delivered_via = str(cur.get("delivery_via") or "mcp_desktop_direct")
                        queued_with_send_now = bool(cur.get("queued_with_send_now"))
                        send_now_triggered = bool(cur.get("send_now_triggered"))
                        break
                    if cur.get("error") and int(cur.get("desktop_attempts") or 0) >= 1:
                        desktop_error = str(cur.get("error") or "")
                        break
                await _asyncio.sleep(0.035)

        pane_live = delivered or self.can_direct_deliver(cid)
        if delivered:
            if send_now_triggered:
                msg_hint = "已立刻发送至原对话"
            elif queued_with_send_now or (was_running and norm_send_mode != "immediate"):
                msg_hint = "已加入原对话排队消息（当前轮次完成后自动执行）"
            else:
                msg_hint = "已直接发布到原对话"
        else:
            msg_hint = "已在本会话排队等待送达（若电脑端未打开 Antigravity 窗口，可点消息下方「立即续聊」直接执行）"
        return {
            "ok": True,
            "kind": "antigravity",
            "delivery_mode": "in_session" if delivered else "queued_for_pane",
            "delivery_via": delivered_via,
            "send_mode": norm_send_mode,
            "send_now_triggered": send_now_triggered,
            "desktop_error": desktop_error,
            "status": "delivered" if delivered else "queued",
            "queued_in_running_conv": bool(delivered and (queued_with_send_now or (was_running and not send_now_triggered))),
            "stayed_in_conversation": True,
            "pane_connected": pane_live,
            "conversation_id": cid,
            "new_id": cid,
            "original_id": cid,
            "reply_id": queued_item["reply_id"] if queued_item else f"rep_{secrets.token_hex(5)}",
            "attachments": staged,
            "message": msg_hint,
            "run_state": detail.get("run_state") or "RUN_STATE_RUNNING",
        }

    async def trigger_send_now(self, conv_id: str, text_hint: str = "") -> Dict[str, Any]:
        """Press Antigravity's native `Send now` button for a queued message inside `conv_id`."""
        import asyncio as _asyncio

        cid = (conv_id or "").strip()
        if not cid:
            raise ValueError("缺少对话 ID")
        if self.desktop_sender.is_available():
            res = await self.desktop_sender.send_to_conversation(
                conv_id=cid,
                text=text_hint,
                action="send_now",
                send_mode="immediate",
            )
            if not res.get("ok"):
                raise RuntimeError(f"未能触发立刻发送：{res.get('error') or '未找到排队中的消息'}")
            self.invalidate_conv_cache()
            return {"ok": True, "conversation_id": cid, "send_now_triggered": True, **res}

        if self.is_desktop_bridge_alive():
            item = self.enqueue_in_session_reply(
                conv_id=cid,
                user_text=text_hint or "立刻发送",
                delivery_text=text_hint or "",
                send_mode="immediate",
                action="send_now",
            )
            deadline = time.monotonic() + 4.5
            while time.monotonic() < deadline:
                cur = self.get_reply_status(item["reply_id"])
                if cur and cur.get("status") == "delivered":
                    self.invalidate_conv_cache()
                    return {"ok": True, "conversation_id": cid, "send_now_triggered": True, "method": cur.get("delivery_via") or "mcp_desktop_send_now"}
                if cur and cur.get("error"):
                    self.cancel_pending_reply(cid, item["reply_id"])
                    raise RuntimeError(f"未能触发立刻发送：{cur['error']}")
                await _asyncio.sleep(0.035)
            self.cancel_pending_reply(cid, item["reply_id"])
            raise RuntimeError("触发立刻发送超时，请重试")

        raise RuntimeError("当前环境不支持原生桌面立刻发送")

    async def promote_queued_reply(
        self,
        conv_id: str,
        reply_id: str,
        *,
        model: str = "default",
    ) -> Dict[str, Any]:
        """Promote a stuck queued reply into an immediate Antigravity follow-up conversation on user tap."""
        item = self.get_reply_status(reply_id)
        if not item or str(item.get("conv_id") or "") != conv_id:
            raise KeyError(f"未找到排队消息：{reply_id}")
        detail = await self.get_conversation_detail(conv_id, limit=4)
        orig_title = detail.get("title") or conv_id[:8]
        prompt = (
            f"{item.get('delivery_text') or item.get('user_text') or ''}\n\n"
            f"> 承接原对话：[{orig_title}](conversation://{conv_id})（ID: `{conv_id}`）\n"
        )
        conv = await self.ag_client.create_conversation(
            prompt_text=prompt,
            title=f"💬 续：{orig_title}"[:60],
            model=model or "default",
            tags=["remote-phone", "mobile-reply", f"reply-to:{conv_id}"],
            project_id=detail.get("project_id") or None,
            environment_id=detail.get("environment_id") or None,
        )
        self.cancel_pending_reply(conv_id, reply_id)
        self.invalidate_conv_cache()
        new_cid = str(conv.get("id") or "")
        return {
            "ok": True,
            "conversation_id": new_cid,
            "new_id": new_cid,
            "original_id": conv_id,
            "reply_id": reply_id,
        }

    async def modify_conversation(
        self,
        conv_id: str,
        *,
        title: Optional[str] = None,
        pinned: Optional[bool] = None,
        starred: Optional[bool] = None,
        archived: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Update title / pinned / starred / archived annotations on an Antigravity conversation or CLI job."""
        raw_id = (conv_id or "").strip()
        if raw_id.startswith("job:") or raw_id in self._jobs:
            jid = raw_id[4:] if raw_id.startswith("job:") else raw_id
            rec = self._jobs.get(jid)
            if rec is None:
                raise KeyError(f"未找到任务对话：{raw_id}")
            if title is not None and title.strip():
                rec.user_text = title.strip()
                self._save_jobs()
            return {"ok": True, "id": f"job:{jid}", "title": rec.user_text}

        ann: Dict[str, Any] = {}
        if title is not None and title.strip():
            ann["title"] = title.strip()[:80]
        if pinned is not None:
            ann["pinned"] = bool(pinned)
        if starred is not None:
            ann["starred"] = bool(starred)
        if archived is not None:
            ann["archived"] = bool(archived)
        if not ann:
            raise ValueError("未提供要修改的字段（title / pinned / starred / archived）。")
        updated = await self.ag_client.update_conversation(raw_id, ann)
        self.invalidate_conv_cache()
        u_ann = updated.get("annotations") or {}
        u_st = updated.get("state") or {}
        return {
            "ok": True,
            "id": str(updated.get("id") or raw_id),
            "title": str(u_ann.get("title") or u_st.get("summary") or ""),
            "pinned": bool(u_ann.get("pinned")),
            "starred": bool(u_ann.get("starred")),
            "archived": bool(u_ann.get("archived")),
        }
