# 万物协同（Agent Phone Bridge）

> 将你的手机（iPhone / Android）、多台电脑与本机运行的任意 **AgentHarness** 无缝打通的开源协同中枢（原名 `antigravity-phone-bridge`）。  
> 支持 **离机手机遥控（下拉控制中心一键秒开 + 仿微信聊天界面 + 0ms 秒开/SSE 实时推送 + 线程内即时切换模型/引擎） + 内置局域网极速快传（LAN Drop · mTLS 加密直传 / 免装 App 浏览器收发 / 自动落盘沙盘一键发给 AI） + 交互式远程命令审批（允许/拒绝） + 内置 Git Worktree 隔离分支 / 手机端语法高亮 Diff / Commit / Push / 一键开 PR + 进行中原会话直发排队/传图 + Type-C 实时连贯视频流与系统内存深度读取 + MacBook 真·硬件深度休眠按需唤醒（~91% 原待机时长 + 多租户云端休眠信箱） + 跨 Agent 一字不差交接与代码委派**。  
> 原生支持 **Antigravity、DeepSeek Harness (`dsh`)、WorkBuddy AI / CodeBuddy、OpenAI Codex、Claude Code、Gemini CLI、OpenCode、Kiro CLI、Grok Build、Pi、Muse Code、fx、通用 ACP 协议 Agent（JSON-RPC 2.0 stdio）、Cursor、DeepSeek API** 及自定义 CLI / MCP Agent。

## 核心能力

1. **离机手机远程遥控（多电脑 · 15+ 引擎 + 通用 ACP · 远程审批 · 内置 Git Worktree）**
   - **扫码直达仿微信极速手机网页控制台（`/mobile`）**：手机相机或微信扫码即开，提供 **「新建任务」** 与 **「进行中对话」** 双标签切换——全屏暗黑仿微信聊天界面（头像 + 紧凑尖角绿/灰气泡 + Markdown 渲染 + `+` 附件抽屉），`localStorage` SWR **0ms 秒开** + **0ms 乐观发消息** + **GZip / ETag 304 / SSE 实时推送** + 侧栏 **35ms 长轮询原位直发排队**，支持传图压缩（6MB 压至 ~150KB）、**线程内即时切换模型/引擎（中途换模型、`⇄ 交接引擎`）**、重命名、置顶或归档。
   - **交互式远程命令审批中心（`phone_request_approval` / `/api/remote/approvals`）**：电脑端 Agent（含 MCP 工具与 ACP `session/request_permission`）在执行高风险命令、部署或改动前，自动向手机推送实时审批卡片（含风险等级与命令预览），手机一键点 **`✓ 允许执行`** / **`✕ 拒绝`**，电脑端 **35ms 唤醒继续**。
   - **内置 Git Worktree 隔离分支 + 手机端 Diff / Commit / Push / 一键开 PR**：新建任务可勾选 **「启用独立 Git Worktree 隔离分支」**，自动在 `<repo>/.ag_worktrees/<slug>` 创建隔离工作树防止多 Agent 并行冲突（写入 `.git/info/exclude`，零污染主仓库）；对话界面内点 **`🌿 Diff / PR`** 即可查看语法高亮实时 Diff、`+/-` 统计，并一键 `Commit`、`Push` 或调用 `gh pr create` 开 PR（同时提供 MCP 工具 `git_worktree_workflow`）。
   - **多台电脑自由切换**：顶部 **「执行电脑」** 支持添加并切换多台 Mac / 电脑（`+ 添加电脑` 粘贴对应配对链接即可，支持 CORS 跨机调度与独立 Token）。
   - **15+ 执行引擎与通用 ACP 协议**：不卖 Token、直接驱动本机已登录的编程 Agent——原生支持 **Antigravity、DeepSeek Harness (`dsh`)、WorkBuddy AI / CodeBuddy、OpenAI Codex、Claude Code、Gemini CLI、OpenCode、Kiro CLI、Grok Build、Pi、Muse Code、fx、通用 ACP 协议 Agent（`AG_PHONE_ACP_CMD`）、DeepSeek API** 与自定义 CLI 模板。
   - **顶部直达 iPhone / Android 快捷工具**：点击网页顶部 **`iPhone`** 直达 5 个 Apple 官方签名快捷指令安装页（**「打开万物协同」下拉控制中心秒开按钮**、轻点背面截屏 OCR、Siri 语音指挥、微信共享传文件、蓝牙耳机查进度）；点击 **`Android`** 直达开源 HTTP Shortcuts 一键导入包、Termux 命令行脚本与免 App 桌面 PWA。
