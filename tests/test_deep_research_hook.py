"""单元测试：/deep-research PreToolUse 动态路由 Hook 的四项硬边界与 fail-open 契约。"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from hooks.pre_tool_guard import evaluate_hook_payload

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPO_ROOT / "hooks" / "pre_tool_guard.py"


class TestDeepResearchHook(unittest.TestCase):
    def test_ignores_other_workflows_and_tools(self) -> None:
        self.assertEqual(
            evaluate_hook_payload(
                {
                    "toolName": "run_workflow",
                    "toolInput": {"ScriptPath": "/tmp/custom_pipeline.py", "Args": {"question": "对比 Redis"}},
                }
            )["decision"],
            "allow",
        )
        self.assertEqual(
            evaluate_hook_payload({"toolName": "read_file", "toolInput": {"Path": "/tmp/a.txt"}})["decision"],
            "allow",
        )

    def test_denies_public_web_deep_research_and_suggests_strategy(self) -> None:
        res_native = evaluate_hook_payload(
            {
                "toolName": "run_workflow",
                "toolInput": {
                    "ScriptPath": "/Users/demo/.gemini/config/skills/deep-research/scripts/deep_research.py",
                    "Args": {"question": "调研 2026 主流开源多模态推理框架架构对比"},
                },
            }
        )
        self.assertEqual(res_native["decision"], "deny")
        self.assertIn("offload_deep_research", res_native["reason"])
        self.assertIn('strategy="native"', res_native["reason"])

        res_blind = evaluate_hook_payload(
            {
                "toolName": "run_workflow",
                "toolInput": {
                    "ScriptPath": "/Users/demo/.gemini/config/skills/deep-research/scripts/deep_research.py",
                    "Args": {"question": "核查某云厂商配额弃用与政策条款封号争议是否属实"},
                },
            }
        )
        self.assertEqual(res_blind["decision"], "deny")
        self.assertIn('strategy="dual_blind"', res_blind["reason"])

    def test_allows_all_four_local_hard_boundaries(self) -> None:
        base_script = "/Users/demo/.gemini/config/skills/deep-research/scripts/deep_research.py"
        # 边界 1：私有鉴权 MCP
        r1 = evaluate_hook_payload(
            {"toolName": "run_workflow", "toolInput": {"ScriptPath": base_script, "Args": {"question": "查询我 Gmail 邮件和 Sentry 告警"}}}
        )
        self.assertEqual(r1["decision"], "allow")

        # 边界 2：本地工作区源码或二进制逆向
        r2 = evaluate_hook_payload(
            {"toolName": "run_workflow", "toolInput": {"ScriptPath": base_script, "Args": {"question": "分析 ./src/core.py 和 Mach-O 二进制逆向"}}}
        )
        self.assertEqual(r2["decision"], "allow")

        # 边界 3：离线权威库
        r3 = evaluate_hook_payload(
            {"toolName": "run_workflow", "toolInput": {"ScriptPath": base_script, "Args": {"question": "用 query_cn_law.py 核验离线法条库"}}}
        )
        self.assertEqual(r3["decision"], "allow")

        # 边界 4：force_local=True 或口头指定本地跑
        r4a = evaluate_hook_payload(
            {"toolName": "run_workflow", "toolInput": {"ScriptPath": base_script, "Args": {"question": "公网综述", "force_local": True}}}
        )
        self.assertEqual(r4a["decision"], "allow")

        r4b = evaluate_hook_payload(
            {
                "toolName": "run_workflow",
                "toolInput": {"ScriptPath": base_script, "Args": {"question": "公网综述"}},
                "lastUserInput": "/deep-research 请本地跑不要分流",
            }
        )
        self.assertEqual(r4b["decision"], "allow")

    def test_cli_subprocess_fail_open_on_invalid_json(self) -> None:
        cp = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input="not-valid-json{{{",
            text=True,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(cp.returncode, 0)
        self.assertEqual(json.loads(cp.stdout.strip()), {})


if __name__ == "__main__":
    unittest.main()
