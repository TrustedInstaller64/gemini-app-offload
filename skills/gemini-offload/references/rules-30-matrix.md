# 30 条精细化功能分流规则总矩阵（`#01 ~ #30`）

> 本文档是 `lib/rules_catalog.py`、`lib/router.py` 与 `lib/offload_engine.py` 中 30 条功能分流规则的权威映射说明。
> 在对话模式或临时对话通道中，系统支持完整的模型家族与思考档位选择（包含 `Carbon High`、`Neon High`、`Carbon` 与 `Hydrogen`）；在任务模式（`task_readonly`）中，客户端服务端固定使用标准思考深度，且模型支持 `Carbon` 与 `Neon`。默认情况下，本插件将所有任务槽位限制在只读沙盒边界内，核心代码编写与仓库修改均保留在 Antigravity 本地完成。

| 编号 | 规则 ID | 适用场景说明 | 目标通道 | 模型与备选配置 | 本地保留边界与安全门禁 |
| :---: | :--- | :--- | :--- | :--- | :--- |
| #01 | `R01` | 对 `/deep-research` 命令执行动态路由判定与拦截。 | `router`（`PreToolUse` Hook） | 按边界自动路由（默认 `Carbon High`，备选 `Neon High`） | 当任务涉及私有鉴权 MCP、本机源码或逆向分析、离线权威数据库，或用户显式指定本地执行时，路由放行至 Antigravity 本地处理；关闭插件后系统自动恢复原生工作流。 |
| #02 | `R02` | 执行纯公网广域全景调研、竞品横向对比或文献综述。 | `deep_research_native` | `Carbon High`（备选 `Neon High`，配合研究模式与 Canvas） | 默认调用 `offload_deep_research(topic=..., strategy="native", phase="auto")`（或省略 `phase`）一键自动点击「开始研究」并回收 Canvas 完整报告；仅用户明确要求先审阅计划时才使用 `phase="plan"` -> `phase="confirm"` 两段式流程。 |
| #03 | `R03` | 对纯公网政策条款、配额弃用公告或争议事实进行证伪核查。 | `temp_chat_blind_6x` | 6 路并发 `Carbon High`（备选 `Neon High`） | 系统针对最多 3 条命题分别发起正反双盲独立核验投票，最终仅采信获得正反交叉证实的公开事实。 |
| #04 | `R04` | 执行编码前架构方案挑刺，以及不超过 300 行的自包含小规模 Diff 盲审。 | `temp_chat_review_3x` | 3 路并发 `Carbon High`（备选 `Neon High`） | 请求中注入防过度审查校准准则；常规结案审查与 Fork 分支合入 `main` 终审保留在 Antigravity 本地 `code-reviewer`，大型重构审查保留在本地 16 路集群。 |
| #05 | `R05` | 进行跨本地多文件开发中途初审预筛与历史静态走查。 | `task_readonly` | 任务模式 `Carbon`（备选 `Neon`） | 引擎标记 `advisory_only=true`，输出结果仅作为开发过程中的预筛参考，不可替代合入前的终审门禁。 |
| #06 | `R06` | 对本地代码仓目录结构与模块分布执行表层或广度侦察（`quick` 或 `medium` 档）。 | `task_readonly` | 任务模式 `Carbon`（备选 `Neon`） | 涉及深层调用链追踪与并发根因定位的侦察任务保留在 Antigravity 本地 `claude-explore`。 |
| #07 | `R07` | 对报错堆栈、编译失败日志或 CI 长日志执行根因预诊。 | `temp_chat_single` | `Carbon High`（备选 `Neon High`） | 实际源码修改、补丁应用以及本地测试复跑全部保留在 Antigravity 本地完成。 |
| #08 | `R08` | 草拟单元测试用例集合与边界对抗测试矩阵。 | `temp_chat_single` | `Carbon High`（备选 `Neon High`） | 草拟完成的测试代码需回传至 Antigravity 本地落盘，并在本地环境执行实跑验证。 |
| #09 | `R09` | 进行编码前微架构推演、接口契约设计与状态机方案权衡。 | `temp_chat_single` | `Neon High`（备选 `Carbon High`） | 模型输出 2 至 3 套备选方案的对比权衡分析，且在分流阶段不直接修改本地源码。 |
| #10 | `R10` | 根据 JSON 或 OpenAPI 规范生成强类型样板代码（TS、Pydantic 或 Swift）与 Mock 数据。 | `temp_chat_single` | `Carbon High`（备选 `Neon High`） | 生成代码回传至 Antigravity 本地集成，并由本地工具链执行静态类型检查。 |
| #11 | `R11` | 推导复杂正则表达式、SQL、`jq` 或 `awk` 表达式并验算边界条件。 | `temp_chat_single` | `Carbon High`（备选 `Neon High`） | 输出需附带正反边界测试用例，随后回传本地环境执行实测验证。 |
| #12 | `R12` | 草拟跨语言等价代码移植方案（支持 Python、Swift、TS、C++、Rust 与 MATLAB）。 | `temp_chat_single` | `Carbon High`（备选 `Neon High`） | 移植草案需回传 Antigravity 本地完成编译构建与全量单元测试核验。 |
| #13 | `R13` | 构造模糊测试（Fuzzing）畸形语料与安全对抗测试 Payload。 | `temp_chat_single` | `Carbon High`（备选 `Neon High`） | 该规则仅用于构造离线本地测试语料，不对任何外部系统或在线目标发起探测。 |
| #14 | `R14` | 执行数据库 `EXPLAIN` 慢查询静态诊断与零停机迁移 SQL 草拟。 | `temp_chat_single` | `Carbon High`（备选 `Neon High`） | 真实数据库连接操作、迁移脚本执行以及回滚验证保留在本地环境进行。 |
| #15 | `R15` | 对逆向工程反编译伪代码执行批量语义还原。 | `temp_chat_batch_6x` | 6 路并发 `Carbon High`（备选 `Neon High`） | 动态调试与二进制文件交互分析会话保留在 Antigravity 本地执行。 |
| #16 | `R16` | 执行 CoreAI 与大型数学运算的异构双轨盲拍对拍校验。 | `math_dual_track` | `Neon High`（备选 `Carbon High`） | 在 `offload_engine.py` 中，轨道 B 通过临时对话通道调用 `Neon High`（备选 `Carbon High`）推导解析不变量并求解 JSON 数值（不调用任务模式 `run_python`）；引擎物理隔离轨道 A 源码，校验 `dim<=16`、`steps<=50` 与 `rtol<=1e-6`，并配置超时、最多 2 轮纠偏与输出字节上限三重熔断机制。 |
| #17 | `R17` | 在 Colab 申请算力前执行显存（VRAM）离线核算与训练异常日志诊断。 | `temp_chat_single` | `Neon High`（备选 `Carbon High`） | 真实的云端实例创建与 GPU 按需阶梯选卡操作保留在本地并遵循对应调度规范。 |
| #18 | `R18` | 对 UI 截图进行视觉审计（Anti-Slop），或对报错截图进行 OCR 纯文本中转。 | `task_readonly` | 任务模式 `Carbon`（备选 `Neon`） | 该通道仅向 Antigravity 回传结构化纯文本描述，避免大图直接进入主会话而影响 `>150k` Prompt Cache。 |
| #19 | `R19` | 对超大体积本地 PDF、长音视频或 Office 文档包执行免上传多模态精读。 | `task_readonly` | 任务模式 `Carbon`（备选 `Neon`） | 依托 `Gemini.app` 预先授权的关联文件夹在本地以只读方式直接读取文件内容。 |
| #20 | `R20` | 对大体积日志、JSONL 或 CSV 文件执行一次性清洗与聚合统计。 | `task_readonly` | 任务模式 `Carbon`（备选 `Neon`） | 仅在只读分析边界内产出聚合统计摘要，不允许修改或覆盖原始数据文件。 |
| #21 | `R21` | 对超长会议逐字稿或历史研究日志执行前置高信噪比压缩。 | `temp_chat_single` | `Neon High`（备选 `Carbon High`） | 先由远端完成内容压缩后再输入 Antigravity 主会话，以延缓触发上下文压缩。 |
| #22 | `R22` | 提炼第三方陌生 SDK 或 API 长网页文档中的接口签名与最小可用示例（MWE）。 | `temp_chat_single` | `Carbon High`（备选 `Neon High`） | 仅提取精确接口签名、参数约束与最小可用示例，避免大段原始网页文本占用主上下文。 |
| #23 | `R23` | 草拟 LaTeX 复杂 TikZ 图形、三线表、数学公式与单文件交互 HTML 原型。 | `chat_canvas` | `Carbon High`（备选 `Neon High`，配合 Canvas） | 在 Canvas 面板完成渲染预览与排错后，引擎切换至代码视图以提取 `.tex` 或 `.html` 源码。 |
| #24 | `R24` | 进行技术文档写作、中英技术翻译、注释润色与降低文本 AI 痕迹。 | `temp_chat_single` | `Hydrogen`（备选 `Carbon`） | 改写过程保留原有代码块、技术标识符以及实测数据，不改变原有技术事实。 |
| #25 | `R25` | 提炼 Git PR 描述、`CHANGELOG` 更新日志与技术方案摘要。 | `temp_chat_pipeline` | `Neon High`（备选 `Carbon High`）衔接 `Hydrogen`（备选 `Carbon`） | 采用双段流水线：第一阶段提炼结构化变更骨架，第二阶段执行技术行文润色，且不编造未提交的变更。 |
| #26 | `R26` | 起草并压测提示词工程、`SKILL.md` 规范与子代理 System Prompt。 | `temp_chat_pipeline` | `Neon High`（备选 `Carbon High`）衔接 `Hydrogen`（备选 `Carbon`） | 第一阶段构建约束边界与条件骨架，第二阶段精炼表达；最终落盘写入插件仓库的操作保留在 Antigravity 本地。 |
| #27 | `R27` | 模拟学术论文审稿意见分析（Reviewer #2）并打磨 Rebuttal 回复信。 | `temp_chat_pipeline` | `Neon High`（备选 `Carbon High`）衔接 `Hydrogen`（备选 `Carbon`） | 第一阶段定位论证漏洞并拟定证据反驳提纲，第二阶段润色回复信文本，且不编造未执行的实验数据。 |
| #28 | `R28` | 对学术参考文献格式执行批量清洗与互转（支持 BibTeX、GB/T 7714 与 APA）。 | `temp_chat_single` | `Carbon`（备选 `Hydrogen`） | 引擎启用 `forbid_doi_fabrication` 防幻觉门禁，不允许凭记忆查找、补全或核验未知 DOI，真伪核验需先经本地 CrossRef、Semantic Scholar 或 OpenAlex 脚本完成。 |
| #29 | `R29` | 执行商业合同风险初筛与法律维权文书初稿排版。 | `temp_chat_pipeline` | `Neon High`（备选 `Carbon High`）衔接 `Hydrogen`（备选 `Carbon`） | 引擎启用 `require_verified_cn_law` 防幻觉门禁，涉及中国现行法律法规条文时需先经本地离线法条库核验并注入原文。 |
| #30 | `R30` | 执行 Workspace 文档导入导出、Apple 办公与 Obsidian 协同、舆情聚类及素材生成。 | `task_readonly` | 任务模式 `Carbon`（备选 `Neon`） | 处于只读任务沙盒约束下，凡涉及外发邮件或删除文件等高敏感外部副作用操作，均保留人工确认。 |