2. **Type-C 有线实时连贯视频流 & 手机内存/系统数据深度读取（全 MCP 互通）**
   - **真正的实时演示视频流（不再是一张张孤立截图）**：支持 iPhone 原生 CoreMediaIO + `AVAssetWriter` 硬件 H.264 连续录制与 Android `ADB screenrecord H.264` 实时管线（`phone_live_stream` / `phone_watch_live_video` / HTTP `/api/usb/stream.mjpeg`），边在桌面「万物协同」侧边栏实时播放手机画面、边录制连贯 `live.mp4` 视频并基于 16×16 亮度感知差分自动提取画面变化关键帧与去重连续文字时间线 `TIMELINE.md`，AI 可直接读取连续视频看懂完整操作流程。
   - **深度读取手机内存、存储与系统运行数据（`phone_inspect_system` / `phone_browse_storage`）**：一键读取 **RAM 运行内存与 Top 进程占用**、**ROM 机身存储容量与大目录分布**、**电池健康度 / 循环次数 / 温度**、**运行进程列表与前台应用**、**Wi-Fi 网络状态**、**实时系统日志（`logcat` / iOS `OsTrace syslog`）** 与 **App 崩溃报告**，并支持按目录树自由浏览与按体积排序排查大文件。
   - **多应用文件与单帧 OCR**：标准 stdio MCP 服务 + Skill，一键非破坏性注册到本机已安装的全部 AgentHarness；按分类浏览并经 SHA-256 校验拉取微信、文档、哔哩哔哩（含 `entry.json` 标题解析）、抖音、游戏、小说与已装应用至独立沙盘目录。
   - **MacBook 真·硬件深度休眠按需唤醒引擎（实测可达 ≥85%–92% 原待机时长，绝不改系统低电量模式）**：
     - **空闲进 ~0.25W 真·硬件深度休眠（冻结所有高耗电应用与 GPU）**：电池模式下无任务空闲自动释放全部 `caffeinate`（`caffeinate -w` 绑定网关防僵尸泄漏）与 `SleepDisabled=0` 并调用 `pmset sleepnow`，彻底硬件冻结 Electron / 浏览器 / 游戏 / WindowServer，不再出现「合盖但整机彻夜运行导致一夜掉电关机」的问题；
     - **云端休眠信箱（`agent-phone relay`，零依赖纯 Python 3）+ 定时静默呼吸唤醒（`DarkWake`）**：MacBook 深度休眠期间，手机照常秒开网页并提交任务/传图至云端信箱（零 502 报错）；电脑按设定周期（默认 180 秒，醒来约 2.5 秒检查信箱，无任务立即重新休眠，平均功耗 ~0.28W ≈ **91% 原待机时长**，整晚掉电仅 ~4%–5%）；一旦检测到新任务，立即解除休眠切回全速核心执行，完成后自动回到真休眠；
     - **智能插电切换 & 低电量兜底**：外接电源自动保持 0 秒极速响应（支持合盖 0% 背光黑屏且桌面解锁运行 `computer-use`）；即使手动切到「极速秒醒」，电池电量 ≤25% 或空闲超 1 小时仍自动转真休眠防止掉电关机。
   - **Antigravity 内置极速四分栏侧边栏面板（`Type-C 手机 | 局域网快传 | 手机配对 | 沙盘任务`）**：支持 **息屏/合盖不关机开关**、**一键启动远程服务**、**保存/复制高清二维码 PNG**、**导出隔空投送**、**安卓 Type-C 一键推送** 与 **一键同步其他 Harness**。
