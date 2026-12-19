# 更新日志（Changelog）

本项目遵循 [语义化版本（Semantic Versioning）](https://semver.org/lang/zh-CN/)。

## [1.2.0] - 2026-12-19

### 变更与增强（零桌面弹窗 · 主窗口单窗排队架构）
- **全程仅复用 `Gemini.app` 主窗口（100% 永不新建小窗口）**：新增 `ensurePrimaryMainWindow`，全面替代原有默认触发 `新窗口 / New Window` 的独立小窗建窗路径，彻底消除后台调用时在桌面弹出独立小窗口抢占界面的问题；强化 `closeWorkerWindowSafely` 永不关闭带侧边栏主窗口。
- **单主窗口全程持锁排队防冲撞**：`run-temp-chat`、`run-canvas`、`run-deep-research` 改为在整轮等待回答与恢复原模型期间全程持有跨进程 `ax_ui.lock`（并在 `OffloadEngine` 增设进程内 `threading.Lock` 排队），确保多路并发（3 路盲审 / 6 路双盲 / 跨插件并发）严格 FIFO 排队复用同一主窗口、零串台且不挤占单路子进程超时。
- **主窗口临时对话激活与中文模型名增强**：`activateFreshTemporaryChat` 在主窗口停留在历史对话或任务槽位时先回到新对话对话态再直点 `tempChat_button`，完成后自动清屏回新对话页；`normalizeModelTokens` 新增中文元素名映射（碳/氖/氢/氦）与 `helium` 家族匹配；`run-canvas` 同步补齐 `chat.failedTurnErrorView` (`code=18`) 早退检测。
- **共享二进制版本门禁升至 `>= 1.2.0`**：确保兄弟插件 `gemini-app-subagents` 同步升至 `1.2.0` 前本机优先使用零弹窗的自带控制器，升级对齐后自动恢复共享。

## [1.1.0] - 2026-12-19

### 修复（基于 macOS 真机 `Gemini.app` 端到端实测）
- **排除 Mini Chat (`AXDialog`) 混入标准窗口与侧边栏任务窗分流**：`getStandardWindows` 严格限定 `AXStandardWindow`，防止无侧边栏迷你浮窗误用或误关标准窗；新增 `hasSidebarCapability` 与 `ensureSidebarWindow`，使 `prepare-task-pool`、`dispatch-task-slot` 与 `poll-task-slot` 始终定位带侧边栏的完整主窗口。
- **无痕临时对话精准激活与后台菜单路由**：新增 `setAppMainWindowQuietly`（应用内 `kAXMainAttribute` 不抢前台焦点）与 `activateFreshTemporaryChat`（优先直点目标窗口内 `tempChat_button`），杜绝后台多窗口菜单串台与临时对话落入历史记录。
- **`copy-button` 回答完成铁锚点、噪声剔除与跨轮防串台**：以内容区 `copy-button` 新增计数作为回答完成真信号，默认采集 `AXStaticText` 排除用户提问 `AXHeading`、窗口对话标题与底部免责声明，移除误杀模板化回答的 `promptTrimmed.contains` 子串过滤；新增 `extractLatestAssistantTurn` 保证在检测到新提问头后绝不回退抓取上一轮历史片段。
- **服务端回合错误卡片（如 `1076`）自愈解锁与精准诊断**：新增 `inspectFailedTurnError` 检测 `chat.failedTurnErrorView`，在 `dispatch-task-slot` 确认非工具确认卡时自动点“返回”清理上一轮遗留报错卡片解除槽位死锁，在 `poll-task-slot` 与 `run-temp-chat` 返回 `code=18` 透传服务端真实错误（避免误报安全门禁拦截），并在 `prepare-task-pool` 支持可选 `--model` 与报错换模重试清理。
- **共享二进制最低版本门禁 & MCP 长连接收尾**：`SubagentsBridge.probe_ax_binary_capabilities` 校验兄弟二进制版本 `>= 1.1.0`；`bin/gemini-offload-mcp` EOF 工作线程收敛超时放宽至 `300s`。

## [1.0.0] - 2026-12-19

### 新增
- **30 条精细化分流规则引擎（`lib/rules_catalog.py` + `lib/router.py`）**：完整覆盖 `/deep-research` 四边界动态路由、四级代码审查准入（`<=300` 行 3 路盲审 / 跨文件只读预筛 / 保留合入终审与 16 路重审）、CoreAI 数学异构双轨盲拍、多模态截图/大文件只读精读、Canvas `.tex`/`.html` 源码提取与 `Hydrogen` 去 AI 腔润色流水线。
- **无焦点原生 Swift AX 控制器（`src/ax_offload_helper.swift`）**：
  - 修复 `modelMatchesTarget` 子串误判缺陷，实现 `family + tier` 精确思考档位匹配；
  - 支持 `open -gj -b com.google.GeminiMacOS` 后台无焦点静默拉起；
  - 新增对话模式原生 `Deep Research` 两段式控制（`plan` / `confirm` / `auto`）与右侧 `Canvas` 源码提取（`run-canvas`）；
  - 与 `gemini-app-subagents` 共享 `ax_ui.lock` 与任务槽位租约池（无兄弟插件时自动无缝独立运行）。
- **零侵入 `/deep-research` `PreToolUse` Hook（`hooks/pre_tool_guard.py`）**：插件开启自动按四项物理硬边界截流纯公网课题，关闭插件即刻无感退回原装本地工作流。
- **并发非阻塞 MCP Server（`bin/gemini-offload-mcp`）与同构 CLI（`bin/gemini-offload`）**：暴露 6 个扁平化 Schema 工具与省额度统计账本。
- **开源脱敏审计与 macOS GitHub Actions CI（`scripts/release_audit.py` + `.github/workflows/ci.yml`）**。
