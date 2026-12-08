from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ag_phone_bridge.remote.antigravity_bridge import AntigravityClient, RemoteAntigravityBridge
from ag_phone_bridge.remote.collaboration import (
    INLINE_VERBATIM_CHAR_LIMIT,
    extract_verbatim_antigravity_turns,
)
from ag_phone_bridge.remote.server import create_remote_app


def _make_fake_cli(path: Path, body: str) -> Path:
    path.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _write_fake_transcript(brain_root: Path, conv_id: str, rows: list[dict], *, full: bool = True) -> Path:
    logs_dir = brain_root / conv_id / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    fname = "transcript_full.jsonl" if full else "transcript.jsonl"
    p = logs_dir / fname
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return p


def test_extract_verbatim_antigravity_turns_zero_loss(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    conv_id = "conv-verbatim-001"
    long_user = "第一行需求：" + ("精确字符A1β中！" * 1000) + "——尾标END_USER"
    long_asst = "详细实现方案：" + ("代码示例X9λ验。" * 1200) + "——尾标END_ASST"
    rows = [
        {
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "step_index": 0,
            "created_at": "2026-12-08T10:00:00Z",
            "content": f"<ADDITIONAL_METADATA>ignored</ADDITIONAL_METADATA>\n<USER_REQUEST>\n{long_user}\n</USER_REQUEST>",
        },
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "created_at": "2026-12-08T10:00:05Z",
            "model": "MODEL_TEST",
            "content": "",
            "tool_calls": [{"name": "read_file"}],
        },
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "created_at": "2026-12-08T10:00:10Z",
            "model": "MODEL_TEST",
            "content": long_asst,
        },
    ]
    _write_fake_transcript(brain, conv_id, rows, full=True)

    res = extract_verbatim_antigravity_turns(conv_id, brain_root=brain)
    assert res["used_full_transcript"] is True
    assert res["turn_count"] == 2
    assert res["turns"][0]["role"] == "user"
    assert res["turns"][0]["text"] == long_user
    assert res["turns"][1]["role"] == "assistant"
    assert res["turns"][1]["text"] == long_asst
    assert res["char_count"] == len(long_user) + len(long_asst)


@pytest.mark.asyncio
async def test_verbatim_handoff_to_deepseek_harness_inline_and_large_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_prompt = tmp_path / "dsh_received_prompt.txt"
    fake_dsh = _make_fake_cli(
        tmp_path / "fake_dsh",
        f'printf "%s" "${{@: -1}}" > "{captured_prompt}"\necho "DSH已完整接收并继续执行"',
    )
    monkeypatch.setenv("DSH_BIN", str(fake_dsh))

    ws = tmp_path / "ws"
    sb = tmp_path / "sandbox"
    repo = tmp_path / "my_project"
    ws.mkdir()
    repo.mkdir()
    bridge = RemoteAntigravityBridge(
        workspace_root=ws,
        sandbox_root=sb,
        ag_client=AntigravityClient(ls_address="", csrf_token=""),
        pairing_token="tok-collab",
    )

    # Case A: short conversation -> 100% verbatim both in handoff file AND directly inlined in dsh prompt
    brain = tmp_path / "brain"
    short_cid = "conv-short-1234"
    u_txt = "请严格保留这句暗号：VERBATIM_EXACT_9981_中文测试"
    a_txt = "收到！已记录暗号 VERBATIM_EXACT_9981_中文测试，下一步准备写测试。"
    _write_fake_transcript(
        brain,
        short_cid,
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": f"<USER_REQUEST>{u_txt}</USER_REQUEST>"},
            {"type": "PLANNER_RESPONSE", "content": a_txt, "model": "pro"},
        ],
    )
    rec = await bridge.coordinator.handoff_conversation(
        source_conversation_id=short_cid,
        target_harness="deepseek-harness",
        instruction="继续完成单元测试",
        workdir=str(repo),
        wait=True,
        brain_root=brain,
    )
    assert rec.status == "completed"
    assert rec.target_harness == "deepseek-harness"
    assert rec.inlined_full_verbatim is True
    assert rec.verbatim_turn_count == 2
    assert rec.verbatim_char_count == len(u_txt) + len(a_txt)
    hfile = Path(rec.handoff_file)
    assert hfile.exists()
    hcontent = hfile.read_text(encoding="utf-8")
    assert u_txt in hcontent and a_txt in hcontent
    received = captured_prompt.read_text(encoding="utf-8")
    assert u_txt in received and a_txt in received
    assert "继续完成单元测试" in received
    assert "DSH已完整接收并继续执行" in rec.output_preview

    # Case B: huge conversation (> INLINE_VERBATIM_CHAR_LIMIT) -> lossless file + recent excerpt without exceeding argv
    long_cid = "conv-huge-5678"
    first_marker = "TURN_ONE_UNIQUE_MARKER_ALPHA_001"
    last_marker = "TURN_LAST_UNIQUE_MARKER_OMEGA_999"
    huge_rows = [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": f"<USER_REQUEST>{first_marker}\n" + ("长段原文" * 4000) + "</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "content": "中间详细回复：" + ("详尽内容" * 4000)},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": f"<USER_REQUEST>{last_marker}</USER_REQUEST>"},
    ]
    _write_fake_transcript(brain, long_cid, huge_rows)
    rec_big = await bridge.coordinator.handoff_conversation(
        source_conversation_id=long_cid,
        target_harness="deepseek-harness",
        instruction="请先读完整交接包再继续",
        workdir=str(repo),
        wait=True,
        brain_root=brain,
    )
    assert rec_big.status == "completed"
    assert rec_big.inlined_full_verbatim is False
    assert rec_big.verbatim_char_count > INLINE_VERBATIM_CHAR_LIMIT
    big_file = Path(rec_big.handoff_file)
    big_text = big_file.read_text(encoding="utf-8")
    assert first_marker in big_text and last_marker in big_text
    received_big = captured_prompt.read_text(encoding="utf-8")
    assert str(big_file) in received_big
    assert rec_big.verbatim_sha256 in received_big
    assert last_marker in received_big