3. **内置局域网极速快传（LAN Drop · 纯原生内置，兼容开放 LocalSend v2.2 协议）**
   - **零中转局域网直传（跨平台互通）**：完全内置于网关与插件，无需安装第三方桌面客户端；支持 UDP 组播自动发现（`224.0.0.167:53317`）、`/24` 网段主动扫描与指定 IP 探测，使用 RSA-2048 自签证书（64 位 SHA-256 指纹持久化）进行 HTTPS mTLS 加密点对点传输，可与同一 Wi-Fi 下的手机、平板、Windows/Linux/macOS 设备直接高速互传文件、完整文件夹目录树与纯文本剪贴板（`204` 秒达），流式落盘自动校验 SHA-256。
   - **安全与效率双模式 + 反向免装浏览器分享**：支持 **自动快存 / 手动同意接收（逐条确认/拒绝）**、**PIN 码保护与防爆破限流**，以及 **反向浏览器链接分享**；同时网关在 `/landrop` 挂载免证书弹窗纯 HTTP 局域网收发页（手机控制台顶栏点 **`快传`** 直达），另一台手机免装 App 扫码或打开浏览器即可向电脑发文件或下载电脑分享的文件。
   - **深度打通沙盘与 AI 工作流**：收到的文件与文件夹自动落盘独立沙盘 `~/Antigravity-Phone-Sandbox/局域网快传/`（内置路径穿越防护）；桌面「万物协同」侧边栏新增 **「局域网快传」** 分栏，收到的任何文件支持 **一键「发给 AI」** 直接注入当前对话；同时暴露 4 个 MCP 工具（`lan_drop_discover`、`lan_drop_send`、`lan_drop_inbox`、`lan_drop_share_link`）与 CLI `agent-phone drop`，让 AI 能主动把编译产物、报表或代码包直传到你的手机或同事电脑。
4. **跨 Agent 无损交接与多引擎编排协作（MCP / 手机端 / CLI 全打通）**
   - **一字不差无损交接对话（`agent_handoff_conversation`）**：直接读取完整 `transcript_full.jsonl`（零截断、零改写），导出带 SHA-256 校验的逐字 Markdown 交接包至 `<工作目录>/.agent_handoffs/handoff_*.md`，并无缝交给 `DeepSeek Harness (dsh)`、`WorkBuddy AI`、`Codex`、`Claude Code`、`Antigravity` 等任意本机引擎继续工作（短对话全文直传，超长对话自动采用「完整无损文件 + 最近原文」规避系统 `ARG_MAX` 限制）。
   - **主控 Agent 指挥其他引擎写代码（`agent_delegate_task`）**：任意接入本 MCP 的 Agent（如 Antigravity）都可直接指挥本机另一个 Agent（如 WorkBuddy AI、DeepSeek `dsh`、Codex、Claude Code）在指定项目目录编写代码、审查或排错，支持同步等待返回结果（`wait=True`）后由主控验收测试，或异步并行执行并用 `agent_handoff_status` 跟踪；同时支持手机端 **「进行中对话 → ⇄ 交接引擎」** 一键切换引擎与命令行 `agent-phone delegate` / `agent-phone handoff`。
5. **自由切换连接模式与服务器**
   - 桌面侧边栏「手机配对」与手机控制台顶部「服务器」支持一键切换 **局域网直连**、**托管中继服务器** 或 **自己的服务器**（自有 HTTPS / 自建 `agent-phone relay` / Tailscale / Cloudflare Tunnel），随机配对 Token 仅存本机 `.harness/remote_bridge.json`（`0600` 权限）。

---

## 架构概览

