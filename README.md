# Agent Phone Bridge

> 原仓库名 `antigravity-phone-bridge`，现已升级为通用多 **AgentHarness** 手机协同桥。

将你的手机与运行中的 Mac **Antigravity / DeepSeek Harness (`dsh`) / WorkBuddy AI / OpenAI Codex / Claude Code** 等任意 **AgentHarness** 打通的两个独立核心能力：

1. **离机手机远程指挥多 AgentHarness**：人不在电脑边（Mac 保持开机），通过 **iPhone 快捷指令（含轻点背面一键截屏识字 / Siri / 蓝牙耳机 / 微信共享菜单）**、**Android 安卓插件（一键导入 HTTP Shortcuts 配置包 / PWA 桌面应用与系统分享 / Termux 脚本 / Type-C 一键推送）**、**手机网页控制台（支持自由切换执行引擎、工作文件夹、模型、思考强度、安全限制）** 或 **Telegram 机器人**，直接把语音、文字、截屏或文件推送到电脑上的任意 AgentHarness，在**独立沙盘目录**或电脑已有项目目录中执行并回传语音汇报。
2. **Type-C 有线手机多应用数据与实时屏幕读取（全 MCP 互通）**：标准 stdio MCP 服务 + Skill，可一键接入 Antigravity、**DeepSeek Harness (`dsh`)**、**WorkBuddy AI / CodeBuddy**、**OpenAI Codex**、**Claude Code**、**Cursor** 等所有支持 MCP 的 AgentHarness，提供 **一键截屏离线中英文 OCR** 与微信/文档/B站/抖音/游戏/小说文件 SHA-256 拉取。

---

## 架构概览

```text
[离机远程模式]
  iPhone 快捷指令 (轻点背面截屏 / Siri / 蓝牙耳机 / 微信分享)
  Android 插件 (HTTP Shortcuts 一键导入 / PWA 桌面应用 / Termux / ADB 推送)
  手机浏览器 (/mobile) / Telegram Bot (5G 免穿透)
        │  HTTPS / LAN / Tailscale + Bearer Token
        ▼
  ag-phone remote (FastAPI Gateway, :8787)
        ├── 创建独立沙盘子目录 (<sandbox>/YYYYMMDD_HHMMSS_<短名>/) 或选中已有项目
        ├── 手机附件 / 截屏 SHA-256 落盘 inbound/（图片自动本地 Vision OCR）
        └── Pluggable AgentHarness 调度层（手机端可实时切换）
              ├── Antigravity (`ConversationService/CreateConversation`)
              ├── DeepSeek Harness (`dsh --profile headless`)
              ├── WorkBuddy AI / CodeBuddy (`codebuddy -p --output-format text`)
              ├── OpenAI Codex (`codex exec -C <dir> --sandbox ...`)
              ├── Claude Code (`claude -p --output-format text`)
              ├── DeepSeek API 直连 (`DEEPSEEK_API_KEY`)
              └── 自定义 CLI 模板 (`AG_PHONE_CUSTOM_HARNESS_CMD` -> OpenCode/Gemini CLI/Aider/Goose)

[Type-C 有线与桌面配对模式]
  iPhone (usbmux / AFC / HouseArrest / CoreMediaIO+Vision) | Android (ADB)
        │  USB Type-C & 局域网二维码配对
        ▼
  Antigravity 原生 MCP 插件 (ag-phone-mcp + 侧边栏三分栏面板)
        ├── Tab 1: Type-C 手机（看当前手机屏幕 OCR / 微信 / 文档 / B站 / 抖音 / 游戏 / 小说 / 已装应用）
        ├── Tab 2: 手机配对（iPhone & Android 实时二维码 / 导出至访达隔空投送 / 安卓 Type-C 一键推送）
        └── Tab 3: 沙盘任务（打开 / 固化 RECEIPT.json / 清理）
```

---

## 快速开始（macOS + Python 3.11+）

### 1. 安装依赖

```bash
git clone https://github.com/dialling/agent-phone-bridge.git
cd agent-phone-bridge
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

安装后在 Antigravity 左侧边栏或对话右侧 `+` 菜单即可打开 **手机协同** 面板（提供 **Type-C 手机**、**手机配对**、**沙盘任务** 三个分栏），点击 **手机配对** 即可直接扫码给 iPhone 或 Android 安装客户端，或通过访达导出 / Type-C 一键推送。

### 3. 启动手机远程遥控与 iPhone / Android 客户端安装

在 Antigravity 终端内运行（自动继承 `ANTIGRAVITY_LS_ADDRESS` 与 `ANTIGRAVITY_CSRF_TOKEN`）：

```bash
.venv/bin/ag-phone remote \
  --host 0.0.0.0 \
  --port 8787 \
  --sandbox "$HOME/Antigravity-Phone-Sandbox"
