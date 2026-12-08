# Antigravity Phone Bridge

将你的手机与运行中的 Mac **Google Antigravity** 打通的两个独立核心能力：

1. **离机手机远程指挥 Antigravity**：人不在电脑边（Mac 保持开机），通过 **iPhone 快捷指令（Siri / 蓝牙耳机 / 微信共享菜单）**、**手机网页控制台** 或 **Telegram 机器人**，直接把语音、文字或文件推送到电脑上的 Antigravity，在**独立沙盘目录**中隔离执行并回传语音汇报。
2. **Type-C 有线手机多应用数据读取**：用 Type-C 数据线连接手机与 Mac，按分类浏览并经 SHA-256 校验拉取手机中的特定文件（微信、文档、哔哩哔哩缓存与 `entry.json` 标题解析、抖音、游戏数据、小说/电子书、已装应用与 Android 屏幕/通知）。

---

## 架构概览

```text
[离机远程模式]
  iPhone 快捷指令 (Siri / 蓝牙耳机 / 微信分享)
  手机浏览器 (/mobile) / Telegram Bot (5G 免穿透)
        │  HTTPS / LAN / Tailscale + Bearer Token
        ▼
  ag-phone remote (FastAPI Gateway, :8787)
        ├── 创建独立沙盘子目录 (<sandbox>/YYYYMMDD_HHMMSS_<短名>/)
        ├── 手机附件 SHA-256 落盘 inbound/
        └── 调用 Antigravity ConversationService/CreateConversation
              └── 在指定「沙盘」项目自动执行，写入 RESULT_SUMMARY.txt -> 回传手机朗读

[Type-C 有线模式]
  iPhone (usbmux / AFC / HouseArrest) | Android (ADB)
        │  USB Type-C
        ▼
  Antigravity 原生 MCP 插件 (ag-phone-mcp + 侧边栏双分栏面板)
        ├── Tab 1: Type-C 手机（微信 / 文档 / B站 / 抖音 / 游戏 / 小说 / 已装应用）
        └── Tab 2: 沙盘任务（打开 / 固化 RECEIPT.json / 清理）
```

---

## 快速开始（macOS + Python 3.11+）

### 1. 安装依赖

```bash
git clone https://github.com/dialling/antigravity-phone-bridge.git
cd antigravity-phone-bridge
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
# 可选：如果要在手机网页/Telegram 直接上传语音条并离线转中文，追加 [asr]
# uv pip install --python .venv/bin/python -e ".[asr,dev]"
```

### 2. 安装 Antigravity 原生插件（侧边栏面板 + Type-C 工具）

```bash
chmod +x scripts/install_antigravity_plugin.sh
./scripts/install_antigravity_plugin.sh
```

安装后在 Antigravity 左侧边栏或对话右侧 `+` 菜单即可打开 **手机协同** 面板（提供 **Type-C 手机** 与 **沙盘任务** 两个专注分栏）。

### 3. 启动手机远程遥控与 iPhone 快捷指令一键安装

在 Antigravity 终端内运行（自动继承 `ANTIGRAVITY_LS_ADDRESS` 与 `ANTIGRAVITY_CSRF_TOKEN`）：

```bash
.venv/bin/ag-phone remote \
  --host 0.0.0.0 \
  --port 8787 \
  --sandbox "$HOME/Projects/沙盘"
```

启动后终端会输出 **快捷指令一键安装页**（`http://<Mac局域网IP>:8787/shortcuts?token=<Token>`）：

1. 在 iPhone **Safari** 打开该链接，一键安装 3 个 Apple 官方签名的 `.shortcut`：
   - **语音指挥 Antigravity**：戴蓝牙耳机喊 Siri、按操作按钮或轻点背面说话，直接推送到电脑独立沙盘执行并朗读确认；
   - **发送文件到 Antigravity**：自动加入 iOS 共享菜单，在微信 / 相册 / 文件 / B站 / 抖音点「分享」直达电脑沙盘；
   - **查 Antigravity 进度**：随时喊 Siri 播报电脑最近任务的执行结果。
2. **外出 5G 远程连回 Mac（任选其一）**：
   - **Tailscale（推荐）**：手机与 Mac 各装 Tailscale，把 Mac 的 `http://100.x.x.x:8787` 填进 `/shortcuts` 页面底部一键重签 3 个快捷指令；
   - **Cloudflare Tunnel**：运行 `cloudflared tunnel --url http://127.0.0.1:8787`，将生成的 `https://*.trycloudflare.com` 填入重签；
   - **Telegram 免穿透模式**：`export TELEGRAM_BOT_TOKEN="..."` 后启动 `ag-phone remote`，外出直接给私密机器人发文字、语音条或文件。

### 4. 将「沙盘」绑定为 Antigravity 独立左侧项目

在 Antigravity 左侧 **项目** 旁点击添加文件夹，选择 `$HOME/Projects/沙盘`，再通过 `--project-id <沙盘项目ID>`（或运行时 `POST /api/remote/config/project`）绑定，即可让所有手机远程对话与文件完全归档在独立的 **沙盘** 项目中，不污染其他代码仓库。

---

## 本地测试与 UI 重构建

```bash
# 运行全部自动化测试
.venv/bin/pytest -v

# 如修改了侧边栏 MCP App 前端（TypeScript + @modelcontextprotocol/ext-apps）
cd src/ag_phone_bridge/mcp_plugin/ui_src
npm install && npm run build
```

## 系统权限边界说明

- **Android（ADB）**：支持 USB 调试授权后的共享存储、App 外部数据目录（微信/文档/B站缓存/抖音/游戏/小说）、屏幕 UI 文字、通知与截屏；系统 `/data/data` 私有加密库仍受 Android 权限保护。
- **iPhone / iPad（usbmux / AFC / HouseArrest）**：支持相册、下载、图书及所有开启 `UIFileSharingEnabled` 的 App 文档容器；未开启文件共享的 App（如 iOS 微信、抖音）可通过「发送文件到 Antigravity」共享表单快捷指令无损发送。

## License

MIT