```text
[手机端 · 离机远程]
  扫码直达 /mobile 万物协同控制台（新建任务 / 进行中对话实时查看·回复·一键交接引擎 / 多电脑切换）
  ├── 顶部 iPhone  -> /shortcuts（5 个 Apple 官方签名快捷指令：下拉屏秒开 / 轻点背面截屏 / Siri / 分享 / 查进度）
  ├── 顶部 Android -> /android（HTTP Shortcuts JSON / Termux 命令行脚本 / PWA 桌面应用）
  └── 可选 Telegram Bot（5G 免穿透）
        │  LAN / 自有 HTTPS 反代 + 零依赖云端休眠信箱 (`agent-phone relay`) + Bearer Token (CORS 多机互通)
        ▼
  agent-phone remote (FastAPI Gateway, :8787, GZip/ETag/SSE) + KeepAwakeManager (~0.25W 真·硬件深度休眠 + DarkWake 呼吸按需唤醒，~91% 原待机时长)
        ├── 独立沙盘目录 (~/Antigravity-Phone-Sandbox/) 或电脑已有项目目录（白名单校验）
        ├── 手机图片/文件 SHA-256 落盘 inbound/（截图自动离线 Apple Vision OCR）
        ├── LanDropService（原生内置局域网快传：UDP 224.0.0.167:53317 + RSA-2048 mTLS v2.2 + /landrop 免装浏览器页 -> 沙盘 局域网快传/）
        ├── CrossAgentCoordinator（跨 Agent 协作引擎：100% 逐字无损交接包 + 主控代码委派）
        ├── GitWorktreeManager（每线程独立 `.ag_worktrees/` 隔离分支 + 实时 Diff / Commit / Push / PR）
        ├── RemoteApprovalManager（跨进程原子审批队列 + 手机端实时 允许/拒绝 交互 + ACP 权限桥接）
        └── Pluggable AgentHarness 调度层（15+ 引擎 + 通用 ACP 协议）
              ├── Antigravity (`ConversationService` + `transcript_full.jsonl` 无损读取)
              ├── DeepSeek Harness (`dsh --profile headless`)
              ├── WorkBuddy AI / CodeBuddy (`codebuddy -p`，自动复用 macOS .app 内置 CLI)
              ├── OpenAI Codex (`codex exec -C <dir> --sandbox ...`)
              ├── Claude Code (`claude -p --permission-mode ...`)
              ├── Gemini CLI (`gemini -p`) | OpenCode (`opencode run`)
              ├── Kiro CLI (`kiro-cli chat`) | Grok Build (`grok`) | Pi (`pi`) | Muse Code (`muse`) | fx (`fx`)
              ├── 通用 ACP 协议 (`ACPHarnessAdapter`: JSON-RPC 2.0 stdio + `session/request_permission` 远程审批)
              ├── DeepSeek API 直连 (`DEEPSEEK_API_KEY`)
              └── 自定义 CLI 模板 (`AG_PHONE_CUSTOM_HARNESS_CMD`)

[桌面端 · Type-C 有线、跨 Agent 协作与全 MCP 互通]
  iPhone (usbmux / AFC / HouseArrest / CoreMediaIO+Vision) | Android (ADB) | 本机多 Agent 互调
        ▼
  agent-phone-mcp (标准 stdio MCP Server + Skill)
        ├── Antigravity 原生「万物协同」侧边栏（Type-C 手机 | 局域网快传 | 手机配对 | 沙盘任务 | 息屏不关机）
        ├── 局域网快传工具（lan_drop_discover / lan_drop_send / lan_drop_inbox / lan_drop_share_link）
        ├── 跨 Agent 协作工具（agent_list_harnesses / agent_handoff_conversation / agent_delegate_task / agent_handoff_status）
        └── 一键自动接入 Codex / DeepSeek dsh / WorkBuddy AI / Claude Code / Gemini CLI / OpenCode / Cursor
```

---

## 快速开始（macOS + Python 3.11+）

### 1. 克隆并安装依赖

