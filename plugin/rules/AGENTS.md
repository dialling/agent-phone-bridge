# Antigravity Phone Bridge 协同规则

当用户要求通过 Type-C 读取/拉取手机特定文件，或处理来自手机远程下发的任务时：

1. **独立沙盘目录隔离**：优先使用 `sandbox_open_task_folder` 在独立沙盘目录下新建本次任务的专属目录，将全部拉取的手机附件存入 `inbound/`、最终结果存入 `output/`，不污染无关项目仓库。
2. **Type-C 按需最小读取**：先调用 `phone_detect_usb` 确认连接与授权状态；仅读取用户明确指定的应用分类或目录（`wechat` / `documents` / `bilibili` / `douyin` / `games` / `novels`），拉取文件经 `phone_pull_file` 校验 SHA-256。
3. **三分支验收与语音摘要**：手机远程任务完成后，在任务目录写入简洁的 `RESULT_SUMMARY.txt`（1–2 句自然中文总结），供 iPhone 快捷指令 / 手机端蓝牙耳机播报；用户验收时支持 `sandbox_finalize_task_folder` 固化（`commit`）或清理（`discard`）。
4. **手机端原会话直发与排队**：在 Antigravity 当前会话中调用 `open_phone_bridge_panel(conversation_id="<当前会话ID>")` 挂载右侧「万物协同」侧栏后，手机端发给本会话的消息、图片和文件会经 `app.sendMessage()` 直接进入当前会话（运行中自动加入原生排队消息，空闲时立即发布），不另开新对话。
