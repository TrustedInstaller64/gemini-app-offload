# 更新日志（Changelog）

本项目遵循 [语义化版本（Semantic Versioning）](https://semver.org/lang/zh-CN/)。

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