```bash
git clone https://github.com/dialling/agent-phone-bridge.git
cd agent-phone-bridge
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
# 可选：如需 Telegram 语音条离线转文字，追加 [asr]
# uv pip install --python .venv/bin/python -e ".[asr,dev]"
```

### 2. 安装桌面插件与同步全部 AgentHarness

```bash
# 安装 Antigravity 侧边栏原生面板与插件
chmod +x scripts/install_antigravity_plugin.sh scripts/install_all_harnesses.sh
./scripts/install_antigravity_plugin.sh

# 一键非破坏性接入本机其他已安装的 AgentHarness（自动备份原配置）
./scripts/install_all_harnesses.sh all

# 查看本机已自动探测到的全部 AgentHarness 与 MCP 接入状态
.venv/bin/agent-phone harnesses

# 跨 Agent 协作示例：指挥 WorkBuddy 在当前项目写代码，或一字不差交接对话给 DeepSeek Harness
.venv/bin/agent-phone delegate --to workbuddy --dir /path/to/repo "实现并测试用户认证模块"
.venv/bin/agent-phone handoff --from <conversation_id> --to deepseek-harness --dir /path/to/repo "承接上方全部对话继续完成剩余步骤"

# Type-C 实时连贯演示视频（10 秒 MP4 + 连续文字时间线）与手机内存/系统数据深度诊断
.venv/bin/agent-phone watch --seconds 10 --fps 10
.venv/bin/agent-phone inspect --sections memory,storage,battery,processes,logs

# 内置局域网快传（LAN Drop）：扫描同 Wi-Fi 设备 / 加密直传文件或文本 / 查看沙盘收件箱
.venv/bin/agent-phone drop scan --subnet
.venv/bin/agent-phone drop send --target 192.168.1.25 /path/to/file.pdf --text "刚生成的报告"
.venv/bin/agent-phone drop inbox
```

### 3. 启动远程服务并扫码配对

- **图形化一键启动（推荐）**：打开 Antigravity 左侧 **万物协同 → 手机配对**，若显示「远程服务未启动」，直接点 **`一键启动服务`**，随后用手机扫描二维码即可直达 **手机网页控制台**（也可点 **保存二维码** / **复制二维码**）；合盖省电待机直接点面板顶部 **「开启」**（完成一次 Touch ID 授权后，电池空闲自动进入 ~0.25W 真·硬件深度休眠，约 **91% 原待机时长**，收到任务自动全速唤醒执行，插电保持 0 秒响应；放入密闭电脑包前请务必关闭防发热）。
- **命令行启动（含可选云端休眠信箱中继）**：

```bash
# 本机启动多引擎远程网关
.venv/bin/agent-phone remote \
  --host 0.0.0.0 \
  --port 8787 \
  --sandbox "$HOME/Antigravity-Phone-Sandbox"

# （可选）在自有云服务器上零依赖启动「单进程多租户」休眠信箱中继（纯 Python 3 标准库，~14MB 内存可承载 500–1,000+ 用户）
# MacBook 真·深度休眠期间继续秒开手机页并按 Token 隔离暂存任务，带单租户/全局磁盘配额与 24h 自动 GC
python3 src/ag_phone_bridge/remote/relay.py \
  --listen 127.0.0.1:18788 \
  --upstream 127.0.0.1:18787 \
  --max-tenant-mb 50 \
  --max-total-mb 20480 \
  --blob-ttl-hours 24

# 多用户动态开户（通过管理员 Token 调用 /api/relay/admin/tenants）
curl -X POST http://127.0.0.1:18788/api/relay/admin/tenants \
  -H "X-Relay-Admin-Token: <admin_token>" \
  -H "Content-Type: application/json" \
  -d '{"tenant_id":"user_a","token":"<user_a_token>","upstream_port":18789,"quota_mb":50}'
```

> **多台电脑同时使用**：每台电脑各自运行上述命令并生成独立二维码；在手机网页顶部 **「执行电脑」→ `+ 添加电脑`** 中粘贴其他电脑的「复制链接」即可备注保存，在同一页面内随时切换多台电脑。

