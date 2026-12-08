from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Tuple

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


def test_self_eco_never_enables_system_lpm_and_manages_qos_display_and_polling(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "repo"
    sb = tmp_path / "sandbox"
    ws.mkdir()

    fake = {
        "sleep_disabled": False,
        "system_lpm": False,
        "lid_closed": False,
        "display_asleep": False,
        "display_sleep_calls": 0,
        "hid_idle": 5.0,
        "pmset_calls": [],
        "eco_qos_calls": [],
    }

    def _fake_read_flags(self) -> Tuple[bool, bool]:
        return fake["sleep_disabled"], fake["system_lpm"]

    def _fake_apply(
        self,
        *,
        disable_sleep: Optional[bool] = None,
        restore_legacy_low_power_off: bool = False,
        prompt_admin: bool = True,
    ) -> Tuple[bool, str]:
        fake["pmset_calls"].append((disable_sleep, restore_legacy_low_power_off, prompt_admin))
        if not prompt_admin:
            return False, "needs admin"
        if disable_sleep is not None:
            fake["sleep_disabled"] = disable_sleep
        if restore_legacy_low_power_off:
            fake["system_lpm"] = False
        return True, ""

    def _fake_sleep_display() -> bool:
        fake["display_sleep_calls"] += 1
        fake["display_asleep"] = True
        return True

    def _fake_eco_qos(pid: int, eco: bool) -> bool:
        fake["eco_qos_calls"].append((pid, eco))
        return True

    monkeypatch.setattr(KeepAwakeManager, "_read_pmset_flags", _fake_read_flags)
    monkeypatch.setattr(KeepAwakeManager, "_apply_pmset", _fake_apply)
    monkeypatch.setattr(power_mod, "is_lid_closed", lambda: fake["lid_closed"])
    monkeypatch.setattr(power_mod, "is_display_asleep", lambda: fake["display_asleep"])
    monkeypatch.setattr(power_mod, "sleep_display_now", _fake_sleep_display)
    monkeypatch.setattr(power_mod, "get_hid_idle_seconds", lambda: fake["hid_idle"])
    monkeypatch.setattr(power_mod, "set_process_eco_qos", _fake_eco_qos)

    mgr = KeepAwakeManager(ws, work_cooldown_seconds=5.0, idle_screen_off_seconds=120.0)
    mgr.register_gateway_pid(os.getpid())
    try:
        assert mgr.status()["mode"] == "off"

        # 1. Enable -> sets ONLY disablesleep=1; NEVER enables macOS system lowpowermode!
        st1 = mgr.enable(allow_lid_close=True, prompt_admin=True, low_power_mode=True)
        assert st1["ok"] is True
        assert st1["lid_close_awake"] is True
        assert st1["self_eco_mode"] is True
        assert st1["low_power_mode"] is True
        assert st1["system_low_power_mode"] is False  # NEVER touched macOS system LPM!
        assert fake["system_lpm"] is False
        assert st1["caffeinate_running"] is False  # standby sheds idle caffeinate
        assert st1["eco_throttled"] is True  # parked on E-core / background QoS
        assert fake["eco_qos_calls"][-1][1] is True
        assert st1["power_phase"] == "standby"
        assert st1["mode"] == "lid_low_power"

        # 2. Lid OPEN & user actively typing (hid_idle=5s) -> MUST NOT turn off screen
        t_open = mgr.tick()
        assert "display_slept" not in t_open["actions"]
        assert "idle_display_slept" not in t_open["actions"]
        assert fake["display_sleep_calls"] == 0
        assert t_open["next_tick_seconds"] == 2.0

        # 3. Lid OPEN & user steps away (hid_idle=150s >= 120s) -> self-managed auto screen-off!
        fake["hid_idle"] = 150.0
        t_idle = mgr.tick()
        assert "idle_display_slept" in t_idle["actions"]
        assert fake["display_asleep"] is True and fake["display_sleep_calls"] == 1
        assert t_idle["next_tick_seconds"] == 6.0  # adaptive 3x slower watchdog in dark standby
        assert t_idle["recommended_poll_ms"] == 2500
        assert mgr.recommended_poll_ms_fast() == 2500

        # 4. Lid CLOSED while display is awake -> immediately sleeps display
        fake["lid_closed"] = True
        fake["display_asleep"] = False
        t_closed = mgr.tick()
        assert "display_slept" in t_closed["actions"]
        assert fake["display_asleep"] is True and fake["display_sleep_calls"] == 2

        # 5. Phone task arrives -> instantly promotes back from E-core to full-speed QoS & holds caffeinate (screen stays off!)
        st_work = mgr.notify_work_started("rjob_test1")
        assert st_work["power_phase"] == "working"
        assert st_work["caffeinate_running"] is True
        assert st_work["eco_throttled"] is False
        assert fake["eco_qos_calls"][-1][1] is False
        assert st_work["active_work_jobs"] == 1
        assert mgr.recommended_poll_ms_fast() == 700

        # 6. Task finishes -> stays full-speed during cooldown, then tick() returns to E-core low-energy standby
        mgr.notify_work_finished("rjob_test1")
        t_during = mgr.tick(now=mgr._load_state()["last_work_ts"] + 1.0)
        assert "entered_standby" not in t_during["actions"]
        t_after = mgr.tick(now=mgr._load_state()["last_work_ts"] + 10.0)
        assert "entered_standby" in t_after["actions"]
        assert "eco_qos_enabled" in t_after["actions"]
        assert t_after["next_tick_seconds"] == 6.0
        assert mgr.status()["caffeinate_running"] is False
        assert mgr.status()["eco_throttled"] is True
        assert mgr.status()["power_phase"] == "standby"

        # 7. Toggle self-eco OFF without admin prompt -> releases E-core QoS immediately
        st_no_eco = mgr.set_eco_mode(False)
        assert st_no_eco["self_eco_mode"] is False
        assert st_no_eco["eco_throttled"] is False

        # 8. Disable -> restores disablesleep=0 and releases QoS
        st_off = mgr.disable(prompt_admin=True)
        assert st_off["ok"] is True
        assert st_off["enabled"] is False
        assert fake["sleep_disabled"] is False
        assert fake["system_lpm"] is False

        # 9. Remote HTTP API /api/remote/power (including instant screen_off & eco toggles)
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
            r_scr = client.post("/api/remote/power", headers=hdrs, json={"action": "screen_off"})
            assert r_scr.status_code == 200
            assert r_scr.json()["caffeinate_running"] is True
            assert r_scr.json()["self_eco_mode"] is True
            assert r_scr.json()["system_low_power_mode"] is False
            r_eco_off = client.post("/api/remote/power", headers=hdrs, json={"action": "eco_off"})
            assert r_eco_off.status_code == 200 and r_eco_off.json()["self_eco_mode"] is False
            r_off = client.post("/api/remote/power", headers=hdrs, json={"enabled": False})
            assert r_off.status_code == 200 and r_off.json()["enabled"] is False
    finally:
        mgr._stop_caffeinate()


def test_gui_ready_zero_backlight_lid_open_restore_and_manual_screen_off(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "repo_gui"
    ws.mkdir()

    fake = {
        "sleep_disabled": True,
        "system_lpm": False,
        "lid_closed": False,
        "brightness": 0.62,
        "kb_brightness": 0.45,
        "hid_idle": 10.0,
        "display_sleep_calls": 0,
    }

    monkeypatch.setattr(KeepAwakeManager, "_read_pmset_flags", lambda self: (fake["sleep_disabled"], fake["system_lpm"]))
    monkeypatch.setattr(KeepAwakeManager, "_apply_pmset", lambda self, **kw: (True, ""))
    monkeypatch.setattr(power_mod, "is_lid_closed", lambda: fake["lid_closed"])
    monkeypatch.setattr(power_mod, "is_display_asleep", lambda: False)
    monkeypatch.setattr(power_mod, "is_screen_locked", lambda: False)
    monkeypatch.setattr(power_mod, "get_display_brightness", lambda: fake["brightness"])
    monkeypatch.setattr(power_mod, "get_keyboard_brightness", lambda: fake["kb_brightness"])
    monkeypatch.setattr(power_mod, "get_hid_idle_seconds", lambda: fake["hid_idle"])
    monkeypatch.setattr(power_mod, "set_process_eco_qos", lambda pid, eco: True)

    def _fake_set_brightness(v: float) -> bool:
        fake["brightness"] = round(float(v), 4)
        return True

    def _fake_set_kb_brightness(v: float) -> bool:
        fake["kb_brightness"] = round(float(v), 4)
        return True

    def _fake_sleep_disp() -> bool:
        fake["display_sleep_calls"] += 1
        return True

    monkeypatch.setattr(power_mod, "set_display_brightness", _fake_set_brightness)
    monkeypatch.setattr(power_mod, "set_keyboard_brightness", _fake_set_kb_brightness)
    monkeypatch.setattr(power_mod, "sleep_display_now", _fake_sleep_disp)

    mgr = KeepAwakeManager(ws, work_cooldown_seconds=5.0, idle_screen_off_seconds=180.0)
    try:
        # 1. Enable GUI-ready mode while lid open -> keeps brightness at 0.62
        st = mgr.enable(allow_lid_close=True, prompt_admin=True, low_power_mode=True, gui_ready=True)
        assert st["gui_ready"] is True and st["mode"] == "lid_gui_ready"
        assert fake["brightness"] == 0.62 and fake["kb_brightness"] == 0.45

        # 2. Close lid -> drops BOTH display & keyboard backlight to 0.0 WITHOUT calling displaysleepnow (unlocked!)
        fake["lid_closed"] = True
        fake["hid_idle"] = 600.0
        t1 = mgr.tick()
        assert "backlight_zero" in t1["actions"]
        assert fake["brightness"] == 0.0 and fake["kb_brightness"] == 0.0
        assert fake["display_sleep_calls"] == 0

        # 3. Open lid even while hid_idle is still 600s -> immediately restores exact saved brightness (0.62 & 0.45)!
        fake["lid_closed"] = False
        t2 = mgr.tick()
        assert "brightness_restored" in t2["actions"]
        assert fake["brightness"] == 0.62 and fake["kb_brightness"] == 0.45

        # 4. Manual instant screen-off while lid is OPEN -> drops backlight to 0.0 while desktop stays unlocked
        st_dim = mgr.screen_off_now(gui_ready=True)
        assert st_dim["screen_action"] == "backlight_zero"
        assert fake["brightness"] == 0.0 and fake["kb_brightness"] == 0.0
        assert fake["display_sleep_calls"] == 0

        # 5. Physical user touches trackpad after grace period -> smoothly restores exact brightness!
        manual_ts = mgr._load_state()["manual_screen_off_ts"]
        fake["hid_idle"] = 0.4
        t3 = mgr.tick(now=manual_ts + 4.0)
        assert "brightness_restored" in t3["actions"]
        assert fake["brightness"] == 0.62 and fake["kb_brightness"] == 0.45
    finally:
        mgr._stop_caffeinate()


def test_legacy_system_lowpowermode_cleanup(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "repo_legacy"
    ws.mkdir()
    fake = {"sleep_disabled": True, "system_lpm": True, "restored_lpm_off": False}

    monkeypatch.setattr(KeepAwakeManager, "_read_pmset_flags", lambda self: (fake["sleep_disabled"], fake["system_lpm"]))
    monkeypatch.setattr(power_mod, "set_process_eco_qos", lambda pid, eco: True)

    def _fake_apply(
        self,
        *,
        disable_sleep: Optional[bool] = None,
        restore_legacy_low_power_off: bool = False,
        prompt_admin: bool = True,
    ) -> Tuple[bool, str]:
        if disable_sleep is not None:
            fake["sleep_disabled"] = disable_sleep
        if restore_legacy_low_power_off:
            fake["system_lpm"] = False
            fake["restored_lpm_off"] = True
        return True, ""

    monkeypatch.setattr(KeepAwakeManager, "_apply_pmset", _fake_apply)

    mgr = KeepAwakeManager(ws)
    # Simulate an older version's state file where bridge turned on macOS lowpowermode
    mgr._save_state({"orig_lowpowermode": False, "enabled_by_bridge": True})
    st_dirty = mgr.status()
    assert st_dirty["legacy_system_lpm_dirty"] is True

    st_fixed = mgr.restore_system_low_power_mode(prompt_admin=True)
    assert st_fixed["ok"] is True
    assert fake["restored_lpm_off"] is True
    assert fake["system_lpm"] is False
    assert st_fixed["legacy_system_lpm_dirty"] is False
