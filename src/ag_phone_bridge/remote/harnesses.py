from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import tempfile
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

        if proc.returncode != 0 and not final_output:
            err_msg = self._clean_stderr(stderr_txt)[:300] or f"退出码 {proc.returncode}"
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
            raw_output=final_output or f"（{self.name} 已执行完毕，退出码 {proc.returncode}）",
        )
        return HarnessRunResult(
            ok=proc.returncode == 0,
            run_state="RUN_STATE_IDLE" if proc.returncode == 0 else "DISPATCH_FAILED",
            summary=summary,
            error="" if proc.returncode == 0 else self._clean_stderr(stderr_txt)[:240],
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
    """Tencent WorkBuddy AI / CodeBuddy CLI runner (`codebuddy -p`)."""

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

    _APP_CLIS = [
        "/Applications/WorkBuddy AI.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy",
        "/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy",
    ]

    def detect(self) -> Tuple[bool, Optional[str], str]:
        binary = _find_binary(["codebuddy", "cbc", *self._APP_CLIS], env_var="WORKBUDDY_CLI_BIN")
        if binary:
            is_app_bundled = ".app/Contents/Resources" in binary
            note = "已检测到 WorkBuddy AI 内置 CLI" if is_app_bundled else "已检测到 CodeBuddy CLI"
            return True, binary, note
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

    async def execute(self, req: HarnessRunRequest) -> HarnessRunResult:
        res = await super().execute(req)
        if res.ok and "authentication required" in (res.summary or "").lower():
            return HarnessRunResult(
                ok=False,
                run_state="DISPATCH_FAILED",
                error="WorkBuddy CLI 尚未登录：请在终端运行一次 codebuddy 并执行 /login 完成账号授权（或设置 CODEBUDDY_API_KEY）。",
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
    "deepseek-api": "deepseek-api",
    "deepseek_api": "deepseek-api",
    "custom": "custom",
}


def normalize_harness_id(raw: Optional[str]) -> str:
    key = (raw or "").strip().lower()
    return HARNESS_ALIASES.get(key, key)


class HarnessRegistry:
    """Registry managing all supported AgentHarness adapters."""

    def __init__(
        self,
        ag_client: AntigravityClient,
        get_custom_cmd: Optional[Any] = None,
    ) -> None:
        self._adapters: Dict[str, AgentHarness] = {}
        for adapter in (
            AntigravityHarness(ag_client),
            DeepSeekHarnessAdapter(),
            WorkBuddyHarnessAdapter(),
            CodexHarnessAdapter(),
            ClaudeCodeHarnessAdapter(),
            GeminiCLIHarnessAdapter(),
            OpenCodeHarnessAdapter(),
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