### 4. 把「万物协同」放到手机下拉屏（控制中心）一键秒开

安装完成后，可以把「万物协同」做成一个圆形快捷按钮放在 iPhone 下拉控制中心（像手电筒、录屏、计算器一样），在任意 App 或锁屏下拉点一下即可秒开网页控制台：

#### iPhone（iOS 18+ 控制中心下拉屏）
1. **添加快捷指令**：在手机上打开「万物协同」网页 → 点右上角 **`iPhone`**（或在电脑「万物协同 → 手机配对」点「导出 `.shortcut`」隔空投送到手机）→ 点击第一项 **「添加『打开万物协同』快捷指令」** → 在系统弹窗中点 **「添加快捷指令」**。
   - *（提示：如外出用 5G 访问，先在安装页底部填入你的外网地址点「按新地址更新安装链接」，再点添加。）*
2. **放进下拉控制中心**：
   - 从 iPhone 屏幕**右上角向下滑**打开**控制中心（Control Center）**；
   - 点击左上角 **`+`** 进入编辑模式 → 点击底部 **「添加控制」**；
   - 在顶部搜索框输入 **`快捷指令`** → 选择 **「运行快捷指令」**（圆形图标）；
   - 点击刚添加的按钮 → 在列表中选择 **「打开万物协同」** → 拖到你最顺手的位置，点击空白处完成。
3. **可选加码入口**：
   - **锁屏底角快捷按钮**：长按锁屏 → 自定义 → 替换底部手电筒/相机为「运行快捷指令 → 打开万物协同」；
   - **操作按钮（iPhone 15 Pro 及以上）**：`设置 → 操作按钮 → 快捷指令 → 打开万物协同`；
   - **轻点背面截屏发给 AI**：同样把 **「截屏发给 Antigravity」** 绑定到 `设置 → 辅助功能 → 触控 → 轻点背面 → 轻点两下`。

#### Android（下拉控制中心磁贴 / 桌面独立 App）
- **方式 A（推荐 · 桌面 PWA）**：在 Chrome / Edge 打开「万物协同」网页 → 菜单点 **「添加到主屏幕 / 安装应用」**，生成原生无地址栏独立图标。
- **方式 B（下拉通知栏快捷开关）**：安装开源 **HTTP Shortcuts** 导入 `/android` 页配置包后，下拉通知栏点编辑（铅笔图标），把对应快捷指令拖进快捷开关磁贴即可。

### 5. 外出 5G 远程连回电脑（自托管，任选其一）

- **自有云服务器固定 HTTPS（最推荐）**：在你的 Nginx HTTPS 站点通过 `X-Forwarded-Prefix: /ag-phone` 零侵入反代至 `127.0.0.1:18787`，并在 Mac 上安装 `launchd` 开机自启与自动重连 SSH 反向隧道：
  ```bash
  ./scripts/install_mac_services.sh \
    --sandbox "$HOME/Antigravity-Phone-Sandbox" \
    --ssh-host <你的SSH主机别名> \
    --remote-port 18787 \
    --public-url "https://<你的域名>/ag-phone"
  ```
- **Tailscale**：手机与电脑均装 Tailscale，把 `http://100.x.x.x:8787` 填进面板「自定义远程地址」更新二维码即可。
- **Cloudflare Tunnel**：运行 `cloudflared tunnel --url http://127.0.0.1:8787`，将临时 HTTPS 地址填入面板更新二维码。
- **Telegram 机器人**：设置 `export TELEGRAM_BOT_TOKEN="..."` 后启动 `agent-phone remote`。

---

## 支持的 AgentHarness 一览

```bash
# 按需安装单个目标或打印通用配置片段（JSON / TOML / Cordis YAML）
./scripts/install_all_harnesses.sh deepseek-harness
./scripts/install_all_harnesses.sh workbuddy-ai
./scripts/install_all_harnesses.sh codex
./scripts/install_all_harnesses.sh generic
```

