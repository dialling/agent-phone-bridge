from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import pytest
from fastapi.testclient import TestClient

from ag_phone_bridge.remote import AntigravityClient, KeepAwakeManager, RemoteAntigravityBridge, create_remote_app
from ag_phone_bridge.remote import power as power_mod
from ag_phone_bridge.remote.power import (
    estimate_standby_ratio,
    parse_pmset_battery,
    parse_pmset_lowpowermode,
    parse_pmset_sleep_disabled,
)
from ag_phone_bridge.remote.relay import StandbyRelayServer


def test_parse_pmset_flags_and_battery() -> None:
    assert parse_pmset_sleep_disabled("Currently in use:\n sleep 1\n") is False
    assert parse_pmset_sleep_disabled("Currently in use:\n SleepDisabled        0\n") is False
    assert parse_pmset_sleep_disabled("Currently in use:\n SleepDisabled        1\n") is True
    assert parse_pmset_lowpowermode("Currently in use:\n lowpowermode         0\n") is False
    assert parse_pmset_lowpowermode("Currently in use:\n lowpowermode         1\n") is True

    batt_b = parse_pmset_battery("Now drawing from 'Battery Power'\n -InternalBattery-0\t42%; discharging; 5:10 remaining\n")
    assert batt_b == {"on_battery": True, "battery_percent": 42, "charging": False}
    batt_ac = parse_pmset_battery("Now drawing from 'AC Power'\n -InternalBattery-0\t88%; charging; 0:30 remaining\n")
    assert batt_ac == {"on_battery": False, "battery_percent": 88, "charging": True}

    # Deep sleep at 180s interval MUST achieve >= 80% of native standby battery life!
    assert estimate_standby_ratio("deep_sleep", 180, on_battery=True) >= 0.85
    assert estimate_standby_ratio("deep_sleep", 120, on_battery=True) >= 0.80


