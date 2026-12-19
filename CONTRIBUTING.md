# 贡献指南（Contributing）

本文档定义了 `gemini-app-offload` 项目的本地开发环境要求、自动化验证步骤与仓库提交规范。为保障代码一致性、跨插件兼容性与开源发版隐私合规，所有变更在提交 Pull Request 前均应在 macOS 环境下通过下列本地验证门禁。

## 开发环境要求

- macOS 14 或更高版本（GitHub Actions 使用 `macos-15` Runner）。
- Xcode Command Line Tools（提供 `swiftc` 编译器及 `Cocoa` / `ApplicationServices` 框架）。
- macOS 系统自带 `/usr/bin/python3`（3.9 及以上版本，测试与运行均不依赖第三方 Python 包）。

## 本地验证门禁（与 CI 工作流对齐）

下列命令与 `.github/workflows/ci.yml` 中的检查步骤一一对应，开发者应在仓库根目录依次执行：

### 1. Swift 无警告编译与模型匹配算法自测

验证原生无焦点控制器 `src/ax_offload_helper.swift` 在开启 `-O -warnings-as-errors` 时编译通过，并检验无 GUI 依赖的命令行入口与中英文模型思考档位精确匹配逻辑：

```bash
swiftc -O -warnings-as-errors \
  -framework Cocoa \
  -framework ApplicationServices \
  src/ax_offload_helper.swift -o /tmp/gemini-ax-offload-ci

/tmp/gemini-ax-offload-ci --version
/tmp/gemini-ax-offload-ci --help | grep -q 'run-deep-research'
/tmp/gemini-ax-offload-ci --help | grep -q 'run-canvas'
/tmp/gemini-ax-offload-ci test-model-match --actual "Carbon 高" --target "Carbon" | grep -q '"model_matched":false'
/tmp/gemini-ax-offload-ci test-model-match --actual "Carbon 高" --target "Carbon High" | grep -q '"model_matched":true'
/tmp/gemini-ax-offload-ci test-model-match --actual "Carbon 高" --target "Carbon" --task-mode | grep -q '"model_matched":true'
/tmp/gemini-ax-offload-ci test-model-match --actual "Neon 高" --target "Neon" | grep -q '"model_matched":false'
/tmp/gemini-ax-offload-ci test-model-match --actual "Neon 高" --target "Neon High" | grep -q '"model_matched":true'
rm -f /tmp/gemini-ax-offload-ci
```

### 2. 系统 Python 全量单元测试

使用系统 `/usr/bin/python3` 运行 `tests/` 下的全部单元测试：

```bash
/usr/bin/python3 -m unittest discover -s tests -v
```

### 3. `/deep-research` `PreToolUse` Hook 烟测

验证四边界路由逻辑对纯公网调研返回 `deny`，并对涉及本地源码或私有仓以及显式传入 `force_local: true` 的请求返回 `allow`：

```bash
echo '{"hookEventName":"PreToolUse","toolName":"run_workflow","toolInput":{"ScriptPath":"/tmp/skills/deep-research/scripts/deep_research.py","Args":{"question":"对比开源向量数据库 Milvus 与 Qdrant 的最新架构演进"}}}' \
  | /usr/bin/python3 hooks/pre_tool_guard.py | grep -q '"decision": "deny"'

echo '{"hookEventName":"PreToolUse","toolName":"run_workflow","toolInput":{"ScriptPath":"/tmp/skills/deep-research/scripts/deep_research.py","Args":{"question":"排查当前工作区 ./src/auth.py 私有仓 Sentry 告警"}}}' \
  | /usr/bin/python3 hooks/pre_tool_guard.py | grep -q '"decision": "allow"'

echo '{"hookEventName":"PreToolUse","toolName":"run_workflow","toolInput":{"ScriptPath":"/tmp/skills/deep-research/scripts/deep_research.py","Args":{"question":"对比 Milvus 与 Qdrant","force_local":true}}}' \
  | /usr/bin/python3 hooks/pre_tool_guard.py | grep -q '"decision": "allow"'
```

### 4. Shell 语法、安全边界与 CI 健康烟测

验证安装与卸载脚本语法、`--dry-run` 路径保护、非空目录覆盖拦截以及 `doctor.sh` CI 烟测模式：

```bash
bash -n install.sh uninstall.sh scripts/setup.sh scripts/doctor.sh
bash install.sh --dry-run
bash uninstall.sh --dry-run

if bash install.sh --dry-run --target "$HOME"; then exit 1; fi
if bash install.sh --dry-run --target "$HOME/.gemini/config/plugins"; then exit 1; fi
if bash uninstall.sh --dry-run --target "/"; then exit 1; fi

NONEMPTY_TMP="$(mktemp -d)"
touch "${NONEMPTY_TMP}/keep.txt"
if bash install.sh --dry-run --target "${NONEMPTY_TMP}"; then rm -rf "${NONEMPTY_TMP}"; exit 1; fi
rm -rf "${NONEMPTY_TMP}"

bash scripts/doctor.sh --ci-smoke
```

### 5. 开源脱敏、构建产物与 MCP Schema 审计

运行发版审计脚本检查隐私路径、邮箱、密钥、内网 IP、禁止提交的本地产物、Git 提交邮箱以及 MCP 扁平化 Schema：

```bash
/usr/bin/python3 scripts/release_audit.py
```

脚本输出的 JSON 结果应包含 `"ok": true` 与 `"error_count": 0`。

## 隐私与仓库提交规范

1. **禁止写入敏感与本机私有信息**：在代码、测试、配置或文档中不得写入真实本机用户路径（仅可使用 `~`、`/Users/YOUR_USERNAME` 等占位路径）、真实个人邮箱、私人 SSH 主机名（示例统一使用 `compute-node`）、RFC1918 私有内网 IP 或任何 API 密钥与私钥内容。
2. **禁止提交本机生成产物**：`bin/gemini-ax-offload` 编译二进制文件、`config/local.json` 私有覆盖配置以及 `.skill` 打包产物不得纳入版本控制。
3. **提交邮箱规范**：所有 `git commit` 的作者与提交者邮箱均应使用 GitHub noreply 隐私邮箱（`users.noreply.github.com` 域名），否则 `scripts/release_audit.py` 会判定不通过。
4. **保持 MCP Schema 扁平化**：修改 `bin/gemini-offload-mcp` 中的工具定义后，需确保经过 `lib/schema_cleaner.py` 清洗并通过 `validate_mcp_tools_schema` 校验。