@pytest.mark.asyncio
async def test_delegate_task_to_workbuddy_sync_and_async(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_wb = _make_fake_cli(
        tmp_path / "fake_codebuddy",
        'printf "def greet():\\n    return \'hello from workbuddy\'\\n" > hello_from_workbuddy.py\n'
        'echo "WorkBuddy 已在当前目录创建 hello_from_workbuddy.py 并自检通过"',
    )
    monkeypatch.setenv("WORKBUDDY_CLI_BIN", str(fake_wb))

    ws = tmp_path / "ws"
    sb = tmp_path / "sandbox"
    repo = tmp_path / "code_repo"
    ws.mkdir()
    repo.mkdir()
    bridge = RemoteAntigravityBridge(
        workspace_root=ws,
        sandbox_root=sb,
        ag_client=AntigravityClient(ls_address="", csrf_token=""),
        pairing_token="tok-wb",
    )

    # Synchronous delegation (Antigravity commands WorkBuddy to write code and waits for result)
    rec = await bridge.coordinator.delegate_task(
        target_harness="workbuddy",
        task="请在当前目录编写 hello_from_workbuddy.py",
        workdir=str(repo),
        wait=True,
        source_agent="antigravity",
    )
    assert rec.status == "completed"
    assert rec.target_harness == "workbuddy"
    assert (repo / "hello_from_workbuddy.py").exists()
    assert "hello from workbuddy" in (repo / "hello_from_workbuddy.py").read_text(encoding="utf-8")
    assert "WorkBuddy 已在当前目录创建 hello_from_workbuddy.py" in rec.output_preview
    assert rec.job_id in bridge._jobs

    # Asynchronous delegation -> returns running immediately, completes in background
    rec_async = await bridge.coordinator.delegate_task(
        target_harness="workbuddy",
        task="异步编写第二份代码",
        workdir=str(repo),
        wait=False,
        source_agent="antigravity",
    )
    assert rec_async.handoff_id.startswith("dlg_")
    bg_task = bridge.coordinator._bg_tasks.get(rec_async.handoff_id)
    if bg_task is not None:
        await bg_task
    done = await bridge.coordinator.get_handoff(rec_async.handoff_id)
    assert done.status == "completed"
    assert "WorkBuddy 已在当前目录创建" in done.output_preview


def test_remote_http_handoff_and_delegate_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_dsh = _make_fake_cli(tmp_path / "fake_dsh", 'echo "DSH_HTTP_HANDOFF_OK"')
    fake_wb = _make_fake_cli(tmp_path / "fake_wb", 'echo "WORKBUDDY_HTTP_DELEGATE_OK"')
    monkeypatch.setenv("DSH_BIN", str(fake_dsh))
    monkeypatch.setenv("WORKBUDDY_CLI_BIN", str(fake_wb))

    ws = tmp_path / "ws"
    sb = tmp_path / "sandbox"
    ws.mkdir()
    bridge = RemoteAntigravityBridge(
        workspace_root=ws,
        sandbox_root=sb,
        ag_client=AntigravityClient(ls_address="", csrf_token=""),
        pairing_token="tok-http-collab",
    )
    app = create_remote_app(bridge=bridge, workspace_root=ws)

    with TestClient(app) as client:
        headers = {"X-VH-Token": "tok-http-collab"}

        # 1. Delegate to WorkBuddy over HTTP
        r_del = client.post(
            "/api/remote/agents/delegate",
            headers=headers,
            json={"target_harness": "workbuddy", "task": "帮我写个示例模块", "wait": True},
        )
        assert r_del.status_code == 200
        d_json = r_del.json()
        assert d_json["ok"] is True
        collab = d_json["collaboration"]
        assert collab["status"] == "completed"
        assert "WORKBUDDY_HTTP_DELEGATE_OK" in collab["output_preview"]
        src_conv_id = d_json["new_conv_id"]
        assert src_conv_id.startswith("job:")

        # 2. Verbatim handoff that WorkBuddy job conversation to DeepSeek Harness
        r_hf = client.post(
            f"/api/remote/conversations/{src_conv_id}/handoff",
            headers=headers,
            json={"target_harness": "deepseek-harness", "instruction": "请基于 WorkBuddy 产物继续重构", "wait": True},
        )
        assert r_hf.status_code == 200
        hf_json = r_hf.json()
        assert hf_json["ok"] is True
        hf = hf_json["handoff"]
        assert hf["target_harness"] == "deepseek-harness"
        assert hf["verbatim_turn_count"] == 2
        assert Path(hf["handoff_file"]).exists()
        assert "WORKBUDDY_HTTP_DELEGATE_OK" in Path(hf["handoff_file"]).read_text(encoding="utf-8")

        # 3. List & inspect handoffs
        r_list = client.get("/api/remote/agents/handoffs", headers=headers)
        assert r_list.status_code == 200
        assert len(r_list.json()["handoffs"]) >= 2

        r_one = client.get(f"/api/remote/agents/handoffs/{hf['handoff_id']}", headers=headers)
        assert r_one.status_code == 200
        assert r_one.json()["handoff"]["handoff_id"] == hf["handoff_id"]

        # 4. Reject arbitrary unallowlisted filesystem path on remote HTTP
        r_bad = client.post(
            "/api/remote/agents/delegate",
            headers=headers,
            json={"target_harness": "workbuddy", "task": "bad", "workdir": "project:/etc"},
        )
        assert r_bad.status_code == 400
