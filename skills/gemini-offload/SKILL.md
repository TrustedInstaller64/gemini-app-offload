---
name: gemini-offload
description: >-
  将 Antigravity 对话中的 30 类非核心编码辅助任务（公网 /deep-research、架构挑刺与小 Diff 盲审、
  数学异构双轨对拍、截图 OCR 防破缓存、超大 PDF/日志只读精读、LaTeX/HTML Canvas 源码提取与
  Hydrogen 润色去 AI 腔）合规无焦点分流至本机 macOS Gemini.app，以降低 Antigravity 配额消耗。
---

# Gemini App 智能省额度分流（`gemini-app-offload`）

本技能是 `gemini-app-offload` 插件的操作手册。完整 30 条精细化分流映射表与防幻觉边界见 [rules-30-matrix.md](references/rules-30-matrix.md)，一次性“关联文件夹与始终允许”权限配置见 [setup-always-allow.md](references/setup-always-allow.md)。

## 适用场景与工具映射

遇到以下任一场景时，直接调用 MCP 服务 `gemini-app-offload_offload`（不确定归属时可先调用零外部开销的 `offload_route_decide`）：

| 工具名 | 适用场景 | 对应规则 |
| :--- | :--- | :--- |
| `offload_route_decide` | 不确定是否应分流、需确认规则号、模型档位或本地保留边界 | `#01~#30` |
| `offload_deep_research` | 纯公网全景综述（`strategy="native"` 默认 `phase="auto"` 一键自动点击「开始研究」并回收完整报告；仅用户要求先审计划时传 `plan` 后 `confirm`）或政策与争议 6 路正反证伪（`strategy="dual_blind"`） | `#01`, `#02`, `#03` |
| `offload_review` | 编码前方案挑刺、`<=300` 行自包含小 Diff 3 路 `Carbon High` 盲审，或跨文件开发中途只读预筛（合入终审拦截回 AGY `code-reviewer`） | `#04`, `#05` |
| `offload_math_crosscheck` | CoreAI 与大型数值计算的异构双轨盲拍校验（轨道 A 基准与 Gemini 轨道 B 独立验证，小尺度 `rtol<=1e-6`、最多 2 轮熔断） | `#16` |
| `offload_execute` | 浅层侦察、报错预诊、单测或样板或正则或 SQL 或跨语言草拟、逆向伪代码 6 路还原、截图 OCR 与 UI 审计、大文档与日志只读精读、Canvas `.tex`/`.html` 提取、`Hydrogen` 润色与降 AI 痕迹 | `#06~#15`, `#17~#30` |
| `offload_status` | 检查 `Gemini.app` AX 就绪度、与 `gemini-app-subagents` 的共享锁及槽位桥接状态、累计节省 Token 统计 | 运维诊断 |

## 标准执行流

1. **检查口头覆盖**：如果用户明确指示“本地跑 / 用 AGY 跑”，保留在本地执行；如果用户明确指示“丢给 Gemini 跑”，走分流执行。
2. **原生 Deep Research 默认一键自动开跑（#02）**：
   - 默认推荐直接调用 `offload_deep_research(topic=..., strategy="native", phase="auto")`（或省略 `phase`），系统在研究计划生成后自动点击「开始研究」并从 Canvas 回收完整长报告；
   - 仅在用户明确要求先审阅或修改研究计划时，才改用两段式：先调 `phase="plan"` 获取 `Research Plan` 与 `conv_id`，核对无偏差后再调 `phase="confirm"` 开跑（需修订时附带 `edit_plan_prompt`）。
3. **分级回退与错误处置**：
   - 如果返回 `fallback_action == "allow_agy_local_micro_fallback"`（估算 `< 2,000 tokens`），由 AGY 本地兜底完成；
   - 如果返回 `fallback_action == "pause_and_ask_user"`（`>= 2,000 tokens` 或重型任务），暂停执行并询问用户是等待配额刷新还是改用 Antigravity 配额。
4. **防幻觉前置检查**：
   - 规则 #28（文献清洗）：仅允许格式化已有条目，不得让 Gemini 补全或核验未知 DOI；
   - 规则 #29（中国法律文书）：先由本机 `query_cn_law.py` 提取权威原文并传入 `verified_law_articles`，再调用 `offload_execute`。
