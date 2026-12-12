from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import httpx

if TYPE_CHECKING:
    from ag_phone_bridge.remote.antigravity_bridge import AntigravityClient


def _extended_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Build a subprocess environment whose PATH covers nvm/fnm/volta/mise/pnpm/bun/cargo/Homebrew."""
    env = dict(os.environ)
    home_p = Path.home()
    home = str(home_p)
    extra_bins: List[str] = [
        f"{home}/.local/node/bin",
        f"{home}/.local/bin",
        f"{home}/.volta/bin",
        f"{home}/.local/share/mise/shims",
        f"{home}/.asdf/shims",
        f"{home}/Library/pnpm",
        f"{home}/.local/share/pnpm",
        f"{home}/.pnpm",
        f"{home}/.npm-global/bin",
        f"{home}/.yarn/bin",
        f"{home}/.bun/bin",
        f"{home}/.cargo/bin",
        f"{home}/Library/Application Support/fnm/aliases/default/bin",
        f"{home}/.local/share/fnm/aliases/default/bin",
    ]
    # Include newest nvm Node bins on fresh developer Macs/Linux
    nvm_dir = home_p / ".nvm" / "versions" / "node"
    if nvm_dir.is_dir():
        try:
            for v in sorted(nvm_dir.iterdir(), reverse=True):
                b = v / "bin"
                if b.is_dir():
                    extra_bins.append(str(b))
        except OSError:
            pass
    extra_bins.extend(["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])

    cur = env.get("PATH", "")
    parts = [p for p in cur.split(os.pathsep) if p]
    merged: List[str] = []
    for p in extra_bins + parts:
        if p and p not in merged:
            merged.append(p)
    env["PATH"] = os.pathsep.join(merged)
    if extra:
        env.update(extra)
    return env


def _find_binary(candidates: List[str], env_var: Optional[str] = None) -> Optional[str]:
    """Resolve a CLI executable across env overrides, PATH, and standard user bin directories."""
    if env_var:
        override = (os.getenv(env_var) or "").strip()
        if override:
            p = Path(override).expanduser()
            if p.exists() and os.access(p, os.X_OK):
                return str(p)
            hit = shutil.which(override)
            if hit:
                return hit

    ext_path = _extended_env().get("PATH", "")
    for name in candidates:
        if "/" in name:
            p = Path(name).expanduser()
            if p.exists() and os.access(p, os.X_OK):
                return str(p)
        else:
            hit = shutil.which(name, path=ext_path)
            if hit:
                return hit
    return None


def _summarize_response(raw_text: str, max_chars: int = 240) -> str:
    """Extract a clean, voice-friendly 1-2 sentence summary from a CLI/API harness reply."""
    cleaned = re.sub(r"```[\s\S]*?```", " ", raw_text or "")
    lines = []
    for ln in cleaned.splitlines():
        s = re.sub(r"^[#>*\-\d.\s`]+", "", ln).strip()
        if not s:
            continue
        if s.lower().startswith(("fetch config failed", "at ", "error: cannot find module")):
            continue
        lines.append(s)
    joined = " ".join(lines).strip()
    joined = re.sub(r"\s+", " ", joined)
    if len(joined) > max_chars:
        return joined[: max_chars - 1].rstrip() + "…"
    return joined


def _persist_harness_output(
    folder_path: Path,
    inbound_dir: Path,
    is_existing_project: bool,
    harness_name: str,
    raw_output: str,
) -> Tuple[str, Path]:
    """Save full harness output Markdown and ensure `RESULT_SUMMARY.txt` exists for mobile playback."""
    out_dir = inbound_dir if is_existing_project else (folder_path / "output")
    out_dir.mkdir(parents=True, exist_ok=True)
    resp_file = out_dir / "HARNESS_RESPONSE.md"
    clean_out = (raw_output or "").strip()
    if clean_out:
        resp_file.write_text(f"# {harness_name} 执行结果\n\n{clean_out}\n", encoding="utf-8")

    summary_file = folder_path / "RESULT_SUMMARY.txt"
    if summary_file.exists():
        existing = summary_file.read_text(encoding="utf-8", errors="replace").strip()
        if existing:
            return existing, resp_file

    summary = _summarize_response(clean_out) or f"{harness_name} 已完成执行，详情已保存至 {resp_file.name}。"
    try:
        summary_file.write_text(summary + "\n", encoding="utf-8")
    except Exception:
        pass
    return summary, resp_file


@dataclass
class HarnessModelOption:
    value: str
    label: str

    def to_dict(self) -> Dict[str, str]:
        return {"value": self.value, "label": self.label}


@dataclass
class HarnessRunRequest:
    prompt: str
    short_title: str
    folder_path: Path
    folder_rel_path: str
    inbound_dir: Path
    is_existing_project: bool
    model: str
    thinking_effort: str
    security_level: str
    source: str
    explicit_project_id: Optional[str] = None


@dataclass
class HarnessRunResult:
    ok: bool
    run_state: str  # "RUN_STATE_RUNNING" | "RUN_STATE_IDLE" | "DISPATCH_FAILED"
    summary: str = ""
    conversation_id: str = ""
    error: str = ""
    response_file: str = ""


class AgentHarness:
    """Abstract adapter for dispatching remote mobile tasks to any desktop Agent Harness."""

    harness_id: str = "generic"
    name: str = "Generic Harness"
    short_name: str = "Generic"
    default_model: str = "default"
    supports_native_conversation: bool = False
    install_hint: str = ""
    models: List[HarnessModelOption] = []

    def detect(self) -> Tuple[bool, Optional[str], str]:
        """Return `(available, binary_or_endpoint, human_status_reason)`."""
        return False, None, "未配置"

    def status_dict(self) -> Dict[str, Any]:
        avail, binary, reason = self.detect()
        return {
            "id": self.harness_id,
            "name": self.name,
            "short_name": self.short_name,
            "available": avail,
            "binary": binary or "",
            "reason": reason,
            "default_model": self.default_model,
            "supports_native_conversation": self.supports_native_conversation,
            "install_hint": self.install_hint,
            "models": [m.to_dict() for m in self.models],
        }

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        raise NotImplementedError

    async def poll(self, conversation_id: str) -> Optional[HarnessRunResult]:
        return None


class AntigravityHarness(AgentHarness):
    harness_id = "antigravity"
    name = "Antigravity"
    short_name = "Antigravity"
    default_model = "pro"
    supports_native_conversation = True
    install_hint = "打开 Antigravity 桌面端并启用万物协同插件即可自动同步连接凭证"
    models = [
        HarnessModelOption("pro", "Gemini 4 Neon"),
        HarnessModelOption("flash", "Gemini 4 Carbon"),
        HarnessModelOption("flash_lite", "Gemini 4 Hydrogen"),
        HarnessModelOption("default", "跟随电脑默认"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def __init__(self, ag_client: AntigravityClient) -> None:
        self.ag_client = ag_client

    def detect(self) -> Tuple[bool, Optional[str], str]:
        if not self.ag_client.is_configured:
            self.ag_client._reload_from_config()
        if self.ag_client.is_configured:
            return True, self.ag_client.ls_address, "已绑定本地 Antigravity"
        return False, None, "未检测到 Antigravity 连接凭证（打开 Antigravity 万物协同插件后自动同步）"

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        conv = await self.ag_client.create_conversation(
            prompt_text=req.prompt,
            title=f"📱 {req.short_title}",
            model=req.model,
            tags=["remote-phone", req.source, f"effort:{req.thinking_effort}", f"security:{req.security_level}"],
            project_id=req.explicit_project_id,
        )
        conv_id = str(conv.get("id") or "")
        st = conv.get("state") or {}
        run_state = str(st.get("runState") or "RUN_STATE_RUNNING")
        summary = str(st.get("summary") or f"已派发到 Antigravity（目录：{req.folder_rel_path}）")
        return HarnessRunResult(ok=True, run_state=run_state, summary=summary, conversation_id=conv_id)

    async def poll(self, conversation_id: str) -> Optional[HarnessRunResult]:
        if not conversation_id or not self.ag_client.is_configured:
            return None
        conv = await self.ag_client.get_conversation(conversation_id)
        st = conv.get("state") or {}
        return HarnessRunResult(
            ok=True,
            run_state=str(st.get("runState") or "RUN_STATE_RUNNING"),
            summary=str(st.get("summary") or ""),
            conversation_id=conversation_id,
        )


class _SubprocessCLIHarness(AgentHarness):
    """Shared async subprocess runner with clean timeout, stderr filtering, and artifact persistence."""

    timeout_seconds: float = 600.0

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        raise NotImplementedError

    def _clean_stderr(self, stderr_text: str) -> str:
        lines = [ln for ln in (stderr_text or "").splitlines() if not ln.strip().startswith("at ")]
        return "\n".join(lines).strip()

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        avail, binary, reason = self.detect()
        if not avail or not binary:
            return HarnessRunResult(
                ok=False,
                run_state="DISPATCH_FAILED",
                error=f"{self.name} 不可用：{reason}。{self.install_hint}",
            )

        cmd, extra_env, out_capture_file = self._build_command(binary, req)
        env = _extended_env(extra_env)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(req.folder_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_seconds)
        except asyncio.TimeoutError:
            try:
                proc.kill()  # type: ignore[name-defined]
            except Exception:
                pass
            return HarnessRunResult(
                ok=False,
                run_state="DISPATCH_FAILED",
                error=f"{self.name} 执行超时（>{int(self.timeout_seconds)}s）",
            )
        except Exception as exc:
            return HarnessRunResult(ok=False, run_state="DISPATCH_FAILED", error=f"启动 {self.name} 失败：{exc}")
        finally:
            pass

        stdout_txt = stdout_b.decode("utf-8", errors="replace").strip()
        stderr_txt = stderr_b.decode("utf-8", errors="replace").strip()

        final_output = ""
        if out_capture_file and out_capture_file.exists():
            try:
                final_output = out_capture_file.read_text(encoding="utf-8", errors="replace").strip()
            finally:
                try:
                    out_capture_file.unlink()
                except Exception:
                    pass
        if not final_output:
            final_output = stdout_txt

        clean_err = self._clean_stderr(stderr_txt)
        if not final_output and clean_err:
            low_err = clean_err.lower()
            if proc.returncode != 0 or any(
                k in low_err
                for k in (
                    "authentication required",
                    "please use /login",
                    "not logged in",
                    "unauthorized",
                    "invalid api key",
                    "error:",
                )
            ):
                return HarnessRunResult(
                    ok=False,
                    run_state="DISPATCH_FAILED",
                    error=f"{self.name} 执行失败：{clean_err[:300]}",
                )

        if proc.returncode != 0 and not final_output:
            err_msg = clean_err[:300] or f"退出码 {proc.returncode}"
            return HarnessRunResult(
                ok=False,
                run_state="DISPATCH_FAILED",
                error=f"{self.name} 执行失败：{err_msg}",
            )

        summary, resp_file = _persist_harness_output(
            folder_path=req.folder_path,
            inbound_dir=req.inbound_dir,
            is_existing_project=req.is_existing_project,
            harness_name=self.name,
            raw_output=final_output or clean_err or f"（{self.name} 已执行完毕，退出码 {proc.returncode}）",
        )
        return HarnessRunResult(
            ok=proc.returncode == 0,
            run_state="RUN_STATE_IDLE" if proc.returncode == 0 else "DISPATCH_FAILED",
            summary=summary,
            error="" if proc.returncode == 0 else clean_err[:240],
            response_file=str(resp_file),
        )


class DeepSeekHarnessAdapter(_SubprocessCLIHarness):
    """DeepSeek Harness (`dsh`) headless runner (`dsh --profile headless "<task>"`)."""

    harness_id = "deepseek-harness"
    name = "DeepSeek Harness (dsh)"
    short_name = "DeepSeek dsh"
    default_model = "default"
    install_hint = "安装 @deepseek-ai/dsh 后确保 `dsh` 在 PATH 或设置 DSH_BIN"
    models = [
        HarnessModelOption("default", "跟随 dsh 默认模型"),
        HarnessModelOption("deepseek-reasoner", "DeepSeek Reasoner"),
        HarnessModelOption("deepseek-chat", "DeepSeek Chat"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["dsh", str(Path.home() / ".local/node/bin/dsh")], env_var="DSH_BIN")
        if binary:
            return True, binary, "已检测到 DeepSeek Harness (dsh)"
        return False, None, "未找到 `dsh` 可执行文件"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        # dsh --profile headless executes one turn in process.cwd() and writes final text to stdout.
        prompt_text = req.prompt
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            prompt_text = f"[偏好模型: {req.model}]\n{prompt_text}"
        cmd = [binary, "--profile", "headless", prompt_text]
        return cmd, {}, None

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        res = await super().execute(req)
        combined = f"{res.summary or ''}\n{res.error or ''}".lower()
        if "authentication fails" in combined or "api key" in combined and "invalid" in combined:
            return HarnessRunResult(
                ok=False,
                run_state="DISPATCH_FAILED",
                error="DeepSeek Harness (dsh) 鉴权失败：当前保存的 API Key 已失效，请在 DSH 中重新登录或更新 ~/.dsh/.credentials.yaml。",
                response_file=res.response_file,
            )
        return res


class CodexHarnessAdapter(_SubprocessCLIHarness):
    """OpenAI Codex CLI non-interactive runner (`codex exec`)."""

    harness_id = "codex"
    name = "OpenAI Codex"
    short_name = "Codex"
    default_model = "default"
    install_hint = "安装 Codex CLI（`npm i -g @openai/codex` 或 `brew install --cask codex`）并登录"
    models = [
        HarnessModelOption("default", "跟随 Codex 默认"),
        HarnessModelOption("gpt-5.4", "GPT-5.4"),
        HarnessModelOption("gpt-5.3-codex", "GPT-5.3 Codex"),
        HarnessModelOption("o4-mini", "o4-mini"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["codex"], env_var="CODEX_BIN")
        if binary:
            return True, binary, "已检测到 Codex CLI"
        if (Path.home() / ".codex").exists():
            return False, None, "已发现 ~/.codex 配置目录，但未找到 `codex` CLI（可仅用 MCP 工具或安装 CLI）"
        return False, None, "未找到 `codex` CLI"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        sandbox_map = {
            "strict": "read-only",
            "request-review": "read-only",
            "proceed-in-sandbox": "workspace-write",
            "always-proceed": "danger-full-access",
        }
        sandbox_mode = sandbox_map.get(req.security_level, "workspace-write")
        fd, tmp_name = tempfile.mkstemp(prefix="ag_codex_last_", suffix=".txt")
        os.close(fd)
        out_path = Path(tmp_name)

        cmd = [
            binary,
            "exec",
            "-C",
            str(req.folder_path),
            "--skip-git-repo-check",
            "--sandbox",
            sandbox_mode,
            "-o",
            str(out_path),
        ]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["-m", req.model])
        if req.thinking_effort and req.thinking_effort != "off":
            effort_val = "high" if req.thinking_effort == "xhigh" else req.thinking_effort
            cmd.extend(["-c", f"model_reasoning_effort={effort_val}"])
        cmd.append(req.prompt)
        return cmd, {}, out_path


class WorkBuddyHarnessAdapter(_SubprocessCLIHarness):
    """Tencent WorkBuddy AI / CodeBuddy runner.

    Prefers native macOS WorkBuddy AI.app desktop dispatch (so the user sees the real conversation
    right inside WorkBuddy AI using their already-logged-in account, and we stream WorkBuddy's real
    JSONL reply from `~/.workbuddy-ai/projects/*/*.jsonl` back to the phone!), with headless
    `codebuddy -p` CLI fallback when running headless or when `CODEBUDDY_API_KEY` / `/login` is set.
    """

    harness_id = "workbuddy"
    name = "WorkBuddy AI / CodeBuddy"
    short_name = "WorkBuddy AI"
    default_model = "default"
    install_hint = "安装 WorkBuddy AI 桌面端或 `npm i -g @tencent-ai/codebuddy-code`"
    models = [
        HarnessModelOption("default", "跟随 WorkBuddy 默认"),
        HarnessModelOption("deep-model", "Deep Model（深度推理）"),
        HarnessModelOption("primary-model", "Primary Model（主力）"),
        HarnessModelOption("balanced-model", "Balanced Model（均衡）"),
        HarnessModelOption("fast-model", "Fast Model（极速）"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    _APP_BUNDLES = [
        "/Applications/WorkBuddy AI.app",
        "/Applications/WorkBuddy.app",
    ]
    _APP_CLIS = [
        "/Applications/WorkBuddy AI.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy",
        "/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy",
    ]

    def __init__(
        self,
        *,
        desktop_dispatch: Optional[Any] = None,
        projects_dirs: Optional[List[Path]] = None,
    ) -> None:
        self._desktop_dispatch = desktop_dispatch
        self._projects_dirs = projects_dirs or [
            Path.home() / ".workbuddy-ai" / "projects",
            Path.home() / ".workbuddy" / "projects",
        ]

    @classmethod
    def _has_desktop_app(cls) -> bool:
        return any(Path(p).exists() for p in cls._APP_BUNDLES)

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["codebuddy", "cbc", *self._APP_CLIS], env_var="WORKBUDDY_CLI_BIN")
        if binary:
            is_app_bundled = ".app/Contents/Resources" in binary
            note = "已检测到 WorkBuddy AI 桌面端（原生直连）" if is_app_bundled else "已检测到 CodeBuddy CLI"
            return True, binary, note
        if self._has_desktop_app():
            return True, self._APP_BUNDLES[0], "已检测到 WorkBuddy AI 桌面端（原生直连）"
        return False, None, "未找到 WorkBuddy AI / CodeBuddy CLI"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        perm_map = {
            "strict": "plan",
            "request-review": "default",
            "proceed-in-sandbox": "acceptEdits",
            "always-proceed": "bypassPermissions",
        }
        perm = perm_map.get(req.security_level, "acceptEdits")
        extra_env: Dict[str, str] = {}
        if ".app/Contents/Resources" in binary:
            extra_env["CODEBUDDY_FORCE_LITE_WB_BUNDLE"] = "1"
            if not os.getenv("CODEBUDDY_CONFIG_DIR"):
                wb_ai_dir = Path.home() / ".workbuddy-ai"
                if wb_ai_dir.is_dir():
                    extra_env["CODEBUDDY_CONFIG_DIR"] = str(wb_ai_dir)
        else:
            extra_env["CODEBUDDY_FORCE_HEADLESS_BUNDLE"] = "1"

        cmd = [
            binary,
            "-p",
            "--output-format",
            "text",
            "--permission-mode",
            perm,
        ]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["--model", req.model])
        cmd.extend(["--", req.prompt])
        return cmd, extra_env, None

    def _snapshot_workbuddy_jsonls(self) -> Dict[Path, Tuple[int, int]]:
        snap: Dict[Path, Tuple[int, int]] = {}
        for root in self._projects_dirs:
            if not root.is_dir():
                continue
            try:
                for p in root.glob("*/*.jsonl"):
                    try:
                        st = p.stat()
                        snap[p] = (int(st.st_mtime_ns), int(st.st_size))
                    except OSError:
                        continue
            except OSError:
                continue
        return snap

    @staticmethod
    def _extract_content_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: List[str] = []
            for item in content:
                if isinstance(item, dict):
                    t = item.get("text")
                    if isinstance(t, str) and t:
                        parts.append(t)
            return "\n".join(parts)
        return ""

    @classmethod
    def _parse_workbuddy_jsonl_after_prompt(
        cls,
        jsonl_path: Path,
        prompt_needle: str,
    ) -> Tuple[bool, str, str, bool]:
        """Parse a WorkBuddy AI JSONL file and return `(matched_prompt, session_id, assistant_text, finished)`."""
        try:
            raw_lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return False, "", "", False

        matched_idx = -1
        session_id = jsonl_path.stem
        needle_clean = (prompt_needle or "").strip()
        for idx, ln in enumerate(raw_lines):
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
            except Exception:
                continue
            if obj.get("sessionId"):
                session_id = str(obj["sessionId"])
            if obj.get("type") == "message" and obj.get("role") == "user":
                utxt = cls._extract_content_text(obj.get("content"))
                if not needle_clean or needle_clean in utxt:
                    matched_idx = idx

        if matched_idx < 0:
            return False, session_id, "", False

        assistant_parts: List[str] = []
        finished = False
        for ln in raw_lines[matched_idx + 1 :]:
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
            except Exception:
                continue
            otype = obj.get("type")
            if otype == "message" and obj.get("role") == "assistant":
                atxt = cls._extract_content_text(obj.get("content")).strip()
                if atxt:
                    assistant_parts.append(atxt)
            elif otype == "acp-terminal-state":
                finished = True

        return True, session_id, "\n\n".join(assistant_parts).strip(), finished

    async def _execute_via_desktop_app(self, req: HarnessRunRequest) -> Optional[HarnessRunResult]:
        """Send prompt straight into WorkBuddy AI.app so it shows up in WorkBuddy's UI and stream back its reply."""
        dispatcher = self._desktop_dispatch
        if dispatcher is None:
            if os.getenv("PYTEST_CURRENT_TEST") or not self._has_desktop_app():
                return None
            from ag_phone_bridge.remote.desktop_sender import AntigravityDesktopSender

            sender = AntigravityDesktopSender()
            if not sender.is_available():
                return None

            async def _direct_dispatch(prompt: str, new_chat: bool = True, title: str = "") -> Dict[str, Any]:
                return await sender.send_to_workbuddy(text=prompt, new_chat=new_chat, title=title)

            dispatcher = _direct_dispatch

        before_snap = self._snapshot_workbuddy_jsonls()
        desktop_prompt = req.prompt
        if req.folder_path and str(req.folder_path) not in desktop_prompt:
            desktop_prompt = f"工作目录：`{req.folder_path}`\n\n{desktop_prompt}"

        send_res = await dispatcher(prompt=desktop_prompt, new_chat=True, title="")
        if not isinstance(send_res, dict) or not send_res.get("ok"):
            return None

        # Match WorkBuddy's newly written JSONL transcript using the first non-empty line of the prompt
        first_lines = [ln.strip() for ln in desktop_prompt.splitlines() if ln.strip()]
        probe_needle = (first_lines[-1] if first_lines else desktop_prompt)[:40]
        if len(probe_needle) < 4 and first_lines:
            probe_needle = first_lines[0][:40]

        deadline = time.monotonic() + min(240.0, float(self.timeout_seconds))
        matched_path: Optional[Path] = None
        session_id = ""
        last_reply = ""
        last_change_ts = time.monotonic()

        while time.monotonic() < deadline:
            await asyncio.sleep(0.55)
            cur_snap = self._snapshot_workbuddy_jsonls()
            candidates: List[Path] = []
            if matched_path is not None and matched_path.exists():
                candidates.append(matched_path)
            else:
                changed = [
                    p
                    for p, meta in cur_snap.items()
                    if before_snap.get(p) != meta
                ]
                changed.sort(key=lambda p: cur_snap[p][0], reverse=True)
                candidates.extend(changed[:6])

            for cand in candidates:
                matched, sid, reply_txt, finished = self._parse_workbuddy_jsonl_after_prompt(cand, probe_needle)
                if not matched:
                    # Fallback: if a brand-new JSONL appeared after send with any user message, accept it
                    if cand not in before_snap:
                        matched2, sid2, reply_txt2, finished2 = self._parse_workbuddy_jsonl_after_prompt(cand, "")
                        if matched2:
                            matched, sid, reply_txt, finished = matched2, sid2, reply_txt2, finished2
                if not matched:
                    continue
                matched_path = cand
                session_id = sid or cand.stem
                if reply_txt and reply_txt != last_reply:
                    last_reply = reply_txt
                    last_change_ts = time.monotonic()
                    _persist_harness_output(
                        folder_path=req.folder_path,
                        inbound_dir=req.inbound_dir,
                        is_existing_project=req.is_existing_project,
                        harness_name=self.name,
                        raw_output=last_reply,
                    )
                if finished:
                    final_txt = last_reply or "（WorkBuddy AI 桌面端已执行完毕，请在 WorkBuddy AI 窗口查看完整详情）"
                    summary, resp_file = _persist_harness_output(
                        folder_path=req.folder_path,
                        inbound_dir=req.inbound_dir,
                        is_existing_project=req.is_existing_project,
                        harness_name=self.name,
                        raw_output=final_txt,
                    )
                    return HarnessRunResult(
                        ok=True,
                        run_state="RUN_STATE_IDLE",
                        summary=summary,
                        conversation_id=f"wb:{session_id}",
                        response_file=str(resp_file),
                    )
                # If we already have non-empty assistant output and it stayed idle for 8s, treat as completed
                if last_reply and (time.monotonic() - last_change_ts) >= 8.0:
                    summary, resp_file = _persist_harness_output(
                        folder_path=req.folder_path,
                        inbound_dir=req.inbound_dir,
                        is_existing_project=req.is_existing_project,
                        harness_name=self.name,
                        raw_output=last_reply,
                    )
                    return HarnessRunResult(
                        ok=True,
                        run_state="RUN_STATE_IDLE",
                        summary=summary,
                        conversation_id=f"wb:{session_id}",
                        response_file=str(resp_file),
                    )
                break

            # If sent cleanly into WorkBuddy AI.app but no JSONL appeared within 12s, return honest confirmation
            if matched_path is None and (time.monotonic() - last_change_ts) >= 12.0:
                msg = "已将任务直接发送至 WorkBuddy AI 桌面端新对话并开始执行，请直接在 WorkBuddy AI 窗口查看实时进度。"
                summary, resp_file = _persist_harness_output(
                    folder_path=req.folder_path,
                    inbound_dir=req.inbound_dir,
                    is_existing_project=req.is_existing_project,
                    harness_name=self.name,
                    raw_output=msg,
                )
                return HarnessRunResult(
                    ok=True,
                    run_state="RUN_STATE_IDLE",
                    summary=summary,
                    conversation_id="wb:desktop",
                    response_file=str(resp_file),
                )

        final_txt = last_reply or "WorkBuddy AI 桌面端仍在处理中，请在 WorkBuddy AI 窗口查看最新进展。"
        summary, resp_file = _persist_harness_output(
            folder_path=req.folder_path,
            inbound_dir=req.inbound_dir,
            is_existing_project=req.is_existing_project,
            harness_name=self.name,
            raw_output=final_txt,
        )
        return HarnessRunResult(
            ok=True,
            run_state="RUN_STATE_IDLE",
            summary=summary,
            conversation_id=f"wb:{session_id}" if session_id else "wb:desktop",
            response_file=str(resp_file),
        )

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        # Prefer WorkBuddy AI Desktop App when installed (visible in WorkBuddy AI history & reuses desktop login!)
        if self._has_desktop_app() or self._desktop_dispatch is not None:
            desktop_res = await self._execute_via_desktop_app(req)
            if desktop_res is not None:
                return desktop_res

        # Fallback: headless `codebuddy -p` CLI
        res = await super().execute(req)
        combined_err = f"{res.summary or ''}\n{res.error or ''}".lower()
        if "authentication required" in combined_err or "please use /login" in combined_err:
            return HarnessRunResult(
                ok=False,
                run_state="DISPATCH_FAILED",
                error=(
                    "WorkBuddy AI 未能执行：桌面端直连未就绪且 CLI 未登录。"
                    "请重载一次 Antigravity 激活 WorkBuddy AI 桌面直连（可直接在 WorkBuddy AI 窗口里干活并留存记录），"
                    "或在终端运行一次 codebuddy 并执行 /login。"
                ),
                response_file=res.response_file,
            )
        return res