```

启动后可直接打开 Antigravity 左侧 **手机协同 → 手机配对** 扫码，或在手机浏览器访问对应安装页：

1. **iPhone 快捷指令**（`/shortcuts?token=<Token>`，自动 Apple 签名，4 个快捷指令一键安装）：
   - **截屏发给 Antigravity**（推荐绑定「轻点背面两下」：微信/抖音/小说看到任何画面轻敲手机背面，瞬间截屏并离线 OCR 传进电脑沙盘）；
   - **语音指挥 Antigravity**：戴蓝牙耳机喊 Siri、按操作按钮或轻点背面说话，直接推送到电脑独立沙盘执行并朗读确认；
   - **发送文件到 Antigravity**：自动加入 iOS 共享菜单，在微信 / 相册 / 文件 / B站 / 抖音点「分享」直达电脑沙盘；
   - **查 Antigravity 进度**：随时喊 Siri 播报电脑最近任务的执行结果。
2. **Android 安卓插件**（`/android?token=<Token>`，三种零门槛方式任选）：
   - **PWA 桌面应用（免安装 APK）**：手机 Chrome 扫码打开后点「添加到主屏幕」，支持微信/相册/文件直接通过系统「分享」发送给 Antigravity；
   - **开源 HTTP Shortcuts 一键导入包**（`antigravity-android-shortcuts.json`）：对标 iPhone 快捷指令，导入即得「语音/文字指挥」「微信分享文件」「查进度并语音朗读」3 条指令，支持桌面小组件与下拉磁贴；
   - **Type-C 一键推送 & Termux 脚本**（`ag-android-helper.sh`）：在 Antigravity **手机配对** 页点「Type-C 一键推送到安卓手机」自动经 ADB 推送至 `/sdcard/Download/Antigravity/` 并拉起手机配置页。
3. **外出 5G 远程连回 Mac（任选其一）**：
   - **自有云服务器固定 HTTPS 入口（最推荐）**：在服务器已有 Nginx HTTPS 站点中通过 `X-Forwarded-Prefix: /ag-phone` 零侵入反代至 `127.0.0.1:18787`，并在 Mac 运行开机自启脚本建立自动重连 SSH 反向隧道：
     ```bash
     ./scripts/install_mac_services.sh \
       --sandbox "$HOME/Antigravity-Phone-Sandbox" \
       --ssh-host <你的SSH主机别名> \
       --remote-port 18787 \
       --public-url "https://<你的域名>/ag-phone"
     ```
     配置后 `ag-phone remote` 与反向隧道均由 macOS `launchd` 常驻后台自动保活，**手机协同 → 手机配对** 会自动使用固定 HTTPS 域名生成二维码。
   - **Tailscale**：手机与 Mac 各装 Tailscale，把 Mac 的 `http://100.x.x.x:8787` 填进面板「自定义远程地址」或 `/shortcuts`、`/android` 页面底部一键更新二维码与重签配置包；
   - **Cloudflare Tunnel**：运行 `cloudflared tunnel --url http://127.0.0.1:8787`，将生成的 `https://*.trycloudflare.com` 填入重签；
   - **Telegram 免穿透模式**：`export TELEGRAM_BOT_TOKEN="..."` 后启动 `ag-phone remote`，外出直接给私密机器人发文字、语音条或文件。

### 4. 将独立沙盘绑定为 Antigravity 左侧专属项目（可选）

程序默认在任意电脑自动创建独立目录 `$HOME/Antigravity-Phone-Sandbox`，**不会污染你的 `Projects` 或任何现有代码仓库**。如希望在 Antigravity 左侧边栏单独归档手机对话，只需点击左侧 **项目** 旁的添加按钮选中 `$HOME/Antigravity-Phone-Sandbox`，再用 `--project-id <沙盘项目ID>` 绑定即可。

### 5. 一键适配 Codex / DeepSeek Harness (`dsh`) / WorkBuddy AI / Claude Code / Cursor

同时提供**双向适配**：
- **正向（手机遥控电脑）**：在手机网页 `/mobile` 顶部直接选择 **执行引擎（AgentHarness）**，或通过 `ag-phone remote --harness <id>` / `POST /api/remote/config/harness` 指定默认引擎，自动映射各引擎的模型列表与安全权限级别。
- **反向（各 AgentHarness 原生调用手机 Type-C MCP 工具 & Skill）**：

```bash
# 查看本机已检测到的 AgentHarness 与 MCP 接入状态
.venv/bin/ag-phone harnesses

# 一键非破坏性写入全部已检测到的 AgentHarness（自动备份原配置，保留其他 MCP 与插件）
chmod +x scripts/install_all_harnesses.sh
./scripts/install_all_harnesses.sh all

# 或按需安装单个目标（支持 codex / deepseek-harness / workbuddy-ai / workbuddy / claude-code / cursor / generic）
./scripts/install_all_harnesses.sh deepseek-harness
./scripts/install_all_harnesses.sh workbuddy-ai
./scripts/install_all_harnesses.sh codex
./scripts/install_all_harnesses.sh generic   # 打印通用 JSON / TOML / Cordis YAML 片段
```

| AgentHarness | 手机遥控调度方式 | MCP & Skill 自动接入位置 |
| :--- | :--- | :--- |
| **Antigravity** | Local Connect RPC (`ConversationService`) | `~/.gemini/config/plugins/voiceharness/`（含侧边栏 UI） |
| **DeepSeek Harness (`dsh`)** | `dsh --profile headless "<task>"` | `~/.dsh/profiles/*/cordis.patch.yml`（`@deepseek-ai/dsh-mcp-client`）+ `~/.dsh/skills/phone-bridge/` |
| **WorkBuddy AI / CodeBuddy** | `codebuddy -p`（自动复用 macOS `.app` 内置 CLI） | `~/.workbuddy-ai/mcp.json` + `~/.workbuddy-ai/skills/phone-bridge/` |
| **OpenAI Codex** | `codex exec -C <dir> --sandbox ...` | `~/.codex/config.toml` (`[mcp_servers.phone_bridge]`) + `~/.codex/skills/phone-bridge/` |
| **Claude Code** | `claude -p --permission-mode ...` | `~/.claude.json` (`mcpServers.phone_bridge`) + `~/.claude/skills/phone-bridge/` |
| **Cursor / 通用 MCP** | `AG_PHONE_CUSTOM_HARNESS_CMD` 自定义模板 | `~/.cursor/mcp.json` / `ag-phone install-harness --target generic` |
| **DeepSeek API（免装 CLI）** | 直连 `DEEPSEEK_API_KEY`（`deepseek-reasoner` / `deepseek-chat`） | — |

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
