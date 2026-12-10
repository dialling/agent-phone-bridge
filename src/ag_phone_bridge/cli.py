from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import uvicorn
from rich.console import Console

from ag_phone_bridge.harness_installer import detect_installed_harnesses, install_harness_integration
from ag_phone_bridge.phone import USBPhoneBridge
from ag_phone_bridge.remote import RemoteAntigravityBridge, create_remote_app, generate_all_iphone_shortcuts
from ag_phone_bridge.remote.server import get_lan_ip

console = Console()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ag-phone",
        description="Antigravity Phone Bridge — Remote Phone Control & USB Type-C File Bridge",
    )
    parser.add_argument("--workspace", type=Path, default=Path.cwd(), help="Workspace directory for bridge state")
    sub = parser.add_subparsers(dest="command", required=True)

    p_remote = sub.add_parser("remote", help="Start remote Phone -> AgentHarness gateway & iPhone/Android installer")
    p_remote.add_argument("--host", default="0.0.0.0")
    p_remote.add_argument("--port", type=int, default=8787)
    p_remote.add_argument("--token", default=None, help="Optional fixed pairing token")
    p_remote.add_argument("--sandbox", type=Path, default=None, help="Dedicated sandbox root directory")
    p_remote.add_argument("--project-id", default=None, help="Target Antigravity left-sidebar projectId")
    p_remote.add_argument(
        "--harness",
        default=None,
        help="Default AgentHarness (antigravity|deepseek-harness|workbuddy|codex|claude-code|deepseek-api|custom)",
    )

    sub.add_parser("harnesses", help="List available AgentHarnesses and MCP registration status on this machine")

    p_inst = sub.add_parser("install-harness", help="Register Phone Bridge MCP server & Skill into other AgentHarnesses")
    p_inst.add_argument(
        "--target",
        default="all",
        help="Target harness: all | codex | deepseek-harness | workbuddy-ai | workbuddy | claude-code | cursor | generic",
    )
    p_inst.add_argument("--sandbox", type=Path, default=None, help="Dedicated sandbox root directory")
    p_inst.add_argument("--dry-run", action="store_true", help="Preview without modifying config files")

    p_sc = sub.add_parser("shortcuts", help="Generate Apple-signed iPhone .shortcut files")
    p_sc.add_argument("--base-url", required=True, help="Gateway URL reachable from iPhone (e.g. http://192.168.1.100:8787)")
    p_sc.add_argument("--token", required=True, help="Pairing token")
    p_sc.add_argument("--out", type=Path, default=Path("artifacts/shortcuts"))
    p_sc.add_argument("--unsigned", action="store_true", help="Skip macOS shortcuts signing")

    sub.add_parser("usb-detect", help="Detect USB Type-C connected Android/iPhone devices")

    p_watch = sub.add_parser("watch", help="Record continuous USB Type-C live phone demo video (.mp4) + OCR timeline")
    p_watch.add_argument("--seconds", type=float, default=10.0, help="Recording duration in seconds (default 10)")
    p_watch.add_argument("--fps", type=float, default=10.0, help="Capture FPS (default 10)")
    p_watch.add_argument("--max-width", type=int, default=720, help="Max video width in pixels (default 720)")
    p_watch.add_argument("--no-ocr", action="store_true", help="Disable continuous OCR timeline extraction")
    p_watch.add_argument("--serial", default=None, help="Optional device serial / UDID")

    p_insp = sub.add_parser("inspect", help="Deeply inspect USB Type-C phone RAM memory, storage, processes, battery & logs")
    p_insp.add_argument(
        "--sections",
        default="hardware,memory,storage,battery,processes,foreground,network",
        help="Comma-separated sections (hardware,memory,storage,battery,processes,foreground,network,logs,crashes,all)",
    )
    p_insp.add_argument("--log-lines", type=int, default=60)
    p_insp.add_argument("--log-filter", default="")
    p_insp.add_argument("--serial", default=None)

    p_relay = sub.add_parser("relay", help="Start zero-dependency single-process Multi-Tenant Standby Mailbox Relay")
    p_relay.add_argument("--listen", default="127.0.0.1:18788", help="Listen host:port (default 127.0.0.1:18788)")
    p_relay.add_argument("--upstream", default="127.0.0.1:18787", help="Default upstream Mac tunnel host:port")
    p_relay.add_argument("--data-dir", type=Path, default=Path.home() / ".ag_phone_relay")
    p_relay.add_argument("--token", default="", help="Optional default tenant pairing token")
    p_relay.add_argument("--admin-token", default="", help="Admin token for /api/relay/admin/tenants provisioning API")
    p_relay.add_argument("--max-tenant-mb", type=int, default=50, help="Per-tenant pending blob quota in MB (default 50)")
    p_relay.add_argument("--max-total-mb", type=int, default=20480, help="Global disk quota in MB (default 20480)")
    p_relay.add_argument("--blob-ttl-hours", type=float, default=24.0, help="Auto-GC TTL for unpulled blobs in hours (default 24)")

    p_awake = sub.add_parser("keep-awake", help="Control MacBook true hardware Deep Sleep + on-demand wake")
    p_awake.add_argument("action", nargs="?", default="status", choices=["status", "on", "off", "sleep-now"])
    p_awake.add_argument("--no-lid-close", action="store_true", help="Only prevent idle/screen-off sleep without admin helper")
    p_awake.add_argument("--gui-ready", action="store_true", help="Dim backlight to 0%% without locking screen during active GUI tasks")
    p_awake.add_argument("--lock-screen", action="store_true", help="Force lock screen on lid close")
    p_awake.add_argument("--standby-mode", choices=["deep_sleep", "instant"], default=None, help="deep_sleep (~91%% native battery) or instant (0s wake)")
    p_awake.add_argument("--wake-interval", type=int, default=None, help="DarkWake mailbox check interval in seconds (30-1800, default 180)")

    p_dlg = sub.add_parser("delegate", help="Command another local AgentHarness (e.g. workbuddy, deepseek-harness, codex) to execute a task")
    p_dlg.add_argument("--to", required=True, dest="target", help="Target AgentHarness ID (workbuddy|deepseek-harness|codex|claude-code|antigravity|...)")
    p_dlg.add_argument("--dir", default="", dest="workdir", help="Working directory path (defaults to workspace)")
    p_dlg.add_argument("--model", default="default", help="Target model override")
    p_dlg.add_argument("--effort", default="medium", help="Thinking effort (xhigh|high|medium|low|off)")
    p_dlg.add_argument("--security", default="proceed-in-sandbox", help="Security level")
    p_dlg.add_argument("--timeout", type=int, default=300, help="Execution timeout in seconds")
    p_dlg.add_argument("--async", action="store_true", dest="run_async", help="Dispatch asynchronously without waiting")
    p_dlg.add_argument("task", help="Task prompt to delegate")

    p_hoff = sub.add_parser("handoff", help="Export a conversation 100% verbatim and hand it off to another AgentHarness")
    p_hoff.add_argument("--from", default="", dest="source_conv", help="Source Antigravity conversation ID or job:<id> (auto-detects active conversation if omitted)")
    p_hoff.add_argument("--to", required=True, dest="target", help="Target AgentHarness ID (deepseek-harness|workbuddy|codex|claude-code|antigravity|...)")
    p_hoff.add_argument("--dir", default="", dest="workdir", help="Target working directory path")
    p_hoff.add_argument("--model", default="default", help="Target model override")
    p_hoff.add_argument("--timeout", type=int, default=300, help="Execution timeout in seconds")
    p_hoff.add_argument("--wait", action="store_true", help="Wait for target harness to finish and print its reply")
    p_hoff.add_argument("instruction", nargs="?", default="", help="Optional follow-up instruction for the target agent")

    p_drop = sub.add_parser("drop", help="Native LAN Drop (LocalSend v2.2 compatible zero-internet LAN file/text transfer)")
    p_drop.add_argument("action", nargs="?", default="scan", choices=["scan", "send", "inbox", "serve"])
    p_drop.add_argument("--to", default="", dest="target", help="Target peer alias or IP[:port] for `send`")
    p_drop.add_argument("--text", default="", help="Plain text/clipboard message to send")
    p_drop.add_argument("--pin", default="", help="Optional PIN code")
    p_drop.add_argument("--subnet", action="store_true", help="Also sweep /24 subnet over HTTP when multicast is blocked")
    p_drop.add_argument("--port", type=int, default=53317, help="LAN Drop port (default 53317)")
    p_drop.add_argument("files", nargs="*", help="Files or folders to send")

    args = parser.parse_args(argv)
    ws = args.workspace.expanduser().resolve()

    if args.command == "remote":
        bridge = RemoteAntigravityBridge(
            workspace_root=ws,
            pairing_token=args.token,
            sandbox_root=args.sandbox,
            target_project_id=args.project_id,
            default_harness=args.harness,
        )
        app = create_remote_app(bridge=bridge, workspace_root=ws)
        lan_ip = get_lan_ip()
        tok = bridge.pairing_token
        ready_names = [h["short_name"] for h in bridge.list_harnesses()["harnesses"] if h["available"]]
        console.print("[bold green]Phone Bridge 多引擎远程网关已启动[/bold green]")
        console.print(f"  快捷指令一键安装页: http://{lan_ip}:{args.port}/shortcuts?token={tok}")
        console.print(f"  手机网页远程控制台: http://{lan_ip}:{args.port}/mobile?token={tok}")
        console.print(f"  独立沙盘目录:       {bridge.sandbox_root}")
        console.print(f"  默认执行引擎:       {bridge.default_harness} (就绪: {', '.join(ready_names) or '无'})")
        console.print(f"  配对 Token:         {tok}")
        if os.getenv("TELEGRAM_BOT_TOKEN"):
            from ag_phone_bridge.remote.telegram_poller import TelegramRemotePoller

            poller = TelegramRemotePoller(bridge=bridge)

            @app.on_event("startup")
            async def _start_tg() -> None:
                asyncio.create_task(poller.run_forever())

            console.print("  [cyan]Telegram 5G 免穿透机器人轮询已启用[/cyan]")
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.command == "harnesses":
        bridge = RemoteAntigravityBridge(workspace_root=ws)
        payload = {
            "dispatch_backends": bridge.list_harnesses(),
            "mcp_clients": detect_installed_harnesses(),
        }
        console.print_json(json.dumps(payload, ensure_ascii=False))
        return 0

    if args.command == "install-harness":
        res = install_harness_integration(
            target=args.target,
            workspace_root=ws,
            sandbox_root=args.sandbox,
            dry_run=args.dry_run,
        )
        console.print_json(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.command == "shortcuts":
        built = generate_all_iphone_shortcuts(
            base_url=args.base_url, token=args.token, out_dir=args.out, sign=not args.unsigned
        )
        for it in built:
            console.print(f"- {it.filename} (signed={it.signed}, {it.size_bytes} B) -> {it.path}")
        return 0

    if args.command == "usb-detect":
        devs = asyncio.run(USBPhoneBridge().detect_devices())
        console.print_json(json.dumps([d.to_dict() for d in devs], ensure_ascii=False))
        return 0

    if args.command == "watch":
        from ag_phone_bridge.phone.live_stream import PhoneLiveStreamManager

        mgr = PhoneLiveStreamManager(USBPhoneBridge())
        sess = asyncio.run(
            mgr.watch_video(
                duration_seconds=args.seconds,
                fps=args.fps,
                max_width=args.max_width,
                ocr_timeline=not args.no_ocr,
                serial=args.serial,
            )
        )
        console.print_json(json.dumps(sess.to_dict(max_timeline=50), ensure_ascii=False))
        return 0 if sess.status != "error" else 1

    if args.command == "inspect":
        secs = [s.strip() for s in str(args.sections).split(",") if s.strip()]
        data = asyncio.run(
            USBPhoneBridge().inspect_device_data(
                serial=args.serial,
                sections=secs,
                log_lines=args.log_lines,
                log_filter=args.log_filter,
            )
        )
        console.print_json(json.dumps(data, ensure_ascii=False))
        return 0

    if args.command == "relay":
        from ag_phone_bridge.remote.relay import main as relay_main

        relay_args = [
            "--listen",
            args.listen,
            "--upstream",
            args.upstream,
            "--data-dir",
            str(args.data_dir),
            "--max-tenant-mb",
            str(args.max_tenant_mb),
            "--max-total-mb",
            str(args.max_total_mb),
            "--blob-ttl-hours",
            str(args.blob_ttl_hours),
        ]
        if args.token:
            relay_args.extend(["--token", args.token])
        if args.admin_token:
            relay_args.extend(["--admin-token", args.admin_token])
        relay_main(relay_args)
        return 0

    if args.command == "keep-awake":
        from ag_phone_bridge.remote.power import KeepAwakeManager

        mgr = KeepAwakeManager(ws)
        if args.action == "on":
            gui_opt = True if args.gui_ready else (False if args.lock_screen else None)
            res = mgr.enable(
                allow_lid_close=not args.no_lid_close,
                prompt_admin=True,
                gui_ready=gui_opt,
                standby_mode=args.standby_mode,
                wake_interval_seconds=args.wake_interval,
            )
        elif args.action == "sleep-now":
            res = mgr.enter_deep_sleep_now(manual=True, wake_interval_seconds=args.wake_interval)
        elif args.action == "off":
            res = mgr.disable(prompt_admin=True)
        else:
            res = mgr.status()
        console.print_json(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok", True) else 1

    if args.command == "delegate":
        bridge = RemoteAntigravityBridge(workspace_root=ws)
        rec = asyncio.run(
            bridge.coordinator.delegate_task(
                target_harness=args.target,
                task=args.task,
                workdir=args.workdir,
                model=args.model,
                thinking_effort=args.effort,
                security_level=args.security,
                source_agent="cli",
                wait=not args.run_async,
                timeout_seconds=float(args.timeout),
                allow_arbitrary_workdir=True,
            )
        )
        console.print_json(json.dumps(rec.to_dict(), ensure_ascii=False))
        return 0 if rec.status != "failed" else 1

    if args.command == "handoff":
        bridge = RemoteAntigravityBridge(workspace_root=ws)
        rec = asyncio.run(
            bridge.coordinator.handoff_conversation(
                source_conversation_id=args.source_conv,
                target_harness=args.target,
                instruction=args.instruction,
                workdir=args.workdir,
                model=args.model,
                wait=bool(args.wait),
                timeout_seconds=float(args.timeout),
                allow_arbitrary_workdir=True,
            )
        )
        console.print_json(json.dumps(rec.to_dict(), ensure_ascii=False))
        return 0 if rec.status != "failed" else 1

    if args.command == "drop":
        from ag_phone_bridge.lan_drop import LanDropService

        svc = LanDropService(workspace_root=ws, port=args.port)
        if args.action == "inbox":
            console.print_json(json.dumps(svc.status(), ensure_ascii=False))
            return 0
        if args.action == "scan":
            async def _do_scan() -> list[dict]:
                await svc.start()
                try:
                    return await svc.scan_network(subnet_scan=bool(args.subnet), port=args.port)
                finally:
                    await svc.stop()

            peers = asyncio.run(_do_scan())
            console.print_json(json.dumps({"ok": True, "peers": peers}, ensure_ascii=False))
            return 0
        if args.action == "send":
            res = asyncio.run(
                svc.send_to_peer(target=args.target, file_paths=list(args.files or []), text=args.text, pin=args.pin)
            )
            console.print_json(json.dumps(res, ensure_ascii=False))
            return 0
        if args.action == "serve":
            async def _serve_forever() -> None:
                st = await svc.start()
                console.print(f"[green]⚡ 局域网快传运行中[/green]: {st['alias']} ({st['web_url']}, 指纹 {st['fingerprint_short']})")
                try:
                    while True:
                        await asyncio.sleep(3600)
                except asyncio.CancelledError:
                    pass
                finally:
                    await svc.stop()

            try:
                asyncio.run(_serve_forever())
            except KeyboardInterrupt:
                pass
            return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
