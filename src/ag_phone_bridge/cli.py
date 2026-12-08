from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import uvicorn
from rich.console import Console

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

    p_remote = sub.add_parser("remote", help="Start remote Phone -> Antigravity gateway & iPhone Shortcuts server")
    p_remote.add_argument("--host", default="0.0.0.0")
    p_remote.add_argument("--port", type=int, default=8787)
    p_remote.add_argument("--token", default=None, help="Optional fixed pairing token")
    p_remote.add_argument("--sandbox", type=Path, default=None, help="Dedicated sandbox root directory")
    p_remote.add_argument("--project-id", default=None, help="Target Antigravity left-sidebar projectId")

    p_sc = sub.add_parser("shortcuts", help="Generate Apple-signed iPhone .shortcut files")
    p_sc.add_argument("--base-url", required=True, help="Gateway URL reachable from iPhone (e.g. http://172.20.10.7:8787)")
    p_sc.add_argument("--token", required=True, help="Pairing token")
    p_sc.add_argument("--out", type=Path, default=Path("artifacts/shortcuts"))
    p_sc.add_argument("--unsigned", action="store_true", help="Skip macOS shortcuts signing")

    sub.add_parser("usb-detect", help="Detect USB Type-C connected Android/iPhone devices")

    args = parser.parse_args(argv)
    ws = args.workspace.expanduser().resolve()

    if args.command == "remote":
        bridge = RemoteAntigravityBridge(
            workspace_root=ws,
            pairing_token=args.token,
            sandbox_root=args.sandbox,
            target_project_id=args.project_id,
        )
        app = create_remote_app(bridge=bridge, workspace_root=ws)
        lan_ip = get_lan_ip()
        tok = bridge.pairing_token
        console.print("[bold green]Antigravity Phone Bridge 远程网关已启动[/bold green]")
        console.print(f"  快捷指令一键安装页: http://{lan_ip}:{args.port}/shortcuts?token={tok}")
        console.print(f"  手机网页远程控制台: http://{lan_ip}:{args.port}/mobile?token={tok}")
        console.print(f"  独立沙盘目录:       {bridge.sandbox_root}")
        console.print(f"  Antigravity 已绑定: {bridge.ag_client.is_configured} (project={bridge.ag_client.project_id or '-'})")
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

    return 1


if __name__ == "__main__":
    sys.exit(main())