class ClaudeCodeHarnessAdapter(_SubprocessCLIHarness):
    """Anthropic Claude Code CLI headless runner (`claude -p`)."""

    harness_id = "claude-code"
    name = "Claude Code"
    short_name = "Claude Code"
    default_model = "default"
    install_hint = "安装 Claude Code CLI（`npm i -g @anthropic-ai/claude-code`）并完成登录"
    models = [
        HarnessModelOption("default", "跟随 Claude 默认"),
        HarnessModelOption("opus", "Claude Opus"),
        HarnessModelOption("sonnet", "Claude Sonnet"),
        HarnessModelOption("haiku", "Claude Haiku"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["claude"], env_var="CLAUDE_BIN")
        if binary:
            return True, binary, "已检测到 Claude Code CLI"
        if (Path.home() / ".claude").exists():
            return False, None, "已发现 ~/.claude 配置目录，但未找到 `claude` CLI"
        return False, None, "未找到 `claude` CLI"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        perm_map = {
            "strict": "plan",
            "request-review": "default",
            "proceed-in-sandbox": "acceptEdits",
            "always-proceed": "bypassPermissions",
        }
        cmd = [
            binary,
            "-p",
            "--output-format",
            "text",
            "--permission-mode",
            perm_map.get(req.security_level, "acceptEdits"),
        ]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["--model", req.model])
        cmd.append(req.prompt)
        return cmd, {}, None


