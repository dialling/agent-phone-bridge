---
name: phone-bridge
description: >-
  Bridge USB Type-C phones (Android ADB & iPhone usbmux/AFC) and remote mobile control
  (iPhone Shortcuts / Android / Mobile Web / Telegram) into isolated sandbox folders for
  Antigravity, DeepSeek Harness (dsh), WorkBuddy AI, Codex, Claude Code, and any MCP AgentHarness.
---

# Agent Phone Bridge 使用指南

## 1. Type-C 有线手机实时连贯视频流、内存系统数据与文件读取
1. 调用 `phone_detect_usb` 检测已连接的 Android (`adb`) 或 iPhone/iPad (`pymobiledevice3`)。
2. **连贯观看手机实时演示视频（而非孤立单张截屏）**：
   - 用户说「看我演示」「看我操作手机」时，调用 `phone_watch_live_video(duration_seconds=10, fps=10, ocr_timeline=True)`（或调用 `phone_live_stream(action="start"|"status"|"stop")` 持续开启/随时查看/结束）。
   - 该工具经原生 CoreMediaIO (iPhone) / ADB H.264 (Android) 持续录制连贯 `live.mp4` 视频并同步生成去重后的画面变化文字时间线 `TIMELINE.md`。完成后直接对 `video_path` 调用 `read_file` 观看连续视频！
3. **深度读取手机内存、存储与系统数据**：
   - 调用 `phone_inspect_system(sections=["hardware","memory","storage","battery","processes","foreground","network","logs","crashes"])` 实时读取 RAM 内存占用与 Top 进程 PSS、ROM 存储空间与大目录分布、电池健康度/循环次数/温度、运行进程列表、实时系统日志与崩溃报告。
   - 调用 `phone_browse_storage(path="/sdcard", sort_by="size")` 自由浏览任意授权目录树，按大小/时间查找文件。
4. 按分类调用 `phone_list_files`（支持 `wechat`、`documents`、`bilibili`、`douyin`、`games`、`novels`、`media`、`all`），或用 `phone_list_apps` 查找任意游戏/阅读器包名与 iOS 文件共享 App；需要单帧快速识别时也可调用 `phone_read_context(mode="screen")`。
5. 先用 `sandbox_open_task_folder` 建立独立沙盘目录，再调用 `phone_pull_file` 将指定文件校验 SHA-256 拉入 `inbound/`。

## 2. 桌面扫码配对与离机远程指挥（iPhone & Android）
- 打开侧边栏 **万物协同 → 手机配对** 分栏即可直接展示 iPhone 与 Android 实时安装二维码、一键导出到访达（隔空投送）或调用 `phone_push_android_plugin` 经 Type-C ADB 直接推送安卓配置包。
- **iPhone**（`/shortcuts?token=...`）：一键安装 4 个 Apple 签名快捷指令（**截屏发给 Antigravity** / **语音指挥 Antigravity** / **发送文件到 Antigravity** / **查 Antigravity 进度**）。
- **Android**（`/android?token=...`）：支持 **PWA 桌面应用（含系统分享菜单）**、开源 **HTTP Shortcuts 一键导入 JSON** 与 **Termux 脚本**。

## 3. 本机跨 Agent 协作（一字不差对话交接 & 代码任务委派）
本机已安装的任意 AgentHarness（`antigravity`、`deepseek-harness`、`workbuddy`、`codex`、`claude-code`、`gemini-cli`、`opencode`、`deepseek-api`、`custom`）之间可直接协作：

1. **查看本机可协作引擎**：调用 `agent_list_harnesses()` 确认各引擎是否就绪。
2. **一字不差交接当前对话**（例如用户说「把我们现在的对话一字不差交付给 DeepSeek Harness 继续工作」）：
   - 调用 `agent_handoff_conversation(target_harness="deepseek-harness", source_conversation_id="<当前对话ID>", workdir="<当前工作区目录>", instruction="<补充指令>", wait=False)`。
   - 该工具会读取 `transcript_full.jsonl`（零截断、零摘要），先生成带 SHA-256 校验的 100% 逐字 Markdown 交接包 `<workdir>/.agent_handoffs/handoff_*.md`；短对话全文直传，超长对话则把完整无损交接文件路径 + 最近原文一起交给目标引擎，避免超出系统命令行长度限制同时保证一字不差。
3. **指挥其他 Agent 写代码 / 审查 / 测试**（例如用户说「让你指挥 WorkBuddy 写某某模块」）：
   - 调用 `agent_delegate_task(target_harness="workbuddy", task="<清晰的代码编写与验收规格>", workdir="<目标项目目录>", wait=True)`。
   - `wait=True` 时会等待目标引擎完成并直接返回其完整修改汇报与 `response_file`，主控 Agent 随后立即读取改动并跑测试验收；需要并行多引擎干活时设 `wait=False`，再用 `agent_handoff_status(handoff_id=...)` 查看结果。
4. **命令行快捷方式**：亦可在终端直接执行 `agent-phone delegate --to workbuddy --dir <目录> "<任务>"` 或 `agent-phone handoff --from <对话ID> --to deepseek-harness --dir <目录> "<指令>"`。

## 4. 内置局域网快传（LAN Drop · 兼容 LocalSend v2.2 协议）
插件已原生内置局域网免流量加密快传引擎（UDP 组播 `224.0.0.167:53317` + RSA-2048 自签 mTLS HTTPS 直传 + 网关免证书弹窗网页 `/landrop`），收到的文件默认保存至独立沙盘 `~/Antigravity-Phone-Sandbox/局域网快传/`：
1. **发现同 Wi-Fi 设备**：调用 `lan_drop_discover(subnet_scan=True)`（或指定 `probe_ip="192.168.x.x"`）发现局域网内其他开启快传/LocalSend 的手机与电脑。
2. **发送文件 / 文件夹 / 纯文本**：调用 `lan_drop_send(target="<ip或fingerprint>", paths=["/abs/path"], text="可选文本", pin="可选PIN")` 加密直传并保留目录结构与 SHA-256 校验。
3. **查看收件箱与审批待接收请求**：调用 `lan_drop_inbox()` 查看沙盘 `局域网快传/` 中最近收到的文件与待同意传输请求，直接读取文件即可继续处理。
4. **生成免装 App 浏览器分享链接**：调用 `lan_drop_share_link(paths=["/abs/path"], pin="可选")` 生成局域网下载链接，任意手机/电脑浏览器点开即可免装 App 直接下载。

