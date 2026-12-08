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
