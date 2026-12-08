from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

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

    def _reload_from_config(self) -> bool:
        if not self._config_path or not self._config_path.exists():
            return False
        try:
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
                async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                    resp = await client.post(url, headers=self._headers(), json=body)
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
    try:
        # Read tail bounded to ~2MB for fast <5ms mobile refresh even on long sessions
        size = t_path.stat().st_size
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

    return {
        "messages": messages[-limit:],
        "latest_activity": latest_activity,
        "transcript_path": str(t_path),
    }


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
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.state_dir = (self.workspace_root / ".harness").resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.state_dir / "remote_bridge.json"
        self.jobs_path = self.state_dir / "remote_jobs.json"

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
                    "# Antigravity 手机协同独立沙盘\n\n"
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
        self.harness_registry = HarnessRegistry(
            ag_client=self.ag_client,
            get_custom_cmd=lambda: self.custom_harness_cmd,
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
        if self.public_base_url:
            payload["public_base_url"] = self.public_base_url
        if self.registered_projects:
            payload["projects"] = self.registered_projects
        payload["default_harness"] = self.default_harness
        if self.custom_harness_cmd:
            payload["custom_harness_cmd"] = self.custom_harness_cmd
        self.cfg_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(self.cfg_path, 0o600)
        except Exception:
            pass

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
            return {k: RemoteJobRecord(**v) for k, v in raw.items()}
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
        )
        self._jobs[job_id] = rec
        self._save_jobs()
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

    def _project_name_map(self) -> Dict[str, str]:
        mp: Dict[str, str] = {}
        for p in self.list_computer_projects(limit=100):
            pid = str(p.get("project_id") or "").strip()
            if pid:
                mp[pid] = str(p.get("name") or "")
        return mp

    async def list_live_conversations(
        self,
        limit: int = 30,
        include_archived: bool = False,
        brain_root: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """List active & recent conversations across Antigravity and CLI/API harnesses (running ones first)."""
        proj_names = self._project_name_map()
        items: List[Dict[str, Any]] = []
        seen_ag_ids: set[str] = set()

        if self.ag_client.is_configured or self.ag_client._reload_from_config():
            try:
                convs = await self.ag_client.list_conversations(
                    page_size=min(50, max(10, limit)),
                    include_archived=include_archived,
                    all_projects=True,
                )
                for c in convs:
                    cid = str(c.get("id") or "").strip()
                    if not cid:
                        continue
                    seen_ag_ids.add(cid)
                    meta = c.get("metadata") or {}
                    ann = c.get("annotations") or {}
                    st = c.get("state") or {}
                    pid = str(meta.get("projectId") or "")
                    run_state = str(st.get("runState") or "RUN_STATE_IDLE")
                    title = str(ann.get("title") or st.get("summary") or f"对话 {cid[:8]}").strip()
                    updated_at = str(st.get("updateTime") or meta.get("createTime") or "")
                    items.append(
                        {
                            "id": cid,
                            "kind": "antigravity",
                            "harness": "antigravity",
                            "harness_name": "Antigravity",
                            "title": title,
                            "summary": str(st.get("summary") or ""),
                            "run_state": run_state,
                            "running": run_state in {"RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"},
                            "project_id": pid,
                            "project_name": proj_names.get(pid, ""),
                            "pinned": bool(ann.get("pinned")),
                            "starred": bool(ann.get("starred")),
                            "archived": bool(ann.get("archived")),
                            "tags": list(ann.get("tags") or meta.get("tags") or []),
                            "updated_at": updated_at,
                            "can_annotate": True,
                        }
                    )
            except Exception:
                pass

        # Include non-Antigravity CLI/API harness jobs (and any Antigravity job not already listed above)
        for j in sorted(self._jobs.values(), key=lambda x: x.created_at, reverse=True)[:limit]:
            if j.conversation_id and j.conversation_id in seen_ag_ids:
                continue
            adapter = self.harness_registry.get(j.harness or "antigravity")
            h_name = adapter.short_name if adapter else (j.harness or "Agent")
            run_state = j.antigravity_run_state or "RUN_STATE_IDLE"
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
                    "project_name": j.task_rel_path,
                    "pinned": False,
                    "starred": False,
                    "archived": False,
                    "tags": [j.source],
                    "updated_at": j.created_at,
                    "can_annotate": False,
                }
            )

        items.sort(key=lambda x: (1 if x["running"] else 0, 1 if x["pinned"] else 0, x["updated_at"]), reverse=True)
        running_count = sum(1 for x in items if x["running"])
        return {
            "conversations": items[:limit],
            "running_count": running_count,
            "total": len(items[:limit]),
        }

    async def get_conversation_detail(
        self,
        conv_id: str,
        *,
        limit: int = 40,
        brain_root: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Return live status, metadata, and chronological messages for an Antigravity conversation or CLI job."""
        raw_id = (conv_id or "").strip()
        if raw_id.startswith("job:") or raw_id in self._jobs:
            jid = raw_id[4:] if raw_id.startswith("job:") else raw_id
            rec = self._jobs.get(jid)
            if rec is None:
                raise KeyError(f"未找到任务对话：{raw_id}")
            rec = await self.refresh_job(jid)
            adapter = self.harness_registry.get(rec.harness or "antigravity")
            msgs: List[Dict[str, Any]] = []
            if rec.user_text:
                msgs.append({"role": "user", "text": rec.user_text, "created_at": rec.created_at})
            resp_txt = ""
            if rec.response_file and Path(rec.response_file).exists():
                resp_txt = Path(rec.response_file).read_text(encoding="utf-8", errors="replace").strip()
            elif rec.summary or rec.error:
                resp_txt = rec.summary or f"错误：{rec.error}"
            if resp_txt:
                msgs.append({"role": "assistant", "text": resp_txt[:8000], "created_at": rec.created_at})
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
                "pinned": False,
                "starred": False,
                "archived": False,
                "can_annotate": False,
                "latest_activity": "后台执行中…" if rec.antigravity_run_state == "RUN_STATE_RUNNING" else "",
                "messages": msgs[-limit:],
            }

        # Antigravity conversation
        if not (self.ag_client.is_configured or self.ag_client._reload_from_config()):
            raise RuntimeError("未连接到本地 Antigravity。")
        conv = await self.ag_client.get_conversation(raw_id)
        meta = conv.get("metadata") or {}
        ann = conv.get("annotations") or {}
        st = conv.get("state") or {}
        pid = str(meta.get("projectId") or "")
        proj_names = self._project_name_map()
        run_state = str(st.get("runState") or "RUN_STATE_IDLE")
        tr = read_antigravity_transcript(raw_id, brain_root=brain_root, limit=limit)
        return {
            "id": str(conv.get("id") or raw_id),
            "kind": "antigravity",
            "harness": "antigravity",
            "harness_name": "Antigravity",
            "title": str(ann.get("title") or st.get("summary") or f"对话 {raw_id[:8]}").strip(),
            "summary": str(st.get("summary") or ""),
            "run_state": run_state,
            "running": run_state in {"RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"},
            "project_id": pid,
            "environment_id": str(meta.get("environmentId") or ""),
            "project_name": proj_names.get(pid, ""),
            "pinned": bool(ann.get("pinned")),
            "starred": bool(ann.get("starred")),
            "archived": bool(ann.get("archived")),
            "tags": list(ann.get("tags") or meta.get("tags") or []),
            "updated_at": str(st.get("updateTime") or meta.get("createTime") or ""),
            "can_annotate": True,
            "latest_activity": tr["latest_activity"] if run_state == "RUN_STATE_RUNNING" else "",
            "messages": tr["messages"],
        }

    async def reply_to_conversation(
        self,
        conv_id: str,
        reply_text: str,
        *,
        model: str = "default",
        thinking_effort: str = "medium",
        security_level: str = "proceed-in-sandbox",
        brain_root: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Reply to or modify direction of an existing Antigravity conversation or CLI harness session."""
        clean_reply = (reply_text or "").strip()
        if not clean_reply:
            raise ValueError("回复内容不能为空。")

        raw_id = (conv_id or "").strip()
        if raw_id.startswith("job:") or raw_id in self._jobs:
            jid = raw_id[4:] if raw_id.startswith("job:") else raw_id
            prev = self._jobs.get(jid)
            if prev is None:
                raise KeyError(f"未找到任务对话：{raw_id}")
            prev_resp = ""
            if prev.response_file and Path(prev.response_file).exists():
                prev_resp = Path(prev.response_file).read_text(encoding="utf-8", errors="replace").strip()[-1800:]
            ctx_prompt = (
                f"{clean_reply}\n\n"
                f"> 这是对上一个任务的续聊/修改指令（原目录：`{prev.task_folder}`）。\n"
                f"> 上一轮需求：{prev.user_text[:400]}\n"
                + (f"> 上一轮回复摘要：{prev_resp[:1200]}" if prev_resp else "")
            )
            # Reuse the same sandbox folder or project path
            target_folder = prev.task_rel_path
            try:
                p_res = Path(prev.task_folder).resolve()
                if not str(p_res).startswith(str(self.sandbox_root.resolve()) + os.sep):
                    target_folder = f"project:{p_res}"
            except Exception:
                pass
            new_job = await self.dispatch_task(
                instruction=ctx_prompt,
                source="mobile_reply",
                task_name=f"续：{self._build_short_label('', clean_reply)}",
                model=model or prev.model or "default",
                thinking_effort=thinking_effort or prev.thinking_effort,
                security_level=security_level or prev.security_level,
                background=True,
                target_folder=target_folder,
                harness=prev.harness,
            )
            return {
                "ok": True,
                "kind": "job",
                "new_id": f"job:{new_job.job_id}",
                "original_id": f"job:{prev.job_id}",
                "title": new_job.task_rel_path,
                "run_state": new_job.antigravity_run_state,
                "job": new_job.to_dict(),
            }

        # Antigravity conversation: continue cleanly in the exact same projectId & environmentId with linked transcript context
        detail = await self.get_conversation_detail(raw_id, limit=8, brain_root=brain_root)
        recent_lines: List[str] = []
        for m in detail.get("messages", [])[-6:]:
            role_lbl = "用户" if m.get("role") == "user" else "助手"
            snippet = str(m.get("text") or "").strip().replace("\n", " ")[:360]
            if snippet:
                recent_lines.append(f"- **{role_lbl}**：{snippet}")
        ctx_block = "\n".join(recent_lines)
        orig_title = detail.get("title") or raw_id[:8]
        effort_key = thinking_effort if thinking_effort in THINKING_EFFORT_DIRECTIVES else "medium"
        sec_key = security_level if security_level in SECURITY_LEVEL_DIRECTIVES else "proceed-in-sandbox"

        prompt = (
            f"{clean_reply}\n\n"
            f"> 手机端续聊/修改自原对话：[{orig_title}](conversation://{raw_id})（ID: `{raw_id}`）\n"
            f"> 请承接原对话的上下文、文件与进度继续执行；如需完整历史可直接读取该对话的 `transcript.jsonl`。\n"
            f"> 执行策略：思考强度={THINKING_EFFORT_DIRECTIVES[effort_key]}；安全级别={SECURITY_LEVEL_DIRECTIVES[sec_key]}\n"
            + (f"\n### 原对话最近上下文\n{ctx_block}\n" if ctx_block else "")
        )
        new_title = f"💬 续：{orig_title}"[:60] if not orig_title.startswith("💬 续：") else orig_title[:60]
        conv = await self.ag_client.create_conversation(
            prompt_text=prompt,
            title=new_title,
            model=model or "default",
            tags=["remote-phone", "mobile-reply", f"reply-to:{raw_id}"],
            project_id=detail.get("project_id") or None,
            environment_id=detail.get("environment_id") or None,
        )
        new_cid = str(conv.get("id") or "")
        st = conv.get("state") or {}
        try:
            self.power_mgr.notify_work_started(f"ag_{new_cid or raw_id}")
        except Exception:
            pass
        return {
            "ok": True,
            "kind": "antigravity",
            "new_id": new_cid,
            "original_id": raw_id,
            "title": new_title,
            "run_state": str(st.get("runState") or "RUN_STATE_RUNNING"),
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
