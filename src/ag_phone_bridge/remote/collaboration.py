from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ag_phone_bridge.remote.antigravity_bridge import (
    SECURITY_LEVEL_DIRECTIVES,
    THINKING_EFFORT_DIRECTIVES,
    RemoteJobRecord,
    _clean_user_transcript_text,
)
from ag_phone_bridge.remote.harnesses import (
    AgentHarness,
    HarnessRunRequest,
    normalize_harness_id,
)

if TYPE_CHECKING:
    from ag_phone_bridge.remote.antigravity_bridge import RemoteAntigravityBridge


INLINE_VERBATIM_CHAR_LIMIT = 24_000
RECENT_EXCERPT_CHAR_LIMIT = 12_000


@dataclass
class HandoffRecord:
    handoff_id: str
    kind: str  # "handoff" | "delegate"
    created_at: str
    updated_at: str
    source_harness: str
    source_conversation_id: str
    source_title: str
    target_harness: str
    target_harness_name: str
    workdir: str
    model: str
    instruction: str
    handoff_file: str = ""
    verbatim_turn_count: int = 0
    verbatim_char_count: int = 0
    verbatim_sha256: str = ""
    inlined_full_verbatim: bool = False
    status: str = "running"  # "running" | "completed" | "failed"
    run_state: str = "RUN_STATE_RUNNING"
    job_id: str = ""
    target_conversation_id: str = ""
    new_conv_id: str = ""
    response_file: str = ""
    summary: str = ""
    output_preview: str = ""
    error: str = ""
    elapsed_seconds: float = 0.0
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def extract_verbatim_antigravity_turns(
    conversation_id: str,
    *,
    brain_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read 100% untruncated chronological user/assistant turns from `transcript_full.jsonl` (fallback `transcript.jsonl`)."""
    cid = (conversation_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,96}", cid):
        return {
            "turns": [],
            "turn_count": 0,
            "char_count": 0,
            "transcript_path": "",
            "used_full_transcript": False,
        }

    base = (
        brain_root.expanduser().resolve()
        if brain_root is not None
        else (Path.home() / ".gemini" / "antigravity" / "brain").resolve()
    )
    logs_dir = (base / cid / ".system_generated" / "logs").resolve()
    if not str(logs_dir).startswith(str(base) + os.sep):
        return {
            "turns": [],
            "turn_count": 0,
            "char_count": 0,
            "transcript_path": "",
            "used_full_transcript": False,
        }

    full_path = logs_dir / "transcript_full.jsonl"
    compact_path = logs_dir / "transcript.jsonl"
    if full_path.exists():
        t_path = full_path
        used_full = True
    elif compact_path.exists():
        t_path = compact_path
        used_full = False
    else:
        return {
            "turns": [],
            "turn_count": 0,
            "char_count": 0,
            "transcript_path": "",
            "used_full_transcript": False,
        }

    turns: List[Dict[str, Any]] = []
    total_chars = 0
    with open(t_path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            rtype = row.get("type")
            ts = str(row.get("created_at") or "")
            step_idx = row.get("step_index")
            if rtype == "USER_INPUT":
                src = row.get("source")
                if src is not None and src != "USER_EXPLICIT":
                    continue
                clean = _clean_user_transcript_text(str(row.get("content") or ""))
                if clean:
                    turns.append(
                        {
                            "role": "user",
                            "text": clean,
                            "created_at": ts,
                            "model": "",
                            "step_index": step_idx,
                        }
                    )
                    total_chars += len(clean)
            elif rtype == "PLANNER_RESPONSE":
                content = str(row.get("content") or "").strip()
                if content:
                    turns.append(
                        {
                            "role": "assistant",
                            "text": content,
                            "created_at": ts,
                            "model": str(row.get("model") or ""),
                            "step_index": step_idx,
                        }
                    )
                    total_chars += len(content)

    return {
        "turns": turns,
        "turn_count": len(turns),
        "char_count": total_chars,
        "transcript_path": str(t_path),
        "used_full_transcript": used_full,
    }


def _git_context(workdir: Path) -> Dict[str, str]:
    """Capture current git branch and HEAD commit hash if `workdir` is inside a git repo."""
    info: Dict[str, str] = {}
    if not workdir.exists():
        return info
    try:
        br = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if br.returncode == 0 and br.stdout.strip():
            info["git_branch"] = br.stdout.strip()
        hd = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if hd.returncode == 0 and hd.stdout.strip():
            info["git_head"] = hd.stdout.strip()
    except Exception:
        pass
    return info


def _render_verbatim_turns_markdown(turns: List[Dict[str, Any]]) -> str:
    """Render every turn verbatim without modifying or truncating a single character."""
    blocks: List[str] = []
    for idx, t in enumerate(turns, start=1):
        role = "用户 (User)" if t.get("role") == "user" else "助手 (Assistant)"
        meta_parts: List[str] = []
        if t.get("created_at"):
            meta_parts.append(str(t["created_at"]))
        if t.get("model"):
            meta_parts.append(str(t["model"]))
        meta_str = f" · {' | '.join(meta_parts)}" if meta_parts else ""
        text = str(t.get("text") or "")
        blocks.append(f"### Turn {idx} · {role}{meta_str}\n\n{text}")
    return "\n\n---\n\n".join(blocks)


def _render_recent_excerpt(turns: List[Dict[str, Any]], max_chars: int = RECENT_EXCERPT_CHAR_LIMIT) -> Tuple[str, int]:
    """Build a verbatim tail excerpt of the most recent turns bounded to `max_chars`."""
    selected: List[Tuple[int, Dict[str, Any]]] = []
    acc = 0
    for idx in range(len(turns) - 1, -1, -1):
        t = turns[idx]
        t_len = len(str(t.get("text") or "")) + 80
        if selected and (acc + t_len) > max_chars:
            break
        selected.append((idx + 1, t))
        acc += t_len
    selected.reverse()
    blocks: List[str] = []
    for turn_no, t in selected:
        role = "用户 (User)" if t.get("role") == "user" else "助手 (Assistant)"
        text = str(t.get("text") or "")
        if len(selected) == 1 and len(text) > max_chars:
            text = "…（前文略，完整一字不差原文请读取上方交接文件）…\n" + text[-max_chars:]
        blocks.append(f"### Turn {turn_no} · {role}\n\n{text}")
    return "\n\n---\n\n".join(blocks), len(selected)


class CrossAgentCoordinator:
    """Lossless verbatim cross-agent handoff and task delegation across all installed AgentHarnesses."""

    def __init__(self, bridge: RemoteAntigravityBridge) -> None:
        self.bridge = bridge
        self.handoffs_path = self.bridge.state_dir / "handoffs.json"
        self._records: Dict[str, HandoffRecord] = self._load_records()
        self._bg_tasks: Dict[str, asyncio.Task[Any]] = {}

    def _load_records(self) -> Dict[str, HandoffRecord]:
        if not self.handoffs_path.exists():
            return {}
        try:
            raw = json.loads(self.handoffs_path.read_text(encoding="utf-8"))
            out: Dict[str, HandoffRecord] = {}
            for k, v in raw.items():
                if isinstance(v, dict):
                    out[k] = HandoffRecord(**v)
            return out
        except Exception:
            return {}

    def _save_records(self) -> None:
        data = {k: v.to_dict() for k, v in self._records.items()}
        self.handoffs_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _resolve_target_adapter(self, target_harness: str) -> AgentHarness:
        raw = (target_harness or "").strip()
        if not raw:
            raise ValueError("必须指定目标 Agent 引擎（如 deepseek-harness、workbuddy、codex、claude-code、antigravity）。")
        hid = normalize_harness_id(raw)
        adapter = self.bridge.harness_registry.get(hid)
        if adapter is None:
            raise ValueError(f"不支持的目标 AgentHarness：{target_harness}（可选：{', '.join(self.bridge.harness_registry.ids())}）")
        return adapter

    def _resolve_workdir(
        self,
        workdir: str,
        *,
        task_label: str,
        requirement: str,
        allow_arbitrary_workdir: bool,
        fallback_folder: Optional[Path] = None,
    ) -> Tuple[Path, str, Path, bool, Optional[str]]:
        """Resolve execution directory `(folder_path, folder_rel_path, inbound_dir, is_existing_project, explicit_project_id)`."""
        raw = (workdir or "").strip()
        ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")

        if raw:
            if raw.startswith("project:"):
                proj = self.bridge._resolve_allowed_project(raw)
                if proj is None:
                    if not allow_arbitrary_workdir:
                        raise ValueError("所选项目文件夹不在允许的电脑项目列表中。")
                    p = Path(raw[len("project:") :].strip()).expanduser().resolve()
                    if not p.exists() or not p.is_dir():
                        raise ValueError(f"目标工作目录不存在：{p}")
                    return p, p.name, p / ".agent_handoffs" / ts_tag, True, None
                p = Path(proj["path"])
                return p, proj["name"], p / ".agent_handoffs" / ts_tag, True, proj.get("project_id") or None

            if allow_arbitrary_workdir:
                candidate = Path(raw).expanduser()
                if candidate.is_absolute() or raw.startswith(".") or "/" in raw:
                    resolved = candidate.resolve()
                    if not resolved.exists() or not resolved.is_dir():
                        raise ValueError(f"目标工作目录不存在：{resolved}")
                    # Match registered project_id if any
                    matched_pid: Optional[str] = None
                    for proj in self.bridge.list_computer_projects(limit=100):
                        if proj["path"] == str(resolved):
                            matched_pid = proj.get("project_id") or None
                            break
                    is_sb = str(resolved).startswith(str(self.bridge.sandbox_root.resolve()) + os.sep)
                    in_dir = (resolved / "inbound") if is_sb else (resolved / ".agent_handoffs" / ts_tag)
                    return resolved, resolved.name, in_dir, not is_sb, matched_pid

            # Treat as sandbox folder name
            created = self.bridge.create_work_folder(raw)
            p = Path(created["path"])
            return p, created["name"], Path(created["inbound_path"]), False, None

        if fallback_folder is not None and fallback_folder.exists() and fallback_folder.is_dir():
            resolved = fallback_folder.resolve()
            is_sb = str(resolved).startswith(str(self.bridge.sandbox_root.resolve()) + os.sep)
            in_dir = (resolved / "inbound") if is_sb else (resolved / ".agent_handoffs" / ts_tag)
            matched_pid = None
            for proj in self.bridge.list_computer_projects(limit=100):
                if proj["path"] == str(resolved):
                    matched_pid = proj.get("project_id") or None
                    break
            return resolved, resolved.name, in_dir, not is_sb, matched_pid

        folder_info = self.bridge.folder_mgr.open_task_folder(
            task_name=self.bridge._build_short_label(task_label, requirement),
            requirement=requirement or task_label,
            phone_context="来源：跨 Agent 协作（agent-phone-bridge）",
        )
        return (
            Path(folder_info.folder_path),
            folder_info.rel_path,
            Path(folder_info.inbound_path),
            False,
            None,
        )

    def _find_project_path_for_id(self, project_id: str) -> Optional[Path]:
        pid = (project_id or "").strip()
        if not pid:
            return None
        for proj in self.bridge.list_computer_projects(limit=100):
            if str(proj.get("project_id") or "").strip() == pid:
                p = Path(proj["path"])
                if p.exists() and p.is_dir():
                    return p
        return None

    async def _collect_source_turns(
        self,
        source_conv_id: str,
        *,
        brain_root: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Collect 100% verbatim turns from either an Antigravity conversation or a CLI harness job."""
        raw_id = (source_conv_id or os.getenv("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
        if not raw_id and (self.bridge.ag_client.is_configured or self.bridge.ag_client._reload_from_config()):
            try:
                convs = await self.bridge.ag_client.list_conversations(page_size=10, all_projects=True)
                running = [c for c in convs if str((c.get("state") or {}).get("runState") or "") == "RUN_STATE_RUNNING"]
                picked = running[0] if running else (convs[0] if convs else None)
                if picked and picked.get("id"):
                    raw_id = str(picked["id"]).strip()
            except Exception:
                pass
        if not raw_id:
            raise ValueError("必须提供 source_conversation_id（未检测到当前活跃 Antigravity 对话 ID）。")

        if raw_id.startswith("job:") or raw_id in self.bridge._jobs:
            jid = raw_id[4:] if raw_id.startswith("job:") else raw_id
            rec = self.bridge._jobs.get(jid)
            if rec is None:
                raise KeyError(f"未找到任务对话：{raw_id}")
            turns: List[Dict[str, Any]] = []
            if rec.user_text:
                turns.append(
                    {
                        "role": "user",
                        "text": rec.user_text,
                        "created_at": rec.created_at,
                        "model": "",
                        "step_index": 0,
                    }
                )
            resp_txt = ""
            if rec.response_file and Path(rec.response_file).exists():
                resp_txt = Path(rec.response_file).read_text(encoding="utf-8", errors="replace").strip()
            elif rec.summary:
                resp_txt = rec.summary
            elif rec.error:
                resp_txt = f"错误：{rec.error}"
            if resp_txt:
                turns.append(
                    {
                        "role": "assistant",
                        "text": resp_txt,
                        "created_at": rec.created_at,
                        "model": rec.model,
                        "step_index": 1,
                    }
                )
            total_chars = sum(len(t["text"]) for t in turns)
            title = (rec.user_text.splitlines()[0][:64] if rec.user_text else rec.task_rel_path) or jid
            return {
                "source_harness": rec.harness or "cli",
                "source_conversation_id": f"job:{rec.job_id}",
                "source_title": title,
                "turns": turns,
                "turn_count": len(turns),
                "char_count": total_chars,
                "fallback_workdir": Path(rec.task_folder) if rec.task_folder else None,
                "used_full_transcript": True,
                "transcript_path": rec.response_file or "",
            }

        # Antigravity conversation
        tr = extract_verbatim_antigravity_turns(raw_id, brain_root=brain_root)
        title = f"对话 {raw_id[:8]}"
        fallback_dir: Optional[Path] = None
        if self.bridge.ag_client.is_configured or self.bridge.ag_client._reload_from_config():
            try:
                conv = await self.bridge.ag_client.get_conversation(raw_id)
                meta = conv.get("metadata") or {}
                ann = conv.get("annotations") or {}
                st = conv.get("state") or {}
                title = str(ann.get("title") or st.get("summary") or title).strip()
                pid = str(meta.get("projectId") or "")
                fallback_dir = self._find_project_path_for_id(pid)
            except Exception:
                pass
        # Also check if a remote job created this conversation
        if fallback_dir is None:
            for j in self.bridge._jobs.values():
                if j.conversation_id == raw_id and j.task_folder:
                    p = Path(j.task_folder)
                    if p.exists() and p.is_dir():
                        fallback_dir = p
                        break

        if not tr["turns"]:
            raise KeyError(f"未找到对话 `{raw_id}` 的可读记录（transcript_full.jsonl / transcript.jsonl 不存在或为空）。")

        return {
            "source_harness": "antigravity",
            "source_conversation_id": raw_id,
            "source_title": title,
            "turns": tr["turns"],
            "turn_count": tr["turn_count"],
            "char_count": tr["char_count"],
            "fallback_workdir": fallback_dir,
            "used_full_transcript": tr["used_full_transcript"],
            "transcript_path": tr["transcript_path"],
        }

    def export_verbatim_handoff_markdown(
        self,
        *,
        handoff_id: str,
        source_harness: str,
        source_conversation_id: str,
        source_title: str,
        target_harness: str,
        workdir: Path,
        turns: List[Dict[str, Any]],
        instruction: str,
        used_full_transcript: bool = True,
    ) -> Tuple[Path, str, int]:
        """Write a 100% lossless verbatim Markdown handoff package into `<workdir>/.agent_handoffs/`."""
        handoffs_dir = workdir / ".agent_handoffs"
        handoffs_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_src = re.sub(r"[^A-Za-z0-9_-]+", "_", source_harness)[:20] or "src"
        safe_dst = re.sub(r"[^A-Za-z0-9_-]+", "_", target_harness)[:20] or "dst"
        out_path = (handoffs_dir / f"handoff_{ts}_{safe_src}_to_{safe_dst}_{handoff_id}.md").resolve()

        verbatim_body = _render_verbatim_turns_markdown(turns)
        verbatim_sha256 = hashlib.sha256(verbatim_body.encode("utf-8")).hexdigest()
        git_info = _git_context(workdir)

        header_lines = [
            f"# 跨 Agent 无损对话交接包（Verbatim Handoff）",
            "",
            f"- **交接编号**：`{handoff_id}`",
            f"- **生成时间 (UTC)**：`{datetime.now(timezone.utc).isoformat()}`",
            f"- **来源引擎**：`{source_harness}`",
            f"- **来源对话 ID**：`{source_conversation_id}`",
            f"- **来源标题**：{source_title}",
            f"- **目标引擎**：`{target_harness}`",
            f"- **工作目录**：`{workdir}`",
            f"- **轮次数**：{len(turns)} 条消息（{sum(len(str(t.get('text') or '')) for t in turns)} 字符，无截断完整记录={used_full_transcript}）",
            f"- **原文 SHA-256**：`{verbatim_sha256}`",
        ]
        if git_info.get("git_branch"):
            header_lines.append(f"- **Git 状态**：分支 `{git_info['git_branch']}` @ `{git_info.get('git_head', '')}`")
        header_lines.extend(
            [
                "",
                "## 交接后待执行指令（Follow-up Instruction）",
                "",
                instruction.strip() or "请一字不差承接上方完整对话上下文、未完成事项与约定，立即继续推进当前工作。",
                "",
                "---",
                "",
                "## 完整逐字对话记录（100% Verbatim Transcript）",
                "",
                verbatim_body,
                "",
            ]
        )
        out_path.write_text("\n".join(header_lines), encoding="utf-8")
        return out_path, verbatim_sha256, len(verbatim_body)

    async def handoff_conversation(
        self,
        source_conversation_id: str,
        target_harness: str,
        *,
        instruction: str = "",
        workdir: str = "",
        model: str = "default",
        thinking_effort: str = "medium",
        security_level: str = "proceed-in-sandbox",
        include_full_verbatim: bool = True,
        wait: bool = False,
        timeout_seconds: float = 300.0,
        allow_arbitrary_workdir: bool = True,
        brain_root: Optional[Path] = None,
    ) -> HandoffRecord:
        """Export a conversation 100% verbatim and hand it off to another AgentHarness to continue."""
        adapter = self._resolve_target_adapter(target_harness)
        avail, _, reason = adapter.detect()
        if not avail:
            raise ValueError(f"目标引擎 {adapter.name} 当前不可用：{reason}。{adapter.install_hint}")

        src = await self._collect_source_turns(source_conversation_id, brain_root=brain_root)
        clean_inst = (instruction or "").strip() or "请承接上方一字不差的完整对话记录与所有约定，继续推进当前未完成的工作。"
        effort_key = thinking_effort if thinking_effort in THINKING_EFFORT_DIRECTIVES else "medium"
        sec_key = security_level if security_level in SECURITY_LEVEL_DIRECTIVES else "proceed-in-sandbox"
        clean_model = (model or "default").strip() or "default"

        fallback_dir = src["fallback_workdir"]
        if fallback_dir is None and allow_arbitrary_workdir and self.bridge.workspace_root.exists():
            fallback_dir = self.bridge.workspace_root

        folder_path, folder_rel_path, inbound_dir, is_existing_project, explicit_project_id = self._resolve_workdir(
            workdir,
            task_label=f"交接-{src['source_title'][:12]}",
            requirement=clean_inst,
            allow_arbitrary_workdir=allow_arbitrary_workdir,
            fallback_folder=fallback_dir,
        )

        handoff_id = f"hoff_{secrets.token_hex(5)}"
        handoff_file, verbatim_sha256, _ = self.export_verbatim_handoff_markdown(
            handoff_id=handoff_id,
            source_harness=src["source_harness"],
            source_conversation_id=src["source_conversation_id"],
            source_title=src["source_title"],
            target_harness=adapter.harness_id,
            workdir=folder_path,
            turns=src["turns"],
            instruction=clean_inst,
            used_full_transcript=src["used_full_transcript"],
        )

        verbatim_md = _render_verbatim_turns_markdown(src["turns"])
        inlined_full = include_full_verbatim and len(verbatim_md) <= INLINE_VERBATIM_CHAR_LIMIT

        if inlined_full:
            prompt = (
                f"# 跨 Agent 无损对话交接（来自 {src['source_harness']}）\n\n"
                f"你现在接管了来自 `{src['source_harness']}` 的对话「{src['source_title']}」（ID: `{src['source_conversation_id']}`）。\n"
                f"以下为 **100% 一字不差的完整历史对话原文**（共 {src['turn_count']} 条消息，SHA-256: `{verbatim_sha256[:16]}`；完整归档亦已保存在 `{handoff_file}`）。\n\n"
                f"## 待继续执行的指令\n{clean_inst}\n\n"
                f"> 工作目录：`{folder_path}`（完成后请在目录内 `RESULT_SUMMARY.txt` 写 1–2 句中文进展总结）\n"
                f"> 执行策略：思考强度={THINKING_EFFORT_DIRECTIVES[effort_key]}；安全级别={SECURITY_LEVEL_DIRECTIVES[sec_key]}\n\n"
                f"---\n\n"
                f"## 完整逐字历史对话\n\n"
                f"{verbatim_md}\n"
            )
        else:
            excerpt_md, excerpt_cnt = _render_recent_excerpt(src["turns"], max_chars=RECENT_EXCERPT_CHAR_LIMIT)
            prompt = (
                f"# 跨 Agent 无损对话交接（来自 {src['source_harness']}）\n\n"
                f"你现在接管了来自 `{src['source_harness']}` 的长对话「{src['source_title']}」（ID: `{src['source_conversation_id']}`）。\n"
                f"**重要（一字不差完整原文文件）**：因完整对话共 {src['turn_count']} 条消息 / {src['char_count']} 字符，"
                f"已将 **100% 无任何截断或删减的逐字原文**完整导出至：\n"
                f"`{handoff_file}`（SHA-256: `{verbatim_sha256}`）\n\n"
                f"**第一步请先读取上述交接文件以获取完整历史细节**；下方亦附带最近 {excerpt_cnt} 条逐字原文供立即对照。\n\n"
                f"## 待继续执行的指令\n{clean_inst}\n\n"
                f"> 工作目录：`{folder_path}`（完成后请在目录内 `RESULT_SUMMARY.txt` 写 1–2 句中文进展总结）\n"
                f"> 执行策略：思考强度={THINKING_EFFORT_DIRECTIVES[effort_key]}；安全级别={SECURITY_LEVEL_DIRECTIVES[sec_key]}\n\n"
                f"---\n\n"
                f"## 最近 {excerpt_cnt} 条逐字对话摘录（完整版请读 `{handoff_file}`）\n\n"
                f"{excerpt_md}\n"
            )

        return await self._execute_collaboration(
            handoff_id=handoff_id,
            kind="handoff",
            source_harness=src["source_harness"],
            source_conversation_id=src["source_conversation_id"],
            source_title=src["source_title"],
            adapter=adapter,
            prompt=prompt,
            short_title=f"交接：{src['source_title'][:16]}",
            instruction=clean_inst,
            folder_path=folder_path,
            folder_rel_path=folder_rel_path,
            inbound_dir=inbound_dir,
            is_existing_project=is_existing_project,
            explicit_project_id=explicit_project_id,
            model=clean_model,
            thinking_effort=effort_key,
            security_level=sec_key,
            handoff_file=str(handoff_file),
            verbatim_turn_count=src["turn_count"],
            verbatim_char_count=src["char_count"],
            verbatim_sha256=verbatim_sha256,
            inlined_full_verbatim=inlined_full,
            wait=wait,
            timeout_seconds=timeout_seconds,
        )

    async def delegate_task(
        self,
        target_harness: str,
        task: str,
        *,
        workdir: str = "",
        model: str = "default",
        thinking_effort: str = "medium",
        security_level: str = "proceed-in-sandbox",
        source_agent: str = "antigravity",
        source_conversation_id: str = "",
        wait: bool = True,
        timeout_seconds: float = 300.0,
        allow_arbitrary_workdir: bool = True,
    ) -> HandoffRecord:
        """Command another AgentHarness (e.g. WorkBuddy AI, DeepSeek dsh, Codex, Claude Code) to execute a subtask."""
        clean_task = (task or "").strip()
        if not clean_task:
            raise ValueError("委派任务内容（task）不能为空。")

        adapter = self._resolve_target_adapter(target_harness)
        avail, _, reason = adapter.detect()
        if not avail:
            raise ValueError(f"目标引擎 {adapter.name} 当前不可用：{reason}。{adapter.install_hint}")

        effort_key = thinking_effort if thinking_effort in THINKING_EFFORT_DIRECTIVES else "medium"
        sec_key = security_level if security_level in SECURITY_LEVEL_DIRECTIVES else "proceed-in-sandbox"
        clean_model = (model or "default").strip() or "default"

        folder_path, folder_rel_path, inbound_dir, is_existing_project, explicit_project_id = self._resolve_workdir(
            workdir,
            task_label=f"委派-{adapter.short_name}",
            requirement=clean_task,
            allow_arbitrary_workdir=allow_arbitrary_workdir,
            fallback_folder=self.bridge.workspace_root if (allow_arbitrary_workdir and self.bridge.workspace_root.exists()) else None,
        )

        handoff_id = f"dlg_{secrets.token_hex(5)}"
        prompt = (
            f"{clean_task}\n\n"
            f"> 协作委派来源：`{source_agent}`"
            + (f"（对话 ID: `{source_conversation_id}`）" if source_conversation_id else "")
            + "\n"
            f"> 目标工作目录：`{folder_path}`（请直接在此目录完成代码编写/检查/测试，并在最终回复中清晰列出修改的文件、执行结果与遗留问题）\n"
            f"> 执行策略：思考强度={THINKING_EFFORT_DIRECTIVES[effort_key]}；安全级别={SECURITY_LEVEL_DIRECTIVES[sec_key]}\n"
        )

        return await self._execute_collaboration(
            handoff_id=handoff_id,
            kind="delegate",
            source_harness=source_agent,
            source_conversation_id=source_conversation_id,
            source_title=self.bridge._build_short_label("", clean_task),
            adapter=adapter,
            prompt=prompt,
            short_title=f"委派：{self.bridge._build_short_label('', clean_task)}",
            instruction=clean_task,
            folder_path=folder_path,
            folder_rel_path=folder_rel_path,
            inbound_dir=inbound_dir,
            is_existing_project=is_existing_project,
            explicit_project_id=explicit_project_id,
            model=clean_model,
            thinking_effort=effort_key,
            security_level=sec_key,
            handoff_file="",
            verbatim_turn_count=0,
            verbatim_char_count=0,
            verbatim_sha256="",
            inlined_full_verbatim=False,
            wait=wait,
            timeout_seconds=timeout_seconds,
        )

    async def _execute_collaboration(
        self,
        *,
        handoff_id: str,
        kind: str,
        source_harness: str,
        source_conversation_id: str,
        source_title: str,
        adapter: AgentHarness,
        prompt: str,
        short_title: str,
        instruction: str,
        folder_path: Path,
        folder_rel_path: str,
        inbound_dir: Path,
        is_existing_project: bool,
        explicit_project_id: Optional[str],
        model: str,
        thinking_effort: str,
        security_level: str,
        handoff_file: str,
        verbatim_turn_count: int,
        verbatim_char_count: int,
        verbatim_sha256: str,
        inlined_full_verbatim: bool,
        wait: bool,
        timeout_seconds: float,
    ) -> HandoffRecord:
        now = datetime.now(timezone.utc).isoformat()
        job_id = f"rjob_{secrets.token_hex(5)}"
        job_rec = RemoteJobRecord(
            job_id=job_id,
            created_at=now,
            user_text=f"[{'跨Agent交接' if kind == 'handoff' else '跨Agent委派'} → {adapter.short_name}] {instruction}",
            source=f"agent_{kind}",
            model=model,
            task_id=f"{kind}_{folder_rel_path}",
            task_folder=str(folder_path),
            task_rel_path=folder_rel_path,
            conversation_id="",
            antigravity_run_state="RUN_STATE_RUNNING",
            summary=f"已{'交接' if kind == 'handoff' else '委派'}给 {adapter.short_name}，正在目录 {folder_rel_path} 执行…",
            uploaded_files=[],
            error="",
            thinking_effort=thinking_effort,
            security_level=security_level,
            harness=adapter.harness_id,
        )
        self.bridge._jobs[job_id] = job_rec
        self.bridge._save_jobs()

        h_rec = HandoffRecord(
            handoff_id=handoff_id,
            kind=kind,
            created_at=now,
            updated_at=now,
            source_harness=source_harness,
            source_conversation_id=source_conversation_id,
            source_title=source_title,
            target_harness=adapter.harness_id,
            target_harness_name=adapter.short_name,
            workdir=str(folder_path),
            model=model,
            instruction=instruction,
            handoff_file=handoff_file,
            verbatim_turn_count=verbatim_turn_count,
            verbatim_char_count=verbatim_char_count,
            verbatim_sha256=verbatim_sha256,
            inlined_full_verbatim=inlined_full_verbatim,
            status="running",
            run_state="RUN_STATE_RUNNING",
            job_id=job_id,
            new_conv_id=f"job:{job_id}",
            summary=job_rec.summary,
        )
        self._records[handoff_id] = h_rec
        self._save_records()

        try:
            self.bridge.power_mgr.notify_work_started(handoff_id)
        except Exception:
            pass

        req = HarnessRunRequest(
            prompt=prompt,
            short_title=short_title,
            folder_path=folder_path,
            folder_rel_path=folder_rel_path,
            inbound_dir=inbound_dir,
            is_existing_project=is_existing_project,
            model=model,
            thinking_effort=thinking_effort,
            security_level=security_level,
            source=f"agent_{kind}",
            explicit_project_id=explicit_project_id,
        )

        t0 = time.monotonic()

        async def _run() -> None:
            try:
                res = await asyncio.wait_for(adapter.execute(req), timeout=max(10.0, float(timeout_seconds)))
                elapsed = round(time.monotonic() - t0, 2)
                full_out = ""
                if res.response_file and Path(res.response_file).exists():
                    full_out = Path(res.response_file).read_text(encoding="utf-8", errors="replace").strip()

                job_rec.conversation_id = res.conversation_id
                job_rec.antigravity_run_state = res.run_state
                job_rec.response_file = res.response_file
                job_rec.summary = res.summary or job_rec.summary
                job_rec.error = res.error

                h_rec.target_conversation_id = res.conversation_id
                h_rec.new_conv_id = res.conversation_id if res.conversation_id else f"job:{job_id}"
                h_rec.run_state = res.run_state
                h_rec.response_file = res.response_file
                h_rec.summary = res.summary or job_rec.summary
                h_rec.output_preview = (full_out or res.summary)[:12_000]
                h_rec.error = res.error
                h_rec.elapsed_seconds = elapsed
                if not res.ok:
                    h_rec.status = "failed"
                elif res.run_state == "RUN_STATE_RUNNING":
                    h_rec.status = "running"
                else:
                    h_rec.status = "completed"
            except asyncio.TimeoutError:
                elapsed = round(time.monotonic() - t0, 2)
                err = f"{adapter.short_name} 执行超时（>{int(timeout_seconds)}s）"
                job_rec.antigravity_run_state = "DISPATCH_FAILED"
                job_rec.error = err
                h_rec.status = "failed"
                h_rec.run_state = "DISPATCH_FAILED"
                h_rec.error = err
                h_rec.elapsed_seconds = elapsed
            except Exception as exc:
                elapsed = round(time.monotonic() - t0, 2)
                err = str(exc)
                job_rec.antigravity_run_state = "DISPATCH_FAILED"
                job_rec.error = err
                h_rec.status = "failed"
                h_rec.run_state = "DISPATCH_FAILED"
                h_rec.error = err
                h_rec.elapsed_seconds = elapsed
            finally:
                h_rec.updated_at = datetime.now(timezone.utc).isoformat()
                self.bridge._jobs[job_id] = job_rec
                self.bridge._save_jobs()
                self._records[handoff_id] = h_rec
                self._save_records()
                if h_rec.run_state != "RUN_STATE_RUNNING":
                    try:
                        self.bridge.power_mgr.notify_work_finished(handoff_id)
                    except Exception:
                        pass
                self._bg_tasks.pop(handoff_id, None)

        if wait:
            await _run()
            return h_rec

        # For native Antigravity target, CreateConversation itself returns quickly (<1s) with conv_id
        if adapter.supports_native_conversation:
            await _run()
            return h_rec

        self._bg_tasks[handoff_id] = asyncio.create_task(_run())
        return h_rec

    async def get_handoff(self, handoff_id: str) -> HandoffRecord:
        self._records = self._load_records()
        rec = self._records.get(handoff_id)
        if rec is None:
            raise KeyError(f"未找到跨 Agent 协作记录：{handoff_id}")
        if rec.status == "running" and rec.job_id and rec.job_id in self.bridge._jobs:
            try:
                job = await self.bridge.refresh_job(rec.job_id)
                rec.run_state = job.antigravity_run_state
                if job.summary:
                    rec.summary = job.summary
                if job.error:
                    rec.error = job.error
                if job.response_file:
                    rec.response_file = job.response_file
                    p = Path(job.response_file)
                    if p.exists():
                        rec.output_preview = p.read_text(encoding="utf-8", errors="replace").strip()[:12_000]
                if job.antigravity_run_state == "RUN_STATE_IDLE":
                    rec.status = "completed"
                elif job.antigravity_run_state == "DISPATCH_FAILED":
                    rec.status = "failed"
                rec.updated_at = datetime.now(timezone.utc).isoformat()
                self._records[handoff_id] = rec
                self._save_records()
            except Exception:
                pass
        return rec

    async def list_handoffs(self, limit: int = 20) -> List[HandoffRecord]:
        self._records = self._load_records()
        ordered = sorted(self._records.values(), key=lambda x: x.created_at, reverse=True)[:limit]
        for rec in ordered:
            if rec.status == "running" and rec.target_conversation_id:
                try:
                    await self.get_handoff(rec.handoff_id)
                except Exception:
                    pass
        return sorted(self._records.values(), key=lambda x: x.created_at, reverse=True)[:limit]
