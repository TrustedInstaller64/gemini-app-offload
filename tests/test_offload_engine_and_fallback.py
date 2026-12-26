"""单元测试：执行编排引擎、限流指数退避、同级回退、护额回退、双段流水线、3 路盲审、6 路证伪与只读槽位安全拦截。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

from lib.offload_engine import OffloadEngine
from lib.subagents_bridge import MIN_SHARED_AX_VERSION, SubagentsBridge, compute_card_fingerprint


class FakeAxBackend:
    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.temp_chat_handler = None
        self.dr_handler = None
        self.canvas_handler = None
        self.poll_sequence: List[Dict[str, Any]] = []

    def check(self, ensure_running: bool = False) -> Dict[str, Any]:
        return {"ok": True, "ax_trusted": True, "app_running": True}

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
        text = Path(prompt_file).read_text(encoding="utf-8")
        self.calls.append(
            {
                "op": "run_temp_chat",
                "models": list(model_candidates),
                "prompt": text,
                "session_mode": session_mode,
                "delete_chat": delete_chat,
            }
        )
        if self.temp_chat_handler:
            return self.temp_chat_handler(text, model_candidates)
        return {
            "ok": True,
            "model_actual": model_candidates[0] if model_candidates else "Carbon High",
            "session_mode": session_mode,
            "chat_deleted": delete_chat if session_mode == "standard" else None,
            "response": f"OK:{model_candidates[0]}",
        }

    def run_deep_research(self, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append({"op": "run_deep_research", **kwargs})
        if self.dr_handler:
            return self.dr_handler(**kwargs)
        phase = kwargs.get("phase")
        if phase == "plan":
            return {"ok": True, "conv_id": "sidebar.conversation.dr1", "research_plan": "1. 调研架构\n2. 对比基准", "ready_to_start": True}
        return {"ok": True, "conv_id": kwargs.get("conv_id") or "sidebar.conversation.dr1", "response": "# Deep Research Report\n...", "canvas_content": "# Deep Research Report\n..."}

    def run_canvas(self, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append({"op": "run_canvas", **kwargs})
        if self.canvas_handler:
            return self.canvas_handler(**kwargs)
        return {"ok": True, "model_actual": "Carbon High", "response": "\\begin{tikzpicture}\\end{tikzpicture}", "canvas_content": "\\begin{tikzpicture}\\end{tikzpicture}", "canvas_mode": "code"}

    def dispatch_task_slot(
        self,
        conv_id: str,
        prompt_file: str,
        model_candidates: List[str] | None = None,
        mount_dir: str = "",
        auto_launch: bool = True,
    ) -> Dict[str, Any]:
        self.calls.append({"op": "dispatch_task_slot", "conv_id": conv_id, "models": model_candidates, "mount_dir": mount_dir})
        if hasattr(self, "dispatch_handler") and self.dispatch_handler:
            return self.dispatch_handler(conv_id=conv_id, prompt_file=prompt_file, model_candidates=model_candidates, mount_dir=mount_dir)
        return {"ok": True, "conv_id": conv_id, "last_assistant_text": "OLD"}

    def poll_task_slot(
        self,
        conv_id: str,
        approve_verified_card: bool = False,
        expected_card_sha256: str = "",
        prefer_always_allow: bool = False,
        deny_verified_card: bool = False,
    ) -> Dict[str, Any]:
        self.calls.append(
            {
                "op": "poll_task_slot",
                "conv_id": conv_id,
                "approve": approve_verified_card,
                "prefer_always_allow": prefer_always_allow,
                "deny": deny_verified_card,
                "sha": expected_card_sha256,
            }
        )
        if deny_verified_card:
            return {"ok": True, "conv_id": conv_id, "denied_card": True, "in_progress": False}
        if self.poll_sequence:
            return self.poll_sequence.pop(0)
        return {"ok": True, "conv_id": conv_id, "in_progress": False, "last_assistant_text": "NEW_READONLY_RESULT"}


class TestOffloadEngineAndFallback(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.sleeps: List[float] = []
        self.bridge = SubagentsBridge(
            shared_state_dir=self.root / "shared",
            subagents_dir=self.root / "nonexistent_subagents",
            sleep_fn=self.sleeps.append,
        )
        self.ax = FakeAxBackend()
        self.engine = OffloadEngine(
            ax_backend=self.ax,
            bridge=self.bridge,
            offload_state_dir=self.root / "offload",
            sleep_fn=self.sleeps.append,
        )

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_rate_limit_backoff_and_peer_model_fallback(self) -> None:
        seq = [
            {"ok": False, "code": 19, "rate_limited": True, "error": "Too many requests"},
            {"ok": False, "code": 19, "quota_exhausted": True, "error": "Carbon High quota exhausted"},
            {"ok": True, "model_actual": "Neon High", "response": "recovered on peer model"},
        ]
        self.ax.temp_chat_handler = lambda _t, _m: seq.pop(0)
        res = self.engine.run_temp_chat_with_resilience(
            prompt="诊断堆栈",
            primary_models=["Carbon High", "Carbon 高"],
            peer_fallback_models=["Neon High", "Neon 高"],
            rule_id="R07",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["tier_used"], "peer_fallback")
        self.assertEqual(self.sleeps, [5])
        self.assertEqual(self.engine.load_stats()["total_offloads"], 1)

    def test_all_quota_exhausted_micro_vs_heavy_fallback(self) -> None:
        self.ax.temp_chat_handler = lambda _t, _m: {"ok": False, "code": 19, "quota_exhausted": True, "error": "over quota"}

        micro = self.engine.run_temp_chat_with_resilience(
            prompt="润色这句简短注释",
            primary_models=["Hydrogen"],
            peer_fallback_models=["Carbon"],
            rule_id="R24",
            channel="temp_chat_single",
        )
        self.assertFalse(micro["ok"])
        self.assertEqual(micro["fallback_action"], "allow_agy_local_micro_fallback")

        large = self.engine.run_temp_chat_with_resilience(
            prompt="长文本" * 2000,
            primary_models=["Neon High"],
            peer_fallback_models=["Carbon High"],
            rule_id="R21",
            channel="temp_chat_single",
        )
        self.assertFalse(large["ok"])
        self.assertEqual(large["fallback_action"], "pause_and_ask_user")

    def test_two_stage_pipeline_neon_to_hydrogen(self) -> None:
        res = self.engine.execute_offload(prompt="整理这份 PR 描述与 CHANGELOG", rule_id="R25")
        self.assertTrue(res["ok"])
        self.assertEqual(res["channel"], "temp_chat_pipeline")
        temp_calls = [c for c in self.ax.calls if c["op"] == "run_temp_chat"]
        self.assertEqual(len(temp_calls), 2)
        self.assertIn("Neon High", temp_calls[0]["models"])
        self.assertIn("Hydrogen", temp_calls[1]["models"])

    def test_review_3x_cluster_and_merge_gate_hard_block(self) -> None:
        blocked = self.engine.execute_review(content="diff...", stage="pre_merge", diff_lines=20)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["route"], "keep_agy_local")

        ok_rev = self.engine.execute_review(content="def f(x): return x + 1\n", stage="small_diff", diff_lines=10)
        self.assertTrue(ok_rev["ok"])
        self.assertEqual(len(ok_rev["perspectives"]), 3)
        for call in self.ax.calls:
            self.assertIn("防过度审查硬校准准则", call["prompt"])

    def test_deep_research_native_two_phase_and_dual_blind_6x(self) -> None:
        p1 = self.engine.execute_deep_research(topic="对比主流开源分布式存储系统架构", strategy="native", phase="plan")
        self.assertTrue(p1["ok"])
        self.assertTrue(p1["ready_to_start"])
        self.assertEqual(p1["conv_id"], "sidebar.conversation.dr1")

        p2 = self.engine.execute_deep_research(topic="对比主流开源分布式存储系统架构", strategy="native", phase="confirm", conv_id=p1["conv_id"])
        self.assertTrue(p2["ok"])
        self.assertIn("Deep Research Report", p2["response"])

        blind = self.engine.execute_deep_research(
            topic="核查某政策条款真伪",
            strategy="dual_blind",
            claims=["命题 A", "命题 B", "命题 C"],
        )
        self.assertTrue(blind["ok"])
        self.assertEqual(blind["worker_count"], 6)

    def test_canvas_and_batch_6x(self) -> None:
        c_res = self.engine.execute_offload(prompt="绘制 LaTeX TikZ 架构图", rule_id="R23")
        self.assertTrue(c_res["ok"])
        self.assertEqual(c_res["canvas_mode"], "code")

        b_res = self.engine.execute_offload(
            prompt="批量推断以下反编译函数语义",
            rule_id="R15",
            batch_items=["void sub_1(){}", "int sub_2(int a){return a;}", "void sub_3(){}"],
        )
        self.assertTrue(b_res["ok"])
        self.assertEqual(b_res["batch_count"], 3)

    def test_readonly_task_slot_blocks_write_card_and_approves_safe_read_card(self) -> None:
        ws = str(self.root / "ws")
        Path(ws).mkdir()
        self.bridge.save_task_pool(ws, ["sidebar.conversation.slot1"])

        # 场景 A：写文件确认卡被只读门禁硬拦截并自动调用 deny_verified_card 清卡防槽位死锁
        write_sha = compute_card_fingerprint('要运行“write_to_file”吗？', f"{ws}/app.py")
        self.ax.poll_sequence = [
            {
                "ok": True,
                "in_progress": False,
                "confirmation_title": '要运行“write_to_file”吗？',
                "confirmation_body": f"{ws}/app.py",
                "confirmation_sha256": write_sha,
            }
        ]
        res_block = self.engine.execute_offload(prompt="只读初审", rule_id="R05", workspace_dir=ws)
        self.assertFalse(res_block["ok"])
        self.assertEqual(res_block["status"], "blocked_by_readonly_safety_gate")
        self.assertTrue(res_block.get("card_denied"))
        deny_calls = [c for c in self.ax.calls if c["op"] == "poll_task_slot" and c.get("deny")]
        self.assertEqual(len(deny_calls), 1)
        self.assertEqual(deny_calls[0]["sha"], write_sha)
        # 租约必须释放
        self.assertEqual(len(self.bridge.load_active_leases()), 0)

        # 场景 B：白名单只读工具确认卡自动核验指纹放行并拿到结果（优先 always_allow）
        read_title = '要运行“view_file”吗？'
        read_body = f"{ws}/README.md"
        read_sha = compute_card_fingerprint(read_title, read_body)
        self.ax.poll_sequence = [
            {"ok": True, "in_progress": True, "confirmation_title": read_title, "confirmation_body": read_body, "confirmation_sha256": read_sha},
            {"ok": True, "in_progress": True, "approved_tool": "view_file"},
            {"ok": True, "in_progress": False, "last_assistant_text": "CLEAN_AUDIT_TEXT"},
        ]
        res_ok = self.engine.execute_offload(prompt="只读初审", rule_id="R05", workspace_dir=ws)
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["response"], "CLEAN_AUDIT_TEXT")
        approve_calls = [c for c in self.ax.calls if c["op"] == "poll_task_slot" and c.get("approve")]
        self.assertEqual(len(approve_calls), 1)
        self.assertEqual(approve_calls[0]["sha"], read_sha)
        self.assertTrue(approve_calls[0]["prefer_always_allow"])

    def test_review_mid_dev_prescreen_sets_advisory_only(self) -> None:
        ws = str(self.root / "ws_rev")
        Path(ws).mkdir()
        self.bridge.save_task_pool(ws, ["sidebar.conversation.rev1"])
        res = self.engine.execute_review(
            content="请跨文件静态走查 auth 模块",
            stage="mid_dev_prescreen",
            cross_file_navigation=True,
            workspace_dir=ws,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["rule_id"], "R05")
        self.assertTrue(res["advisory_only"])

    def test_deep_research_native_quota_exhausted_pauses_for_user(self) -> None:
        self.ax.dr_handler = lambda **_kw: {"ok": False, "code": 19, "quota_exhausted": True, "error": "Deep Research quota exhausted"}
        res = self.engine.execute_deep_research(topic="对比主流开源向量数据库", strategy="native", phase="auto")
        self.assertFalse(res["ok"])
        self.assertEqual(res["fallback_action"], "pause_and_ask_user")

    def test_deep_research_defaults_and_normalizes_phase_to_auto_and_v131_contracts(self) -> None:
        # 1. 省略 phase 默认透传 "auto" 并写入 prompt_file
        r_default = self.engine.execute_deep_research(topic="对比主流开源分布式存储系统架构", strategy="native")
        self.assertTrue(r_default["ok"])
        self.assertEqual(r_default["phase"], "auto")
        call_default = self.ax.calls[-1]
        self.assertEqual(call_default["op"], "run_deep_research")
        self.assertEqual(call_default["phase"], "auto")
        self.assertTrue(call_default["prompt_file"])
        self.assertTrue(call_default["close_window"])

        # 2. 空字符串与未知 phase 统一归一为 "auto"
        for raw_phase in ("", "   ", "invalid_phase"):
            r_norm = self.engine.execute_deep_research(
                topic="对比主流开源向量数据库",
                strategy="native",
                phase=raw_phase,
            )
            self.assertTrue(r_norm["ok"])
            self.assertEqual(r_norm["phase"], "auto")
            call_norm = self.ax.calls[-1]
            self.assertEqual(call_norm["phase"], "auto")
            self.assertTrue(call_norm["prompt_file"])
            self.assertTrue(call_norm["close_window"])

        # 3. 校验 v1.3.1 全局版本与 MIN_SHARED_AX_VERSION 契约
        repo_root = Path(__file__).resolve().parent.parent
        pj = json.loads((repo_root / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(pj["version"], "1.3.1")
        self.assertEqual(MIN_SHARED_AX_VERSION, (1, 3, 1))
        swift_src = (repo_root / "src" / "ax_offload_helper.swift").read_text(encoding="utf-8")
        self.assertIn('let kHelperVersion = "1.3.1"', swift_src)

    def test_get_status_reports_ledger_and_bridge_fields(self) -> None:
        self.engine.execute_offload(prompt="润色注释", rule_id="R24")
        st = self.engine.get_status(check_ax=True)
        self.assertTrue(st["ok"])
        self.assertEqual(st["version"], "1.3.1")
        self.assertEqual(st["rules_registered"], 30)
        self.assertEqual(st["chat_session_mode"], "standard")
        self.assertTrue(st["auto_delete_standard_chat"])
        self.assertEqual(st["savings_ledger"]["total_offloads"], 1)
        self.assertGreater(st["savings_ledger"]["estimated_saved_tokens"], 0)
        self.assertIn("shared_ui_lock_path", st["subagents_bridge"])

    def test_standard_chat_mode_with_auto_delete_and_temporary_revert(self) -> None:
        r_std = self.engine.execute_offload(prompt="推导正则表达式", rule_id="R11")
        self.assertTrue(r_std["ok"])
        std_call = [c for c in self.ax.calls if c["op"] == "run_temp_chat"][-1]
        self.assertEqual(std_call["session_mode"], "standard")
        self.assertTrue(std_call["delete_chat"])

        # 一键切换回临时对话模式（可无损还原）
        self.engine.chat_session_mode = "temporary"
        r_tmp = self.engine.execute_offload(prompt="推导正则表达式", rule_id="R11")
        self.assertTrue(r_tmp["ok"])
        tmp_call = [c for c in self.ax.calls if c["op"] == "run_temp_chat"][-1]
        self.assertEqual(tmp_call["session_mode"], "temporary")
        self.assertFalse(tmp_call["delete_chat"])

    def test_canvas_channel_rate_limit_backoff_and_quota_fallback(self) -> None:
        seq = [
            {"ok": False, "code": 19, "rate_limited": True, "error": "Too many requests"},
            {"ok": False, "code": 19, "quota_exhausted": True, "error": "Carbon High exhausted"},
            {"ok": True, "model_actual": "Neon High", "response": "\\begin{tikzpicture}\\end{tikzpicture}", "canvas_mode": "code"},
        ]
        self.ax.canvas_handler = lambda **_kw: seq.pop(0)
        res = self.engine.execute_offload(prompt="绘制 LaTeX TikZ 图", rule_id="R23")
        self.assertTrue(res["ok"])
        self.assertEqual(res["tier_used"], "peer_fallback")
        self.assertEqual(self.sleeps, [5])

        # 全部耗尽时触发护额分级回退
        self.ax.canvas_handler = lambda **_kw: {"ok": False, "code": 19, "quota_exhausted": True, "error": "over quota"}
        res_q = self.engine.execute_offload(prompt="长图" * 1500, rule_id="R23")
        self.assertFalse(res_q["ok"])
        self.assertEqual(res_q["fallback_action"], "pause_and_ask_user")

    def test_readonly_task_slot_handles_missing_slot_rate_limit_unknown_attention_and_echo(self) -> None:
        ws = str(self.root / "ws_edge")
        Path(ws).mkdir()
        self.bridge.save_task_pool(ws, ["sidebar.conversation.e1"])

        # 1. conv_found=False 早退并自动驱逐坏槽位
        self.ax.poll_sequence = [{"ok": True, "conv_found": False}]
        r1 = self.engine.execute_offload(prompt="浅层侦察", rule_id="R06", workspace_dir=ws)
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["status"], "slot_not_found")
        self.assertTrue(r1.get("slot_evicted"))
        self.assertEqual(self.bridge.load_task_pool(), {})

        # 重新注册槽位继续验证其余分支
        self.bridge.save_task_pool(ws, ["sidebar.conversation.e2"])

        # 2. rate_limited 早退
        self.ax.poll_sequence = [{"ok": True, "conv_found": True, "rate_limited": True}]
        r2 = self.engine.execute_offload(prompt="浅层侦察", rule_id="R06", workspace_dir=ws)
        self.assertFalse(r2["ok"])
        self.assertTrue(r2["rate_limited"])

        # 3. 无标题 needs_attention 阻断
        self.ax.poll_sequence = [{"ok": True, "conv_found": True, "needs_attention": True}]
        r3 = self.engine.execute_offload(prompt="浅层侦察", rule_id="R06", workspace_dir=ws)
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["status"], "blocked_by_readonly_safety_gate")

        # 4. 首轮用户回显被忽略，下一轮真正回复被接受
        self.ax.poll_sequence = [
            {"ok": True, "conv_found": True, "in_progress": False, "last_assistant_text": "[GEMINI-OFFLOAD-READONLY rule=R06 ...]"},
            {"ok": True, "conv_found": True, "in_progress": False, "last_assistant_text": "REAL_ASSISTANT_SUMMARY"},
        ]
        r4 = self.engine.execute_offload(prompt="浅层侦察", rule_id="R06", workspace_dir=ws)
        self.assertTrue(r4["ok"])
        self.assertEqual(r4["response"], "REAL_ASSISTANT_SUMMARY")

    def test_readonly_task_slot_passes_mount_dir_strips_thinking_and_evicts_on_code13(self) -> None:
        ws = str(self.root / "ws_mount")
        Path(ws).mkdir()
        self.bridge.save_task_pool(ws, ["sidebar.conversation.m1", "sidebar.conversation.m2"])

        res = self.engine._run_readonly_task_slot(
            prompt="检查目录",
            rule_id="R06",
            workspace_dir=ws,
            models=["Carbon High", "Carbon 高", "Auto", "Neon Medium", "氦"],
        )
        self.assertTrue(res["ok"])
        disp_call = [c for c in self.ax.calls if c["op"] == "dispatch_task_slot"][-1]
        self.assertEqual(disp_call["mount_dir"], ws)
        self.assertEqual(disp_call["models"], ["Carbon", "Neon", "Helium"])

        # disp code=13 且非 in_progress 自动驱逐坏槽位
        self.ax.dispatch_handler = lambda **_kw: {"ok": False, "code": 13, "error": "目录未关联"}
        r_bad = self.engine._run_readonly_task_slot(prompt="检查", rule_id="R06", workspace_dir=ws)
        self.assertFalse(r_bad["ok"])
        self.assertTrue(r_bad.get("slot_evicted"))
        norm_ws = str(Path(ws).resolve())
        self.assertEqual(self.bridge.load_task_pool().get(norm_ws), ["sidebar.conversation.m2"])

        # disp code=13 但 in_progress=True 时仅报错不误驱逐
        self.ax.dispatch_handler = lambda **_kw: {"ok": False, "code": 13, "in_progress": True, "error": "运行中"}
        r_busy = self.engine._run_readonly_task_slot(prompt="检查", rule_id="R06", workspace_dir=ws)
        self.assertFalse(r_busy["ok"])
        self.assertFalse(r_busy.get("slot_evicted"))
        self.assertEqual(self.bridge.load_task_pool().get(norm_ws), ["sidebar.conversation.m2"])


if __name__ == "__main__":
    unittest.main()
