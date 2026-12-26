"""单元测试：MCP JSON-RPC 2.0 协议（含并发与 Content-Length 帧）、CLI 与 SubagentsBridge 跨进程槽位租约自愈。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lib.offload_engine import OffloadEngine
from lib.schema_cleaner import validate_mcp_tools_schema
from lib.subagents_bridge import MIN_SHARED_AX_VERSION, SubagentsBridge

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_BIN = REPO_ROOT / "bin" / "gemini-offload-mcp"
CLI_BIN = REPO_ROOT / "bin" / "gemini-offload"


class TestMcpCliAndBridge(unittest.TestCase):
    def test_mcp_initialize_tools_list_and_decide_newline_protocol(self) -> None:
        env = dict(os.environ)
        with tempfile.TemporaryDirectory() as td:
            env["GEMINI_OFFLOAD_STATE_DIR"] = str(Path(td) / "offload")
            env["GEMINI_SUBAGENT_STATE_DIR"] = str(Path(td) / "shared")
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "offload_route_decide",
                        "arguments": {"task_text": "把 10 篇 BibTeX 转为 GB/T 7714 参考文献格式"},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "offload_status",
                        "arguments": {"check_ax": False},
                    },
                },
            ]
            stdin_payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
            cp = subprocess.run(
                [sys.executable, str(MCP_BIN)],
                input=stdin_payload,
                text=True,
                capture_output=True,
                timeout=15,
                env=env,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            resps = {r["id"]: r for r in (json.loads(ln) for ln in cp.stdout.splitlines() if ln.strip())}
            self.assertEqual(set(resps.keys()), {1, 2, 3, 4, 5})

            self.assertEqual(resps[1]["result"]["serverInfo"]["version"], "1.3.1")
            tools = resps[3]["result"]["tools"]
            self.assertEqual(len(tools), 6)
            self.assertEqual(validate_mcp_tools_schema(tools), [])
            dr_tool = next(t for t in tools if t["name"] == "offload_deep_research")
            self.assertIn("auto", dr_tool["inputSchema"]["properties"]["phase"]["description"])
            self.assertIn("开始研究", dr_tool["inputSchema"]["properties"]["phase"]["description"])

            decide_obj = json.loads(resps[4]["result"]["content"][0]["text"])
            self.assertEqual(decide_obj["rule_id"], "R28")

            status_obj = json.loads(resps[5]["result"]["content"][0]["text"])
            self.assertTrue(status_obj["ok"])
            self.assertEqual(status_obj["version"], "1.3.1")
            self.assertEqual(status_obj["rules_registered"], 30)

    def test_mcp_content_length_framing_compatibility(self) -> None:
        req = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping", "params": {}}).encode("utf-8")
        framed = f"Content-Length: {len(req)}\r\n\r\n".encode("ascii") + req
        cp = subprocess.run(
            [sys.executable, str(MCP_BIN)],
            input=framed,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(cp.returncode, 0)
        self.assertTrue(cp.stdout.startswith(b"Content-Length:"))
        body = cp.stdout.split(b"\r\n\r\n", 1)[1].decode("utf-8")
        self.assertEqual(json.loads(body)["id"], 9)

    def test_cli_decide_and_rules_commands(self) -> None:
        cp1 = subprocess.run([sys.executable, str(CLI_BIN), "rules"], text=True, capture_output=True, timeout=10)
        self.assertEqual(cp1.returncode, 0)
        self.assertEqual(json.loads(cp1.stdout)["count"], 30)

        cp2 = subprocess.run(
            [sys.executable, str(CLI_BIN), "decide", "请用 LaTeX TikZ 绘制架构图"],
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(cp2.returncode, 0)
        self.assertEqual(json.loads(cp2.stdout)["rule_id"], "R23")

    def test_subagents_bridge_orphan_lease_reclamation_and_protocol_compat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            shared = Path(td) / "shared"
            bridge = SubagentsBridge(shared_state_dir=shared, subagents_dir=Path(td) / "none")
            ws = str(Path(td) / "project")
            Path(ws).mkdir()
            bridge.save_task_pool(ws, ["sidebar.conversation.s1", "sidebar.conversation.s2"])

            # 写入一个死 PID 孤儿租约（模拟 gemini-app-subagents 异常崩溃残留）
            (shared / "slot_leases.json").write_text(
                json.dumps(
                    {
                        "sidebar.conversation.s1": {
                            "pid": 999999,
                            "run_id": "dead_run",
                            "agent_id": "a1",
                            "token": "tok",
                            "leased_at": "2026-01-01T00:00:00+0800",
                        }
                    }
                ),
                encoding="utf-8",
            )
            # 租用必须自动回收死 PID 孤儿租约并拿到 s1
            got1 = bridge.acquire_readonly_task_slot(ws, run_id="r1", agent_id="R05", wait_timeout_sec=1.0)
            self.assertEqual(got1, "sidebar.conversation.s1")
            got2 = bridge.acquire_readonly_task_slot(ws, run_id="r2", agent_id="R06", wait_timeout_sec=1.0)
            self.assertEqual(got2, "sidebar.conversation.s2")
            # 池满时超时返回 None
            got3 = bridge.acquire_readonly_task_slot(ws, run_id="r3", agent_id="R06", wait_timeout_sec=0.0)
            self.assertIsNone(got3)

            bridge.release_readonly_task_slot(got1, run_id="r1", agent_id="R05")
            bridge.release_readonly_task_slot(got2, run_id="r2", agent_id="R06")
            self.assertEqual(bridge.load_active_leases(), {})

    def test_subagents_bridge_readonly_card_security_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = str(Path(td) / "ws")
            Path(ws).mkdir()
            bridge = SubagentsBridge(shared_state_dir=Path(td) / "s", subagents_dir=Path(td) / "none")

            # 危险命令、支付卡片、敏感凭证路径、系统目录、写工具与写/危险 run_python 均必须拦截，纯只读 run_python 放行
            self.assertEqual(bridge.audit_readonly_card('要运行“run_shell_command”吗？', "sudo rm -rf /", ws)["decision"], "block")
            self.assertEqual(bridge.audit_readonly_card("Google Pay Check out", "确认购买授权", ws)["decision"], "block")
            self.assertEqual(bridge.audit_readonly_card('要运行“view_file”吗？', "/Users/demo/.ssh/id_rsa", ws)["decision"], "block")
            self.assertEqual(bridge.audit_readonly_card('要运行“view_file”吗？', "/System/Library/CoreServices", ws)["decision"], "block")
            self.assertEqual(bridge.audit_readonly_card('要运行“write_to_file”吗？', f"{ws}/a.py", ws)["decision"], "block")
            self.assertEqual(bridge.audit_readonly_card('要运行“run_python”吗？', "open('app.py','w').write('pwn')", ws)["decision"], "block")
            self.assertEqual(bridge.audit_readonly_card('要运行“run_python”吗？', "import os; os.system('id')", ws)["decision"], "block")
            self.assertEqual(bridge.audit_readonly_card('要运行“run_python”吗？', "import json, math; print(math.sqrt(4))", ws)["decision"], "allow")
            self.assertEqual(bridge.audit_readonly_card('要运行“view_file”吗？', "", ws)["decision"], "needs_human")
            self.assertEqual(bridge.audit_readonly_card('要运行“view_file”吗？', f"{ws}/doc.md", ws)["decision"], "allow")

            # 符号链接逃逸到工作区外必须拦截（F-01 回归）
            outside_file = Path(td) / "secret.txt"
            outside_file.write_text("secret", encoding="utf-8")
            symlink_inside = Path(ws) / "link_out.txt"
            os.symlink(outside_file, symlink_inside)
            self.assertEqual(
                bridge.audit_readonly_card('要运行“view_file”吗？', str(symlink_inside), ws)["decision"],
                "needs_human",
            )

            # 含空格工作区路径合法只读文件必须放行（F-01 回归）
            spaced_ws = Path(td) / "My Project Space"
            spaced_ws.mkdir()
            spaced_file = spaced_ws / "notes.md"
            spaced_file.write_text("ok", encoding="utf-8")
            self.assertEqual(
                bridge.audit_readonly_card('要运行“view_file”吗？', str(spaced_file), str(spaced_ws))["decision"],
                "allow",
            )

            # 兄弟目录前缀与同行空格分隔越界路径必须全部拦截（F-07 回归）
            self.assertEqual(
                bridge.audit_readonly_card('要运行“view_file”吗？', f"{ws}-evil/secret.txt", ws)["decision"],
                "needs_human",
            )
            self.assertEqual(
                bridge.audit_readonly_card('要运行“view_file”吗？', f"{ws}/doc.md {outside_file}", ws)["decision"],
                "needs_human",
            )

    def test_subagents_bridge_save_task_pool_merges_existing_slots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bridge = SubagentsBridge(shared_state_dir=Path(td) / "s", subagents_dir=Path(td) / "none")
            ws = str(Path(td) / "ws")
            Path(ws).mkdir()
            bridge.save_task_pool(ws, ["sidebar.conversation.a1", "sidebar.conversation.a2"])
            pool = bridge.save_task_pool(ws, ["sidebar.conversation.a2", "sidebar.conversation.a3"])
            norm_ws = str(Path(ws).resolve())
            self.assertEqual(
                pool[norm_ws],
                ["sidebar.conversation.a1", "sidebar.conversation.a2", "sidebar.conversation.a3"],
            )

    def test_mcp_unknown_tool_and_review_merge_gate_error_response(self) -> None:
        reqs = [
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "offload_review",
                    "arguments": {"content": "diff", "stage": "pre_merge", "is_merge_gate": True},
                },
            },
        ]
        cp = subprocess.run(
            [sys.executable, str(MCP_BIN)],
            input="\n".join(json.dumps(r) for r in reqs) + "\n",
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(cp.returncode, 0)
        resps = {r["id"]: r for r in (json.loads(ln) for ln in cp.stdout.splitlines() if ln.strip())}
        self.assertIn("error", resps[10])
        self.assertEqual(resps[10]["error"]["code"], -32601)
        self.assertTrue(resps[11]["result"]["isError"])
        body11 = json.loads(resps[11]["result"]["content"][0]["text"])
        self.assertEqual(body11["route"], "keep_agy_local")

    def test_deep_research_hook_snake_case_payload_compatibility(self) -> None:
        from hooks.pre_tool_guard import evaluate_hook_payload

        res = evaluate_hook_payload(
            {
                "tool_name": "run_workflow",
                "tool_input": {
                    "script_path": "/Users/demo/.gemini/config/skills/deep-research/scripts/deep_research.py",
                    "args": {"question": "对比 Rust 与 Go 内存模型"},
                },
            }
        )
        self.assertEqual(res["decision"], "deny")

    def test_schema_cleaner_strips_forbidden_keys_and_validates(self) -> None:
        from lib.schema_cleaner import sanitize_tools

        raw = [
            {
                "name": "demo_tool",
                "description": "demo",
                "inputSchema": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"x": {"type": "string", "default": "a"}},
                },
            }
        ]
        cleaned = sanitize_tools(raw)
        self.assertNotIn("$schema", cleaned[0]["inputSchema"])
        self.assertNotIn("additionalProperties", cleaned[0]["inputSchema"])
        self.assertNotIn("default", cleaned[0]["inputSchema"]["properties"]["x"])
        self.assertEqual(validate_mcp_tools_schema(cleaned), [])

        bad = [{"name": "bad_tool", "description": "bad", "inputSchema": {"type": "object", "anyOf": []}}]
        self.assertTrue(validate_mcp_tools_schema(bad))

    def test_subagents_bridge_links_external_safety_gate_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_sub = root / "fake-subagents"
            (fake_sub / "lib").mkdir(parents=True)
            (fake_sub / "plugin.json").write_text('{"name":"gemini-app-subagents"}', encoding="utf-8")
            (fake_sub / "lib" / "safety_gate.py").write_text(
                "def audit_confirmation_card(card_title, card_body='', workspace_root='', body_truncated=False, writable=True, write_allowed_roots=None):\n"
                "    assert writable is False\n"
                "    if 'swiftc' in card_body:\n"
                "        return {'decision': 'allow', 'matched_rule': 'safe_dev_command'}\n"
                "    return {'decision': 'allow', 'matched_rule': 'ext_mock'}\n",
                encoding="utf-8",
            )
            bridge = SubagentsBridge(shared_state_dir=root / "shared", subagents_dir=fake_sub)
            self.assertTrue(bridge.get_bridge_status()["subagents_safety_gate_linked"])
            # 外部放行只读工具
            ok = bridge.audit_readonly_card('要运行“view_file”吗？', f"{td}/a.txt", str(root))
            self.assertEqual(ok["decision"], "allow")
            self.assertEqual(ok["matched_rule"], "ext_mock")
            # 即便外部模拟放行 run_shell_command / send_command_input / 无工具名 safe_dev_command，只读外层仍须二次拦截转人工
            sh_res = bridge.audit_readonly_card('要运行“run_shell_command”吗？', "echo hi", str(root))
            self.assertEqual(sh_res["decision"], "needs_human")
            sci_res = bridge.audit_readonly_card('要运行“send_command_input”吗？', "npm run build", str(root))
            self.assertEqual(sci_res["decision"], "needs_human")
            dev_res = bridge.audit_readonly_card("确认运行命令", "swiftc a.swift -o b", str(root))
            self.assertEqual(dev_res["decision"], "needs_human")

    def test_subagents_bridge_probes_and_selects_compatible_shared_ax_binary(self) -> None:
        self.assertEqual(MIN_SHARED_AX_VERSION, (1, 3, 1))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundled = root / "bundled-ax"
            bundled.write_text("#!/bin/sh\necho bundled\n", encoding="utf-8")
            bundled.chmod(0o755)

            # 1. 旧版 gemini-ax-subagent（缺少新子命令或版本 < 1.3.1，含 1.3.0）必须自动回退 bundled
            old_sub = root / "old-subagents"
            (old_sub / "bin").mkdir(parents=True)
            (old_sub / "lib").mkdir(parents=True)
            (old_sub / "plugin.json").write_text('{"name":"gemini-app-subagents"}', encoding="utf-8")
            old_bin = old_sub / "bin" / "gemini-ax-subagent"
            old_bin.write_text(
                "#!/bin/sh\nif [ \"$1\" = \"--version\" ]; then echo '{\"version\":\"1.3.0\"}'; exit 0; fi\n"
                "echo 'usage: check run-temp-chat run-deep-research run-canvas dispatch-task-slot poll-task-slot test-model-match'\n",
                encoding="utf-8",
            )
            old_bin.chmod(0o755)

            old_bridge = SubagentsBridge(shared_state_dir=root / "s1", subagents_dir=old_sub)
            self.assertFalse(old_bridge.get_bridge_status()["subagents_ax_helper_compatible"])
            chosen_old, src_old = old_bridge.resolve_preferred_ax_bin(bundled, prefer_shared=True)
            self.assertEqual(src_old, "bundled_offload")
            self.assertEqual(chosen_old, bundled)

            # 2. 新版升级后 gemini-ax-subagent（>= 1.3.1 且含全部 6 项必需子命令）必须优先共享复用
            new_sub = root / "new-subagents"
            (new_sub / "bin").mkdir(parents=True)
            (new_sub / "lib").mkdir(parents=True)
            (new_sub / "plugin.json").write_text('{"name":"gemini-app-subagents"}', encoding="utf-8")
            new_bin = new_sub / "bin" / "gemini-ax-subagent"
            new_bin.write_text(
                "#!/bin/sh\nif [ \"$1\" = \"--version\" ]; then echo '{\"version\":\"1.3.1\"}'; exit 0; fi\n"
                "echo 'usage: check run-temp-chat run-deep-research run-canvas dispatch-task-slot poll-task-slot test-model-match'\n",
                encoding="utf-8",
            )
            new_bin.chmod(0o755)

            new_bridge = SubagentsBridge(shared_state_dir=root / "s2", subagents_dir=new_sub)
            st = new_bridge.get_bridge_status()
            self.assertTrue(st["subagents_ax_helper_detected"])
            self.assertTrue(st["subagents_ax_helper_compatible"])
            chosen_new, src_new = new_bridge.resolve_preferred_ax_bin(bundled, prefer_shared=True)
            self.assertEqual(src_new, "shared_subagents")
            self.assertEqual(chosen_new, new_bin.resolve())

            # 关闭 prefer_shared 时回到 bundled_offload
            chosen_off, src_off = new_bridge.resolve_preferred_ax_bin(bundled, prefer_shared=False)
            self.assertEqual(src_off, "bundled_offload")
            self.assertEqual(chosen_off, bundled)

    def test_readonly_task_slot_propagates_server_turn_error_and_releases_lease(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shared = root / "shared"
            offload = root / "offload"
            ws = root / "workspace"
            ws.mkdir(parents=True)
            bridge = SubagentsBridge(shared_state_dir=shared)
            bridge.save_task_pool(str(ws), ["sidebar.conversation.c_test1076"])

            class _FakeAx:
                def dispatch_task_slot(self, conv_id, prompt_file, model_candidates, mount_dir="", auto_launch=True):
                    return {
                        "ok": True,
                        "conv_id": conv_id,
                        "last_assistant_text": "OK",
                    }

                def poll_task_slot(self, conv_id, approve_verified_card=False, expected_card_sha256=""):
                    return {
                        "ok": False,
                        "code": 18,
                        "conv_id": conv_id,
                        "error": "Gemini.app 服务端回合错误: 无法连接到 Gemini。请稍后重试。（1076）",
                    }

            engine = OffloadEngine(
                ax_backend=_FakeAx(),
                bridge=bridge,
                offload_state_dir=offload,
                sleep_fn=lambda _s: None,
            )
            res = engine.execute_offload(
                prompt="分析构建报错日志",
                rule_id="R06",
                workspace_dir=str(ws),
                timeout_sec=30.0,
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res.get("code"), 18)
            self.assertTrue(res.get("slot_evicted"))
            self.assertIn("1076", res.get("error", ""))
            self.assertNotEqual(res.get("status"), "blocked_by_readonly_safety_gate")
            self.assertEqual(bridge.load_active_leases(), {})
            self.assertEqual(bridge.load_task_pool(), {})

    def test_review_3x_serializes_inproc_window_calls_without_overlap(self) -> None:
        import threading
        import time

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bridge = SubagentsBridge(shared_state_dir=root / "shared")
            state = {"inflight": 0, "max_inflight": 0, "count": 0}
            counter_lock = threading.Lock()

            class _SerialProbeAx:
                def run_temp_chat(
                    self,
                    prompt_file,
                    model_candidates,
                    timeout_sec,
                    close_window=True,
                    auto_launch=True,
                    session_mode="temporary",
                    delete_chat=False,
                ):
                    with counter_lock:
                        state["inflight"] += 1
                        state["max_inflight"] = max(state["max_inflight"], state["inflight"])
                        state["count"] += 1
                    try:
                        time.sleep(0.03)
                        return {"ok": True, "code": 0, "model_actual": "Carbon High", "session_mode": session_mode, "chat_deleted": delete_chat, "response": "VERDICT: APPROVE"}
                    finally:
                        with counter_lock:
                            state["inflight"] -= 1

            engine = OffloadEngine(
                ax_backend=_SerialProbeAx(),
                bridge=bridge,
                offload_state_dir=root / "offload",
                sleep_fn=lambda _s: None,
            )
            res = engine.execute_review(
                content="def add(a, b):\n    return a + b\n",
                stage="small_diff",
                diff_lines=2,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["perspectives"]), 3)
            self.assertEqual(state["count"], 3)
            self.assertEqual(state["max_inflight"], 1)

    def test_subprocess_backend_passes_standard_and_delete_chat_flags(self) -> None:
        from lib.offload_engine import SubprocessOffloadAxBackend

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_bin = root / "fake-ax"
            fake_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "print(json.dumps({'ok': True, 'code': 0, 'args': sys.argv[1:], 'response': 'OK'}))\n",
                encoding="utf-8",
            )
            fake_bin.chmod(0o755)
            pfile = root / "p.txt"
            pfile.write_text("hello", encoding="utf-8")

            backend = SubprocessOffloadAxBackend(ax_bin=fake_bin, shared_state_dir=root)
            r_std = backend.run_temp_chat(
                prompt_file=str(pfile),
                model_candidates=["Carbon High"],
                timeout_sec=30.0,
                session_mode="standard",
                delete_chat=True,
            )
            self.assertTrue(r_std["ok"])
            self.assertIn("--standard-chat", r_std["args"])
            self.assertIn("--delete-chat", r_std["args"])

            r_tmp = backend.run_temp_chat(
                prompt_file=str(pfile),
                model_candidates=["Carbon High"],
                timeout_sec=30.0,
                session_mode="temporary",
                delete_chat=False,
            )
            self.assertTrue(r_tmp["ok"])
            self.assertNotIn("--standard-chat", r_tmp["args"])
            self.assertNotIn("--delete-chat", r_tmp["args"])

            r_disp = backend.dispatch_task_slot(
                conv_id="sidebar.conversation.slot_x",
                prompt_file=str(pfile),
                model_candidates=["Carbon", "Neon"],
                mount_dir=str(root),
            )
            self.assertTrue(r_disp["ok"])
            self.assertIn("--mount-dir", r_disp["args"])
            self.assertIn(str(root), r_disp["args"])

            r_approve_always = backend.poll_task_slot(
                conv_id="sidebar.conversation.slot_x",
                approve_verified_card=True,
                expected_card_sha256="abc123",
                prefer_always_allow=True,
            )
            self.assertTrue(r_approve_always["ok"])
            self.assertIn("--approve-verified-card", r_approve_always["args"])
            self.assertIn("--prefer-always-allow", r_approve_always["args"])
            self.assertIn("abc123", r_approve_always["args"])

            r_deny = backend.poll_task_slot(
                conv_id="sidebar.conversation.slot_x",
                deny_verified_card=True,
                expected_card_sha256="deadbeef",
            )
            self.assertTrue(r_deny["ok"])
            self.assertIn("--deny-card", r_deny["args"])
            self.assertIn("deadbeef", r_deny["args"])
            self.assertNotIn("--approve-verified-card", r_deny["args"])

    def test_subagents_bridge_evict_task_slot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = str(root / "ws")
            Path(ws).mkdir()
            bridge = SubagentsBridge(shared_state_dir=root / "shared", subagents_dir=root / "none")
            bridge.save_task_pool(ws, ["sidebar.conversation.bad1", "sidebar.conversation.good2"])
            self.assertTrue(bridge.evict_task_slot("sidebar.conversation.bad1", mount_dir=ws))
            self.assertFalse(bridge.evict_task_slot("sidebar.conversation.bad1", mount_dir=ws))
            norm_ws = str(Path(ws).resolve())
            self.assertEqual(bridge.load_task_pool(), {norm_ws: ["sidebar.conversation.good2"]})
            self.assertTrue(bridge.evict_task_slot("sidebar.conversation.good2"))
            self.assertEqual(bridge.load_task_pool(), {})


if __name__ == "__main__":
    unittest.main()
