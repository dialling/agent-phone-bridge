from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi.testclient import TestClient

from ag_phone_bridge.remote import (
    AntigravityClient,
    RemoteAntigravityBridge,
    build_android_http_shortcuts_json,
    build_android_termux_helper,
    create_remote_app,
    generate_all_iphone_shortcuts,
    make_qr_svg,
)


class _FakeAG(AntigravityClient):
    def __init__(self) -> None:
        super().__init__(ls_address="localhost:65084", csrf_token="csrf", project_id="proj_sandbox")
        self.prompts: List[Dict[str, Any]] = []
        self.run_state = "RUN_STATE_RUNNING"

    async def create_conversation(
        self,
        prompt_text: str,
        title: Optional[str] = None,
        model: str = "flash",
        tags: Optional[List[str]] = None,
        project_id: Optional[str] = None,
        environment_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        cid = f"conv_{len(self.prompts) + 1}"
        self.prompts.append(
            {
                "id": cid,
                "title": title,
                "model": model,
                "prompt": prompt_text,
                "project_id": project_id or self.project_id,
                "environment_id": environment_id or "",
            }
        )
        return {"id": cid, "state": {"runState": self.run_state, "summary": "执行中"}}

    async def get_conversation(self, conversation_id: str) -> Dict[str, Any]:
        return {
            "id": conversation_id,
            "metadata": {"projectId": self.project_id, "environmentId": "env_1", "tags": ["remote-phone"]},
            "annotations": {"title": "正在进行的对话", "pinned": False, "starred": False, "archived": False},
            "state": {"runState": self.run_state, "summary": "已完成", "updateTime": "2026-12-08T11:40:00Z"},
        }

    async def list_conversations(
        self,
        page_size: int = 20,
        project_id: Optional[str] = None,
        include_archived: bool = False,
        all_projects: bool = False,
    ) -> List[Dict[str, Any]]:
        return [
            {
                "id": "conv_live_1",
                "metadata": {"projectId": self.project_id, "tags": ["remote-phone"]},
                "annotations": {"title": "正在进行的对话", "pinned": False, "archived": False},
                "state": {"runState": "RUN_STATE_RUNNING", "summary": "运行中", "updateTime": "2026-12-08T11:40:00Z"},
            },
            {
                "id": "conv_older_1",
                "metadata": {"projectId": self.project_id, "tags": []},
                "annotations": {"title": "较早的对话", "pinned": False, "archived": False},
                "state": {"runState": "RUN_STATE_IDLE", "summary": "空闲", "updateTime": "2026-12-08T08:00:00Z"},
            },
            {
                "id": "conv_ext_1",
                "metadata": {"projectId": "pid_ext_1", "tags": []},
                "annotations": {"title": "另一文件夹对话", "pinned": False, "archived": False},
                "state": {"runState": "RUN_STATE_IDLE", "summary": "空闲", "updateTime": "2026-12-08T10:00:00Z"},
            },
        ]

    async def update_conversation(self, conversation_id: str, annotations: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": conversation_id,
            "annotations": {**annotations},
            "state": {"runState": self.run_state, "summary": annotations.get("title", "")},
        }


def test_remote_gateway_shortcuts_clean_prompt_and_sandbox_isolation(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    sandbox_dir = tmp_path / "沙盘"
    repo_dir.mkdir()
    ag = _FakeAG()
    bridge = RemoteAntigravityBridge(
        workspace_root=repo_dir,
        ag_client=ag,
        pairing_token="tok_demo_123",
        sandbox_root=sandbox_dir,
        target_project_id="proj_sandbox",
    )
    app = create_remote_app(bridge=bridge, workspace_root=repo_dir)

    with TestClient(app) as client:
        assert client.get("/api/remote/health").status_code == 401
        hdrs = {"X-VH-Token": "tok_demo_123"}
        h_resp = client.get("/api/remote/health", headers={**hdrs, "Origin": "https://other-machine.example"})
        assert h_resp.headers.get("access-control-allow-origin") == "*"
        h = h_resp.json()
        assert h["ok"] is True
        assert h["machine_name"] and h["machine_id"]
        assert h["sandbox_root"] == str(sandbox_dir.resolve())
        assert h["project_id"] == "proj_sandbox"

        # Voice shortcut dispatch -> clean prompt, isolated inside sandbox_dir (NOT repo_dir!)
        r1 = client.post("/api/remote/shortcut", headers=hdrs, json={"text": "帮我检查部署脚本并输出报告"})
        assert r1.status_code == 200 and r1.json()["ok"] is True
        job = r1.json()["job"]
        assert str(sandbox_dir.resolve()) in job["task_folder"]
        assert ag.prompts[0]["prompt"].startswith("帮我检查部署脚本并输出报告")
        assert "> 独立工作目录：" in ag.prompts[0]["prompt"]

        # Share Sheet base64 file upload
        raw_file = b"# Weekly Notes\nAll green"
        r2 = client.post(
            "/api/remote/shortcut",
            headers=hdrs,
            json={
                "text": "整理这份笔记",
                "file_name": "notes",
                "file_ext": "md",
                "file_base64": base64.b64encode(raw_file).decode("ascii"),
            },
        )
        assert r2.status_code == 200
        j2 = r2.json()["job"]
        assert j2["uploaded_files"][0]["filename"] == "notes.md"
        assert j2["uploaded_files"][0]["sha256"] == hashlib.sha256(raw_file).hexdigest()

        # Completion status check reads RESULT_SUMMARY.txt
        ag.run_state = "RUN_STATE_IDLE"
        (Path(j2["task_folder"]) / "RESULT_SUMMARY.txt").write_text("笔记已整理并提炼 3 点结论。", encoding="utf-8")
        latest = client.get("/api/remote/shortcut/latest", headers=hdrs).json()
        assert "3 点结论" in latest["spoken_report"]

        # Mobile web console: clean composer only, no broken voice/camera buttons, direct iPhone/Android nav
        r_mob = client.get("/mobile?token=tok_demo_123")
        assert r_mob.status_code == 200
        assert "耳机语音录入" not in r_mob.text
        assert "系统录音上传" not in r_mob.text
        assert "远程任务记录" not in r_mob.text
        assert 'id="shortcuts-link"' in r_mob.text and 'id="android-link"' in r_mob.text

        # Installer page & unsigned shortcut builder test (all 5 shortcuts including 1-tap Control Center opener & Back-Tap Screen OCR!)
        r_sc_page = client.get("/shortcuts?token=tok_demo_123")
        assert r_sc_page.status_code == 200 and "/mobile?token=tok_demo_123" in r_sc_page.text
        assert "/shortcuts/download/open.shortcut" in r_sc_page.text
        assert "控制中心" in r_sc_page.text
        built = generate_all_iphone_shortcuts("http://127.0.0.1:8787", "tok_demo_123", tmp_path / "sc", sign=False)
        assert {b.key for b in built} == {"open", "screen", "voice", "share", "status"}
        assert all(b.path.exists() and b.size_bytes > 200 for b in built)

        # Android plugin routes: /android setup page, HTTP Shortcuts JSON, Termux helper, PWA manifest & sw.js
        r_and = client.get("/android?token=tok_demo_123")
        assert r_and.status_code == 200
        assert "HTTP Shortcuts" in r_and.text and "PWA" in r_and.text

        r_json = client.get("/android/download/antigravity-android-shortcuts.json?token=tok_demo_123&base_url=https://demo.trycloudflare.com")
        assert r_json.status_code == 200
        sc_pkg = r_json.json()
        shortcuts = sc_pkg["categories"][0]["shortcuts"]
        assert len(shortcuts) == 3
        assert all("https://demo.trycloudflare.com" in s["url"] for s in shortcuts)
        assert all(s["headers"][0]["value"] == "tok_demo_123" for s in shortcuts)

        r_sh = client.get("/android/download/ag-android-helper.sh?token=tok_demo_123")
        assert r_sh.status_code == 200
        assert 'AG_TOKEN="tok_demo_123"' in r_sh.text

        r_manifest = client.get("/manifest.webmanifest?token=tok_demo_123")
        assert r_manifest.status_code == 200
        mf = r_manifest.json()
        assert mf["share_target"]["action"].startswith("/api/remote/dispatch?token=tok_demo_123")

        assert client.get("/sw.js").status_code == 200

        # Direct builder & inline QR SVG verification
        svg = make_qr_svg("http://127.0.0.1:8787/android?token=tok_demo_123")
        assert "<svg" in svg and "</svg>" in svg and 'viewBox="0 0 ' in svg
        assert len(build_android_http_shortcuts_json("http://127.0.0.1:8787", "tok_demo_123")["variables"]) == 2
        assert "android_termux" in build_android_termux_helper("http://127.0.0.1:8787", "tok_demo_123")

        # Subpath reverse-proxy verification (X-Forwarded-Prefix + X-Forwarded-Proto)
        proxy_hdrs = {"X-Forwarded-Prefix": "/ag-phone", "X-Forwarded-Proto": "https", "Host": "demo.example.com"}
        r_px_sc = client.get("/shortcuts?token=tok_demo_123", headers=proxy_hdrs)
        assert r_px_sc.status_code == 200
        assert "/ag-phone/shortcuts/download/screen.shortcut" in r_px_sc.text
        assert "https://demo.example.com/ag-phone" in r_px_sc.text

        r_px_mf = client.get("/manifest.webmanifest?token=tok_demo_123", headers=proxy_hdrs).json()
        assert r_px_mf["start_url"] == "/ag-phone/mobile?token=tok_demo_123"
        assert r_px_mf["share_target"]["action"] == "/ag-phone/api/remote/dispatch?token=tok_demo_123"

        r_px_and = client.get("/android/download/antigravity-android-shortcuts.json?token=tok_demo_123", headers=proxy_hdrs).json()
        assert r_px_and["categories"][0]["shortcuts"][0]["url"] == "https://demo.example.com/ag-phone/api/remote/shortcut"

        # Model + Thinking Effort + Security Level dispatch verification
        r_pol = client.post(
            "/api/remote/dispatch",
            headers=hdrs,
            json={"text": "审查代码安全性", "model": "default", "thinking_effort": "xhigh", "security_level": "strict"},
        )
        assert r_pol.status_code == 200
        j_pol = r_pol.json()["job"]
        assert j_pol["model"] == "default"
        assert j_pol["thinking_effort"] == "xhigh"
        assert j_pol["security_level"] == "strict"
        assert "严格只读" in ag.prompts[-1]["prompt"]
        assert "极高" in ag.prompts[-1]["prompt"]

        # Instant non-blocking background dispatch (returns immediately while staging files)
        r_bg = client.post(
            "/api/remote/dispatch",
            headers=hdrs,
            json={"text": "极速异步派发测试", "background": True},
        )
        assert r_bg.status_code == 200 and r_bg.json()["ok"] is True
        assert Path(r_bg.json()["job"]["task_folder"]).exists()

        # Mobile work folder create, list, path-jail reject, and targeted dispatch
        r_mk = client.post("/api/remote/folders", headers=hdrs, json={"name": "周报工作区"})
        assert r_mk.status_code == 200 and r_mk.json()["folder"]["name"] == "周报工作区"
        assert (sandbox_dir / "周报工作区" / "inbound").is_dir()

        r_ls = client.get("/api/remote/folders", headers=hdrs)
        assert r_ls.status_code == 200
        assert any(f["name"] == "周报工作区" for f in r_ls.json()["folders"])

        assert client.post("/api/remote/folders", headers=hdrs, json={"name": ".."}).status_code == 400

        r_tgt = client.post(
            "/api/remote/dispatch",
            headers=hdrs,
            json={"text": "把今天进度汇总进周报", "target_folder": "周报工作区"},
        )
        assert r_tgt.status_code == 200
        assert r_tgt.json()["job"]["task_rel_path"] == "周报工作区"
        assert r_tgt.json()["job"]["task_folder"] == str((sandbox_dir / "周报工作区").resolve())

        # Computer existing project folders list + allowlist dispatch + path escape block
        ext_proj = tmp_path / "existing_app"
        ext_proj.mkdir()
        bridge.registered_projects = [{"name": "existing_app", "path": str(ext_proj.resolve()), "project_id": "pid_ext_1", "pinned": "1"}]
        bridge._save_config()

        r_ls2 = client.get("/api/remote/folders", headers=hdrs).json()
        assert any(p["name"] == "existing_app" and p["project_id"] == "pid_ext_1" for p in r_ls2["projects"])

        r_proj = client.post(
            "/api/remote/dispatch",
            headers=hdrs,
            json={"text": "检查现有项目结构", "target_folder": f"project:{ext_proj.resolve()}", "model": "pro"},
        )
        assert r_proj.status_code == 200
        assert r_proj.json()["job"]["task_folder"] == str(ext_proj.resolve())
        assert ag.prompts[-1]["project_id"] == "pid_ext_1"
        assert ag.prompts[-1]["model"] == "pro"

        # Non-allowlisted project path must be rejected
        assert client.post("/api/remote/dispatch", headers=hdrs, json={"text": "bad", "target_folder": "project:/etc"}).status_code == 400

        # Live conversations list (grouped by desktop folder, sorted chronologically by chat time)
        r_convs = client.get("/api/remote/conversations", headers=hdrs)
        assert r_convs.status_code == 200
        cdata = r_convs.json()
        assert cdata["running_count"] >= 1
        assert any(c["id"] == "conv_live_1" and c["running"] is True for c in cdata["conversations"])
        groups = cdata["groups"]
        assert len(groups) >= 2
        ext_grp = next(g for g in groups if g["folder_name"] == "existing_app")
        assert any(c["id"] == "conv_ext_1" for c in ext_grp["conversations"])
        ext_times = [c["updated_at"] for c in ext_grp["conversations"]]
        assert ext_times == sorted(ext_times, reverse=True)
        sb_grp = next(g for g in groups if any(c["id"] == "conv_live_1" for c in g["conversations"]))
        sb_ids = [c["id"] for c in sb_grp["conversations"]]
        assert sb_ids.index("conv_live_1") < sb_ids.index("conv_older_1")

        r_det = client.get("/api/remote/conversations/conv_live_1", headers=hdrs)
        assert r_det.status_code == 200 and r_det.json()["conversation"]["id"] == "conv_live_1"

        r_upd = client.post("/api/remote/conversations/conv_live_1/update", headers=hdrs, json={"title": "改后的标题", "pinned": True})
        assert r_upd.status_code == 200 and r_upd.json()["title"] == "改后的标题" and r_upd.json()["pinned"] is True

        # In-session reply with file upload: MUST NOT create a new 💬 续 conversation!
        prompts_before = len(ag.prompts)
        r_rep = client.post(
            "/api/remote/conversations/conv_live_1/reply",
            headers=hdrs,
            data={"text": "改成方案 B 执行", "model": "pro"},
            files=[("files", ("spec.txt", b"hello attachment", "text/plain"))],
        )
        assert r_rep.status_code == 200
        rep_json = r_rep.json()
        assert rep_json["ok"] is True
        assert rep_json["stayed_in_conversation"] is True
        assert rep_json["conversation_id"] == "conv_live_1"
        assert len(ag.prompts) == prompts_before  # Zero new fork conversation created!
        assert rep_json["attachments"][0]["filename"] == "spec.txt"
        assert Path(rep_json["attachments"][0]["local_path"]).exists()

        # Simulate open aux_pane claiming & delivering via official app.sendMessage()
        claimed = bridge.claim_pending_reply(pane_id="pane_test", bound_conv_id="conv_live_1")
        assert claimed is not None and claimed["reply_id"] == rep_json["reply_id"]
        assert "改成方案 B 执行" in claimed["delivery_text"]
        assert "spec.txt" in claimed["delivery_text"]
        bridge.ack_pending_reply(claimed["reply_id"], ok=True)
        assert bridge.get_reply_status(claimed["reply_id"])["status"] == "delivered"
        assert bridge.is_aux_pane_connected("conv_live_1") is True

        # Queue another message and cancel it cleanly
        q2 = bridge.enqueue_in_session_reply("conv_live_1", "临时排队消息", "临时排队消息")
        r_can = client.post(f"/api/remote/conversations/conv_live_1/queue/{q2['reply_id']}/cancel", headers=hdrs)
        assert r_can.status_code == 200 and r_can.json()["ok"] is True
        assert bridge.list_pending_replies("conv_live_1") == []

        # Desktop direct sender delivers directly into original conversation WITHOUT any aux_pane!
        calls = []

        class _FakeDesktopSender:
            def is_available(self) -> bool:
                return True

            async def ensure_binary(self):
                return Path("/tmp/fake")

            async def send_to_conversation(self, **kwargs):
                calls.append(kwargs)
                is_imm = kwargs.get("send_mode") == "immediate" or kwargs.get("action") == "send_now"
                return {
                    "ok": True,
                    "method": "ax_paste_btn",
                    "conv_id": kwargs["conv_id"],
                    "queued_with_send_now": True,
                    "send_now_triggered": is_imm,
                    "elapsed_ms": 120,
                }

        bridge.desktop_sender = _FakeDesktopSender()  # type: ignore[assignment]
        r_dir = client.post(
            "/api/remote/conversations/conv_ext_1/reply",
            headers=hdrs,
            json={"text": "直接发进原对话，不开续聊", "send_mode": "queue"},
        )
        assert r_dir.status_code == 200
        djson = r_dir.json()
        assert djson["ok"] is True
        assert djson["stayed_in_conversation"] is True
        assert djson["status"] == "delivered"
        assert djson["conversation_id"] == "conv_ext_1"
        assert djson["delivery_via"] == "ax_paste_btn"
        assert djson["send_now_triggered"] is False
        assert calls[-1]["conv_id"] == "conv_ext_1" and calls[-1]["send_mode"] == "queue"

        r_imm = client.post(
            "/api/remote/conversations/conv_ext_1/reply",
            headers=hdrs,
            json={"text": "立刻插队执行这条", "send_mode": "immediate"},
        )
        assert r_imm.status_code == 200
        ij = r_imm.json()
        assert ij["ok"] is True and ij["status"] == "delivered" and ij["send_now_triggered"] is True

        r_sn = client.post(
            "/api/remote/conversations/conv_ext_1/send-now",
            headers=hdrs,
            json={"text": "直接发进原对话"},
        )
        assert r_sn.status_code == 200 and r_sn.json()["send_now_triggered"] is True
        assert calls[-1]["action"] == "send_now"

