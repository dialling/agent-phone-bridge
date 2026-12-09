from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ag_phone_bridge.remote.antigravity_bridge import AntigravityClient, RemoteAntigravityBridge
from ag_phone_bridge.remote.approvals import RemoteApprovalManager
from ag_phone_bridge.remote.git_workflow import GitWorkflowError, GitWorktreeManager
from ag_phone_bridge.remote.harnesses import (
    ACPHarnessAdapter,
    HarnessRegistry,
    HarnessRunRequest,
    normalize_harness_id,
)
from ag_phone_bridge.remote.server import create_remote_app


def _init_temp_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=str(repo_dir), check=True)
    (repo_dir / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo_dir), check=True, capture_output=True)
    return repo_dir


def test_harness_registry_includes_all_15_engines_and_aliases() -> None:
    reg = HarnessRegistry(AntigravityClient())
    ids = set(reg.ids())
    expected = {
        "antigravity",
        "deepseek-harness",
        "workbuddy",
        "codex",
        "claude-code",
        "gemini-cli",
        "opencode",
        "kiro",
        "grok",
        "pi",
        "muse",
        "fx",
        "acp",
        "deepseek-api",
        "custom",
    }
    assert expected.issubset(ids)
    assert normalize_harness_id("kiro-cli") == "kiro"
    assert normalize_harness_id("grok-build") == "grok"
    assert normalize_harness_id("muse-code") == "muse"
    assert normalize_harness_id("acp") == "acp"


def test_git_worktree_diff_commit_and_isolation(tmp_path: Path) -> None:
    repo = _init_temp_git_repo(tmp_path / "repo")
    mgr = GitWorktreeManager()
    assert mgr.is_git_repo(repo) is True

    # Create isolated worktree
    wt = mgr.create_worktree(repo, label="fix login")
    assert wt["ok"] is True
    wt_path = Path(wt["worktree_path"])
    assert wt_path.is_dir()
    assert wt["branch"].startswith("ag/")

    # Main repo stays completely clean (`.ag_worktrees/` is in `.git/info/exclude`)
    main_diff = mgr.inspect_diff(repo)
    assert main_diff["clean"] is True
    assert len(main_diff["worktrees"]) == 2

    # Edit file inside isolated worktree + add a new file
    (wt_path / "app.py").write_text("def greet():\n    return 'hello worktree'\n", encoding="utf-8")
    (wt_path / "notes.txt").write_text("line1\nline2\n", encoding="utf-8")

    # Main repo STILL unaffected
    assert "hello worktree" not in (repo / "app.py").read_text(encoding="utf-8")

    # Diff inspection accurately detects both modified and untracked files
    diff = mgr.inspect_diff(wt_path)
    assert diff["clean"] is False
    assert diff["is_worktree"] is True
    assert diff["changed_count"] == 2
    assert diff["total_added"] >= 3
    assert diff["total_deleted"] >= 1
    assert "hello worktree" in diff["diff"]
    assert "notes.txt" in diff["diff"]

    # Commit inside worktree
    c_res = mgr.commit_changes(wt_path, "feat: update greet in worktree")
    assert c_res["ok"] is True
    assert c_res["branch"] == wt["branch"]
    assert mgr.inspect_diff(wt_path)["clean"] is True

    # Security guard: refuse removing paths outside `.ag_worktrees/`
    with pytest.raises(GitWorkflowError):
        mgr.remove_worktree(repo, repo)

    # Remove isolated worktree + delete its ag/* branch
    rm = mgr.remove_worktree(repo, wt_path, delete_branch=True)
    assert rm["ok"] is True
    assert rm["branch_deleted"] is True
    assert not wt_path.exists()


