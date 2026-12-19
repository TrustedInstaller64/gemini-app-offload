# 安全策略与 Google 用户守则合规声明

## 1. 合规边界与运行原理

`gemini-app-offload` 仅面向本机已正版安装并登录个人账号的 macOS `/Applications/Gemini.app`（`com.google.GeminiMacOS`），用于将 Antigravity 对话中符合条件的辅助任务路由至本机官方桌面端执行。本插件在架构上遵守以下边界：

1. **零反代端口**：插件不开启任何 HTTP、WebSocket 或 OpenAI 兼容反代服务，也不对外转发或共享桌面端订阅会话。
2. **零凭证与流量提取**：插件不抓包、不拦截私有网络 RPC 请求，也不读取浏览器或桌面应用的 Cookie、Keychain 条目或 OAuth 令牌。
3. **零二进制修改**：插件不修改 `/Applications/Gemini.app` 应用包体，也不注入任何动态库（dylib）。
4. **官方原生无障碍通道**：Swift 控制器仅通过 macOS 原生 `AXUIElement` API 与本地 `Gemini.app` 标准主窗口交互，完全受系统“辅助功能（Accessibility）”授权门禁约束。
5. **共享控制器只读隔离**：当与兄弟插件 `gemini-app-subagents` 共享控制器及 `ax_ui.lock`、`task_pool.json`、`slot_leases.json` 时，本插件的所有任务模式槽位调用均以只读方式接入，不自动放行写项目源码操作。

## 2. 只读任务模式确认卡双层审计

对于命中任务模式只读槽位（`task_readonly`）的任务，插件通过 `lib/subagents_bridge.py` 中的 `audit_readonly_card` 函数对 `Gemini.app` 弹出的每一张工具确认卡执行双层只读门禁审计（优先复用 `gemini-app-subagents` 的 `safety_gate` 并传入 `writable=False`，未安装时启用等价内置审计逻辑）：

- **空卡或截断保护**：当确认卡为空或正文超长截断时，审计函数返回 `needs_human` 并挂起交由人工确认。
- **高危模式阻断**：当确认卡命中提权命令（`sudo`）、递归强删（`rm -rf`）、系统破坏命令（`mkfs`、`diskutil erase`、`dd`、`shutdown`、`reboot`、`killall`）、破坏性 Git 操作（`push --force`/`-f`、`reset --hard`、`clean -f`）、远程脚本管道执行（`curl|sh`、`wget|sh`）、支付或身份验证请求、敏感凭证路径（`.ssh`、`.aws`、`.gnupg`、`.netrc`、Keychain、私钥与 OAuth 令牌）或受保护系统目录时，审计函数返回 `block`。
- **写操作与执行类工具拦截**：在只读沙盒模式下，所有写文件工具（`write_to_file`、`replace_file_content`、`multi_replace_file_content`）均返回 `block`；所有命令与脚本执行工具（`run_shell_command`、`run_command`、`bash`、`shell`、`send_command_input`、`run_python`）默认不自动放行，统一返回 `needs_human` 交由人工审核确认。
- **只读白名单与 `realpath` 路径校验**：审计函数仅对只读白名单工具（`list_dir`、`view_file`、`find_by_name`、`grep_search`、`find_folders`、`command_status`、`search`、`browse`、`read_file`）返回 `allow`。对路径敏感的只读工具要求确认卡正文非空，并提取候选路径与授权工作区根目录分别执行 `os.path.realpath` 解析比对，拒绝 `../` 相对路径穿越、`~/` 主目录未授权路径以及符号链接向工作区外的逃逸。

## 3. 防幻觉与资源保护门禁

### 3.1 规则 `#16` 数学异构双轨盲拍与三重熔断

- **盲拍物理隔离**：`lib/math_crosscheck.py` 通过 `_detect_track_a_code_leak` 检测 `problem_spec` 是否粘贴了轨道 A（Python 或 MATLAB）实现源码。如果检测到源码泄露，引擎将拦截该请求且不发送给 `Gemini.app` 轨道 B，从而避免双轨沿用同一实现错误。
- **小尺度先导门禁**：引擎要求 `dim <= 16` 且 `steps <= 50`（默认 `rtol <= 1e-6`），仅在小尺度参数对拍通过后才放行后续全量计算。
- **三重物理熔断**：引擎对轨道 A 子进程与轨道 B 交互施加单步超时上限（默认 `180` 秒）、最多 `2` 轮误差定位纠偏上限（超限时挂起并返回 `needs_human_review`）以及 `65536` 字节标准输出截断保护。
- **远端执行安全封装**：引擎通过 `validate_ssh_host` 校验 SSH 主机别名字符集并附加 `--` 选项终止符；针对 Windows `cmd` 远端执行 MATLAB 时，命令采用 UTF-8 Base64 编码并通过 PowerShell `-EncodedCommand` 参数数组安全调用，避免命令注入与引号逃逸。

### 3.2 规则 `#28` 与 `#29` 防幻觉门禁

- **规则 `#28`（学术文献清洗）**：门禁默认不允许 `Gemini.app` 凭记忆查找、补全或核验未知 DOI 的真实性。除非调用方已通过本地学术核验接口取得元数据并显式传入 `verified_metadata_provided=true`，否则包含未知 DOI 查证意图的请求会被门禁拦截；允许执行的格式化任务对缺失字段统一要求输出 `[MISSING]`。
- **规则 `#29`（法律文书起草）**：当检测到中国法律法规条文引用意图时，门禁要求通过 `verified_law_articles` 参数注入经本地离线法条库（默认路径 `~/.gemini/config/china-law-kb/query_cn_law.py`）核验的条文原文，或提供 `law_query_keywords` 由引擎在本地自动检索后注入；未提供经核验法条原文时请求将被拒绝。

### 3.3 配额耗尽分级回退

当触发短时间限流时，引擎按配置的 `rate_limit_backoff_seconds`（默认 `[5, 15, 45]` 秒）执行退避重试；当遇到配额耗尽时，引擎首先尝试同级备选模型。如果同级模型池均已耗尽，仅非重型通道且估算总 Token 数低于 `2000`（`quota_fallback_micro_token_ceiling`）的轻量任务会返回 `allow_agy_local_micro_fallback`；重型通道（如原生 Deep Research、6 路证伪、3 路盲审、6 路批量逆向、数学双轨对拍及大文件多模态或日志聚合）或高 Token 估算任务均返回 `pause_and_ask_user`，暂停等待用户决策。

## 4. 漏洞报告

如果用户在本项目中发现安全问题（例如确认卡绕过、路径穿越、命令注入或敏感信息泄露），请通过 GitHub Security Advisories 私密提交报告，请勿在公开 Issue 中披露可被利用的细节。维护人员将在 72 小时内响应并跟进修复。