def test_true_hardware_deep_sleep_on_battery_darkwake_and_demand_wake(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "repo"
    sb = tmp_path / "sandbox"
    ws.mkdir()

    fake: Dict[str, Any] = {
        "sleep_disabled": False,
        "system_lpm": False,
        "helper_installed": True,
        "lid_closed": False,
        "display_asleep": False,
        "on_battery": True,
        "battery_percent": 76,
        "display_sleep_calls": 0,
        "system_sleep_calls": 0,
        "scheduled_wakes": [],
        "cancelled_wakes": 0,
        "hid_idle": 5.0,
        "eco_qos_calls": [],
        "caff_running": False,
        "caff_flags": None,
    }

    def _fake_read_flags(self) -> Tuple[bool, bool]:
        return fake["sleep_disabled"], fake["system_lpm"]

    def _fake_helper(self, subcmd: str, arg: Optional[str] = None) -> Tuple[bool, str]:
        if subcmd == "disablesleep-on":
            fake["sleep_disabled"] = True
        elif subcmd == "disablesleep-off":
            fake["sleep_disabled"] = False
        elif subcmd == "schedule-wake":
            fake["scheduled_wakes"].append(int(arg or 0))
        elif subcmd == "cancel-wake":
            fake["cancelled_wakes"] += 1
        elif subcmd == "clear-legacy-lpm":
            fake["system_lpm"] = False
        return True, ""

    def _fake_start_caff(self, *, light_only: bool = False, keep_gui_unlocked: bool = False) -> Optional[int]:
        fake["caff_running"] = True
        fake["caff_flags"] = (
            ["-d", "-i"] if (keep_gui_unlocked and light_only)
            else ["-d", "-i", "-m", "-s"] if keep_gui_unlocked
            else ["-i"] if light_only
            else ["-i", "-m", "-s"]
        )
        st = self._load_state()
        st["caffeinate_flags"] = fake["caff_flags"]
        self._save_state(st)
        return 99999

    def _fake_stop_caff(self) -> bool:
        was = fake["caff_running"]
        fake["caff_running"] = False
        fake["caff_flags"] = None
        st = self._load_state()
        st.pop("caffeinate_flags", None)
        self._save_state(st)
        return was

    monkeypatch.setattr(KeepAwakeManager, "_read_pmset_flags", _fake_read_flags)
    monkeypatch.setattr(KeepAwakeManager, "is_deep_sleep_helper_installed", lambda self: fake["helper_installed"])
    monkeypatch.setattr(KeepAwakeManager, "_run_power_helper", _fake_helper)
    monkeypatch.setattr(KeepAwakeManager, "_start_caffeinate", _fake_start_caff)
    monkeypatch.setattr(KeepAwakeManager, "_stop_caffeinate", _fake_stop_caff)
    monkeypatch.setattr(KeepAwakeManager, "_read_tracked_pid", lambda self: 99999 if fake["caff_running"] else None)
    monkeypatch.setattr(power_mod, "is_lid_closed", lambda: fake["lid_closed"])
    monkeypatch.setattr(power_mod, "is_display_asleep", lambda: fake["display_asleep"])
    monkeypatch.setattr(power_mod, "sleep_display_now", lambda: (fake.__setitem__("display_sleep_calls", fake["display_sleep_calls"] + 1) or True))
    monkeypatch.setattr(power_mod, "sleep_system_now", lambda: (fake.__setitem__("system_sleep_calls", fake["system_sleep_calls"] + 1) or True))
    monkeypatch.setattr(power_mod, "get_hid_idle_seconds", lambda: fake["hid_idle"])
    monkeypatch.setattr(power_mod, "set_process_eco_qos", lambda pid, eco: (fake["eco_qos_calls"].append((pid, eco)) or True))
    monkeypatch.setattr(
        power_mod,
        "get_battery_info",
        lambda: {"on_battery": fake["on_battery"], "battery_percent": fake["battery_percent"], "charging": not fake["on_battery"]},
    )
    monkeypatch.setattr(power_mod, "detect_energy_hogs", lambda ignore_pids=None: [])

    mgr = KeepAwakeManager(ws, work_cooldown_seconds=5.0, idle_screen_off_seconds=120.0, wake_interval_seconds=180, sleep_after_idle_seconds=20.0)
    mgr.register_gateway_pid(os.getpid())

    # 1. Enable on battery -> deep_sleep mode by default: NEVER sets disablesleep=1 or system lowpowermode=1 while idle!
    st1 = mgr.enable(allow_lid_close=True, prompt_admin=True, low_power_mode=True)
    assert st1["ok"] is True
    assert st1["standby_mode"] == "deep_sleep"
    assert st1["disablesleep_active"] is False  # SleepDisabled=0 so Mac can genuinely sleep!
    assert st1["system_low_power_mode"] is False
    assert st1["caffeinate_running"] is False  # Zero idle caffeinate!
    assert st1["estimated_standby_ratio"] >= 0.85
    assert st1["darkwake_armed"] is True  # Hardware RTC DarkWake MUST be pre-armed BEFORE lid-close!
    assert fake["scheduled_wakes"][-1] == 180

    # 2. Close lid on battery -> after brief idle (20s), schedules DarkWake (+180s) & calls `pmset sleepnow`!
    fake["lid_closed"] = True
    t_first = mgr.tick(now=1000.0)
    assert "entered_deep_sleep" not in t_first["actions"]
    t_sleep = mgr.tick(now=1025.0)
    assert "darkwake_scheduled" in t_sleep["actions"]
    assert "entered_deep_sleep" in t_sleep["actions"]
    assert fake["system_sleep_calls"] == 1
    assert fake["scheduled_wakes"][-1] == 180
    assert fake["sleep_disabled"] is False
    assert fake["caff_running"] is False

    # 3. DarkWake fires 3 minutes later, mailbox has NO tasks -> goes RIGHT BACK to Hardware Deep Sleep!
    w_idle = mgr.on_system_wake_check(has_pending_work=False, now=1205.0)
    assert w_idle["action"] == "returned_to_deep_sleep"
    assert fake["system_sleep_calls"] == 2
    assert fake["scheduled_wakes"][-1] == 180

    # 3b. Physical lid-close sleep (even if `in_deep_sleep` wasn't set by software) STILL re-arms DarkWake on wake!
    st_raw = mgr._load_state()
    st_raw["in_deep_sleep"] = False
    st_raw["manual_deep_sleep"] = False
    mgr._save_state(st_raw)
    w_phys = mgr.on_system_wake_check(has_pending_work=False, now=1250.0)
    assert w_phys["action"] == "returned_to_deep_sleep"
    assert fake["scheduled_wakes"][-1] == 180

    # 4. DarkWake fires & a phone task arrived -> IMMEDIATELY exits sleep, sets disablesleep=1 + full caffeinate + P-core QoS!
    w_work = mgr.on_system_wake_check(has_pending_work=True, now=1385.0)
    assert w_work["action"] == "woke_for_work"
    st_work = mgr.notify_work_started("mbx_task_1")
    assert st_work["power_phase"] == "working"
    assert fake["sleep_disabled"] is True  # Protected against lid-close sleep ONLY during active work!
    assert fake["caff_running"] is True
    assert st_work["eco_throttled"] is False

    # 5. Work finishes -> after cooldown, releases disablesleep=0 + stops caffeinate + schedules next DarkWake + sleeps again!
    mgr.notify_work_finished("mbx_task_1")
    last_ts = mgr._load_state()["last_work_ts"]
    t_back = mgr.tick(now=last_ts + 25.0)
    assert "entered_deep_sleep" in t_back["actions"]
    assert fake["sleep_disabled"] is False
    assert fake["caff_running"] is False
    assert fake["system_sleep_calls"] == 4

    # 6. Switching to `instant` mode MUST immediately set SleepDisabled=1 + caffeinate (keeps Wi-Fi & music alive on lid-close!)
    st_inst = mgr.set_eco_mode(True, standby_mode="instant")
    assert st_inst["standby_mode"] == "instant"
    assert fake["sleep_disabled"] is True
    assert st_inst["disablesleep_active"] is True
    assert fake["caff_running"] is True
    # Battery Guard: even in `instant` mode on battery, <=25% battery forces deep sleep!
    fake["battery_percent"] = 22
    t_guard = mgr.tick(now=last_ts + 60.0)
    assert "battery_guard_deep_sleep" in t_guard["actions"]
    assert "entered_deep_sleep" in t_guard["actions"]

    # 7. Disable -> cancels scheduled wake & restores stock sleep
    st_off = mgr.disable(prompt_admin=True)
    assert st_off["enabled"] is False
    assert fake["cancelled_wakes"] >= 1
    assert fake["sleep_disabled"] is False

    # 8. HTTP API `/api/remote/power` supports deep_sleep_now & mode switching
    bridge = RemoteAntigravityBridge(
        workspace_root=ws,
        ag_client=AntigravityClient(ls_address="localhost:65084", csrf_token="csrf"),
        pairing_token="tok_pwr_123",
        sandbox_root=sb,
    )
    app = create_remote_app(bridge=bridge, workspace_root=ws)
    hdrs = {"X-VH-Token": "tok_pwr_123"}
    with TestClient(app) as client:
        r_slp = client.post("/api/remote/power", headers=hdrs, json={"action": "deep_sleep_now", "wake_interval_seconds": 120})
        assert r_slp.status_code == 200
        assert r_slp.json()["entered_deep_sleep"] is True
        assert r_slp.json()["wake_interval_seconds"] == 120


def test_gui_ready_zero_backlight_on_ac_power_and_lid_open_restore(tmp_path: Path, monkeypatch) -> None:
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
        "caff_running": False,
    }

    monkeypatch.setattr(KeepAwakeManager, "_read_pmset_flags", lambda self: (fake["sleep_disabled"], fake["system_lpm"]))
    monkeypatch.setattr(KeepAwakeManager, "is_deep_sleep_helper_installed", lambda self: True)
    monkeypatch.setattr(KeepAwakeManager, "_run_power_helper", lambda self, cmd, arg=None: (True, ""))
    monkeypatch.setattr(KeepAwakeManager, "_start_caffeinate", lambda self, **kw: (fake.__setitem__("caff_running", True) or 88888))
    monkeypatch.setattr(KeepAwakeManager, "_stop_caffeinate", lambda self: (fake.__setitem__("caff_running", False) or True))
    monkeypatch.setattr(KeepAwakeManager, "_read_tracked_pid", lambda self: 88888 if fake["caff_running"] else None)
    monkeypatch.setattr(power_mod, "is_lid_closed", lambda: fake["lid_closed"])
    monkeypatch.setattr(power_mod, "is_display_asleep", lambda: False)
    monkeypatch.setattr(power_mod, "is_screen_locked", lambda: False)
    monkeypatch.setattr(power_mod, "get_display_brightness", lambda: fake["brightness"])
    monkeypatch.setattr(power_mod, "get_keyboard_brightness", lambda: fake["kb_brightness"])
    monkeypatch.setattr(power_mod, "get_hid_idle_seconds", lambda: fake["hid_idle"])
    monkeypatch.setattr(power_mod, "set_process_eco_qos", lambda pid, eco: True)
    # Plugged into AC Power -> stays 0s instant GUI-ready with 0% backlight!
    monkeypatch.setattr(power_mod, "get_battery_info", lambda: {"on_battery": False, "battery_percent": 100, "charging": True})
    monkeypatch.setattr(power_mod, "detect_energy_hogs", lambda ignore_pids=None: [])
    monkeypatch.setattr(power_mod, "set_display_brightness", lambda v: (fake.__setitem__("brightness", round(float(v), 4)) or True))
    monkeypatch.setattr(power_mod, "set_keyboard_brightness", lambda v: (fake.__setitem__("kb_brightness", round(float(v), 4)) or True))
    monkeypatch.setattr(power_mod, "sleep_display_now", lambda: (fake.__setitem__("display_sleep_calls", fake["display_sleep_calls"] + 1) or True))

    mgr = KeepAwakeManager(ws, work_cooldown_seconds=5.0, idle_screen_off_seconds=180.0)
    st = mgr.enable(allow_lid_close=True, prompt_admin=True, low_power_mode=True, gui_ready=True)
    assert st["gui_ready"] is True and st["mode"] == "lid_gui_ready"
    assert fake["brightness"] == 0.62

    fake["lid_closed"] = True
    fake["hid_idle"] = 600.0
    t1 = mgr.tick()
    assert "backlight_zero" in t1["actions"]
    assert fake["brightness"] == 0.0 and fake["kb_brightness"] == 0.0
    assert fake["display_sleep_calls"] == 0

    fake["lid_closed"] = False
    t2 = mgr.tick()
    assert "brightness_restored" in t2["actions"]
    assert fake["brightness"] == 0.62 and fake["kb_brightness"] == 0.45