@pytest.mark.asyncio
async def test_acp_adapter_jsonrpc_and_remote_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mock_acp = tmp_path / "mock_acp_server.py"
    mock_acp.write_text(
        """
import json, sys

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1, "agentInfo": {"name": "mock-acp"}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "sess_mock_12345"}})
    elif method == "session/prompt":
        # Ask client for permission via ACP session/request_permission
        send({
            "jsonrpc": "2.0",
            "id": 99,
            "method": "session/request_permission",
            "params": {
                "toolCall": {"title": "Run pytest", "rawInput": {"command": "pytest -q"}},
                "options": [
                    {"optionId": "allow_once", "kind": "allow_once"},
                    {"optionId": "reject_once", "kind": "reject_once"},
                ],
            },
        })
        resp_line = sys.stdin.readline()
        perm_resp = json.loads(resp_line)
        outcome = (perm_resp.get("result") or {}).get("outcome") or {}
        decision = outcome.get("optionId") or outcome.get("outcome")
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": f"ACP_OK decision={decision}"},
                }
            },
        })
        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}})
        break
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("AG_PHONE_ACP_CMD", f"{sys.executable} {mock_acp}")
    approval_mgr = RemoteApprovalManager(tmp_path / ".harness")
    adapter = ACPHarnessAdapter(approval_mgr=approval_mgr)

    ok_det, _, _ = adapter.detect()
    assert ok_det is True

    workdir = tmp_path / "work"
    workdir.mkdir()

    # Background task that approves the incoming ACP permission request as soon as it appears
    async def _auto_approve() -> None:
        for _ in range(100):
            reqs = approval_mgr.list_requests(status="pending")
            if reqs:
                approval_mgr.decide(reqs[0]["id"], "approve", note="手机端测试批准")
                return
            await asyncio.sleep(0.03)

    approver = asyncio.create_task(_auto_approve())
    res = await adapter.execute(
        HarnessRunRequest(
            prompt="hello acp",
            short_title="acp test",
            folder_path=workdir,
            folder_rel_path="work",
            inbound_dir=workdir / "inbound",
            is_existing_project=False,
            model="default",
            thinking_effort="medium",
            security_level="request-review",
            source="test",
        )
    )
    await approver

    assert res.ok is True
    assert res.conversation_id.startswith("acp:sess_mock")
    assert "ACP_OK decision=allow_once" in res.summary
    assert Path(res.response_file).exists()


def test_http_approvals_git_endpoints_and_worktree_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _init_temp_git_repo(tmp_path / "my_project")
    ws = tmp_path / "ws"
    ws.mkdir()
    sb = tmp_path / "sandbox"
    sb.mkdir()

    # Register `repo` in workspace config so it's allowlisted
    (ws / ".harness").mkdir(parents=True, exist_ok=True)
    (ws / ".harness" / "remote_bridge.json").write_text(
        json.dumps(
            {
                "pairing_token": "tok_t3_test",
                "projects": [{"name": "my_project", "path": str(repo), "project_id": "", "pinned": True}],
                "custom_harness_cmd": f"{sys.executable} -c \"import pathlib; pathlib.Path('created_by_agent.txt').write_text('hi\\n'); print('done')\"",
            }
        ),
        encoding="utf-8",
    )

    bridge = RemoteAntigravityBridge(
        workspace_root=ws,
        ag_client=AntigravityClient(ls_address="", csrf_token=""),
        pairing_token="tok_t3_test",
        sandbox_root=sb,
    )
    app = create_remote_app(bridge=bridge, workspace_root=ws)
    client = TestClient(app)
    hdrs = {"X-VH-Token": "tok_t3_test"}

    # 1. Health reports all 15 harnesses + pending_approvals_count
    h = client.get("/api/remote/health", headers=hdrs).json()
    assert h["ok"] is True
    assert len(h["harnesses"]) >= 15
    assert h["pending_approvals_count"] == 0

    # 2. Approvals create -> list -> decide
    cr = client.post(
        "/api/remote/approvals",
        headers=hdrs,
        json={"title": "部署测试", "command": "rm -rf build && make deploy", "risk_level": "high", "agent": "codex"},
    ).json()
    assert cr["ok"] is True
    apr_id = cr["approval"]["id"]

    ls = client.get("/api/remote/approvals?status=pending", headers=hdrs).json()
    assert ls["pending_count"] == 1
    assert ls["approvals"][0]["id"] == apr_id

    dec = client.post(f"/api/remote/approvals/{apr_id}/decide", headers=hdrs, json={"decision": "approve", "note": "ok"}).json()
    assert dec["ok"] is True
    assert dec["approval"]["status"] == "approved"

    # 3. Dispatch with `use_worktree=True` into allowlisted Git project
    disp = client.post(
        "/api/remote/dispatch",
        headers=hdrs,
        json={
            "text": "add file",
            "harness": "custom",
            "target_folder": f"project:{repo}",
            "use_worktree": True,
            "worktree_branch": "ag/test-wt",
            "background": False,
        },
    ).json()
    assert disp["ok"] is True
    job = disp["job"]
    assert job["worktree_branch"] == "ag/test-wt"
    assert ".ag_worktrees" in job["task_folder"]
    # Main repo was NOT modified
    assert not (repo / "created_by_agent.txt").exists()

    # 4. Inspect conversation Git diff via `/api/remote/conversations/{conv_id}/git`
    conv_id = f"job:{job['job_id']}"
    gdiff = client.get(f"/api/remote/conversations/{conv_id}/git", headers=hdrs).json()
    assert gdiff["ok"] is True
    assert gdiff["branch"] == "ag/test-wt"
    assert gdiff["is_worktree"] is True
    assert any(f["path"] == "created_by_agent.txt" for f in gdiff["files"])

    # 5. Commit changes via `/api/remote/git/commit`
    gcm = client.post(
        "/api/remote/git/commit",
        headers=hdrs,
        json={"conv_id": conv_id, "message": "feat: add created_by_agent.txt"},
    ).json()
    assert gcm["ok"] is True
    assert gcm["branch"] == "ag/test-wt"

    # 6. Security check: non-allowlisted system path rejected
    bad = client.get("/api/remote/git/diff?workdir=/etc", headers=hdrs)
    assert bad.status_code == 400

    # 7. Mobile HTML contains all new T3-parity UI elements
    html = client.get("/mobile").text
    for marker in ("use-worktree", "wx-model-sel", "wx-git-fold", "approval-dock", "wx-approval-dock", "acp", "kiro", "grok"):
        assert marker in html
