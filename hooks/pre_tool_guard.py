#!/usr/bin/env python3
"""规则 #01：零侵入 /deep-research PreToolUse 动态拦截钩子。

机制：
- 仅拦截调用 deep_research.py 的 run_workflow；其他所有 run_workflow 毫秒级直接放行；
- 按四项物理硬边界（私有鉴权 MCP / 本地源码与逆向 / 离线权威库 / 显式 force_local）判定；
- 命中任一边界 -> {"decision": "allow"}；
- 纯公网调研课题 -> {"decision": "deny", "reason": "...引导改调 offload_deep_research"}；
- 在 Antigravity 插件页关闭 gemini-app-offload 时，本钩子随之自动卸载，/deep-research 瞬间恢复原装行为；
- 任意未预期解析异常 fail-open 返回 {}，绝不阻塞正常工具调用。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib.router import evaluate_deep_research_boundary  # noqa: E402


def evaluate_hook_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    tool_name = str(payload.get("toolName") or payload.get("tool_name") or "").strip()
    if tool_name and tool_name != "run_workflow":
        return {"decision": "allow"}

    tool_input = payload.get("toolInput") or payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return {"decision": "allow"}

    script_path = str(tool_input.get("ScriptPath") or tool_input.get("script_path") or "").strip()
    norm_sp = script_path.replace("\\", "/")
    if not (norm_sp.endswith("/deep_research.py") or norm_sp == "deep_research.py"):
        return {"decision": "allow"}

    args = tool_input.get("Args") or tool_input.get("args") or {}
    if not isinstance(args, dict):
        args = {}

    question = str(args.get("question") or "").strip()
    force_local = bool(args.get("force_local", False))
    last_user_input = str(payload.get("lastUserInput") or payload.get("last_user_input") or "").strip()

    verdict = evaluate_deep_research_boundary(
        question=question,
        last_user_input=last_user_input,
        force_local=force_local,
    )
    if not verdict["should_offload"]:
        return {"decision": "allow"}

    strategy = verdict["recommended_strategy"] or "native"
    rule_id = verdict["rule_id"]
    reason = (
        f"【Gemini App 省额度自动分流 ({rule_id})】检测到本次 `/deep-research` 属于纯公网调研课题"
        f"（未命中私有鉴权 MCP、本地源码/逆向、离线权威库或强制本地指令）。"
        f"请改调 `gemini-app-offload_offload` MCP 的 `offload_deep_research` 工具"
        f"（推荐 `strategy=\"{strategy}\"`）消耗本机 Gemini.app 独立订阅额度执行；"
        f"若确需消耗 Antigravity 本地额度运行原装工作流，请在 `Args` 中显式传入 `\"force_local\": true` 后重试。"
    )
    return {"decision": "deny", "reason": reason}


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            print("{}")
            return 0
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            print("{}")
            return 0
        result = evaluate_hook_payload(payload)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception:
        # fail-open：绝不因意外格式阻塞其他正常工具
        print("{}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
