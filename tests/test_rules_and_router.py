"""单元测试：30 条规则目录完整性、精确模型档位匹配、四级代码审查、口头覆盖与护额回退。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from lib.router import (
    classify_task,
    decide_quota_exhausted_fallback,
    estimate_tokens,
    evaluate_deep_research_boundary,
    evaluate_review_tier,
    load_settings,
    model_matches_target,
    normalize_task_mode_candidates,
    parse_model_spec,
    parse_verbal_override,
)
from lib.rules_catalog import RULES_BY_ID, RULES_BY_NUMBER, RULES_LIST, get_rule


class TestRulesAndRouter(unittest.TestCase):
    def test_all_30_rules_registered_and_contiguous(self) -> None:
        self.assertEqual(len(RULES_LIST), 30)
        self.assertEqual(len(RULES_BY_ID), 30)
        self.assertEqual(set(RULES_BY_NUMBER.keys()), set(range(1, 31)))
        for idx in range(1, 31):
            r = get_rule(idx)
            self.assertEqual(r["rule_id"], f"R{idx:02d}")
            self.assertTrue(r["primary_models"])
            self.assertTrue(r["channel"])

    def test_get_rule_accepts_multiple_formats(self) -> None:
        self.assertEqual(get_rule("#02")["rule_id"], "R02")
        self.assertEqual(get_rule("R16")["number"], 16)
        self.assertEqual(get_rule("29")["rule_id"], "R29")

    def test_exact_model_matching_fixes_substring_bug(self) -> None:
        # 核心 Bug 修复：对话模式下 "Carbon 高" 绝不能误匹配低/标准档 "Carbon"
        self.assertFalse(model_matches_target("Carbon 高", "Carbon", is_task_mode=False))
        self.assertFalse(model_matches_target("Carbon High", "Carbon Low", is_task_mode=False))
        self.assertFalse(model_matches_target("Carbon 中", "Carbon", is_task_mode=False))
        self.assertFalse(model_matches_target("Carbon", "Carbon High", is_task_mode=False))
        self.assertFalse(model_matches_target("Neon 高", "Neon", is_task_mode=False))

        # 精确命中
        self.assertTrue(model_matches_target("Carbon 高", "Carbon High", is_task_mode=False))
        self.assertTrue(model_matches_target("Carbon", "Carbon", is_task_mode=False))
        self.assertTrue(model_matches_target("Carbon 低", "Carbon", is_task_mode=False))
        self.assertTrue(model_matches_target("Neon 高", "Neon High", is_task_mode=False))
        self.assertTrue(model_matches_target("Hydrogen", "Hydrogen", is_task_mode=False))
        self.assertFalse(model_matches_target("Neon High", "Carbon High", is_task_mode=False))

        # 任务模式服务端锁死 think=1，按 family 匹配
        self.assertTrue(model_matches_target("Carbon 高", "Carbon", is_task_mode=True))
        self.assertTrue(model_matches_target("Carbon", "Carbon High", is_task_mode=True))
        self.assertFalse(model_matches_target("Hydrogen", "Carbon", is_task_mode=True))

    def test_verbal_overrides(self) -> None:
        self.assertEqual(parse_verbal_override("这个课题用 AGY 跑，别分流"), "force_local")
        self.assertEqual(parse_verbal_override("请丢给 Gemini 跑一下这个总结"), "force_offload")
        self.assertEqual(parse_verbal_override("正常分析一下这段报错日志"), "auto")

    def test_four_tier_review_gate(self) -> None:
        # 1. 合入终审必留本地 code-reviewer
        merge_gate = evaluate_review_tier(stage="pre_merge", diff_lines=50)
        self.assertFalse(merge_gate["allowed_offload"])
        self.assertEqual(merge_gate["target_executor"], "agy_code_reviewer")

        flag_merge = evaluate_review_tier(stage="small_diff", diff_lines=40, is_merge_gate=True)
        self.assertFalse(flag_merge["allowed_offload"])

        # 2. 重型重构必留本地 16 路集群
        heavy = evaluate_review_tier(stage="small_diff", diff_lines=100, is_heavy_refactor=True)
        self.assertFalse(heavy["allowed_offload"])
        self.assertEqual(heavy["target_executor"], "agy_16x_review_cluster")

        # 3. >300 行大 Diff 拒绝走临时对话盲审
        big_diff = evaluate_review_tier(stage="small_diff", diff_lines=350)
        self.assertFalse(big_diff["allowed_offload"])

        # 4. <=300 行小 Diff 与方案挑刺放行 R04 3 路盲审
        ok_small = evaluate_review_tier(stage="small_diff", diff_lines=220)
        self.assertTrue(ok_small["allowed_offload"])
        self.assertEqual(ok_small["rule_id"], "R04")

        ok_plan = evaluate_review_tier(stage="plan_critique", diff_lines=500)
        self.assertTrue(ok_plan["allowed_offload"])
        self.assertEqual(ok_plan["rule_id"], "R04")

        # 5. 跨文件开发中途初审预筛放行 R05 且标记 advisory_only
        prescreen = evaluate_review_tier(stage="mid_dev_prescreen", cross_file_navigation=True)
        self.assertTrue(prescreen["allowed_offload"])
        self.assertEqual(prescreen["rule_id"], "R05")
        self.assertTrue(prescreen["advisory_only"])

    def test_quota_exhausted_tiered_fallback(self) -> None:
        # 轻量 <2k 单步文本 -> 允许 AGY 无感兜底
        micro = decide_quota_exhausted_fallback(850, channel="temp_chat_single", rule_id="R24")
        self.assertEqual(micro["fallback_action"], "allow_agy_local_micro_fallback")

        # >=2k -> 暂停请示用户
        large = decide_quota_exhausted_fallback(2400, channel="temp_chat_single", rule_id="R24")
        self.assertEqual(large["fallback_action"], "pause_and_ask_user")

        # 重型通道即便 token 不多也不静默偷烧 AGY
        heavy = decide_quota_exhausted_fallback(600, channel="deep_research_native", rule_id="R02")
        self.assertEqual(heavy["fallback_action"], "pause_and_ask_user")

    def test_classify_task_coverage(self) -> None:
        self.assertEqual(classify_task("直接修改业务源码修复支付回调")["decision"], "keep_agy_local")
        self.assertEqual(classify_task("本地跑这段报错堆栈分析")["decision"], "keep_agy_local")
        self.assertEqual(classify_task("用 TikZ 画一张带三线表的 LaTeX 流程图")["rule_id"], "R23")
        self.assertEqual(classify_task("请帮我做去 AI 腔文案润色与降 AI 率")["rule_id"], "R24")
        self.assertEqual(classify_task("把这 20 条 BibTeX 转为 GB/T 7714 参考文献格式")["rule_id"], "R28")
        self.assertEqual(classify_task("起草一份商业合同风险初筛与劳动维权文书")["rule_id"], "R29")
        self.assertEqual(classify_task("做一次 CoreAI 偏微分方程双轨对拍校验")["rule_id"], "R16")
        self.assertEqual(classify_task("帮我分析这张截图", has_images=True)["rule_id"], "R18")
        self.assertEqual(classify_task("精读文档", file_paths=["/Users/demo/paper.pdf"])["rule_id"], "R19")
        self.assertEqual(classify_task("聚合统计", file_paths=["/Users/demo/access.jsonl"])["rule_id"], "R20")

    def test_deep_research_boundary_and_strategy_selection(self) -> None:
        pub_overview = evaluate_deep_research_boundary("全景调研 2026 主流开源向量数据库 Milvus 与 Qdrant 架构对比")
        self.assertTrue(pub_overview["should_offload"])
        self.assertEqual(pub_overview["recommended_strategy"], "native")
        self.assertEqual(pub_overview["rule_id"], "R02")

        pub_policy = evaluate_deep_research_boundary("核查 Google Gemini CLI 个人配额弃用与 ToS 封号政策条款真伪")
        self.assertTrue(pub_policy["should_offload"])
        self.assertEqual(pub_policy["recommended_strategy"], "dual_blind")
        self.assertEqual(pub_policy["rule_id"], "R03")

        priv = evaluate_deep_research_boundary("排查我们私有仓的 Sentry 线上告警")
        self.assertFalse(priv["should_offload"])

    def test_load_settings_merges_local_override_and_env(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            local_cfg = Path(td) / "local.json"
            local_cfg.write_text(
                json.dumps({"math_crosscheck": {"default_ssh_host": "node-from-local"}}),
                encoding="utf-8",
            )
            old_cfg = os.environ.get("GEMINI_OFFLOAD_LOCAL_CONFIG")
            old_ssh = os.environ.get("GEMINI_OFFLOAD_MATH_SSH_HOST")
            try:
                os.environ["GEMINI_OFFLOAD_LOCAL_CONFIG"] = str(local_cfg)
                os.environ.pop("GEMINI_OFFLOAD_MATH_SSH_HOST", None)
                cfg1 = load_settings()
                self.assertEqual(cfg1["math_crosscheck"]["default_ssh_host"], "node-from-local")

                os.environ["GEMINI_OFFLOAD_MATH_SSH_HOST"] = "node-from-env"
                cfg2 = load_settings()
                self.assertEqual(cfg2["math_crosscheck"]["default_ssh_host"], "node-from-env")
            finally:
                if old_cfg is None:
                    os.environ.pop("GEMINI_OFFLOAD_LOCAL_CONFIG", None)
                else:
                    os.environ["GEMINI_OFFLOAD_LOCAL_CONFIG"] = old_cfg
                if old_ssh is None:
                    os.environ.pop("GEMINI_OFFLOAD_MATH_SSH_HOST", None)
                else:
                    os.environ["GEMINI_OFFLOAD_MATH_SSH_HOST"] = old_ssh

    def test_estimate_tokens_positive(self) -> None:
        self.assertGreater(estimate_tokens("你好世界 hello world", expected_output_tokens=100), 100)

    def test_classify_remaining_rules_r06_to_r30(self) -> None:
        cases = [
            ("摸清目录结构做一次浅层侦察", "R06"),
            ("帮我做报错堆栈预诊分析这条 traceback", "R07"),
            ("草拟边界单元测试矩阵", "R08"),
            ("做一下编码前微架构推演和状态机权衡", "R09"),
            ("将这份 OpenAPI 生成强类型样板 TS 与 Mock 数据", "R10"),
            ("推导一条复杂正则表达式和 jq 表达式", "R11"),
            ("把这段算法做跨语言移植转写成 Rust", "R12"),
            ("构造解析器 Fuzzing 畸形语料", "R13"),
            ("诊断这条数据库 EXPLAIN 慢查询并写零停机迁移 SQL", "R14"),
            ("反编译伪代码批量语义还原", "R15"),
            ("Colab 开卡前先做 VRAM 显存核算", "R17"),
            ("压缩这份超长会议逐字稿", "R21"),
            ("抓取陌生 SDK 官方文档并提炼 MWE", "R22"),
            ("整理这份 Git PR 描述和 CHANGELOG", "R25"),
            ("起草新插件 SKILL.md 和 System Prompt", "R26"),
            ("模拟 Reviewer #2 给论文挑刺并写 Rebuttal", "R27"),
            ("整理 Workspace 导入导出和舆情聚类", "R30"),
        ]
        for text, expected_rule in cases:
            res = classify_task(text)
            self.assertEqual(res.get("rule_id"), expected_rule, msg=f"text={text!r} got={res}")

    def test_force_offload_verbal_override_on_unknown_task(self) -> None:
        res = classify_task("帮我随便整理几个点子，丢给 Gemini 跑")
        self.assertEqual(res["decision"], "offload_gemini_app")
        self.assertEqual(res["override"], "force_offload")

    def test_unknown_generic_task_defaults_to_keep_agy_local(self) -> None:
        res = classify_task("今天帮我核对一下这个函数的业务逻辑")
        self.assertEqual(res["decision"], "keep_agy_local")

    def test_parse_model_spec_handles_chinese_and_english_variants(self) -> None:
        self.assertTrue(model_matches_target("Carbon 中", "Carbon Medium", is_task_mode=False))
        self.assertFalse(model_matches_target("Carbon 中", "Carbon High", is_task_mode=False))
        self.assertTrue(model_matches_target("自动", "Auto", is_task_mode=False))
        self.assertTrue(model_matches_target("Hydrogen", "Hydrogen Low", is_task_mode=False))
        self.assertFalse(model_matches_target("Hydrogen 高", "Hydrogen", is_task_mode=False))
        # 氦 / Helium 与 碳/氖/氢/氦 同构解析
        self.assertEqual(parse_model_spec("氦"), ("helium", "default"))
        self.assertEqual(parse_model_spec("Helium High"), ("helium", "high"))
        self.assertEqual(parse_model_spec("碳 高"), ("carbon", "high"))
        self.assertEqual(parse_model_spec("氖 中"), ("neon", "medium"))
        self.assertEqual(parse_model_spec("氢"), ("hydrogen", "default"))
        self.assertTrue(model_matches_target("氦", "Helium", is_task_mode=True))
        self.assertTrue(model_matches_target("氦", "Helium High", is_task_mode=True))
        self.assertFalse(model_matches_target("氦", "Hydrogen", is_task_mode=True))

    def test_normalize_task_mode_candidates_strips_thinking_and_auto(self) -> None:
        self.assertEqual(
            normalize_task_mode_candidates(["Carbon High", "Carbon 高", "Auto", "自动", "Neon Medium", "氦", "Helium 高"]),
            ["Carbon", "Neon", "Helium"],
        )
        self.assertEqual(normalize_task_mode_candidates(["Auto", "自动", ""]), [])
        self.assertEqual(normalize_task_mode_candidates(None), [])

    def test_rules_r24_to_r29_include_helium_fallback(self) -> None:
        for num in range(24, 30):
            r = get_rule(num)
            all_models = list(r["primary_models"]) + list(r["peer_fallback_models"])
            for stage in r.get("pipeline_stages") or []:
                all_models.extend(stage.get("models") or [])
            self.assertIn("Hydrogen", all_models, msg=f"R{num} should reference Hydrogen")
            self.assertIn("Helium", all_models, msg=f"R{num} should include Helium fallback")

    def test_load_settings_chat_session_mode_defaults_and_env_override(self) -> None:
        old_mode = os.environ.pop("GEMINI_OFFLOAD_CHAT_MODE", None)
        old_del = os.environ.pop("GEMINI_OFFLOAD_AUTO_DELETE_CHAT", None)
        try:
            default_cfg = load_settings()
            self.assertEqual(default_cfg.get("chat_session_mode"), "standard")
            self.assertTrue(default_cfg.get("auto_delete_standard_chat"))

            os.environ["GEMINI_OFFLOAD_CHAT_MODE"] = "temporary"
            os.environ["GEMINI_OFFLOAD_AUTO_DELETE_CHAT"] = "false"
            override_cfg = load_settings()
            self.assertEqual(override_cfg.get("chat_session_mode"), "temporary")
            self.assertFalse(override_cfg.get("auto_delete_standard_chat"))
        finally:
            if old_mode is None:
                os.environ.pop("GEMINI_OFFLOAD_CHAT_MODE", None)
            else:
                os.environ["GEMINI_OFFLOAD_CHAT_MODE"] = old_mode
            if old_del is None:
                os.environ.pop("GEMINI_OFFLOAD_AUTO_DELETE_CHAT", None)
            else:
                os.environ["GEMINI_OFFLOAD_AUTO_DELETE_CHAT"] = old_del


if __name__ == "__main__":
    unittest.main()
