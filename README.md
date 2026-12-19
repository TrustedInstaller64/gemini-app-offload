# Gemini App Offload (`gemini-app-offload`)

[English Documentation](README.en.md)

`gemini-app-offload`（版本 `1.2.1`）是一款面向 macOS 的 Antigravity 插件，用于将符合条件的辅助任务分流至本机已安装并登录的 `/Applications/Gemini.app`。

该插件通过 macOS 原生 `AXUIElement` 辅助功能接口在后台控制 `Gemini.app`（`com.google.GeminiMacOS`），依据 30 条精细化分流规则（`R01`~`R30`）将纯公网深度调研、编码前架构挑刺、自包含小规模 Diff 盲审、数学异构双轨对拍、截图视觉审计与 OCR、本地大文档只读精读、Canvas 源码提取以及文本润色等任务交由 `Gemini.app` 的独立消费端订阅额度执行，同时将核心业务编码与合入终审保留在 Antigravity 本地。

## 核心机制与合规边界

`gemini-app-offload` 在设计上遵循 Google 用户守则与最小权限原则：

- **纯桌面端辅助功能自动化**：插件仅通过 macOS 原生 `AXUIElement` API 与本机已安装的官方 `/Applications/Gemini.app`（`com.google.GeminiMacOS`）交互，并受系统“辅助功能”授权门禁约束。
- **零反代与零凭证提取**：插件不开启任何 HTTP 或 OpenAI 兼容反代端口，不拦截网络流量，不读取浏览器或应用的 Cookie、Keychain 或 OAuth 凭证，也不修改 `Gemini.app` 应用二进制文件或注入动态库。
- **零第三方 Python 依赖**：核心编排器、路由模块、钩子脚本与 MCP 服务端仅使用 macOS 系统 `/usr/bin/python3`（3.9 及以上版本）标准库运行，不引入外部 Python 运行时依赖。

## 关键架构特性（`v1.2.1`）

### 1. 单主窗口复用、双层锁排队与可还原普通对话模式

- **标准窗口过滤**：Swift 控制器中的 `getStandardWindows` 函数仅匹配 `AXRole == "AXWindow"` 且 `AXSubrole == "AXStandardWindow"` 的标准窗口，自动排除 `AXDialog` 类型的迷你浮窗。
- **主窗口复用与静默启动**：`ensurePrimaryMainWindow` 函数全程复用带有侧边栏的 `Gemini.app` 主窗口，不调用新建窗口菜单创建独立辅助窗口。当 `Gemini.app` 尚未运行且 `config/settings.json` 中的 `auto_launch_gemini_app` 为 `true`（默认启用）时，控制器通过 `/usr/bin/open -g -j -b com.google.GeminiMacOS` 在后台静默启动应用；如果窗口定位过程中发生焦点偏移，控制器会自动恢复原先的前台应用。
- **可还原普通对话与新建会话自动清理**：为规避当前 `Gemini` 临时对话忽略所选模型并回退为 `Auto` 路由的上游行为，插件在 `config/settings.json` 中默认设置 `"chat_session_mode": "standard"` 与 `"auto_delete_standard_chat": true`。在该模式下，原生控制器开启空白普通对话以确保所选模型与思考档位生效，并在提取回答后依据侧边栏发送前后的会话差集自动删除本次新建的单条分流对话，不触碰其他历史记录。待上游行为修复后，用户只需将 `chat_session_mode` 改回 `"temporary"`（或通过 `local.json`、`GEMINI_OFFLOAD_CHAT_MODE=temporary` 或 CLI `--chat-mode temporary` 覆盖）即可恢复临时对话模式。
- **双层互斥排队**：Python 侧的 `OffloadEngine` 类通过进程内 `_inproc_window_lock`（`threading.Lock`）对多线程并发分流请求执行内存排队，随后再启动子进程。Swift 侧控制器通过跨进程 `flock` 全程持有 `~/.cache/gemini-app-subagents/ax_ui.lock`（支持通过环境变量 `GEMINI_SUBAGENT_STATE_DIR` 覆盖），依次覆盖对话激活、模型切换、提示词发送、回答读取、原模型恢复、可选新建会话删除与主窗口新对话复位全过程；在常规收尾阶段，控制器仅将主窗口重置为空白新对话页，而不关闭主窗口。

### 2. 精确模型匹配与兄弟插件协同

