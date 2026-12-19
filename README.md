# Gemini App Offload (`gemini-app-offload`)

[English Documentation](README.en.md)

**合规、无焦点、面向 macOS 的 Antigravity → `Gemini.app` 智能省额度分流插件。**

通过 macOS 原生 `AXUIElement` 后台控制本机正版 `/Applications/Gemini.app`，依据 **30 条精细化分流规则（`#01~#30`）**，将纯公网深度调研、编码前架构挑刺、自包含小 Diff 盲审、CoreAI 数学异构双轨对拍、截图 OCR 防破缓存、大文档只读精读、LaTeX/HTML Canvas 源码提取及写作润色自动分流至 `Gemini.app` 独立的消费端订阅额度，显著降低 Antigravity 5 小时 / 每周配额消耗。

## 核心特性

- **100% 合规，零反代零抓包**：严守 Google 用户守则；仅控制本机已登录正版 `Gemini.app`（`com.google.GeminiMacOS`），不暴露任何外部反代端口，不提取 Cookie/OAuth，不修改应用二进制。
- **插件级 `/deep-research` 零侵入路由（#01/#02/#03）**：通过 `PreToolUse` Hook 动态识别 4 项物理硬边界（私有鉴权 MCP / 本地源码与二进制逆向 / 离线权威库 / 强制本地指令）；纯公网课题自动分流至 `Gemini.app` 原生 Deep Research（两段式 `Research Plan` 核对 + Canvas 提取）或 6 路正反双盲证伪池；**关闭插件即刻无感退回原装本地工作流**。
- **修复级精确思考档位选择**：Swift 原生控制器内置 `family + tier` 精确模型匹配（支持 `Carbon High`/`Carbon`/`Neon High`/`Hydrogen`），彻底杜绝子串误判导致卡在错误思考深度的问题，并支持 `open -gj` 后台无焦点静默拉起。
- **四级代码审查硬边界（#04/#05）**：自动放行编码前挑刺与 `<=300` 行自包含小 Diff 3 路 `Carbon High` 防过度审查盲审、跨文件只读初审预筛；**硬拦截**任何常规结案与 Fork 合入 `main` 终审，强制留归 Antigravity 本地 `code-reviewer`。
- **三大防幻觉硬红线 + 护额分级回退**：
  - `#16` 数学异构对拍：物理盲拍隔离轨道 A 代码、`dim<=16, steps<=50, rtol<=1e-6` 小尺度门禁、超时/最多 2 轮纠偏/输出字节三重熔断；
  - `#28` 文献清洗：严禁裸编或盲猜 DOI；
  - `#29` 法律文书：涉中国法条强制要求注入经本地离线法条库核验的原文；
  - 配额耗尽护额回退：`< 2,000 tokens` 微小任务允许无感退回 AGY，`>= 2,000 tokens` 或重型任务一律暂停请示用户。
- **与 `gemini-app-subagents` 无缝共享锁池 + 独立自包含**：若本机已安装兄弟插件 `gemini-app-subagents`，自动共用 `ax_ui.lock`、`task_pool.json`、`slot_leases.json` 与 `safety_gate`；未安装时 100% 独立运行。

## 快速安装（macOS）

要求：macOS 14+、Xcode Command Line Tools（`swiftc`）、正版 `/Applications/Gemini.app`、系统 `/usr/bin/python3`（3.9+，零第三方 Python 依赖）。

```bash
git clone https://github.com/TrustedInstaller64/gemini-app-offload.git
cd gemini-app-offload
bash install.sh
```

安装脚本会自动将插件同步至 `~/.gemini/config/plugins/gemini-app-offload/` 并在目标目录现场编译原生无焦点二进制 `bin/gemini-ax-offload`。

运行健康诊断：

```bash
bash ~/.gemini/config/plugins/gemini-app-offload/scripts/doctor.sh
```

## 暴露的 6 个 MCP 工具（`gemini-app-offload_offload`）

1. `offload_route_decide`：零开销判定任务规则（`#01~#30`）、推荐通道、模型与本地保留边界。
2. `offload_execute`：统一执行临时对话、双段流水线（`Neon High -> Hydrogen`）、6 路批量还原、Canvas 源码提取与只读任务槽位。
3. `offload_deep_research`：公网深度调研（`native` 两段式 `plan`/`confirm`/`auto` + Canvas 提取，或 `dual_blind` 6 路正反证伪）。
4. `offload_review`：代码预审与架构挑刺（强制四级准入校验，合入终审自动拦回本地）。
5. `offload_math_crosscheck`：CoreAI / 大型数值异构双轨盲拍对拍引擎。
6. `offload_status`：查询 AX 健康度、兄弟插件共享锁桥接状态与累计节省的 Antigravity Token 账本。

## 卸载

```bash
bash uninstall.sh
```

详见 [30 条规则总矩阵](skills/gemini-offload/references/rules-30-matrix.md)、[一次性权限配置指南](skills/gemini-offload/references/setup-always-allow.md) 与 [安全与合规声明](SECURITY.md)。
