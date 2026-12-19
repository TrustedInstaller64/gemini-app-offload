# 更新日志（Changelog）

本项目遵循[语义化版本规范（Semantic Versioning）](https://semver.org/lang/zh-CN/)。

## [1.2.1] - 2026-12-19

### 临时规避与可还原配置（普通对话默认模式与新建会话自动删除）
- **默认对话模式切换为普通对话（可一键配置还原）**：由于当前全平台 `Gemini` 临时对话存在忽略显式选定模型与思考档位并退化为 `Auto` 路由的上游行为，`config/settings.json` 新增 `chat_session_mode`（默认值 `"standard"`，支持 `"standard"` 与 `"temporary"`）及 `auto_delete_standard_chat`（默认值 `true`）两项配置。当上游问题修复后，用户只需将 `chat_session_mode` 改回 `"temporary"`（或通过 `local.json`、`GEMINI_OFFLOAD_CHAT_MODE=temporary` 或 CLI `--chat-mode temporary` 覆盖）即可在不修改源码的前提下还原为临时对话模式。
- **原生控制器双模并存与新建单会话自动删除**：`src/ax_offload_helper.swift` 完整保留 `activateFreshTemporaryChat` 原有路径，同时新增 `activateFreshStandardChat`（确保退出残留临时对话开关并回到普通对话态）与 `deleteSidebarConversation`（通过发送前后侧边栏会话集合差集精准定位本次新建的唯一 `conv_id`，经 `AXShowMenu` 上下文菜单与删除确认弹窗自动清理本次分流对话，不触碰既有历史会话）。`run-temp-chat` 子命令新增 `--standard-chat`（或 `--session-mode standard`）与 `--delete-chat` 参数，并在返回 JSON 中增加 `session_mode` 与 `chat_deleted` 状态字段。
- **共享控制器版本门禁与状态透出**：`SubagentsBridge` 将共享控制器最低兼容版本门禁提升至 `1.2.1`，确保在兄弟插件同步升级前优先使用自带的 `1.2.1` 控制器；`offload_status` 响应新增 `chat_session_mode` 与 `auto_delete_standard_chat` 字段以便实时核查当前模式。

## [1.2.0] - 2026-12-19

### 变更与增强（主窗口单窗排队与无弹窗复用）
- **主窗口单窗复用**：控制器新增 `ensurePrimaryMainWindow` 函数，替代原有的“新窗口（New Window）”建窗路径。在后台执行任务时，插件仅复用 `Gemini.app` 现有主窗口，不再在桌面创建独立辅助小窗口。同时，`closeWorkerWindowSafely` 函数增加了侧边栏检测保护，防止在窗口清理阶段误关带有侧边栏的主窗口。
- **跨进程与进程内单窗排队**：`run-temp-chat`、`run-canvas` 与 `run-deep-research` 命令在等待模型回复以及恢复默认模型期间，全程持有跨进程文件锁 `ax_ui.lock`。此外，`OffloadEngine` 类新增了进程内线程锁 `_inproc_window_lock`，使 3 路并发审查、6 路并发核验以及跨插件调用按先进先出（FIFO）顺序排队复用同一主窗口，从而防止内容串台与排队等待导致的子进程超时。
- **主窗口临时对话激活与中文模型名称解析**：当主窗口停留在历史对话或任务槽位视图时，`activateFreshTemporaryChat` 函数会先将界面切换回新对话状态，再点击 `tempChat_button` 按钮，并在任务完成后将界面恢复至新对话页。`normalizeModelTokens` 函数新增了中文元素名称（“碳”、“氖”、“氢”、“氦”）与 `helium` 模型家族的映射规则。`run-canvas` 命令补充了 `chat.failedTurnErrorView`（`code=18`）服务端错误卡片的早期检测逻辑。
- **共享原生控制器版本门禁提升**：`SubagentsBridge` 将兄弟插件 `gemini-app-subagents` 共享控制器的最低兼容版本要求提升至 `1.2.0`。当本机未安装兄弟插件或兄弟插件版本低于 `1.2.0` 时，插件优先调用自带的 `bin/gemini-ax-offload` 控制器；待兄弟插件升级对齐后，系统自动恢复共享调用。

## [1.1.0] - 2026-12-19

### 修复（基于 macOS 真机 `Gemini.app` 端到端实测）
- **排除迷你浮窗并识别侧边栏窗口**：`getStandardWindows` 函数将窗口筛选条件限定为 `AXStandardWindow`，防止将无侧边栏的 Mini Chat（`AXDialog`）识别或误关为标准窗口。控制器新增 `hasSidebarCapability` 与 `ensureSidebarWindow` 函数，使 `prepare-task-pool`、`dispatch-task-slot` 与 `poll-task-slot` 命令始终定位至带有侧边栏的主窗口。
- **无焦点临时对话激活与窗口定位**：控制器新增 `setAppMainWindowQuietly` 函数，通过设置应用内 `kAXMainAttribute` 属性切换目标窗口而不抢占系统前台焦点。`activateFreshTemporaryChat` 函数优先在目标窗口内部直接点击 `tempChat_button`，从而避免后台多窗口场景下的菜单串台，并确保临时对话不写入历史记录列表。
- **回答完成判定、噪声过滤与轮次隔离**：控制器以内容区新增的 `copy-button` 数量作为助手回复完成信号，默认采集 `AXStaticText` 节点文本，并过滤用户提问 `AXHeading`、窗口对话标题以及底部免责声明。同时，控制器移除了容易误过滤模板化回复的 `promptTrimmed.contains` 子串匹配逻辑，并新增 `extractLatestAssistantTurn` 函数，确保在检测到新一轮提问标题后不会回退抓取上一轮历史文本。
- **服务端回合错误卡片处理与诊断透传**：控制器新增 `inspectFailedTurnError` 函数，用于检测 `chat.failedTurnErrorView` 错误卡片（例如错误码 `1076`）。在 `dispatch-task-slot` 阶段确认当前不存在工具确认卡时，控制器自动点击“返回”按钮清理遗留报错卡片以恢复槽位可用状态；在 `poll-task-slot` 与 `run-temp-chat` 阶段遇到此类报错时，控制器直接返回 `code=18` 并透传服务端错误信息，避免误判为安全门禁拦截。此外，`prepare-task-pool` 命令新增了对可选 `--model` 参数及报错换模型重试的支持。
- **共享二进制版本校验与 MCP 退出等待**：`SubagentsBridge.probe_ax_binary_capabilities` 函数增加了兄弟控制器版本号校验（在 `1.1.0` 版本中设定最低版本门禁为 `1.1.0`）。`bin/gemini-offload-mcp` 将标准输入流关闭（EOF）后的工作线程等待超时上限调整为 `300` 秒。

## [1.0.0] - 2026-12-19

### 新增
- **30 条功能分流规则引擎（`lib/rules_catalog.py` 与 `lib/router.py`）**：提供覆盖 `R01` 至 `R30` 的规则目录与分类器，支持 `/deep-research` 四项本地边界动态路由、四级代码审查准入门禁、CoreAI 数学异构双轨盲拍对拍、多模态截图与大文件只读精读、Canvas `.tex` 与 `.html` 源码提取，以及 `Hydrogen` 文本润色流水线。
- **无焦点原生 Swift AX 控制器（`src/ax_offload_helper.swift`）**：实现了基于模型家族与思考档位（`family + tier`）的精确匹配逻辑，避免了仅按子串匹配造成的思考深度偏差；支持通过 `open -gj -b com.google.GeminiMacOS` 在后台静默启动 `Gemini.app`；提供原生 Deep Research 两段式控制（`plan`、`confirm` 与 `auto`）及 Canvas 源码提取命令（`run-canvas`）；在安装有 `gemini-app-subagents` 时共享 `ax_ui.lock` 文件锁与任务槽位租约池，在未安装时独立运行。
- **非侵入式 `/deep-research` 前置拦截钩子（`hooks/pre_tool_guard.py`）**：在插件启用状态下，钩子依据四项本地耦合边界将纯公网课题引导至 `Gemini.app`；在插件关闭后，系统自动恢复原有的本地执行流程。
- **非阻塞并发 MCP 服务（`bin/gemini-offload-mcp`）与同构 CLI（`bin/gemini-offload`）**：对外提供 6 个扁平化 Schema 的 MCP 工具，并维护用于记录分流次数与估算节省 Token 数的本地账本。
- **开源发布脱敏审计与 macOS CI 流水线**：提供 `scripts/release_audit.py` 审计脚本与 `.github/workflows/ci.yml` 自动化检查流程。