- **中英文模型族与思考档位匹配**：Swift 原生控制器支持中英文模型族（`carbon`/`碳`、`neon`/`氖`、`hydrogen`/`氢`、`helium`/`氦`、`auto`、`pro`、`flash`、`ultra`）及思考档位（`xhigh`、`high`、`medium`、`low`、`default`，对应中文“极高/超高/最高”、“高”、“中”、“低/标准”、“自动”）的精确解析。在对话模式下，请求 `high`、`medium` 或 `xhigh` 时控制器校验档位严格相等，避免“Carbon 高”误匹配为“Carbon”标准档；在任务模式下，由于服务端固定标准思考深度，控制器按模型族一致判定匹配。
- **与 `gemini-app-subagents` 共享或独立运行**：如果本机已安装兄弟插件 `gemini-app-subagents`（支持通过 `GEMINI_SUBAGENTS_DIR` 指定路径），且其 `bin/gemini-ax-subagent` 支持全部 6 个必需子命令（`run-temp-chat`、`run-deep-research`、`run-canvas`、`dispatch-task-slot`、`poll-task-slot`、`test-model-match`）并且版本号不低于 `1.2.1`，则默认优先共享该控制器（也可通过 `GEMINI_OFFLOAD_AX_BIN` 手动覆盖），并与之共用 `~/.cache/gemini-app-subagents` 目录下的 `ax_ui.lock`、`pool.lock`、`task_pool.json`、`slot_leases.json` 与 `safety_gate`（由本插件传入 `writable=False`）。如果本机未安装该兄弟插件或其版本低于 `1.2.1`，本插件自动使用自带的 `bin/gemini-ax-offload` 与内置只读审计逻辑独立运行。

### 3. `/deep-research` 动态路由钩子（`R01`~`R03`）

`hooks.json` 注册了针对 `run_workflow` 的 `PreToolUse` 钩子（`hooks/pre_tool_guard.py`）。当工作流调用 `deep_research.py` 时，钩子按以下四项本地耦合边界进行判定：

1. 是否涉及私有鉴权 MCP 工具（如私有代码仓、Sentry 告警、个人邮件、日历、云盘或内部工单）；
2. 是否涉及本机工作区源码、二进制逆向分析或本地及 SSH 命令实测；
3. 是否涉及本机离线权威数据库或本地核验脚本（如离线法条库、本地 DuckDB 或 DOI 核验脚本）；
4. 是否传入 `force_local: true` 参数或包含口头强制本地指令（如“本地跑”、“不要分流”）。

如果命中上述任一边界，钩子返回 `allow` 放行本地执行。如果属于纯公网调研课题，钩子返回 `deny` 并引导改调 `offload_deep_research`（广域综述推荐 `native` 两段式 `Research Plan` 核对与 Canvas 报告提取，政策或争议核查推荐 `dual_blind` 6 路正反盲证）。当用户在 Antigravity 中关闭本插件时，该钩子随之卸载并恢复原有本地工作流；钩子在遇到意外解析异常时采用 fail-open 策略输出 `{}`，不会阻塞正常工具调用。

### 4. 四级代码审查边界、防幻觉门禁与配额回退

- **四级代码审查门禁（`R04`/`R05`）**：编码前架构挑刺与行数不超过 `300` 行的自包含小 Diff 放行至 3 路 `Carbon High` 盲审集群（附带防过度审查校准准则）；跨本地多文件开发中途初审预筛放行至只读任务槽位（标记 `advisory_only: true`）。任何超过 `300` 行的 Diff 审查、常规结案审查、Fork 合入 `main` 终审与大型跨模块重构审查均被拦截，保留在 Antigravity 本地执行。
- **防幻觉门禁（`R16`/`R28`/`R29`）**：规则 `R16` 对数学双轨对拍实施轨道 A 源码物理隔离、小尺度门禁（`dim <= 16`、`steps <= 50`、`rtol <= 1e-6`）与最多 `2` 轮纠偏熔断；规则 `R28` 不允许模型凭记忆查找或补全未知 DOI；规则 `R29` 在涉及中国法律法规时要求注入经本地离线法条库核验的条文原文。
- **配额耗尽分级回退**：当触发短时间限流时，引擎按 `5s -> 15s -> 45s` 执行退避重试；当确认配额耗尽时，引擎优先尝试同级备选模型。如果同级模型均已耗尽，仅估算总 Token 数低于 `2000` 的非重型单步文本任务会返回 `allow_agy_local_micro_fallback`，其余重型通道或高 Token 估算任务均返回 `pause_and_ask_user` 并暂停等待用户决策。

## 系统要求与安装

### 运行环境要求

- macOS 14 或更高版本，已安装 Xcode Command Line Tools（提供 `swiftc` 编译器）。
- 本机已安装并登录个人账号的 `/Applications/Gemini.app`（`com.google.GeminiMacOS`），且已在系统“隐私与安全性 -> 辅助功能”中为宿主运行环境授予权限。
- 系统自带 `/usr/bin/python3`（3.9 及以上版本）。

### 安装与初始化

```bash
git clone https://github.com/TrustedInstaller64/gemini-app-offload.git
cd gemini-app-offload
bash install.sh
```

`install.sh` 支持以下参数：

- `--target <目录>`：指定安装目录（默认为 `~/.gemini/config/plugins/gemini-app-offload`）。脚本会拒绝根目录、用户主目录或插件总目录等危险路径，并在目标目录非空时校验 `plugin.json` 中的 `name` 字段是否为 `gemini-app-offload`。
- `--dry-run`：仅输出部署计划，不执行文件同步与编译。
- `--skip-build`：仅同步源码与配置，跳过目标目录的 Swift 控制器编译。

如需单独编译原生控制器或预建只读任务槽位池，可以运行 `scripts/setup.sh`：

