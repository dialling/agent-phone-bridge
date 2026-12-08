---
name: phone-bridge
description: >-
  Bridge USB Type-C phones (Android ADB & iPhone usbmux/AFC) and remote mobile control
  (iPhone Shortcuts / Android / Mobile Web / Telegram) into isolated sandbox folders for
  Antigravity, DeepSeek Harness (dsh), WorkBuddy AI, Codex, Claude Code, and any MCP AgentHarness.
---

# Agent Phone Bridge 使用指南

## 1. Type-C 有线手机多应用与屏幕读取
1. 调用 `phone_detect_usb` 检测已连接的 Android (`adb`) 或 iPhone/iPad (`pymobiledevice3`)。
2. 调用 `phone_read_context(mode="screen")` 直接截取当前手机屏幕并执行离线中文/英文 OCR（支持 iPhone CoreMediaIO + Apple Vision 与 Android ADB），快速读取微信聊天/抖音/小说当前画面。
3. 按分类调用 `phone_list_files`（支持 `wechat`、`documents`、`bilibili`、`douyin`、`games`、`novels`、`media`、`all`），或用 `phone_list_apps` 查找任意游戏/阅读器包名与 iOS 文件共享 App。
4. 先用 `sandbox_open_task_folder` 建立独立沙盘目录，再调用 `phone_pull_file` 将指定文件校验 SHA-256 拉入 `inbound/`。

## 2. 桌面扫码配对与离机远程指挥（iPhone & Android）
- 打开侧边栏 **手机协同 → 手机配对** 分栏即可直接展示 iPhone 与 Android 实时安装二维码、一键导出到访达（隔空投送）或调用 `phone_push_android_plugin` 经 Type-C ADB 直接推送安卓配置包。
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