def test_legacy_system_lowpowermode_cleanup(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "repo_legacy"
    ws.mkdir()
    fake = {"sleep_disabled": True, "system_lpm": True, "restored_lpm_off": False}

    monkeypatch.setattr(KeepAwakeManager, "_read_pmset_flags", lambda self: (fake["sleep_disabled"], fake["system_lpm"]))
    monkeypatch.setattr(KeepAwakeManager, "is_deep_sleep_helper_installed", lambda self: False)
    monkeypatch.setattr(power_mod, "set_process_eco_qos", lambda pid, eco: True)
    monkeypatch.setattr(power_mod, "get_battery_info", lambda: {"on_battery": False, "battery_percent": 90, "charging": True})
    monkeypatch.setattr(power_mod, "detect_energy_hogs", lambda ignore_pids=None: [])

    def _fake_apply(self, *, disable_sleep=None, restore_legacy_low_power_off=False, prompt_admin=True):
        if restore_legacy_low_power_off:
            fake["system_lpm"] = False
            fake["restored_lpm_off"] = True
        return True, ""

    monkeypatch.setattr(KeepAwakeManager, "_apply_pmset", _fake_apply)

    mgr = KeepAwakeManager(ws)
    mgr._save_state({"orig_lowpowermode": False, "enabled_by_bridge": True})
    assert mgr.status()["legacy_system_lpm_dirty"] is True
    st_fixed = mgr.restore_system_low_power_mode(prompt_admin=True)
    assert st_fixed["ok"] is True and fake["restored_lpm_off"] is True and st_fixed["legacy_system_lpm_dirty"] is False


@pytest.mark.asyncio
async def test_standby_relay_offline_mailbox_and_pull_ack(tmp_path: Path) -> None:
    """Verify zero-dependency StandbyRelayServer queues phone tasks while Mac is in Deep Sleep and delivers on DarkWake pull."""
    relay = StandbyRelayServer(
        listen_host="127.0.0.1",
        listen_port=0,  # ephemeral port
        upstream_host="127.0.0.1",
        upstream_port=1,  # unreachable -> simulates sleeping MacBook tunnel
        data_dir=tmp_path / "relay_data",
        token="tok_sleep_xyz",
    )
    await relay.start()
    try:
        assert relay._server is not None
        port = relay._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        hdrs = {"X-VH-Token": "tok_sleep_xyz"}

        # Seed a cached /mobile page as if Mac was previously awake
        relay.store.save_snapshot("page:/mobile", "text/html; charset=utf-8", b"<html><body>cached mobile</body></html>")

        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            # 1. Phone opens /mobile while Mac sleeps -> 200 OK from cache (ZERO 502!)
            r_mob = await client.get(f"{base}/mobile")
            assert r_mob.status_code == 200 and "cached mobile" in r_mob.text

            # 2. Phone checks health -> 200 OK with mac_sleeping=True
            r_h = await client.get(f"{base}/api/remote/health", headers=hdrs)
            assert r_h.status_code == 200 and r_h.json()["mac_sleeping"] is True

            # 3. Phone sends a task while Mac is in 0.25W Hardware Deep Sleep -> 200 OK queued in relay mailbox!
            r_send = await client.post(
                f"{base}/api/remote/dispatch",
                headers=hdrs,
                json={"text": "帮我跑全套单测并生成报告"},
            )
            assert r_send.status_code == 200
            j = r_send.json()
            assert j["ok"] is True and j["queued_in_relay"] is True and j["mac_sleeping"] is True
            mbx_id = j["mailbox_id"]

            # 4. Mac wakes on DarkWake pulse -> pulls pending task from relay mailbox & acks it!
            r_pull = await client.get(f"{base}/api/relay/mailbox/pull?wake_interval=180", headers=hdrs)
            assert r_pull.status_code == 200
            pulled = r_pull.json()["items"]
            assert len(pulled) == 1 and pulled[0]["id"] == mbx_id
            assert pulled[0]["path"] == "/api/remote/dispatch"

            r_ack = await client.post(f"{base}/api/relay/mailbox/ack", headers=hdrs, json={"ids": [mbx_id], "ok": True})
            assert r_ack.status_code == 200 and r_ack.json()["acked"] == 1

            # 5. Next DarkWake pull -> 0 pending tasks -> Mac goes right back to 0.25W sleep!
            r_pull2 = await client.get(f"{base}/api/relay/mailbox/pull", headers=hdrs)
            assert r_pull2.json()["count"] == 0
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_standby_relay_multi_tenant_isolation_quotas_and_gc(tmp_path: Path) -> None:
    """Verify ONE single-process relay isolates multiple tenants strictly, enforces disk quotas, and runs TTL GC."""
    relay = StandbyRelayServer(
        listen_host="127.0.0.1",
        listen_port=0,
        upstream_host="127.0.0.1",
        upstream_port=1,
        data_dir=tmp_path / "mt_relay",
        admin_token="adm_secret_999",
        max_tenant_mb=1,  # 1 MB per tenant quota for deterministic testing
        max_total_mb=10,
        blob_ttl_hours=0.1,
    )
    await relay.start()
    try:
        assert relay._server is not None
        port = relay._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        adm_hdrs = {"X-Relay-Admin-Token": "adm_secret_999"}

        # Seed shared static /mobile HTML ONCE across all tenants
        relay.registry.save_shared_page("page:/mobile", "text/html; charset=utf-8", b"<html>shared mobile ui</html>")

        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            # 1. Admin API requires admin token
            assert (await client.get(f"{base}/api/relay/admin/tenants")).status_code == 401

            # 2. Dynamically register two isolated tenants (Alice & Bob) inside the SAME process
            r_a = await client.post(
                f"{base}/api/relay/admin/tenants",
                headers=adm_hdrs,
                json={"tenant_id": "alice", "token": "tok_alice_111111", "upstream_port": 18791, "quota_mb": 1},
            )
            r_b = await client.post(
                f"{base}/api/relay/admin/tenants",
                headers=adm_hdrs,
                json={"tenant_id": "bob", "token": "tok_bob_222222", "upstream_port": 18792, "quota_mb": 1},
            )
            assert r_a.status_code == 200 and r_b.status_code == 200

            # Seed Alice-only snapshot -> Bob MUST NOT see it!
            relay.registry.get_store("alice").save_snapshot(
                "api:/api/remote/conversations",
                "application/json",
                json.dumps({"ok": True, "conversations": [{"id": "alice_secret_conv"}]}).encode("utf-8"),
            )

            # 3. Both share /mobile shell, but API requests & mailbox queues are 100% isolated by token
            assert (await client.get(f"{base}/mobile")).status_code == 200
            r_ca = await client.get(f"{base}/api/remote/conversations", headers={"X-VH-Token": "tok_alice_111111"})
            assert r_ca.status_code == 200 and r_ca.json()["conversations"][0]["id"] == "alice_secret_conv"
            r_cb = await client.get(f"{base}/api/remote/conversations", headers={"X-VH-Token": "tok_bob_222222"})
            assert r_cb.status_code == 503  # Bob has no snapshot of his own -> ZERO leak of Alice's data!

            # 4. Alice enqueues a task; Bob pulls -> 0 items! Alice pulls -> gets her exact task!
            r_qa = await client.post(
                f"{base}/api/remote/dispatch",
                headers={"X-VH-Token": "tok_alice_111111"},
                json={"text": "Alice private task"},
            )
            assert r_qa.status_code == 200 and r_qa.json()["tenant_id"] == "alice"

            r_pb = await client.get(f"{base}/api/relay/mailbox/pull", headers={"X-VH-Token": "tok_bob_222222"})
            assert r_pb.status_code == 200 and r_pb.json()["count"] == 0

            r_pa = await client.get(f"{base}/api/relay/mailbox/pull", headers={"X-VH-Token": "tok_alice_111111"})
            assert r_pa.status_code == 200 and r_pa.json()["count"] == 1
            assert r_pa.json()["tenant_id"] == "alice"

            # 5. Per-tenant 1MB disk quota enforcement -> >1MB payload returns 507 Insufficient Storage
            big_payload = json.dumps({"text": "X" * (1_100_000)})
            r_over = await client.post(
                f"{base}/api/remote/dispatch",
                headers={"X-VH-Token": "tok_bob_222222", "Content-Type": "application/json"},
                content=big_payload.encode("utf-8"),
            )
            assert r_over.status_code == 507

            # 6. TTL GC reclaims expired blobs cleanly
            r_qb = await client.post(
                f"{base}/api/remote/dispatch",
                headers={"X-VH-Token": "tok_bob_222222"},
                json={"text": "Bob temporary payload"},
            )
            assert r_qb.status_code == 200
            bob_store = relay.registry.get_store("bob")
            assert bob_store.current_blob_bytes() > 0
            gc_res = relay.registry.gc_all(now=1e12)  # far future -> expires all unpulled blobs
            assert gc_res["blobs_removed"] >= 1
            assert bob_store.current_blob_bytes() == 0

            # 7. Admin lists & deletes tenant cleanly
            r_ls = await client.get(f"{base}/api/relay/admin/tenants", headers=adm_hdrs)
            assert r_ls.status_code == 200 and r_ls.json()["tenant_count"] >= 2
            r_del = await client.delete(f"{base}/api/relay/admin/tenants/bob", headers=adm_hdrs)
            assert r_del.status_code == 200 and r_del.json()["ok"] is True
            assert (await client.get(f"{base}/api/relay/status", headers={"X-VH-Token": "tok_bob_222222"})).status_code == 401
    finally:
        await relay.stop()