```bash
bash ~/.gemini/config/plugins/gemini-app-offload/scripts/setup.sh --compile-only
bash ~/.gemini/config/plugins/gemini-app-offload/scripts/setup.sh --prepare-pool --mount-dir /path/to/workspace --count 6
```

运行健康诊断脚本 `scripts/doctor.sh`（支持 `--ci-smoke` 跳过本机 GUI 探测与 `--json` 输出结构化摘要）：

```bash
bash ~/.gemini/config/plugins/gemini-app-offload/scripts/doctor.sh
```

### 卸载

```bash
bash uninstall.sh [--target <目录>] [--purge-state] [--dry-run]
```

`uninstall.sh` 同样会在校验 `plugin.json` 归属后才删除目标目录；传入 `--purge-state` 参数时会一并清理 `~/.cache/gemini-app-offload` 统计与临时运行目录。

## 入口说明

### 1. MCP 工具（服务名 `offload`）

插件通过 `mcp_config.json` 启动 `bin/gemini-offload-mcp`（JSON-RPC 2.0 stdio 服务），在 Antigravity 中以 `gemini-app-offload_offload` 暴露以下 6 个工具：

| 工具名 | 用途说明 |
| :--- | :--- |
| `offload_route_decide` | 以零外部调用开销判定任务归属（`R01`~`R30` 或保留在 Antigravity 本地），返回推荐通道、目标模型与本地保留边界。 |
| `offload_execute` | 通用分流执行器，用于调度临时对话、双段流水线（`Neon High -> Hydrogen`）、6 路批量逆向还原、Canvas 源码提取与只读任务槽位。 |
| `offload_deep_research` | 规则 `R01`/`R02`/`R03` 公网深度调研执行器，支持 `auto`、`native`（`plan`/`confirm`/`auto`）与 `dual_blind`（6 路正反证伪）。 |
| `offload_review` | 规则 `R04`/`R05` 代码预审与方案挑刺入口，校验四级审查边界并将合入终审拦截回本地。 |
| `offload_math_crosscheck` | 规则 `R16` 数学异构双轨盲拍对拍引擎，支持注入本地基准值或通过 Python 与 MATLAB（本地或 SSH）运行轨道 A。 |
| `offload_status` | 查询 `Gemini.app` 无障碍健康度、兄弟插件共享锁与槽位桥接状态以及累计节省 Token 账本。 |

### 2. 同构命令行工具（`bin/gemini-offload`）

`bin/gemini-offload` 提供与 MCP 服务同构的 8 个本地子命令：

- `decide <task_text> [--hint ...] [--diff-lines N] [--has-images] [--rule Rxx]`：判定任务所属分流规则。
- `exec --prompt <文本> [--rule Rxx] [--dir <目录>] [--law-articles ...] [--law-keywords ...] [--timeout-sec N]`：执行通用分流任务。
- `deep-research --topic <课题> [--strategy auto|native|dual_blind] [--phase auto|plan|confirm] [--conv-id <ID>] [--edit-plan <文本>] [--force-local]`：执行公网深度调研。
- `review [--file <文件> | --content <正文>] [--stage plan_critique|small_diff|mid_dev_prescreen|final|pre_merge|heavy_refactor] [--diff-lines N] [--dir <目录>]`：执行代码预审或方案挑刺。
- `math-crosscheck --spec <定义> --params-json <JSON> [--track-a-json <JSON>] [--ssh-host <别名>]`：执行异构双轨数学盲拍对拍。
- `status [--no-ax]`：查看插件健康度、桥接状态与省额统计账本。
- `rules`：列出全部 30 条精细化分流规则摘要。
- `setup-guide`：打印 `Gemini.app` 关联文件夹与权限配置指南。

## 配置与状态目录

- **默认配置**：`config/settings.json` 定义共享状态目录、对话模式开关（`chat_session_mode` 默认 `"standard"`、`auto_delete_standard_chat` 默认 `true`）、并发上限（默认 `6`）、超时时长、退避序列（`[5, 15, 45]`）、微任务回退阈值（`2000` tokens）、Diff 行数上限（`300` 行）及防幻觉门禁参数。
- **私有本地覆盖**：用户可在 `~/.config/gemini-app-offload/local.json`（或通过 `GEMINI_OFFLOAD_LOCAL_CONFIG` 指定路径）中覆盖本地配置；对话模式与自动删除行为支持通过 `GEMINI_OFFLOAD_CHAT_MODE` 与 `GEMINI_OFFLOAD_AUTO_DELETE_CHAT` 环境变量覆盖，数学对拍远端主机别名可通过 `GEMINI_OFFLOAD_MATH_SSH_HOST` 指定，避免写入仓库文件。
- **运行状态目录**：运行日志、临时提示词文件与统计账本 `stats.json` 保存在 `~/.cache/gemini-app-offload`（或 `GEMINI_OFFLOAD_STATE_DIR`）。

## 延伸阅读

- [30 条规则总矩阵](skills/gemini-offload/references/rules-30-matrix.md)
- [一次性权限配置指南](skills/gemini-offload/references/setup-always-allow.md)
- [贡献与本地验证指南](CONTRIBUTING.md)
- [安全策略与 Google 用户守则合规声明](SECURITY.md)
