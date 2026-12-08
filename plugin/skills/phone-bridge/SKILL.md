---
name: phone-bridge
description: >-
  Bridge USB Type-C phones (Android ADB & iPhone usbmux/AFC) and remote mobile control
  (iPhone Shortcuts / Mobile Web / Telegram) directly into Antigravity isolated sandbox folders.
---

# Antigravity Phone Bridge 使用指南

## 1. Type-C 有线手机多应用读取
1. 调用 `phone_detect_usb` 检测已连接的 Android (`adb`) 或 iPhone/iPad (`pymobiledevice3`)。
2. 按分类调用 `phone_list_files`（支持 `wechat`、`documents`、`bilibili`、`douyin`、`games`、`novels`、`media`、`all`），或用 `phone_list_apps` 查找任意游戏/阅读器包名与 iOS 文件共享 App。
3. 先用 `sandbox_open_task_folder` 建立独立沙盘目录，再调用 `phone_pull_file` 将指定文件校验 SHA-256 拉入 `inbound/`。

## 2. 离机手机远程指挥 Antigravity
- 启动远程网关：`ag-phone remote --sandbox ~/Projects/沙盘 --project-id <目标项目ID>`
- 手机 Safari 打开 `/shortcuts?token=...` 一键安装 3 个 Apple 签名快捷指令：
  - **语音指挥 Antigravity**（Siri / 蓝牙耳机免提口述任务）
  - **发送文件到 Antigravity**（微信/相册/文件共享表单直传）
  - **查 Antigravity 进度**（蓝牙耳机朗读最新任务总结）