| AgentHarness | 手机遥控调度方式 | MCP & Skill 自动接入位置 |
| :--- | :--- | :--- |
| **Antigravity** | Local Connect RPC (`ConversationService`) | `~/.gemini/config/plugins/voiceharness/`（含侧边栏 UI） |
| **DeepSeek Harness (`dsh`)** | `dsh --profile headless "<task>"` | `~/.dsh/profiles/*/cordis.patch.yml`（`@deepseek-ai/dsh-mcp-client`）+ `~/.dsh/skills/phone-bridge/` |
| **WorkBuddy AI / CodeBuddy** | `codebuddy -p`（自动复用 macOS `.app` 内置 CLI） | `~/.workbuddy-ai/mcp.json` + `~/.workbuddy-ai/skills/phone-bridge/` |
| **OpenAI Codex** | `codex exec -C <dir> --sandbox ...` | `~/.codex/config.toml` (`[mcp_servers.phone_bridge]`) + `~/.codex/skills/phone-bridge/` |
| **Claude Code** | `claude -p --permission-mode ...` | `~/.claude.json` (`mcpServers.phone_bridge`) + `~/.claude/skills/phone-bridge/` |
| **Gemini CLI** | `gemini -p "<task>"` | `~/.gemini/settings.json` (`mcpServers.phone_bridge`) |
| **OpenCode** | `opencode run "<task>"` | `~/.config/opencode/opencode.json` (`mcp.phone_bridge`) |
| **Kiro CLI / Grok Build / Pi / Muse Code / fx** | 原生无头 CLI 适配器（自动探测本机二进制） | 通过通用 MCP 配置或 `agent-phone harnesses` 自动探测 |
| **任意 ACP 协议 Agent** | `ACPHarnessAdapter`（JSON-RPC 2.0 stdio：`initialize` / `session/new` / `session/prompt` / `session/request_permission` 手机审批） | 设置 `AG_PHONE_ACP_CMD` 或自动探测 `claude-code-acp` / `codex-acp` / `opencode acp` / `kiro-cli acp` / `goose acp` |
| **Cursor / 通用 MCP** | `AG_PHONE_CUSTOM_HARNESS_CMD` 自定义模板 | `~/.cursor/mcp.json` / `agent-phone install-harness --target generic` |
| **DeepSeek API（免装 CLI）** | 直连 `DEEPSEEK_API_KEY`（`deepseek-reasoner` / `deepseek-chat`） | — |

---

## 本地测试与 UI 构建

```bash
# 运行全部自动化测试
.venv/bin/pytest -v

# 修改侧边栏 MCP App 前端（TypeScript + 轻量 SEP-1865 桥接，产物 ~35 KB）
cd src/ag_phone_bridge/mcp_plugin/ui_src
npm install && npm run build
```

## 系统权限边界说明

- **Android（即插即用 USB MTP + 可选 ADB 自动升级）**：无需开启开发者模式或 USB 调试，插上数据线并点一下系统默认弹窗「传输文件」即可通过内置纯 Python USB MTP 1.1 协议直接读取/拉取共享存储（微信下载/图片/文档/截图/相册/小说/电影）、电量与机身存储容量；开启 USB 调试后自动无缝升级至完整 ADB 模式（解锁实时 H.264 视频流、屏幕 UI 抓取、通知、内存进程与 `logcat`）；系统 `/data/data` 私有加密库仍受 Android 权限保护。
- **iPhone / iPad（usbmux / AFC / HouseArrest）**：支持相册、下载、图书及所有开启 `UIFileSharingEnabled` 的 App 文档容器；未开启文件共享的 App（如 iOS 微信、抖音）可通过「发送文件到 Antigravity」共享表单快捷指令无损发送。

## 隐私声明

我们不会收集、查看、留存或拿取用户的任何数据；你可随时在局域网直连、托管中继或你自己的服务器之间自由切换。

## License

MIT
