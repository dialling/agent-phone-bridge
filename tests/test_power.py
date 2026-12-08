from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

from fastapi.testclient import TestClient

from ag_phone_bridge.remote import AntigravityClient, KeepAwakeManager, RemoteAntigravityBridge, create_remote_app
from ag_phone_bridge.remote import power as power_mod
from ag_phone_bridge.remote.power import parse_pmset_lowpowermode, parse_pmset_sleep_disabled


def test_parse_pmset_flags() -> None:
    assert parse_pmset_sleep_disabled("Currently in use:\n sleep 1\n") is False
    assert parse_pmset_sleep_disabled("Currently in use:\n SleepDisabled        0\n") is False
    assert parse_pmset_sleep_disabled("Currently in use:\n SleepDisabled        1\n") is True
    assert parse_pmset_lowpowermode("Currently in use:\n lowpowermode         0\n") is False
    assert parse_pmset_lowpowermode("Currently in use:\n lowpowermode         1\n") is True


def test_keep_awake_low_power_clamshell_standby_and_demand_wake(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "repo"
    sb = tmp_path / "sandbox"
    ws.mkdir()

    fake = {
        "sleep_disabled": False,
        "low_power_mode": False,
        "lid_closed": False,
        "display_asleep": False,
        "display_sleep_calls": 0,
    }

    def _fake_read_flags(self) -> Tuple[bool, bool]:
        return fake["sleep_disabled"], fake["low_power_mode"]

    def _fake_apply(
        self,
        *,
        disable_sleep: Optional[bool] = None,
        low_power_mode: Optional[bool] = None,
        prompt_admin: bool = True,
    ) -> Tuple[bool, str]:
        if not prompt_admin:
            return False, "needs admin"
        if disable_sleep is not None:
            fake["sleep_disabled"] = disable_sleep
        if low_power_mode is not None:
            fake["low_power_mode"] = low_power_mode
        return True, ""

    def _fake_sleep_display() -> bool:
        fake["display_sleep_calls"] += 1
        fake["display_asleep"] = True
        return True

    monkeypatch.setattr(KeepAwakeManager, "_read_pmset_flags", _fake_read_flags)
    monkeypatch.setattr(KeepAwakeManager, "_apply_pmset", _fake_apply)
    monkeypatch.setattr(power_mod, "is_lid_closed", lambda: fake["lid_closed"])
    monkeypatch.setattr(power_mod, "is_display_asleep", lambda: fake["display_asleep"])
    monkeypatch.setattr(power_mod, "sleep_display_now", _fake_sleep_display)

    mgr = KeepAwakeManager(ws, work_cooldown_seconds=5.0)
    try:
        assert mgr.status()["mode"] == "off"

        # 1. Enable -> activates disablesleep=1 + lowpowermode=1, rests in low-power standby (NO idle caffeinate!)
        st1 = mgr.enable(allow_lid_close=True, prompt_admin=True, low_power_mode=True)
        assert st1["ok"] is True
        assert st1["lid_close_awake"] is True
        assert st1["low_power_mode"] is True
        assert st1["caffeinate_running"] is False  # standby releases idle caffeinate
        assert st1["power_phase"] == "standby"
        assert st1["mode"] == "lid_low_power"

        # 2. Lid OPEN -> tick() MUST NOT turn off the user's screen
        t_open = mgr.tick()
        assert "display_slept" not in t_open["actions"]
        assert fake["display_sleep_calls"] == 0

        # 3. Lid CLOSED while display is still lit -> tick() immediately turns display OFF!
        fake["lid_closed"] = True
        fake["display_asleep"] = False
        t_closed = mgr.tick()
        assert "display_slept" in t_closed["actions"]
        assert fake["display_asleep"] is True and fake["display_sleep_calls"] == 1

        # 4. Phone task arrives -> transitions to working state & holds caffeinate (without waking display!)
        st_work = mgr.notify_work_started("rjob_test1")
        assert st_work["power_phase"] == "working"
        assert st_work["caffeinate_running"] is True
        assert st_work["active_work_jobs"] == 1

        # 5. Task finishes -> stays working during cooldown, then tick() after cooldown returns to low-power standby!
        mgr.notify_work_finished("rjob_test1")
        t_during = mgr.tick(now=mgr._load_state()["last_work_ts"] + 1.0)
        assert "entered_standby" not in t_during["actions"]
        t_after = mgr.tick(now=mgr._load_state()["last_work_ts"] + 10.0)
        assert "entered_standby" in t_after["actions"]
        assert mgr.status()["caffeinate_running"] is False
        assert mgr.status()["power_phase"] == "standby"

        # 6. Disable -> restores original disablesleep=0 and original lowpowermode=False
        st_off = mgr.disable(prompt_admin=True)
        assert st_off["ok"] is True
        assert st_off["enabled"] is False
        assert fake["sleep_disabled"] is False
        assert fake["low_power_mode"] is False

        # 7. Remote HTTP API /api/remote/power
        bridge = RemoteAntigravityBridge(
            workspace_root=ws,
            ag_client=AntigravityClient(ls_address="localhost:65084", csrf_token="csrf"),
            pairing_token="tok_pwr_123",
            sandbox_root=sb,
        )
        app = create_remote_app(bridge=bridge, workspace_root=ws)
        hdrs = {"X-VH-Token": "tok_pwr_123"}
        with TestClient(app) as client:
            assert client.get("/api/remote/power", headers=hdrs).json()["mode"] == "off"
            r_on = client.post("/api/remote/power", headers=hdrs, json={"enabled": True, "lid_close": False})
            assert r_on.status_code == 200 and r_on.json()["caffeinate_running"] is True
            r_off = client.post("/api/remote/power", headers=hdrs, json={"enabled": False})
            assert r_off.status_code == 200 and r_off.json()["enabled"] is False
    finally:
        mgr._stop_caffeinate()


def test_gui_ready_clamshell_zero_backlight_and_auto_restore(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "repo_gui"
    ws.mkdir()

    fake = {
        "sleep_disabled": True,
        "low_power_mode": True,
        "lid_closed": False,
        "brightness": 0.62,
        "display_sleep_calls": 0,
    }

    monkeypatch.setattr(KeepAwakeManager, "_read_pmset_flags", lambda self: (fake["sleep_disabled"], fake["low_power_mode"]))
    monkeypatch.setattr(KeepAwakeManager, "_apply_pmset", lambda self, **kw: (True, ""))
    monkeypatch.setattr(power_mod, "is_lid_closed", lambda: fake["lid_closed"])
    monkeypatch.setattr(power_mod, "is_display_asleep", lambda: False)
    monkeypatch.setattr(power_mod, "is_screen_locked", lambda: False)
    monkeypatch.setattr(power_mod, "get_display_brightness", lambda: fake["brightness"])

    def _fake_set_brightness(v: float) -> bool:
        fake["brightness"] = round(float(v), 4)
        return True

    def _fake_sleep_disp() -> bool:
        fake["display_sleep_calls"] += 1
        return True

    monkeypatch.setattr(power_mod, "set_display_brightness", _fake_set_brightness)
    monkeypatch.setattr(power_mod, "sleep_display_now", _fake_sleep_disp)

    mgr = KeepAwakeManager(ws, work_cooldown_seconds=5.0)
    try:
        # Enable GUI-ready mode while lid is open -> keeps brightness at 0.62 and holds unlocked GUI assertion
        st = mgr.enable(allow_lid_close=True, prompt_admin=True, low_power_mode=True, gui_ready=True)
        assert st["gui_ready"] is True and st["mode"] == "lid_gui_ready"
        assert fake["brightness"] == 0.62

        # Close lid -> watchdog drops hardware backlight to 0.0 WITHOUT calling displaysleepnow (no lock screen!)
        fake["lid_closed"] = True
        t1 = mgr.tick()
        assert "backlight_zero" in t1["actions"]
        assert fake["brightness"] == 0.0
        assert fake["display_sleep_calls"] == 0

        # Open lid -> watchdog automatically restores exact saved brightness (0.62)!
        fake["lid_closed"] = False
        t2 = mgr.tick()
        assert "brightness_restored" in t2["actions"]
        assert fake["brightness"] == 0.62
    finally:
        mgr._stop_caffeinate()
