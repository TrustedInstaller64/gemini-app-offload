#!/usr/bin/env bash
set -euo pipefail

PLUGIN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CI_SMOKE=0
JSON_OUT=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ci-smoke)
      CI_SMOKE=1
      shift
      ;;
    --json)
      JSON_OUT=1
      shift
      ;;
    -h|--help)
      echo "用法: bash scripts/doctor.sh [--ci-smoke] [--json]"
      exit 0
      ;;
    *)
      echo "[ERROR] 未知参数: $1" >&2
      exit 2
      ;;
  esac
done

PASS=0
WARN=0
FAIL=0

record_pass() { PASS=$((PASS + 1)); [[ "$JSON_OUT" -eq 0 ]] && echo "[PASS] $1"; }
record_warn() { WARN=$((WARN + 1)); [[ "$JSON_OUT" -eq 0 ]] && echo "[WARN] $1"; }
record_fail() { FAIL=$((FAIL + 1)); [[ "$JSON_OUT" -eq 0 ]] && echo "[FAIL] $1"; }

# 1. 核心清单 JSON 校验
if python3 - "$PLUGIN_ROOT" <<'PY' >/dev/null 2>&1
import json, sys
from pathlib import Path
r = Path(sys.argv[1])
pj = json.loads((r / "plugin.json").read_text(encoding="utf-8"))
assert pj.get("name") == "gemini-app-offload"
json.loads((r / "mcp_config.json").read_text(encoding="utf-8"))
json.loads((r / "hooks.json").read_text(encoding="utf-8"))
json.loads((r / "config" / "settings.json").read_text(encoding="utf-8"))
PY
then
  record_pass "plugin.json / mcp_config.json / hooks.json / settings.json 结构有效"
else
  record_fail "核心 JSON 清单或配置缺失/损坏"
fi

# 2. 30 条规则完整性校验
if python3 - "$PLUGIN_ROOT" <<'PY' >/dev/null 2>&1
import sys
sys.path.insert(0, sys.argv[1])
from lib.rules_catalog import RULES_BY_ID
assert len(RULES_BY_ID) == 30
PY
then
  record_pass "30 条精细化分流规则目录 (R01~R30) 加载完整"
else
  record_fail "规则目录加载失败或条数不足 30"
fi

# 3. MCP tools/list 与扁平化 Schema 校验
if python3 - "$PLUGIN_ROOT" <<'PY' >/dev/null 2>&1
import json, subprocess, sys
from pathlib import Path
r = Path(sys.argv[1])
sys.path.insert(0, str(r))
from lib.schema_cleaner import validate_mcp_tools_schema
p = subprocess.Popen([sys.executable, str(r / "bin" / "gemini-offload-mcp")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
assert p.stdin and p.stdout
p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n")
p.stdin.flush()
resp = json.loads(p.stdout.readline())
p.stdin.close()
p.wait(timeout=5)
tools = resp.get("result", {}).get("tools", [])
assert len(tools) == 6
assert not validate_mcp_tools_schema(tools)
PY
then
  record_pass "MCP Server (gemini-offload-mcp) 6 个工具 Schema 校验通过"
else
  record_fail "MCP Server 启动或 Schema 校验失败"
fi

# 4. PreToolUse /deep-research Hook 烟测
if printf '%s\n' '{"hookEventName":"PreToolUse","toolName":"run_workflow","toolInput":{"ScriptPath":"/tmp/skills/deep-research/scripts/deep_research.py","Args":{"question":"对比开源向量数据库"}}}' \
  | python3 "${PLUGIN_ROOT}/hooks/pre_tool_guard.py" | grep -q '"decision": "deny"'; then
  record_pass "/deep-research PreToolUse 路由 Hook 响应正常"
else
  record_fail "/deep-research PreToolUse 路由 Hook 异常"
fi

# 5. Swift 工具链检查
if command -v swiftc >/dev/null 2>&1; then
  record_pass "macOS Swift 编译器 (swiftc) 可用"
else
  record_fail "未检测到 swiftc（需安装 Xcode Command Line Tools）"
fi

# 6. 原生 AX 助手与 Gemini.app 状态（CI 模式下跳过本机 GUI 实测）
if [[ "$CI_SMOKE" -eq 1 ]]; then
  record_pass "CI 烟测模式：跳过本机 Gemini.app GUI/AX 权限探测"
else
  AX_BIN="${PLUGIN_ROOT}/bin/gemini-ax-offload"
  if [[ -x "$AX_BIN" ]]; then
    record_pass "原生无焦点控制器 bin/gemini-ax-offload 已就绪"
    CHK="$("$AX_BIN" check || true)"
    if echo "$CHK" | grep -q '"ok":true'; then
      record_pass "Gemini.app 已安装且 macOS 辅助功能权限 (AXIsProcessTrusted) 已授权"
    else
      record_fail "Gemini.app AX 探测未通过: ${CHK}"
    fi
  else
    record_fail "缺少已编译二进制 ${AX_BIN}，请运行 bash scripts/setup.sh --compile-only"
  fi
fi

# 7. 兄弟插件共享桥接状态（非阻断）
if python3 - "$PLUGIN_ROOT" <<'PY' >/dev/null 2>&1
import sys
sys.path.insert(0, sys.argv[1])
from lib.subagents_bridge import SubagentsBridge
st = SubagentsBridge().get_bridge_status()
assert st["shared_ui_lock_path"].endswith("ax_ui.lock")
PY
then
  record_pass "共享 UI 互斥锁与槽位桥接层 (SubagentsBridge) 就绪"
else
  record_fail "SubagentsBridge 初始化失败"
fi

if [[ "$JSON_OUT" -eq 1 ]]; then
  printf '{"ok":%s,"pass":%d,"warn":%d,"fail":%d,"ci_smoke":%s}\n' \
    "$([[ "$FAIL" -eq 0 ]] && echo true || echo false)" "$PASS" "$WARN" "$FAIL" "$([[ "$CI_SMOKE" -eq 1 ]] && echo true || echo false)"
else
  echo "=== doctor 汇总: PASS=${PASS}, WARN=${WARN}, FAIL=${FAIL} ==="
fi

[[ "$FAIL" -eq 0 ]]
