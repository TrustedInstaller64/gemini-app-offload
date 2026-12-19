# 30 条精细化功能分流规则总矩阵（`#01 ~ #30`）

> 本表是 `lib/rules_catalog.py` 与 `lib/router.py` 的权威文档映射。其中：
> - **对话模式 / 临时对话**支持完整思考档位（`Carbon High` / `Neon High` / `Carbon` / `Hydrogen`）；
> - **任务模式（Remy）**服务端固定标准思考深度（`think=1`），支持 `Carbon` / `Hydrogen` / `Neon`，且本插件默认强制 `allow_write=false`（只读沙盒，代码编写留在 Antigravity 本地）。

| 编号 | 规则 ID | 场景 | 目标通道 | 首选模型与档位 | 本地保留边界 / 防幻觉门禁 |
| :---: | :--- | :--- | :--- | :--- | :--- |
| #01 | `R01` | `/deep-research` 命令动态路由拦截 | `router`（`PreToolUse` Hook） | 自动判定 | 命中私有鉴权 MCP、本机源码/逆向、离线权威库或强制本地指令时放行 AGY 本地；关闭插件自动退回原装 |
| #02 | `R02` | 公网广域全景摸底 / 竞品横评 / 文献综述 | `deep_research_native` | `Carbon High` + 研究芯片 + Canvas | 两段式 `plan` → AGY 1 秒核对 `Research Plan` → `confirm` 开跑提取 Canvas |
| #03 | `R03` | 纯公网政策条款 / 配额弃用 / 争议事实证伪 | `temp_chat_blind_6x` | 6 路并发 `Carbon High` | 正反双盲（Confirm + Contradict）独立投票，仅采信交叉证实事实 |
| #04 | `R04` | 编码前架构挑刺 & 自包含小 Diff（`<=300` 行）盲审 | `temp_chat_review_3x` | 3 路并发 `Carbon High` | 注入防过度审查校准；常规结案与 Fork 合入 `main` 终审留 AGY `code-reviewer`，重型大改留 AGY 16 路集群 |
| #05 | `R05` | 跨本地多文件开发中途初审预筛 / 历史静态走查 | `task_readonly` | 任务 `Carbon` | `advisory_only=true`，仅作预筛参考，严禁替代合入终审 |
| #06 | `R06` | 表层与广度只读代码仓侦察（`quick / medium`） | `task_readonly` | 任务 `Carbon` | 深层调用链与并发根因留 AGY `claude-explore` |
| #07 | `R07` | 报错堆栈 / 编译失败 / CI 长日志根因预诊 | `temp_chat_single` | `Carbon High` | 真实代码修复与测试复跑留 AGY 本地 |
| #08 | `R08` | 单元测试与边界对抗测试矩阵草拟 | `temp_chat_single` | `Carbon High` | 回传 AGY 落盘并实机运行验证 |
| #09 | `R09` | 编码前微架构推演、接口契约与状态机权衡 | `temp_chat_single` | `Neon High` | 对比 2~3 套备选方案，不直接改源码 |
| #10 | `R10` | 强类型样板生成（JSON/OpenAPI → TS/Pydantic/Swift）与 Mock 数据 | `temp_chat_single` | `Carbon High` | 回传 AGY 集成并做类型检查 |
| #11 | `R11` | 复杂正则 / SQL / `jq` / `awk` 推导与边界验算 | `temp_chat_single` | `Carbon High` | 含反例边界用例，回传本地实测 |
| #12 | `R12` | 跨语言等价代码移植草拟（Py ↔ Swift ↔ TS ↔ C++/Rust ↔ MATLAB） | `temp_chat_single` | `Carbon High` | 回传 AGY 编译与单测核验 |
| #13 | `R13` | 模糊测试（Fuzzing）畸形语料与安全对抗 Payload 构造 | `temp_chat_single` | `Carbon High` | 仅构造离线测试语料，不直接攻击外部目标 |
| #14 | `R14` | 数据库 `EXPLAIN` 慢查询静态诊断与零停机迁移 SQL 草拟 | `temp_chat_single` | `Carbon High` | 真实连库执行与回滚留本地 |
| #15 | `R15` | 逆向工程反编译伪代码批量语义还原 | `temp_chat_batch_6x` | 6 路并发 `Carbon High` | 动态调试与二进制分析会话留 AGY |
| #16 | `R16` | CoreAI / 大型数学运算异构双轨对拍校验 | `math_dual_track` | `Neon High` + 任务 `run_python` | 物理盲拍隔离轨道 A 代码；强制 `dim<=16, steps<=50, rtol<=1e-6`；超时/最多 2 轮纠偏/字节上限三重硬锁 |
| #17 | `R17` | Colab 开卡前显存（VRAM）离线核算与训练异常日志诊断 | `temp_chat_single` | `Neon High` / `Carbon High` | 实际开卡与算力调度留本地 Colab 规范 |
| #18 | `R18` | 截图 UI 视觉防丑审计（Anti-Slop）与报错图 OCR 纯文本中转 | `task_readonly` | 任务 `Carbon` | 仅回传结构化纯文本，防止大图片击穿 AGY `>150k` Prompt Cache |
| #19 | `R19` | 超大本地 PDF / 长音视频 / Office 文档包免上传多模态精读 | `task_readonly` | 任务 `Carbon` | 通过 `Gemini.app` 关联文件夹只读直读 |
| #20 | `R20` | 大体积日志 / JSONL / CSV 一次性清洗聚合统计 | `task_readonly` | 任务 `Carbon`（禁网 `run_python`） | 仅产出聚合摘要，不修改原始数据文件 |
| #21 | `R21` | 超长会议逐字稿 / 历史研究日志前置高信噪比压缩 | `temp_chat_single` | `Neon High` | 压缩后再喂入 AGY，延缓触发 `/compact` |
| #22 | `R22` | 第三方陌生 SDK / API 长网页抓取与最小可用示例（MWE）提炼 | `task_readonly` / `temp_chat_single` | `Carbon High` | 提炼精确签名与坑点，避免数万字原文污染主上下文 |
| #23 | `R23` | LaTeX 复杂 TikZ / 三线表 / 公式与单文件交互 HTML 原型草拟 | `chat_canvas` | `Carbon High` + Canvas | 切换 `代码 / Code` 视图无损提取 `.tex`/`.html` 源码 |
| #24 | `R24` | 写作、中英技术翻译、注释文案润色与降 AIGC 率（去 AI 腔） | `temp_chat_single` | `Hydrogen` | 保留代码块、标识符与精确数据 |
| #25 | `R25` | Git PR 描述 / CHANGELOG / 技术方案摘要提炼 | `temp_chat_pipeline` | `Neon High` → `Hydrogen` | 双段流水线：先结构化提炼再润色 |
| #26 | `R26` | 提示词工程、`SKILL.md` 与子代理 System Prompt 起草压测 | `temp_chat_pipeline` | `Neon High` → `Hydrogen` | 先搭约束骨架再去套话腔调 |
| #27 | `R27` | 学术论文审稿人挑刺（Reviewer #2）与 Rebuttal 回复信打磨 | `temp_chat_pipeline` | `Neon High` → `Hydrogen` | 先找实验/论证漏洞再礼貌有力回复 |
| #28 | `R28` | 学术参考文献格式批量清洗互转（BibTeX ↔ GB/T 7714 ↔ APA） | `temp_chat_single` | `Carbon` | **防幻觉硬红线**：严禁裸编或核验未知 DOI，核验真伪必须走本地 CrossRef/OpenAlex 脚本 |
| #29 | `R29` | 商业合同风险初筛与法律维权文书初稿排版 | `temp_chat_pipeline` | `Neon High` → `Hydrogen` | **防幻觉硬红线**：涉中国法条时强制要求注入本地离线权威法条库核验原文 `verified_law_articles` |
| #30 | `R30` | Workspace 文档导入导出、Apple 办公/Obsidian 跑腿、舆情聚类与素材生成 | `task_readonly` / `temp_chat_single` | 任务 `Carbon` / 聚类 `Neon High` | 外发邮件、删除文件等高敏动作一律保留人工确认 |
