from __future__ import annotations

from pathlib import Path
from typing import Tuple

from fastapi.testclient import TestClient

from ag_phone_bridge.remote import AntigravityClient, KeepAwakeManager, RemoteAntigravityBridge, create_remote_app
from ag_phone_bridge.remote.power import parse_pmset_sleep_disabled


def test_parse_pmset_sleep_disabled() -> None:
    assert parse_pmset_sleep_disabled("Currently in use:\n sleep 1\n") is False
    assert parse_pmset_sleep_disabled("Currently in use:\n SleepDisabled        0\n") is False
    assert parse_pmset_sleep_disabled("Currently in use:\n SleepDisabled        1\n") is True


def test_keep_awake_manager_lifecycle_and_api(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "repo"
    sb = tmp_path / "sandbox"
    ws.mkdir()

    # Mock pmset state so tests never trigger macOS admin dialogs or mutate host pmset
    fake_state = {"sleep_disabled": False}

    def _fake_read(self) -> bool:
        return fake_state["sleep_disabled"]

    def _fake_set(self, disable_sleep: bool, prompt_admin: bool = True) -> Tuple[bool, str]:
        if not prompt_admin:
            return False, "needs admin"
        fake_state["sleep_disabled"] = disable_sleep
        return True, ""

    monkeypatch.setattr(KeepAwakeManager, "_read_sleep_disabled", _fake_read)
    monkeypatch.setattr(KeepAwakeManager, "_set_pmset_disablesleep", _fake_set)

    mgr = KeepAwakeManager(ws)
    try:
        st0 = mgr.status()
        assert st0["enabled"] is False and st0["mode"] == "off"

        # Enable full lid-close mode
        st1 = mgr.enable(allow_lid_close=True, prompt_admin=True)
        assert st1["ok"] is True
        assert st1["enabled"] is True
        assert st1["caffeinate_running"] is True
        assert st1["lid_close_awake"] is True
        assert st1["mode"] == "lid_close"

        # Disable cleanly restores pmset and stops caffeinate
        st2 = mgr.disable(prompt_admin=True)
        assert st2["ok"] is True
        assert st2["enabled"] is False
        assert st2["caffeinate_running"] is False
        assert st2["lid_close_awake"] is False
        assert st2["mode"] == "off"

        # Verify remote HTTP API /api/remote/power (screen-off caffeinate without GUI admin prompt)
        bridge = RemoteAntigravityBridge(
            workspace_root=ws,
            ag_client=AntigravityClient(ls_address="localhost:65084", csrf_token="csrf"),
            pairing_token="tok_pwr_123",
            sandbox_root=sb,
        )
        app = create_remote_app(bridge=bridge, workspace_root=ws)
        hdrs = {"X-VH-Token": "tok_pwr_123"}
        with TestClient(app) as client:
            r_get = client.get("/api/remote/power", headers=hdrs)
            assert r_get.status_code == 200 and r_get.json()["mode"] == "off"

            r_on = client.post("/api/remote/power", headers=hdrs, json={"enabled": True, "lid_close": False})
            assert r_on.status_code == 200 and r_on.json()["caffeinate_running"] is True

            r_off = client.post("/api/remote/power", headers=hdrs, json={"enabled": False})
            assert r_off.status_code == 200 and r_off.json()["enabled"] is False
    finally:
        mgr._stop_caffeinate()