class GeminiCLIHarnessAdapter(_SubprocessCLIHarness):
    """Google Gemini CLI headless runner (`gemini -p`)."""

    harness_id = "gemini-cli"
    name = "Gemini CLI"
    short_name = "Gemini CLI"
    default_model = "default"
    install_hint = "安装 Gemini CLI（`npm i -g @google/gemini-cli` 或 `brew install gemini-cli`）"
    models = [
        HarnessModelOption("default", "跟随 Gemini CLI 默认"),
        HarnessModelOption("gemini-2.5-pro", "Gemini 2.5 Pro"),
        HarnessModelOption("gemini-2.5-flash", "Gemini 2.5 Flash"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["gemini"], env_var="GEMINI_CLI_BIN")
        if binary:
            return True, binary, "已检测到 Gemini CLI"
        return False, None, "未找到 `gemini` CLI"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        cmd = [binary, "-p", req.prompt]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["-m", req.model])
        if req.security_level == "always-proceed":
            cmd.append("--yolo")
        return cmd, {}, None


class OpenCodeHarnessAdapter(_SubprocessCLIHarness):
    """OpenCode CLI headless runner (`opencode run`)."""

    harness_id = "opencode"
    name = "OpenCode"
    short_name = "OpenCode"
    default_model = "default"
    install_hint = "安装 OpenCode（`brew install anomalyco/tap/opencode` 或 `npm i -g opencode-ai`）"
    models = [
        HarnessModelOption("default", "跟随 OpenCode 默认"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["opencode"], env_var="OPENCODE_BIN")
        if binary:
            return True, binary, "已检测到 OpenCode CLI"
        if (Path.home() / ".config" / "opencode").exists():
            return False, None, "已发现 OpenCode 配置目录，但未找到 `opencode` CLI"
        return False, None, "未找到 `opencode` CLI"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        cmd = [binary, "run"]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["-m", req.model])
        cmd.append(req.prompt)
        return cmd, {}, None


