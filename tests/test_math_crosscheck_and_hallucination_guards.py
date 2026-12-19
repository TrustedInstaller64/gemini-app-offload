"""单元测试：规则 #16 异构双轨数学盲拍（盲拍隔离、小尺度门禁、rtol<=1e-6、2轮硬熔断）与 #28/#29 防幻觉硬门禁。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

from lib.math_crosscheck import MathCrosscheckEngine, compare_numeric_outputs
from lib.offload_engine import OffloadEngine, check_cn_law_hallucination_guard, check_doi_hallucination_guard
from lib.subagents_bridge import SubagentsBridge


class _EchoAx:
    def check(self, ensure_running: bool = False) -> Dict[str, Any]:
        return {"ok": True}

    def run_temp_chat(
        self,
        prompt_file: str,
        model_candidates: List[str],
        timeout_sec: float,
        close_window: bool = True,
        auto_launch: bool = True,
        session_mode: str = "temporary",
        delete_chat: bool = False,
    ) -> Dict[str, Any]:
        return {"ok": True, "model_actual": model_candidates[0], "session_mode": session_mode, "chat_deleted": delete_chat, "response": "CLEAN_OUTPUT"}


class TestMathCrosscheckAndHallucinationGuards(unittest.TestCase):
    def test_small_scale_gate_blocks_large_dimension(self) -> None:
        eng = MathCrosscheckEngine(track_b_chat_runner=lambda _p, _m, _t: {"ok": True, "response": "{}"})
        res = eng.run_crosscheck(
            problem_spec="求解 N 维特征值问题",
            small_scale_params={"dim": 64, "steps": 10},
            track_a_result={"eig_max": 2.0},
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "blocked_small_scale_gate")

    def test_blind_isolation_blocks_track_a_code_leak(self) -> None:
        code_a = "import numpy as np\nA = np.diag([1.0, 2.0, 3.0, 4.0])\nvals = np.linalg.eigvals(A)\nprint(json.dumps({'trace': float(sum(vals))}))\n"
        eng = MathCrosscheckEngine(track_b_chat_runner=lambda _p, _m, _t: {"ok": True, "response": "{}"})
        res = eng.run_crosscheck(
            problem_spec=f"求解下列矩阵问题：\n{code_a}",
            small_scale_params={"dim": 4, "steps": 5},
            track_a_python_code=code_a,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "blocked_blind_isolation")

    def test_crosscheck_passes_after_round_2_repair_without_leaking_code(self) -> None:
        sent_prompts: List[str] = []
        responses = [
            {"ok": True, "model_actual": "Neon High", "response": "不变量：1. 迹守恒 2. 正定性"},
            {"ok": True, "model_actual": "Neon High", "response": '```json\n{"energy": 10.5}\n```'},
            {"ok": True, "model_actual": "Neon High", "response": '```json\n{"energy": 10.0000001}\n```'},
        ]

        def fake_b(prompt: str, models: List[str], timeout: float) -> Dict[str, Any]:
            sent_prompts.append(prompt)
            return responses.pop(0)

        code_a = "import json\nsecret_marker = 'TRACK_A_SECRET_IMPL'\nprint(json.dumps({'energy': 10.0}))\n"
        eng = MathCrosscheckEngine(track_b_chat_runner=fake_b)
        res = eng.run_crosscheck(
            problem_spec="计算 4x4 谐振子基态能量，返回 {\"energy\": float}",
            small_scale_params={"dim": 4, "steps": 10},
            track_a_python_code=code_a,
            rtol=1e-6,
            max_repair_rounds=2,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "verified_ready_for_full_scale")
        self.assertEqual(res["rounds_used"], 2)
        for p in sent_prompts:
            self.assertNotIn("TRACK_A_SECRET_IMPL", p)

    def test_crosscheck_halts_after_2_rounds_hard_breaker(self) -> None:
        responses = [
            {"ok": True, "model_actual": "Neon High", "response": "不变量：能量守恒"},
            {"ok": True, "model_actual": "Neon High", "response": '```json\n{"energy": 12.0}\n```'},
            {"ok": True, "model_actual": "Neon High", "response": '```json\n{"energy": 11.5}\n```'},
        ]
        eng = MathCrosscheckEngine(track_b_chat_runner=lambda _p, _m, _t: responses.pop(0))
        res = eng.run_crosscheck(
            problem_spec="计算能量",
            small_scale_params={"dim": 4, "steps": 10},
            track_a_result={"energy": 10.0},
            rtol=1e-6,
            max_repair_rounds=5,  # 即便传入 5，硬上限也必须锁死为 2
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "needs_human_review")
        self.assertEqual(res["rounds_used"], 2)

    def test_compare_numeric_outputs_detects_nan_and_missing_keys(self) -> None:
        c1 = compare_numeric_outputs({"x": [1.0, 2.0]}, {"x": [1.0, 2.0 + 1e-8]}, rtol=1e-6)
        self.assertTrue(c1["matched"])
        c2 = compare_numeric_outputs({"x": 1.0, "y": 2.0}, {"x": 1.0}, rtol=1e-6)
        self.assertFalse(c2["matched"])
        self.assertIn("y", c2["missing_in_b"])

    def test_rule_28_doi_hallucination_guard(self) -> None:
        blk = check_doi_hallucination_guard("帮我查找并补全这 5 篇论文缺失的 DOI 并验证真伪")
        self.assertIsNotNone(blk)
        assert blk is not None
        self.assertEqual(blk["status"], "blocked_hallucination_guard")

        ok = check_doi_hallucination_guard("请把下方已有完整 BibTeX 条目转换为 GB/T 7714 格式")
        self.assertIsNone(ok)

    def test_rule_29_cn_law_hallucination_guard(self) -> None:
        blk = check_cn_law_hallucination_guard("根据民法典和消费者权益保护法起草一份 12315 举报书")
        self.assertFalse(blk["ok"])
        self.assertEqual(blk["status"], "blocked_hallucination_guard")

        ok_with_articles = check_cn_law_hallucination_guard(
            "根据消费者权益保护法起草 12315 举报书",
            verified_law_articles="《中华人民共和国消费者权益保护法》第五十五条：经营者提供商品或者服务有欺诈行为的...",
        )
        self.assertTrue(ok_with_articles["ok"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            engine = OffloadEngine(
                ax_backend=_EchoAx(),
                bridge=SubagentsBridge(shared_state_dir=root / "s", subagents_dir=root / "none"),
                offload_state_dir=root / "o",
            )
            r_blk = engine.execute_offload(prompt="依据劳动合同法起草仲裁申请书", rule_id="R29")
            self.assertFalse(r_blk["ok"])
            self.assertEqual(r_blk["status"], "blocked_hallucination_guard")

            r_ok = engine.execute_offload(
                prompt="依据劳动合同法起草仲裁申请书",
                rule_id="R29",
                verified_law_articles="《劳动合同法》第四十七条...",
            )
            self.assertTrue(r_ok["ok"])

    def test_track_a_timeout_and_stdout_truncation_guards(self) -> None:
        eng = MathCrosscheckEngine(
            settings={
                "math_crosscheck": {
                    "small_scale_max_dim": 16,
                    "small_scale_max_steps": 50,
                    "rtol_threshold": 1e-6,
                    "max_repair_rounds": 2,
                    "step_timeout_sec": 1,
                    "max_stdout_bytes": 128,
                }
            },
            track_b_chat_runner=lambda _p, _m, _t: {"ok": True, "response": "{}"},
        )
        # 1. 超时硬熔断
        res_to = eng.run_crosscheck(
            problem_spec="休眠超时测试",
            small_scale_params={"dim": 2, "steps": 2},
            track_a_python_code="import time; time.sleep(3); print('{\"x\":1}')",
            step_timeout_sec=1,
        )
        self.assertFalse(res_to["ok"])
        self.assertEqual(res_to["status"], "track_a_failed")
        self.assertIn("超时", res_to["error"])

        # 2. 超大输出字节截断保护
        res_big = eng._run_track_a_subprocess(
            track_a_python_code="print('A' * 500)",
            timeout_sec=5,
            max_stdout_bytes=64,
        )
        self.assertFalse(res_big["ok"])
        self.assertTrue(res_big.get("stdout_truncated"))

    def test_ssh_host_injection_rejected(self) -> None:
        from lib.math_crosscheck import build_remote_matlab_command, validate_ssh_host

        eng = MathCrosscheckEngine()
        for bad_host in ("badhost; rm -rf /", "-Fevil.conf", "-oProxyCommand=id", "--help"):
            self.assertFalse(validate_ssh_host(bad_host))
            res = eng._run_track_a_subprocess(
                track_a_python_code="print('{\"x\":1}')",
                ssh_host=bad_host,
                timeout_sec=5,
                max_stdout_bytes=1024,
            )
            self.assertFalse(res["ok"])
            self.assertIn("非法 SSH 主机别名", res["error"])

        # F-02 回归：Windows cmd 远端使用 PowerShell -EncodedCommand 且含 '--'；POSIX 使用 shlex.quote 且含 '--'
        tricky_matlab = 'disp("a\\" & calc.exe %PATH% $(id)"); fprintf("%s\\n", jsonencode(struct("x", 1)))'
        cmd_win = build_remote_matlab_command(tricky_matlab, ssh_host="compute-node", remote_shell="cmd")
        self.assertEqual(cmd_win[:4], ["ssh", "-n", "--", "compute-node"])
        self.assertIn("-EncodedCommand", cmd_win[4])
        self.assertNotIn("calc.exe", cmd_win[4])

        cmd_posix = build_remote_matlab_command(tricky_matlab, ssh_host="compute-node", remote_shell="posix")
        self.assertEqual(cmd_posix[:4], ["ssh", "-n", "--", "compute-node"])
        self.assertIn("matlab -batch", cmd_posix[4])
        self.assertTrue(cmd_posix[4].endswith("'") or "\\'" in cmd_posix[4])

    def test_rule_28_verified_metadata_allows_execution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            engine = OffloadEngine(
                ax_backend=_EchoAx(),
                bridge=SubagentsBridge(shared_state_dir=root / "s", subagents_dir=root / "none"),
                offload_state_dir=root / "o",
            )
            res = engine.execute_offload(
                prompt="帮我验证并格式化已核验文献 DOI 10.1000/demo",
                rule_id="R28",
                verified_metadata_provided=True,
            )
            self.assertTrue(res["ok"])


if __name__ == "__main__":
    unittest.main()
