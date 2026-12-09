from __future__ import annotations

import re
import secrets
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class GitWorkflowError(RuntimeError):
    """Raised when a Git worktree / diff / commit / push / PR action fails safely."""


def _run_git(cwd: Path, args: List[str], *, timeout: float = 30.0) -> Tuple[int, str, str]:
    git_bin = shutil.which("git") or "/usr/bin/git"
    proc = subprocess.run(
        [git_bin, *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _sanitize_slug(raw: str, max_len: int = 28) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw or "").strip()).strip("-._").lower()
    if not cleaned:
        cleaned = f"task-{datetime.now().strftime('%m%d-%H%M')}-{secrets.token_hex(2)}"
    return cleaned[:max_len]


class GitWorktreeManager:
    """Built-in Git Worktree isolation, Diff inspection, Commit, Push & GitHub PR manager.

    Prevents parallel Agent threads from colliding on the same working tree by isolating each
    thread inside `<repo>/.ag_worktrees/<slug>` on a dedicated branch (`ag/<slug>`), and lets
    mobile/MCP users inspect live unified diffs, commit, push, and open PRs in one tap.
    """

    @staticmethod
    def resolve_repo_root(path: Path) -> Path:
        target = path.expanduser().resolve()
        if not target.is_dir():
            raise GitWorkflowError(f"目录不存在：{target}")
        rc, out, err = _run_git(target, ["rev-parse", "--show-toplevel"])
        if rc != 0 or not out.strip():
            raise GitWorkflowError(f"该目录不是 Git 仓库：{target} ({err.strip()})")
        return Path(out.strip()).resolve()

    @staticmethod
    def is_git_repo(path: Path) -> bool:
        try:
            GitWorktreeManager.resolve_repo_root(path)
            return True
        except Exception:
            return False

    def create_worktree(
        self,
        repo_path: Path,
        *,
        branch_name: str = "",
        base_ref: str = "HEAD",
        label: str = "",
    ) -> Dict[str, Any]:
        """Create an isolated `git worktree` under `<repo>/.ag_worktrees/<slug>` on a fresh branch."""
        repo_root = self.resolve_repo_root(repo_path)
        slug = _sanitize_slug(branch_name or label)
        branch = branch_name.strip() if (branch_name and "/" in branch_name) else f"ag/{slug}"
        if not re.fullmatch(r"[A-Za-z0-9._/-]{2,80}", branch):
            raise GitWorkflowError(f"非法的分支名：{branch}")

        wt_parent = repo_root / ".ag_worktrees"
        wt_parent.mkdir(parents=True, exist_ok=True)
        # Ensure `.ag_worktrees/` is excluded locally via `.git/info/exclude` without dirtying tracked `.gitignore`
        self._ensure_git_exclude(repo_root, ".ag_worktrees/")

        wt_dir = (wt_parent / slug).resolve()
        if wt_dir.exists():
            wt_dir = (wt_parent / f"{slug}-{secrets.token_hex(2)}").resolve()
            branch = f"{branch}-{secrets.token_hex(2)}"

        rc, _out, err = _run_git(repo_root, ["worktree", "add", "-b", branch, str(wt_dir), base_ref or "HEAD"])
        if rc != 0:
            raise GitWorkflowError(f"创建 Git Worktree 失败：{err.strip() or 'unknown git error'}")

        return {
            "ok": True,
            "repo_root": str(repo_root),
            "worktree_path": str(wt_dir),
            "branch": branch,
            "base_ref": base_ref or "HEAD",
        }

    @staticmethod
    def _ensure_git_exclude(repo_root: Path, pattern: str) -> None:
        try:
            rc, out, _ = _run_git(repo_root, ["rev-parse", "--git-common-dir"])
            if rc != 0 or not out.strip():
                return
            gdir = Path(out.strip())
            if not gdir.is_absolute():
                gdir = (repo_root / gdir).resolve()
            excl = gdir / "info" / "exclude"
            excl.parent.mkdir(parents=True, exist_ok=True)
            existing = excl.read_text(encoding="utf-8") if excl.exists() else ""
            if pattern not in existing.splitlines():
                sep = "" if (not existing or existing.endswith("\n")) else "\n"
                excl.write_text(existing + sep + pattern + "\n", encoding="utf-8")
        except Exception:
            pass

    def list_worktrees(self, repo_path: Path) -> List[Dict[str, Any]]:
        repo_root = self.resolve_repo_root(repo_path)
        rc, out, err = _run_git(repo_root, ["worktree", "list", "--porcelain"])
        if rc != 0:
            raise GitWorkflowError(f"读取 Git Worktree 列表失败：{err.strip()}")
        items: List[Dict[str, Any]] = []
        cur: Dict[str, Any] = {}
        for ln in out.splitlines():
            if not ln.strip():
                if cur.get("path"):
                    items.append(cur)
                cur = {}
                continue
            if ln.startswith("worktree "):
                cur["path"] = ln[len("worktree ") :].strip()
                cur["is_isolated"] = ".ag_worktrees" in cur["path"]
            elif ln.startswith("HEAD "):
                cur["head"] = ln[len("HEAD ") :].strip()[:12]
            elif ln.startswith("branch "):
                b = ln[len("branch ") :].strip()
                cur["branch"] = b.removeprefix("refs/heads/")
            elif ln == "detached":
                cur["detached"] = True
        if cur.get("path"):
            items.append(cur)
        return items

    def remove_worktree(self, repo_path: Path, worktree_path: Path, *, delete_branch: bool = False, force: bool = True) -> Dict[str, Any]:
        repo_root = self.resolve_repo_root(repo_path)
        target = worktree_path.expanduser().resolve()
        wt_base = (repo_root / ".ag_worktrees").resolve()
        if not str(target).startswith(str(wt_base) + "/"):
            raise GitWorkflowError("仅允许删除由万物协同创建的 `.ag_worktrees/` 隔离工作树。")
        branch_name = ""
        for wt in self.list_worktrees(repo_root):
            if Path(wt["path"]).resolve() == target:
                branch_name = str(wt.get("branch") or "")
                break
        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.append(str(target))
        rc, _out, err = _run_git(repo_root, args)
        if rc != 0:
            raise GitWorkflowError(f"移除 Worktree 失败：{err.strip()}")
        branch_deleted = False
        if delete_branch and branch_name and branch_name.startswith("ag/"):
            rc_b, _, _ = _run_git(repo_root, ["branch", "-D", branch_name])
            branch_deleted = rc_b == 0
        return {"ok": True, "removed": str(target), "branch_deleted": branch_deleted, "branch": branch_name}

    def inspect_diff(self, workdir: Path, *, max_diff_chars: int = 48000) -> Dict[str, Any]:
        """Inspect live branch, ahead/behind, changed files (+/- lines), and unified diff."""
        repo_root = self.resolve_repo_root(workdir)
        _, branch_out, _ = _run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch = branch_out.strip() or "HEAD"
        _, sha_out, _ = _run_git(repo_root, ["rev-parse", "--short", "HEAD"])
        head_sha = sha_out.strip()

        ahead, behind = 0, 0
        rc_ab, ab_out, _ = _run_git(repo_root, ["rev-list", "--left-right", "--count", "@{upstream}...HEAD"])
        if rc_ab == 0 and len(ab_out.split()) == 2:
            behind, ahead = int(ab_out.split()[0]), int(ab_out.split()[1])

        _, st_out, _ = _run_git(repo_root, ["status", "--porcelain=v1", "-uall"])
        files: List[Dict[str, Any]] = []
        status_map: Dict[str, str] = {}
        for ln in st_out.splitlines():
            if len(ln) < 4:
                continue
            code = ln[:2]
            fpath = ln[3:].strip()
            if " -> " in fpath:
                fpath = fpath.split(" -> ", 1)[1].strip()
            status_map[fpath] = code.strip() or "M"

        # Line stats for tracked staged + unstaged changes
        stats_map: Dict[str, Tuple[int, int]] = {}
        for diff_args in (["diff", "--numstat"], ["diff", "--cached", "--numstat"]):
            _, ns_out, _ = _run_git(repo_root, diff_args)
            for ln in ns_out.splitlines():
                parts = ln.split("\t")
                if len(parts) >= 3:
                    a = int(parts[0]) if parts[0].isdigit() else 0
                    d = int(parts[1]) if parts[1].isdigit() else 0
                    prev_a, prev_d = stats_map.get(parts[2], (0, 0))
                    stats_map[parts[2]] = (prev_a + a, prev_d + d)

        total_add, total_del = 0, 0
        for fpath, code in sorted(status_map.items()):
            add_n, del_n = stats_map.get(fpath, (0, 0))
            if code == "??":
                p = repo_root / fpath
                if p.is_file() and p.stat().st_size < 256_000:
                    try:
                        add_n = len(p.read_text(encoding="utf-8", errors="replace").splitlines())
                    except Exception:
                        pass
            total_add += add_n
            total_del += del_n
            files.append({"path": fpath, "status": code, "added": add_n, "deleted": del_n})

        # Unified diff combining staged + unstaged + previews of untracked text files
        _, diff_unstaged, _ = _run_git(repo_root, ["diff", "--no-color", "--unified=3"])
        _, diff_staged, _ = _run_git(repo_root, ["diff", "--cached", "--no-color", "--unified=3"])
        chunks: List[str] = []
        if diff_staged.strip():
            chunks.append(diff_staged.rstrip())
        if diff_unstaged.strip():
            chunks.append(diff_unstaged.rstrip())
        for f in files:
            if f["status"] == "??":
                p = repo_root / f["path"]
                if p.is_file() and p.stat().st_size < 64_000:
                    try:
                        txt = p.read_text(encoding="utf-8", errors="replace")
                        lines = "\n".join("+" + ln for ln in txt.splitlines()[:120])
                        chunks.append(f"diff --git a/{f['path']} b/{f['path']}\nnew file\n--- /dev/null\n+++ b/{f['path']}\n@@ -0,0 +1,{len(txt.splitlines())} @@\n{lines}")
                    except Exception:
                        pass

        full_diff = "\n\n".join(chunks)
        truncated = len(full_diff) > max_diff_chars
        if truncated:
            full_diff = full_diff[:max_diff_chars] + "\n... [diff truncated]"

        _, rem_out, _ = _run_git(repo_root, ["remote", "get-url", "origin"])
        worktrees = self.list_worktrees(repo_root)
        return {
            "ok": True,
            "repo_root": str(repo_root),
            "branch": branch,
            "head": head_sha,
            "ahead": ahead,
            "behind": behind,
            "remote_origin": rem_out.strip(),
            "clean": len(files) == 0,
            "changed_count": len(files),
            "total_added": total_add,
            "total_deleted": total_del,
            "files": files[:80],
            "diff": full_diff,
            "truncated": truncated,
            "is_worktree": ".ag_worktrees" in str(repo_root),
            "worktrees": worktrees,
        }

    def commit_changes(self, workdir: Path, message: str, *, stage_all: bool = True) -> Dict[str, Any]:
        repo_root = self.resolve_repo_root(workdir)
        msg = (message or "").strip()
        if not msg:
            raise GitWorkflowError("Commit 提交说明不能为空。")
        if stage_all:
            rc_a, _, err_a = _run_git(repo_root, ["add", "-A"])
            if rc_a != 0:
                raise GitWorkflowError(f"git add 失败：{err_a.strip()}")
        rc_c, out_c, err_c = _run_git(repo_root, ["commit", "-m", msg])
        if rc_c != 0:
            raise GitWorkflowError(f"git commit 失败：{(err_c or out_c).strip()}")
        _, sha_out, _ = _run_git(repo_root, ["rev-parse", "--short", "HEAD"])
        _, br_out, _ = _run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        return {
            "ok": True,
            "repo_root": str(repo_root),
            "branch": br_out.strip(),
            "commit_sha": sha_out.strip(),
            "summary": (out_c or "").strip()[:300],
        }

    def push_branch(self, workdir: Path, *, remote: str = "origin", set_upstream: bool = True) -> Dict[str, Any]:
        repo_root = self.resolve_repo_root(workdir)
        _, br_out, _ = _run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch = br_out.strip()
        if not branch or branch == "HEAD":
            raise GitWorkflowError("当前处于游离 HEAD 状态，无法直接推送。")
        args = ["push"]
        if set_upstream:
            args.append("-u")
        args.extend([remote or "origin", branch])
        rc, out, err = _run_git(repo_root, args, timeout=60.0)
        if rc != 0:
            raise GitWorkflowError(f"git push 失败：{(err or out).strip()}")
        return {
            "ok": True,
            "repo_root": str(repo_root),
            "remote": remote or "origin",
            "branch": branch,
            "output": (err or out).strip()[:400],
        }

    def create_pull_request(
        self,
        workdir: Path,
        *,
        title: str,
        body: str = "",
        base: str = "",
        draft: bool = False,
        push_first: bool = True,
    ) -> Dict[str, Any]:
        repo_root = self.resolve_repo_root(workdir)
        clean_title = (title or "").strip()
        if not clean_title:
            raise GitWorkflowError("PR 标题不能为空。")
        gh_bin = shutil.which("gh") or "/opt/homebrew/bin/gh"
        if not Path(gh_bin).exists():
            raise GitWorkflowError("本机未安装 GitHub CLI (`gh`)，请先运行 `brew install gh && gh auth login`。")
        if push_first:
            self.push_branch(repo_root)
        cmd = [gh_bin, "pr", "create", "--title", clean_title, "--body", body or "Created via 万物协同 (Agent Phone Bridge)"]
        if base.strip():
            cmd.extend(["--base", base.strip()])
        if draft:
            cmd.append("--draft")
        proc = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, timeout=60.0)
        if proc.returncode != 0:
            raise GitWorkflowError(f"创建 PR 失败：{(proc.stderr or proc.stdout).strip()}")
        pr_url = (proc.stdout or "").strip().splitlines()[-1].strip() if (proc.stdout or "").strip() else ""
        return {"ok": True, "pr_url": pr_url, "title": clean_title, "repo_root": str(repo_root)}