class DeepSeekAPIHarnessAdapter(AgentHarness):
    """Lightweight DeepSeek / OpenAI-compatible Chat Completions API runner (no CLI required)."""

    harness_id = "deepseek-api"
    name = "DeepSeek API（直连）"
    short_name = "DeepSeek API"
    default_model = "deepseek-reasoner"
    install_hint = "在环境变量设置 DEEPSEEK_API_KEY（可选 DEEPSEEK_BASE_URL，默认 https://api.deepseek.com/v1）"
    models = [
        HarnessModelOption("deepseek-reasoner", "DeepSeek Reasoner (R1)"),
        HarnessModelOption("deepseek-chat", "DeepSeek Chat (V3)"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def _credentials(self) -> Tuple[str, str]:
        api_key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
        base_url = (os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1").strip().rstrip("/")
        return api_key, base_url

    def detect(self) -> Tuple[bool, Optional[str], str]:
        api_key, base_url = self._credentials()
        if api_key:
            return True, base_url, "已配置 DEEPSEEK_API_KEY"
        return False, base_url, "未设置 DEEPSEEK_API_KEY 环境变量"

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        api_key, base_url = self._credentials()
        if not api_key:
            return HarnessRunResult(
                ok=False,
                run_state="DISPATCH_FAILED",
                error=f"未配置 DEEPSEEK_API_KEY。{self.install_hint}",
            )
        model_id = req.model if (req.model and req.model not in {"default", "pro", "flash", "flash_lite"}) else self.default_model
        url = f"{base_url}/chat/completions"
        payload = {
            "model": model_id,
            "messages": [
                {
                    "role": "system",
                    "content": "你是运行在用户电脑上的专业 AI 助手，请使用清晰简洁的简体中文完成用户从手机发来的任务。",
                },
                {"role": "user", "content": req.prompt},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=180.0) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=payload,
                )
                if resp.status_code >= 400:
                    return HarnessRunResult(
                        ok=False,
                        run_state="DISPATCH_FAILED",
                        error=f"DeepSeek API HTTP {resp.status_code}: {resp.text[:240]}",
                    )
                data = resp.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                content = str(msg.get("content") or "").strip()
        except Exception as exc:
            return HarnessRunResult(ok=False, run_state="DISPATCH_FAILED", error=f"DeepSeek API 请求失败：{exc}")

        summary, resp_file = _persist_harness_output(
            folder_path=req.folder_path,
            inbound_dir=req.inbound_dir,
            is_existing_project=req.is_existing_project,
            harness_name=f"DeepSeek API ({model_id})",
            raw_output=content,
        )
        return HarnessRunResult(
            ok=True,
            run_state="RUN_STATE_IDLE",
            summary=summary,
            response_file=str(resp_file),
        )


class CustomCLIHarnessAdapter(_SubprocessCLIHarness):
    """Generic CLI template adapter for OpenCode, Gemini CLI, Goose, Aider, or any custom Agent Harness."""

    harness_id = "custom"
    name = "自定义 CLI Harness"
    short_name = "自定义 CLI"
    default_model = "default"
    install_hint = '设置 AG_PHONE_CUSTOM_HARNESS_CMD，例如：opencode run "{prompt}" 或 gemini -p "{prompt}"'
    models = [
        HarnessModelOption("default", "命令默认模型"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def __init__(self, get_template: Optional[Any] = None) -> None:
        self._get_template = get_template

    def _template(self) -> str:
        env_cmd = (os.getenv("AG_PHONE_CUSTOM_HARNESS_CMD") or "").strip()
        if env_cmd:
            return env_cmd
        if callable(self._get_template):
            return str(self._get_template() or "").strip()
        return ""

    def detect(self) -> Tuple[bool, Optional[str], str]:
        tpl = self._template()
        if not tpl:
            return False, None, "未配置自定义命令模板（AG_PHONE_CUSTOM_HARNESS_CMD）"
        try:
            parts = shlex.split(tpl)
        except ValueError:
            return False, tpl, "自定义命令模板语法无效"
        if not parts:
            return False, None, "自定义命令模板为空"
        exe = _find_binary([parts[0]])
        if exe:
            return True, exe, f"已就绪：{parts[0]}"
        return False, parts[0], f"未找到命令 `{parts[0]}`"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        tpl = self._template()
        prompt_file = req.folder_path / ".ag_phone_prompt.txt"
        prompt_file.write_text(req.prompt, encoding="utf-8")
        tokens = shlex.split(tpl)
        mapping = {
            "prompt": req.prompt,
            "prompt_file": str(prompt_file),
            "workdir": str(req.folder_path),
            "model": req.model,
            "thinking_effort": req.thinking_effort,
            "security_level": req.security_level,
            "summary_file": str(req.folder_path / "RESULT_SUMMARY.txt"),
        }
        cmd: List[str] = []
        used_prompt = False
        for i, tok in enumerate(tokens):
            if i == 0:
                cmd.append(binary)
                continue
            replaced = tok
            for k, v in mapping.items():
                if f"{{{k}}}" in replaced:
                    if k in {"prompt", "prompt_file"}:
                        used_prompt = True
                    replaced = replaced.replace(f"{{{k}}}", v)
            cmd.append(replaced)
        if not used_prompt:
            cmd.append(req.prompt)
        return cmd, {}, None


class KiroHarnessAdapter(_SubprocessCLIHarness):
    """AWS Kiro CLI headless runner (`kiro-cli chat --no-interactive`)."""

    harness_id = "kiro"
    name = "Kiro CLI"
    short_name = "Kiro"
    default_model = "default"
    install_hint = "安装 Kiro CLI（`brew install kiro-cli` 或 kiro.dev）并完成登录"
    models = [
        HarnessModelOption("default", "跟随 Kiro 默认"),
        HarnessModelOption("claude-sonnet-4", "Claude Sonnet 4"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["kiro-cli", "kiro"], env_var="KIRO_BIN")
        if binary:
            return True, binary, "已检测到 Kiro CLI"
        return False, None, "未找到 `kiro-cli` / `kiro`"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        cmd = [binary, "chat", "--no-interactive"]
        if req.security_level in {"always-proceed", "proceed-in-sandbox"}:
            cmd.append("--trust-all-tools")
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["--model", req.model])
        cmd.append(req.prompt)
        return cmd, {}, None


class GrokHarnessAdapter(_SubprocessCLIHarness):
    """xAI Grok Build / Grok CLI headless runner."""

    harness_id = "grok"
    name = "Grok Build"
    short_name = "Grok"
    default_model = "default"
    install_hint = "安装 Grok Build / CLI（`npm i -g @vibe-kit/grok-cli` 或 `grok`）并配置 XAI_API_KEY"
    models = [
        HarnessModelOption("default", "跟随 Grok 默认"),
        HarnessModelOption("grok-4", "Grok 4"),
        HarnessModelOption("grok-code-fast-1", "Grok Code Fast"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["grok-build", "grok"], env_var="GROK_BIN")
        if binary:
            return True, binary, "已检测到 Grok CLI"
        return False, None, "未找到 `grok` / `grok-build`"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        cmd = [binary, "-p", req.prompt]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["--model", req.model])
        return cmd, {}, None


class PiHarnessAdapter(_SubprocessCLIHarness):
    """Pi coding agent CLI headless runner (`pi -p`)."""

    harness_id = "pi"
    name = "Pi Agent"
    short_name = "Pi"
    default_model = "default"
    install_hint = "安装 Pi Agent CLI（`npm i -g @mariozechner/pi-coding-agent`）并运行 `pi` 执行 `/login`"
    models = [
        HarnessModelOption("default", "跟随 Pi 默认"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    @staticmethod
    def _find_pi_candidates() -> List[str]:
        cands = ["pi"]
        pi_node_root = Path.home() / ".local" / "share" / "pi-node"
        if pi_node_root.is_dir():
            try:
                for p in sorted(pi_node_root.glob("*/bin/pi"), reverse=True):
                    cands.append(str(p))
            except OSError:
                pass
        return cands

    @staticmethod
    def _has_pi_auth() -> bool:
        for env_k in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY"):
            if (os.getenv(env_k) or "").strip():
                return True
        auth_file = Path.home() / ".pi" / "agent" / "auth.json"
        if auth_file.exists():
            try:
                data = json.loads(auth_file.read_text(encoding="utf-8", errors="replace"))
                if isinstance(data, dict) and len(data) > 0:
                    return True
            except Exception:
                pass
        return False

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(self._find_pi_candidates(), env_var="PI_BIN")
        if binary:
            if not self._has_pi_auth() and not os.getenv("PYTEST_CURRENT_TEST"):
                return True, binary, "已检测到 Pi CLI（未登录：请先在终端运行 pi 执行 /login）"
            return True, binary, "已检测到 Pi CLI"
        return False, None, "未找到 `pi` CLI"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        cmd = [binary, "-p", req.prompt]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["--model", req.model])
        return cmd, {}, None

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        res = await super().execute(req)
        combined = f"{res.summary or ''}\n{res.error or ''}".lower()
        if "no api key found" in combined or "use /login" in combined:
            return HarnessRunResult(
                ok=False,
                run_state="DISPATCH_FAILED",
                error="Pi Agent 尚未登录模型账号：请在终端运行一次 `pi` 并执行 `/login` 完成授权。",
                response_file=res.response_file,
            )
        return res


class FactoryDroidHarnessAdapter(_SubprocessCLIHarness):
    """Factory Droid CLI non-interactive runner (`droid exec`)."""

    harness_id = "droid"
    name = "Factory Droid"
    short_name = "Droid"
    default_model = "default"
    install_hint = "安装 Factory Droid CLI（`~/.local/bin/droid`）并完成登录"
    models = [
        HarnessModelOption("default", "跟随 Droid 默认（gpt-5.6-sol）"),
        HarnessModelOption("gpt-5.6-sol", "GPT-5.6 Sol"),
        HarnessModelOption("claude-opus-4-6", "Claude Opus 4.6"),
        HarnessModelOption("claude-sonnet-4-6", "Claude Sonnet 4.6"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(
            ["droid", str(Path.home() / ".local/bin/droid"), str(Path.home() / ".factory/bin/droid")],
            env_var="DROID_BIN",
        )
        if binary:
            return True, binary, "已检测到 Factory Droid CLI（可同步至 Factory 桌面端记录）"
        return False, None, "未找到 `droid` CLI"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        auto_map = {
            "strict": "",
            "request-review": "low",
            "proceed-in-sandbox": "medium",
            "always-proceed": "high",
        }
        auto_lvl = auto_map.get(req.security_level, "medium")
        cmd = [binary, "exec", "-o", "text"]
        if auto_lvl:
            cmd.extend(["--auto", auto_lvl])
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["-m", req.model])
        if req.thinking_effort in {"low", "medium", "high"}:
            cmd.extend(["-r", req.thinking_effort])
        cmd.append(req.prompt)
        return cmd, {}, None


class CursorAgentHarnessAdapter(_SubprocessCLIHarness):
    """Cursor Agent CLI headless runner (`cursor-agent -p`)."""

    harness_id = "cursor-agent"
    name = "Cursor Agent"
    short_name = "Cursor"
    default_model = "default"
    install_hint = "安装 Cursor Agent CLI 并在终端运行 `cursor-agent login`（或设置 CURSOR_API_KEY）"
    models = [
        HarnessModelOption("default", "跟随 Cursor 默认"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(
            ["cursor-agent", str(Path.home() / ".local/bin/cursor-agent")],
            env_var="CURSOR_AGENT_BIN",
        )
        if binary:
            return True, binary, "已检测到 Cursor Agent CLI"
        return False, None, "未找到 `cursor-agent` CLI"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        cmd = [binary, "-p", "--output-format", "text"]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["--model", req.model])
        cmd.append(req.prompt)
        return cmd, {}, None

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        res = await super().execute(req)
        combined = f"{res.summary or ''}\n{res.error or ''}".lower()
        if "authentication required" in combined or "agent login" in combined:
            return HarnessRunResult(
                ok=False,
                run_state="DISPATCH_FAILED",
                error="Cursor Agent 尚未登录：请在终端运行一次 `cursor-agent login`（或设置 CURSOR_API_KEY）。",
                response_file=res.response_file,
            )
        return res


class MuseCodeHarnessAdapter(_SubprocessCLIHarness):
    """Muse Code CLI headless runner."""

    harness_id = "muse"
    name = "Muse Code"
    short_name = "Muse"
    default_model = "default"
    install_hint = "安装 Muse Code CLI（`muse` / `muse-code`）"
    models = [
        HarnessModelOption("default", "跟随 Muse 默认"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["muse-code", "muse"], env_var="MUSE_BIN")
        if binary:
            return True, binary, "已检测到 Muse Code CLI"
        return False, None, "未找到 `muse-code` / `muse`"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        cmd = [binary, "-p", req.prompt]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["--model", req.model])
        return cmd, {}, None


class FxHarnessAdapter(_SubprocessCLIHarness):
    """fx coding agent CLI headless runner."""

    harness_id = "fx"
    name = "fx Agent"
    short_name = "fx"
    default_model = "default"
    install_hint = "安装 fx Agent CLI 并设置 FX_BIN（避免与 JSON viewer 冲突）"
    models = [
        HarnessModelOption("default", "跟随 fx 默认"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["fx-agent"], env_var="FX_BIN")
        if binary:
            return True, binary, "已检测到 fx Agent"
        return False, None, "未找到 `fx-agent`（可设 FX_BIN 指定）"

    def _build_command(self, binary: str, req: HarnessRunRequest) -> Tuple[List[str], Dict[str, str], Optional[Path]]:
        cmd = [binary, "-p", req.prompt]
        if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
            cmd.extend(["--model", req.model])
        return cmd, {}, None


class ACPHarnessAdapter(AgentHarness):
    """Universal ACP (Agent Client Protocol, JSON-RPC 2.0 over stdio) adapter.

    Drives ANY ACP-compliant coding agent (`AG_PHONE_ACP_CMD`, or auto-detected `opencode acp`,
    `claude-code-acp`, `codex-acp`, `kiro-cli acp`, `goose acp`, etc.):
      `initialize` -> `session/new` -> `session/prompt` (streaming `session/update` text chunks
      + bridging `session/request_permission` to RemoteApprovalManager when `request-review`!).
    """

    harness_id = "acp"
    name = "ACP 通用协议 Agent"
    short_name = "ACP"
    default_model = "default"
    timeout_seconds = 600.0
    install_hint = "设置环境变量 AG_PHONE_ACP_CMD（如 `opencode acp` / `claude-code-acp` / `kiro-cli acp`）"
    models = [
        HarnessModelOption("default", "跟随 ACP Agent 默认"),
        HarnessModelOption("custom", "自定义模型 ID…"),
    ]

    def __init__(self, approval_mgr: Optional[Any] = None) -> None:
        self._approval_mgr = approval_mgr

    def _resolve_acp_cmd(self) -> Tuple[Optional[List[str]], str]:
        env_cmd = (os.getenv("AG_PHONE_ACP_CMD") or "").strip()
        if env_cmd:
            try:
                toks = shlex.split(env_cmd)
            except ValueError:
                return None, "AG_PHONE_ACP_CMD 格式无效"
            if not toks:
                return None, "AG_PHONE_ACP_CMD 为空"
            b = _find_binary([toks[0]])
            if not b:
                return None, f"未找到 ACP 可执行文件 `{toks[0]}`"
            return [b, *toks[1:]], f"已配置 ACP：{env_cmd}"

        for cand in (
            (["claude-code-acp"], "claude-code-acp"),
            (["codex-acp"], "codex-acp"),
            (["opencode", "acp"], "opencode acp"),
            (["kiro-cli", "acp"], "kiro-cli acp"),
            (["goose", "acp"], "goose acp"),
        ):
            b = _find_binary([cand[0][0]])
            if b:
                return [b, *cand[0][1:]], f"已自动探测 ACP 引擎：{cand[1]}"
        return None, "未配置 AG_PHONE_ACP_CMD 且未检测到常见 ACP Agent"

    def detect(self) -> Tuple[bool, Optional[str], str]:
        cmd, note = self._resolve_acp_cmd()
        if cmd:
            return True, " ".join(cmd), note
        return False, None, note

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        cmd, note = self._resolve_acp_cmd()
        if not cmd:
            return HarnessRunResult(ok=False, run_state="DISPATCH_FAILED", error=note)

        req.folder_path.mkdir(parents=True, exist_ok=True)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(req.folder_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_extended_env(),
            )
        except Exception as exc:
            return HarnessRunResult(ok=False, run_state="DISPATCH_FAILED", error=f"启动 ACP 进程失败：{exc}")

        assert proc.stdin is not None and proc.stdout is not None
        next_id = 1
        collected_chunks: List[str] = []

        async def _send(obj: Dict[str, Any]) -> None:
            line = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
            proc.stdin.write(line)
            await proc.stdin.drain()

        async def _rpc(method: str, params: Dict[str, Any], timeout: float = 300.0) -> Dict[str, Any]:
            nonlocal next_id
            req_id = next_id
            next_id += 1
            await _send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                rem = deadline - asyncio.get_running_loop().time()
                if rem <= 0:
                    raise asyncio.TimeoutError(f"ACP {method} timeout")
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=rem)
                if not raw:
                    raise RuntimeError(f"ACP EOF waiting for {method}")
                try:
                    msg = json.loads(raw.decode("utf-8", errors="replace"))
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                # Response to our RPC
                if msg.get("id") == req_id and ("result" in msg or "error" in msg):
                    if "error" in msg:
                        raise RuntimeError(f"ACP {method} error: {msg['error']}")
                    res = msg.get("result")
                    return res if isinstance(res, dict) else {}
                # Streaming session/update notification
                if msg.get("method") == "session/update":
                    p = msg.get("params") or {}
                    upd = p.get("update") if isinstance(p, dict) else {}
                    if isinstance(upd, dict):
                        content = upd.get("content")
                        if isinstance(content, dict) and content.get("type") == "text" and content.get("text"):
                            collected_chunks.append(str(content["text"]))
                        elif isinstance(upd.get("text"), str):
                            collected_chunks.append(upd["text"])
                # Incoming permission request from ACP agent -> route to phone approval or policy!
                elif msg.get("method") == "session/request_permission" and msg.get("id") is not None:
                    p = msg.get("params") or {}
                    opts = p.get("options") if isinstance(p, dict) else []
                    allow_opt = next(
                        (o.get("optionId") for o in (opts or []) if isinstance(o, dict) and "allow" in str(o.get("kind") or o.get("optionId") or "").lower()),
                        (opts[0].get("optionId") if opts and isinstance(opts[0], dict) else "allow_once"),
                    )
                    deny_opt = next(
                        (o.get("optionId") for o in (opts or []) if isinstance(o, dict) and "reject" in str(o.get("kind") or o.get("optionId") or "").lower()),
                        "reject_once",
                    )
                    approved = req.security_level in {"always-proceed", "proceed-in-sandbox"}
                    if req.security_level == "request-review" and self._approval_mgr is not None:
                        tc = p.get("toolCall") if isinstance(p, dict) else {}
                        title = str((tc or {}).get("title") or "ACP 工具执行审批")
                        detail = json.dumps(tc or p, ensure_ascii=False)[:800]
                        ap = self._approval_mgr.create_request(
                            title=title,
                            command=title,
                            detail=detail,
                            risk_level="medium",
                            agent="acp",
                        )
                        dec = await self._approval_mgr.wait_for_decision(ap["id"], timeout_seconds=180.0)
                        approved = dec.get("status") == "approved"
                    chosen = allow_opt if approved else deny_opt
                    await _send(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {"outcome": {"outcome": "selected", "optionId": chosen}},
                        }
                    )

        try:
            await _rpc(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True}},
                    "clientInfo": {"name": "agent-phone-bridge", "version": "0.2.0"},
                },
                timeout=20.0,
            )
            sess_params: Dict[str, Any] = {"cwd": str(req.folder_path), "mcpServers": []}
            sess_res = await _rpc("session/new", sess_params, timeout=20.0)
            sid = str(sess_res.get("sessionId") or "")
            if not sid:
                raise RuntimeError("ACP session/new did not return sessionId")
            prompt_params: Dict[str, Any] = {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": req.prompt}],
            }
            if req.model and req.model not in {"default", "pro", "flash", "flash_lite"}:
                prompt_params["model"] = req.model
            prompt_res = await _rpc("session/prompt", prompt_params, timeout=self.timeout_seconds)
            final_text = "".join(collected_chunks).strip()
            if not final_text and isinstance(prompt_res.get("output"), str):
                final_text = prompt_res["output"].strip()
            summary, resp_file = _persist_harness_output(
                req.folder_path, req.inbound_dir, req.is_existing_project, self.name, final_text
            )
            return HarnessRunResult(
                ok=True,
                run_state="RUN_STATE_IDLE",
                conversation_id=f"acp:{sid[:16]}",
                summary=summary,
                response_file=str(resp_file),
            )
        except Exception as exc:
            return HarnessRunResult(ok=False, run_state="DISPATCH_FAILED", error=f"ACP 执行失败：{exc}")
        finally:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


HARNESS_ALIASES: Dict[str, str] = {
    "agy": "antigravity",
    "antigravity": "antigravity",
    "dsh": "deepseek-harness",
    "deepseek": "deepseek-harness",
    "deepseek-harness": "deepseek-harness",
    "deepseek_harness": "deepseek-harness",
    "harness": "deepseek-harness",
    "codex": "codex",
    "openai-codex": "codex",
    "workbuddy": "workbuddy",
    "workbuddy-ai": "workbuddy",
    "workbuddy_ai": "workbuddy",
    "codebuddy": "workbuddy",
    "cbc": "workbuddy",
    "claude": "claude-code",
    "claude-code": "claude-code",
    "claude_code": "claude-code",
    "gemini": "gemini-cli",
    "gemini-cli": "gemini-cli",
    "gemini_cli": "gemini-cli",
    "opencode": "opencode",
    "kiro": "kiro",
    "kiro-cli": "kiro",
    "grok": "grok",
    "grok-build": "grok",
    "grok-cli": "grok",
    "pi": "pi",
    "droid": "droid",
    "factory": "droid",
    "factory-droid": "droid",
    "factory_droid": "droid",
    "cursor": "cursor-agent",
    "cursor-agent": "cursor-agent",
    "cursor_agent": "cursor-agent",
    "muse": "muse",
    "muse-code": "muse",
    "fx": "fx",
    "acp": "acp",
    "deepseek-api": "deepseek-api",
    "deepseek_api": "deepseek-api",
    "custom": "custom",
}


def normalize_harness_id(raw: Optional[str]) -> str:
    key = (raw or "").strip().lower()
    return HARNESS_ALIASES.get(key, key)


class HarnessRegistry:
    """Registry managing all supported AgentHarness adapters (15+ native CLIs + universal ACP)."""

    def __init__(
        self,
        ag_client: AntigravityClient,
        get_custom_cmd: Optional[Any] = None,
        approval_mgr: Optional[Any] = None,
        workbuddy_desktop_dispatch: Optional[Any] = None,
    ) -> None:
        self._adapters: Dict[str, AgentHarness] = {}
        for adapter in (
            AntigravityHarness(ag_client),
            DeepSeekHarnessAdapter(),
            WorkBuddyHarnessAdapter(desktop_dispatch=workbuddy_desktop_dispatch),
            CodexHarnessAdapter(),
            ClaudeCodeHarnessAdapter(),
            GeminiCLIHarnessAdapter(),
            OpenCodeHarnessAdapter(),
            KiroHarnessAdapter(),
            GrokHarnessAdapter(),
            PiHarnessAdapter(),
            FactoryDroidHarnessAdapter(),
            CursorAgentHarnessAdapter(),
            MuseCodeHarnessAdapter(),
            FxHarnessAdapter(),
            ACPHarnessAdapter(approval_mgr=approval_mgr),
            DeepSeekAPIHarnessAdapter(),
            CustomCLIHarnessAdapter(get_template=get_custom_cmd),
        ):
            self._adapters[adapter.harness_id] = adapter

    def register(self, adapter: AgentHarness) -> None:
        self._adapters[adapter.harness_id] = adapter

    def get(self, harness_id: str) -> Optional[AgentHarness]:
        norm = normalize_harness_id(harness_id)
        return self._adapters.get(norm)

    def ids(self) -> List[str]:
        return list(self._adapters.keys())

    def list_statuses(self) -> List[Dict[str, Any]]:
        return [adapter.status_dict() for adapter in self._adapters.values()]

    def resolve_default(self, preferred: str = "") -> str:
        norm = normalize_harness_id(preferred)
        if norm and norm in self._adapters:
            return norm
        # Prefer Antigravity when connected, otherwise pick first available CLI/API harness
        ag = self._adapters.get("antigravity")
        if ag and ag.detect()[0]:
            return "antigravity"
        for hid, adapter in self._adapters.items():
            if adapter.detect()[0]:
                return hid
        return "antigravity"
