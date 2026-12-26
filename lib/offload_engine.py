"""Gemini App 智能省额度分流核心执行编排引擎。

职责：
1. 统一调度单步临时对话、双段流水线（Neon High -> Hydrogen）、3 路防过度审查盲审集群、
   6 路正反双盲证伪池、6 路批量逆向伪代码还原、原生 Deep Research 一键自动点击开跑（可选两段式核对）、
   Canvas 源码提取与只读任务槽位执行；
2. 强制执行 #28（禁编造 DOI）与 #29（中国法条先查本地离线库）防幻觉硬门禁；
3. 内置限流指数退避（5s -> 15s -> 45s）、同级模型内部回退与护额式分级回退（<2k vs >=2k tokens）；
4. 跨进程 flock 原子维护省额度统计账本（~/.cache/gemini-app-offload/stats.json）。
"""

from __future__ import annotations

import concurrent.futures
import fcntl
import inspect
import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .math_crosscheck import MathCrosscheckEngine
from .router import (
    classify_task,
    decide_quota_exhausted_fallback,
    estimate_tokens,
    evaluate_deep_research_boundary,
    evaluate_review_tier,
    load_settings,
    normalize_task_mode_candidates,
)
from .rules_catalog import RULES_BY_ID, get_rule
from .subagents_bridge import (
    SubagentsBridge,
    _atomic_write_json,
    compute_card_fingerprint,
    resolve_offload_state_dir,
)

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_AX_BIN = PLUGIN_ROOT / "bin" / "gemini-ax-offload"

ANTI_OVER_REVIEW_PREAMBLE = (
    "【防过度审查硬校准准则】\n"
    "1. 仅报告真实可复现的 Correctness 缺陷、Security 漏洞、Reliability 故障或破坏性契约风险；\n"
    "2. 严禁把明确声明的设计范围、平台能力边界、有意取舍或未承诺功能误判为 Bug；\n"
    "3. 每条发现必须给出具体位置、触发路径、实际影响与最小修复方案；无实质问题时直说 APPROVE。"
)

REVIEW_3X_PERSPECTIVES = [
    {
        "name": "correctness",
        "title": "正确性与边界条件盲审",
        "focus": "核查状态机一致性、空值/边界输入、竞态条件、错误处理与重试幂等性。",
    },
    {
        "name": "security",
        "title": "安全与合规边界盲审",
        "focus": "排查命令注入、路径穿越、越权写入、隐私/密钥泄露与 Google ToS 合规红线。",
    },
    {
        "name": "architecture",
        "title": "接口契约与可靠性盲审",
        "focus": "核查跨模块接口兼容性、超时/资源释放、降级回退逻辑与可维护性。",
    },
]


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())


class SubprocessOffloadAxBackend:
    """生产后端：优先复用已升级兼容的兄弟插件控制器，未装或旧版自动回退自带 bin/gemini-ax-offload。"""

    def __init__(
        self,
        ax_bin: Optional[Path] = None,
        shared_state_dir: Optional[Path] = None,
        ax_source: str = "bundled_offload",
    ) -> None:
        env_bin = os.environ.get("GEMINI_OFFLOAD_AX_BIN", "").strip()
        if env_bin:
            self.ax_bin = Path(os.path.expanduser(env_bin))
            self.ax_source = "env_override"
        else:
            self.ax_bin = Path(ax_bin) if ax_bin else DEFAULT_AX_BIN
            self.ax_source = ax_source
        self.shared_state_dir = Path(shared_state_dir).resolve() if shared_state_dir is not None else None

    def _exec(self, args: List[str], timeout_sec: float = 120.0) -> Dict[str, Any]:
        if not self.ax_bin.is_file():
            return {
                "ok": False,
                "code": 15,
                "error": f"原生 Swift 助手未找到: {self.ax_bin}（请先运行 bash install.sh 或 scripts/setup.sh 编译）",
            }
        env = dict(os.environ)
        if self.shared_state_dir is not None:
            env["GEMINI_SUBAGENT_STATE_DIR"] = str(self.shared_state_dir)
        try:
            cp = subprocess.run(
                [str(self.ax_bin), *args],
                text=True,
                capture_output=True,
                timeout=timeout_sec,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": 124, "error": f"AX 助手执行超时（>{timeout_sec}s）"}
        except Exception as exc:
            return {"ok": False, "code": 15, "error": f"调用 AX 助手失败: {exc}"}

        raw = (cp.stdout or "").strip()
        if raw:
            for line in reversed(raw.splitlines()):
                s = line.strip()
                if s.startswith("{") and s.endswith("}"):
                    try:
                        return json.loads(s)
                    except json.JSONDecodeError:
                        pass
        return {
            "ok": cp.returncode == 0,
            "code": cp.returncode,
            "error": (cp.stderr or raw or f"AX 助手退出码 {cp.returncode}").strip(),
        }

    def check(self, ensure_running: bool = False) -> Dict[str, Any]:
        args = ["check"]
        if ensure_running:
            args.append("--ensure-running")
        return self._exec(args, timeout_sec=20.0)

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
        args = [
            "run-temp-chat",
            "--prompt-file",
            prompt_file,
            "--timeout-sec",
            str(int(max(15, timeout_sec))),
        ]
        if model_candidates:
            args.extend(["--model", ",".join(model_candidates)])
        if session_mode == "standard":
            args.append("--standard-chat")
            if delete_chat:
                args.append("--delete-chat")
        if close_window:
            args.append("--close-window")
        if not auto_launch:
            args.append("--no-auto-launch")
        return self._exec(args, timeout_sec=timeout_sec + 30.0)

    def run_deep_research(
        self,
        phase: str,
        prompt_file: str = "",
        conv_id: str = "",
        edit_prompt_file: str = "",
        model_candidates: Optional[List[str]] = None,
        timeout_sec: float = 900.0,
        close_window: bool = True,
        auto_launch: bool = True,
    ) -> Dict[str, Any]:
        args = [
            "run-deep-research",
            "--phase",
            phase,
            "--timeout-sec",
            str(int(max(30, timeout_sec))),
        ]
        if prompt_file:
            args.extend(["--prompt-file", prompt_file])
        if conv_id:
            args.extend(["--conv-id", conv_id])
        if edit_prompt_file:
            args.extend(["--edit-prompt-file", edit_prompt_file])
        if model_candidates:
            args.extend(["--model", ",".join(model_candidates)])
        if close_window and phase != "plan":
            args.append("--close-window")
        if not auto_launch:
            args.append("--no-auto-launch")
        return self._exec(args, timeout_sec=timeout_sec + 45.0)

    def run_canvas(
        self,
        prompt_file: str,
        model_candidates: Optional[List[str]] = None,
        prefer_code: bool = True,
        timeout_sec: float = 300.0,
        close_window: bool = True,
        auto_launch: bool = True,
    ) -> Dict[str, Any]:
        args = [
            "run-canvas",
            "--prompt-file",
            prompt_file,
            "--timeout-sec",
            str(int(max(20, timeout_sec))),
        ]
        if model_candidates:
            args.extend(["--model", ",".join(model_candidates)])
        if not prefer_code:
            args.append("--no-prefer-code")
        if close_window:
            args.append("--close-window")
        if not auto_launch:
            args.append("--no-auto-launch")
        return self._exec(args, timeout_sec=timeout_sec + 30.0)

    def dispatch_task_slot(
        self,
        conv_id: str,
        prompt_file: str,
        model_candidates: Optional[List[str]] = None,
        mount_dir: str = "",
        auto_launch: bool = True,
    ) -> Dict[str, Any]:
        args = ["dispatch-task-slot", "--conv-id", conv_id, "--prompt-file", prompt_file]
        if mount_dir:
            args.extend(["--mount-dir", mount_dir])
        if model_candidates:
            args.extend(["--model", ",".join(model_candidates)])
        if not auto_launch:
            args.append("--no-auto-launch")
        return self._exec(args, timeout_sec=45.0)

    def poll_task_slot(
        self,
        conv_id: str,
        approve_verified_card: bool = False,
        expected_card_sha256: str = "",
        prefer_always_allow: bool = False,
        deny_verified_card: bool = False,
    ) -> Dict[str, Any]:
        args = ["poll-task-slot", "--conv-id", conv_id]
        if deny_verified_card and expected_card_sha256:
            args.extend(["--deny-card", "--expected-card-sha256", expected_card_sha256])
        elif approve_verified_card and expected_card_sha256:
            args.extend(["--approve-verified-card", "--expected-card-sha256", expected_card_sha256])
            if prefer_always_allow:
                args.append("--prefer-always-allow")
        return self._exec(args, timeout_sec=30.0)


# MARK: - 防幻觉硬门禁（#28 DOI / #29 中国法条）

_DOI_FABRICATION_INTENT_RE = re.compile(
    r"(?:查找|补全|补齐|帮我找|搜索|核验|验证|查证|确认).{0,16}(?:doi|真伪|真实文献|出处)|"
    r"(?:find|lookup|verify|check)\s+(?:missing\s+)?doi",
    re.IGNORECASE,
)

_CN_LAW_INTENT_RE = re.compile(
    r"(?:民法典|刑法|劳动法|劳动合同法|消费者权益保护法|公司法|合同法|民事诉讼法|行政处罚法|治安管理处罚法|"
    r"电子商务法|个人信息保护法|著作权法|专利法|反不正当竞争法|广告法|12315|12366|12378|起诉状|中国法条|法律依据|司法解释)",
    re.IGNORECASE,
)


def check_doi_hallucination_guard(prompt: str, verified_metadata_provided: bool = False) -> Optional[Dict[str, Any]]:
    """规则 #28：拒绝让 Gemini 凭记忆查找/核验未知 DOI，防止编造假文献。"""
    if verified_metadata_provided:
        return None
    if _DOI_FABRICATION_INTENT_RE.search(prompt or ""):
        return {
            "ok": False,
            "rule_id": "R28",
            "status": "blocked_hallucination_guard",
            "guard": "forbid_doi_fabrication",
            "error": (
                "防幻觉门禁拦截（#28）：禁止让 Gemini.app 凭记忆查找、补全或核验未知 DOI 真实性。"
                "请先在本地运行 CrossRef / Semantic Scholar / OpenAlex 文献核验脚本获取权威元数据，"
                "再将已核验条目交给规则 #28 做批量格式互转（BibTeX / GB/T 7714 / APA）。"
            ),
        }
    return None


def check_cn_law_hallucination_guard(
    prompt: str,
    verified_law_articles: str = "",
    law_query_keywords: str = "",
    settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """规则 #29：涉中国法条时强制要求注入本地离线权威法条原文，严禁裸背法条。"""
    if not _CN_LAW_INTENT_RE.search(prompt or ""):
        return {"ok": True, "verified_law_articles": verified_law_articles, "auto_queried": False}

    if (verified_law_articles or "").strip():
        return {"ok": True, "verified_law_articles": verified_law_articles.strip(), "auto_queried": False}

    cfg = settings if isinstance(settings, dict) else load_settings()
    hcfg = cfg.get("hallucination_guards") or {}
    kb_script = Path(os.path.expanduser(str(hcfg.get("china_law_kb_script") or "~/.gemini/config/china-law-kb/query_cn_law.py")))

    if law_query_keywords.strip() and kb_script.is_file():
        try:
            cp = subprocess.run(
                ["python3", str(kb_script), "search", law_query_keywords.strip()],
                text=True,
                capture_output=True,
                timeout=15,
            )
            out = (cp.stdout or "").strip()
            if cp.returncode == 0 and out:
                return {"ok": True, "verified_law_articles": out[:6000], "auto_queried": True}
        except Exception:
            pass

    return {
        "ok": False,
        "rule_id": "R29",
        "status": "blocked_hallucination_guard",
        "guard": "require_verified_cn_law",
        "error": (
            "防幻觉门禁拦截（#29）：检测到任务涉及中国法律法规条文引用，但未提供经核验的法条原文（verified_law_articles）。"
            "请先通过本地离线法条库 `query_cn_law.py` 提取现行有效条文原文并传入 `verified_law_articles`（或提供 `law_query_keywords` 自动检索），严禁模型裸背法条。"
        ),
    }


class OffloadEngine:
    """gemini-app-offload 核心编排器。"""

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        ax_backend: Optional[Any] = None,
        bridge: Optional[SubagentsBridge] = None,
        offload_state_dir: Optional[Path] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings if isinstance(settings, dict) else load_settings()
        self.bridge = bridge or SubagentsBridge(settings=self.settings, sleep_fn=sleep_fn)
        self.offload_state_dir = (
            Path(offload_state_dir).resolve()
            if offload_state_dir is not None
            else resolve_offload_state_dir(self.settings)
        )
        self.offload_state_dir.mkdir(parents=True, exist_ok=True)
        (self.offload_state_dir / "prompts").mkdir(parents=True, exist_ok=True)
        (self.offload_state_dir / "runs").mkdir(parents=True, exist_ok=True)
        if ax_backend is not None:
            self.ax = ax_backend
            self.ax_binary_source = getattr(ax_backend, "ax_source", "injected")
        else:
            prefer_shared = bool(self.settings.get("prefer_shared_subagents_ax_helper", True))
            chosen_bin, source = self.bridge.resolve_preferred_ax_bin(DEFAULT_AX_BIN, prefer_shared=prefer_shared)
            self.ax = SubprocessOffloadAxBackend(
                ax_bin=chosen_bin,
                shared_state_dir=self.bridge.shared_state_dir,
                ax_source=source,
            )
            self.ax_binary_source = source
        self.sleep_fn = sleep_fn
        # 进程内主窗口互斥队列：确保多线程 3 路/6 路分流在内存排队后再启动子进程，避免排队耗时挤占单路子进程超时
        self._inproc_window_lock = threading.Lock()
        self.max_concurrency = max(1, min(6, int(self.settings.get("max_concurrency", 6))))
        self.auto_launch = bool(self.settings.get("auto_launch_gemini_app", True))
        raw_mode = str(self.settings.get("chat_session_mode") or "standard").strip().lower()
        self.chat_session_mode = raw_mode if raw_mode in ("standard", "temporary") else "standard"
        self.auto_delete_standard_chat = bool(self.settings.get("auto_delete_standard_chat", True))
        self.backoff_seconds = [int(x) for x in (self.settings.get("rate_limit_backoff_seconds") or [5, 15, 45])]
        self.micro_token_ceiling = int(self.settings.get("quota_fallback_micro_token_ceiling", 2000))

    def _write_prompt_file(self, text: str, prefix: str = "offload") -> str:
        p = self.offload_state_dir / "prompts" / f"{prefix}_{uuid.uuid4().hex[:10]}.txt"
        p.write_text(text, encoding="utf-8")
        return str(p)

    def _cleanup_file(self, path_str: str) -> None:
        try:
            if path_str:
                Path(path_str).unlink(missing_ok=True)
        except OSError:
            pass

    def _record_savings(self, rule_id: str, channel: str, input_text: str, output_text: str) -> None:
        stats_path = self.offload_state_dir / "stats.json"
        lock_path = self.offload_state_dir / "stats.lock"
        saved_est = estimate_tokens(input_text, expected_output_tokens=0) + estimate_tokens(output_text, expected_output_tokens=0)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            data: Dict[str, Any] = {}
            if stats_path.is_file():
                try:
                    data = json.loads(stats_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    data = {}
            data["total_offloads"] = int(data.get("total_offloads", 0)) + 1
            data["estimated_saved_tokens"] = int(data.get("estimated_saved_tokens", 0)) + saved_est
            by_rule = dict(data.get("by_rule") or {})
            by_rule[rule_id] = int(by_rule.get(rule_id, 0)) + 1
            data["by_rule"] = by_rule
            by_chan = dict(data.get("by_channel") or {})
            by_chan[channel] = int(by_chan.get(channel, 0)) + 1
            data["by_channel"] = by_chan
            data["updated_at"] = _now_iso()
            _atomic_write_json(stats_path, data)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def load_stats(self) -> Dict[str, Any]:
        stats_path = self.offload_state_dir / "stats.json"
        if not stats_path.is_file():
            return {
                "total_offloads": 0,
                "estimated_saved_tokens": 0,
                "by_rule": {},
                "by_channel": {},
            }
        try:
            return json.loads(stats_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"total_offloads": 0, "estimated_saved_tokens": 0, "by_rule": {}, "by_channel": {}}

    def run_temp_chat_with_resilience(
        self,
        prompt: str,
        primary_models: List[str],
        peer_fallback_models: Optional[List[str]] = None,
        rule_id: str = "R09",
        channel: str = "temp_chat_single",
        timeout_sec: Optional[float] = None,
        chat_mode_override: Optional[str] = None,
        delete_chat_override: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """带限流退避（5s/15s/45s）、同级模型内部回退与护额式分级回退的对话执行器（支持普通对话与临时对话可配置切换）。"""
        t_sec = float(timeout_sec if timeout_sec is not None else self.settings.get("default_timeout_sec", 300))
        eff_mode = (chat_mode_override or self.chat_session_mode or "standard").strip().lower()
        if eff_mode not in ("standard", "temporary"):
            eff_mode = "standard"
        eff_delete = (
            bool(delete_chat_override)
            if delete_chat_override is not None
            else (eff_mode == "standard" and self.auto_delete_standard_chat)
        )
        model_tiers: List[List[str]] = [list(primary_models)]
        if peer_fallback_models:
            model_tiers.append(list(peer_fallback_models))

        pfile = self._write_prompt_file(prompt, prefix=rule_id.lower())
        last_res: Dict[str, Any] = {}
        try:
            for tier_idx, candidates in enumerate(model_tiers):
                attempts = 0
                while True:
                    with self._inproc_window_lock:
                        res = self.ax.run_temp_chat(
                            prompt_file=pfile,
                            model_candidates=candidates,
                            timeout_sec=t_sec,
                            close_window=True,
                            auto_launch=self.auto_launch,
                            session_mode=eff_mode,
                            delete_chat=eff_delete,
                        )
                    last_res = res
                    if res.get("ok"):
                        self._record_savings(rule_id, channel, prompt, str(res.get("response") or ""))
                        res["tier_used"] = "primary" if tier_idx == 0 else "peer_fallback"
                        return res

                    if res.get("rate_limited") and attempts < len(self.backoff_seconds):
                        self.sleep_fn(self.backoff_seconds[attempts])
                        attempts += 1
                        continue

                    if res.get("quota_exhausted"):
                        # 尝试下一个同级备选模型
                        break

                    # 其他非限流/非配额错误直接返回
                    return res

            # 所有同级模型均配额耗尽 -> 护额式分级回退
            est_tokens = estimate_tokens(prompt, expected_output_tokens=600)
            fb = decide_quota_exhausted_fallback(
                estimated_total_tokens=est_tokens,
                channel=channel,
                rule_id=rule_id,
                micro_ceiling=self.micro_token_ceiling,
            )
            return {
                "ok": False,
                "code": 19,
                "rule_id": rule_id,
                "channel": channel,
                "quota_exhausted": True,
                "error": last_res.get("error") or "Gemini.app 全部同级模型配额已耗尽",
                **fb,
            }
        finally:
            self._cleanup_file(pfile)

    def _poll_task_slot_compat(
        self,
        conv_id: str,
        approve_verified_card: bool = False,
        expected_card_sha256: str = "",
        prefer_always_allow: bool = False,
        deny_verified_card: bool = False,
    ) -> Dict[str, Any]:
        fn = self.ax.poll_task_slot
        kwargs: Dict[str, Any] = {"conv_id": conv_id}
        if approve_verified_card:
            kwargs["approve_verified_card"] = True
            kwargs["expected_card_sha256"] = expected_card_sha256
        elif deny_verified_card:
            kwargs["expected_card_sha256"] = expected_card_sha256
        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if prefer_always_allow and (accepts_var_kw or "prefer_always_allow" in params):
                kwargs["prefer_always_allow"] = True
            if deny_verified_card:
                if accepts_var_kw or "deny_verified_card" in params:
                    kwargs["deny_verified_card"] = True
                else:
                    return {"ok": False, "denied_card": False, "skipped": "backend_no_deny_support"}
        except (TypeError, ValueError):
            if prefer_always_allow:
                kwargs["prefer_always_allow"] = True
            if deny_verified_card:
                kwargs["deny_verified_card"] = True
        return fn(**kwargs)

    def _run_readonly_task_slot(
        self,
        prompt: str,
        rule_id: str,
        workspace_dir: str = "",
        models: Optional[List[str]] = None,
        timeout_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """在共享只读任务槽位中执行受控任务，所有确认卡经双层只读门禁审计。"""
        t_sec = float(timeout_sec if timeout_sec is not None else self.settings.get("default_timeout_sec", 300))
        mount_dir = self.bridge.find_matching_mount(workspace_dir) if workspace_dir else None
        if not mount_dir:
            pool = self.bridge.load_task_pool()
            for m, slots in pool.items():
                if slots:
                    mount_dir = m
                    break
        if not mount_dir:
            return {
                "ok": False,
                "rule_id": rule_id,
                "status": "task_pool_not_configured",
                "error": (
                    "尚未预建 Gemini.app 任务模式复用槽位池。请先在 Gemini.app 设置 → 任务 → 关联的文件夹添加工作区，"
                    "并运行 `bash ~/.gemini/config/plugins/gemini-app-offload/scripts/setup.sh --prepare-pool --mount-dir <dir>`。"
                ),
            }

        run_id = f"offload_{uuid.uuid4().hex[:8]}"
        conv_id = self.bridge.acquire_readonly_task_slot(mount_dir, run_id=run_id, agent_id=rule_id, wait_timeout_sec=15.0)
        if not conv_id:
            return {
                "ok": False,
                "rule_id": rule_id,
                "status": "no_free_slot",
                "error": f"任务槽位池 ({mount_dir}) 当前全部被占用，请稍后重试。",
            }

        wrapped = (
            f"[GEMINI-OFFLOAD-READONLY rule={rule_id} run_id={run_id}]\n"
            "【只读分流边界】请严格以只读方式分析下方任务，严禁修改任何项目源码文件或执行破坏性命令，直接输出精炼结构化纯文本结果。\n\n"
            + (f"【参考目录】{workspace_dir}\n\n" if workspace_dir else "")
            + prompt.strip()
        )
        task_models = normalize_task_mode_candidates(models or ["Carbon", "Neon"]) or ["Carbon", "Neon"]
        target_mount = workspace_dir or mount_dir
        pfile = self._write_prompt_file(wrapped, prefix=f"task_{rule_id.lower()}")
        try:
            disp = self.ax.dispatch_task_slot(
                conv_id=conv_id,
                prompt_file=pfile,
                model_candidates=task_models,
                mount_dir=target_mount,
                auto_launch=self.auto_launch,
            )
            if not disp.get("ok"):
                evicted = False
                if disp.get("code") == 13 and not disp.get("in_progress"):
                    evicted = self.bridge.evict_task_slot(conv_id, mount_dir=mount_dir)
                return {
                    "ok": False,
                    "code": disp.get("code"),
                    "rule_id": rule_id,
                    "conv_id": conv_id,
                    "slot_evicted": evicted,
                    "error": disp.get("error") or "任务槽位派发失败",
                }

            baseline = str(disp.get("last_assistant_text") or "").strip()
            deadline = time.monotonic() + t_sec
            while time.monotonic() < deadline:
                poll = self.ax.poll_task_slot(conv_id=conv_id)
                if not poll.get("ok"):
                    evicted = False
                    if poll.get("code") == 18:
                        evicted = self.bridge.evict_task_slot(conv_id, mount_dir=mount_dir)
                    return {
                        "ok": False,
                        "code": poll.get("code"),
                        "rule_id": rule_id,
                        "conv_id": conv_id,
                        "slot_evicted": evicted,
                        "error": poll.get("error") or "轮询槽位失败",
                    }

                if poll.get("conv_found") is False:
                    evicted = self.bridge.evict_task_slot(conv_id, mount_dir=mount_dir)
                    return {
                        "ok": False,
                        "rule_id": rule_id,
                        "conv_id": conv_id,
                        "status": "slot_not_found",
                        "slot_evicted": evicted,
                        "error": f"侧边栏未找到预建任务槽位 {conv_id}，请重新初始化任务池",
                    }

                if poll.get("rate_limited"):
                    return {
                        "ok": False,
                        "code": 19,
                        "rule_id": rule_id,
                        "conv_id": conv_id,
                        "rate_limited": True,
                        "error": "Gemini.app 任务槽位触发短时间限流（Too many requests）",
                    }

                if poll.get("quota_exhausted"):
                    fb = decide_quota_exhausted_fallback(
                        estimated_total_tokens=estimate_tokens(prompt, 800),
                        channel="task_readonly",
                        rule_id=rule_id,
                        micro_ceiling=self.micro_token_ceiling,
                    )
                    return {"ok": False, "rule_id": rule_id, "quota_exhausted": True, "error": "Gemini.app 任务配额已耗尽", **fb}

                card_title = str(poll.get("confirmation_title") or "").strip()
                card_body = str(poll.get("confirmation_body") or "").strip()
                if card_title:
                    audit = self.bridge.audit_readonly_card(
                        card_title=card_title,
                        card_body=card_body,
                        workspace_root=workspace_dir or mount_dir,
                        body_truncated=bool(poll.get("confirmation_truncated")),
                    )
                    sha = str(poll.get("confirmation_sha256") or compute_card_fingerprint(card_title, card_body))
                    decision = audit.get("decision")
                    if decision == "allow":
                        self._poll_task_slot_compat(
                            conv_id=conv_id,
                            approve_verified_card=True,
                            expected_card_sha256=sha,
                            prefer_always_allow=(audit.get("button_tier") == "always_allow"),
                        )
                        self.sleep_fn(0.5)
                        continue
                    card_denied = False
                    if decision == "block" and audit.get("auto_deny", True) and not bool(poll.get("confirmation_truncated")):
                        deny_res = self._poll_task_slot_compat(
                            conv_id=conv_id,
                            deny_verified_card=True,
                            expected_card_sha256=sha,
                        )
                        card_denied = bool(deny_res.get("denied_card"))
                    return {
                        "ok": False,
                        "rule_id": rule_id,
                        "conv_id": conv_id,
                        "status": "blocked_by_readonly_safety_gate",
                        "safety_audit": audit,
                        "confirmation_title": card_title,
                        "card_denied": card_denied,
                        "error": f"只读安全门禁拦截确认卡: {audit.get('reason')}",
                    }

                if poll.get("needs_attention"):
                    return {
                        "ok": False,
                        "rule_id": rule_id,
                        "conv_id": conv_id,
                        "status": "blocked_by_readonly_safety_gate",
                        "error": "任务槽位处于未知待注意态（缺少可审计卡片标题），按最小权限挂起交人工确认",
                    }

                last_txt = str(poll.get("last_assistant_text") or "").strip()
                is_echo = (
                    f"run_id={run_id}" in last_txt
                    or last_txt.startswith("[GEMINI-OFFLOAD-READONLY")
                    or last_txt == prompt.strip()
                    or last_txt == wrapped.strip()
                )
                if not poll.get("in_progress") and last_txt and last_txt != baseline and not is_echo:
                    self._record_savings(rule_id, "task_readonly", prompt, last_txt)
                    return {
                        "ok": True,
                        "rule_id": rule_id,
                        "channel": "task_readonly",
                        "conv_id": conv_id,
                        "response": last_txt,
                        "body_text": poll.get("body_text"),
                    }
                self.sleep_fn(1.5)

            return {"ok": False, "rule_id": rule_id, "code": 124, "conv_id": conv_id, "error": "只读任务槽位等待超时"}
        finally:
            self._cleanup_file(pfile)
            self.bridge.release_readonly_task_slot(conv_id, run_id=run_id, agent_id=rule_id)

    def execute_offload(
        self,
        prompt: str,
        rule_id: str = "",
        task_hint: str = "",
        workspace_dir: str = "",
        file_paths: Optional[List[str]] = None,
        has_images: bool = False,
        batch_items: Optional[List[str]] = None,
        verified_law_articles: str = "",
        law_query_keywords: str = "",
        verified_metadata_provided: bool = False,
        prefer_code: bool = True,
        timeout_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """统一分流执行入口，覆盖 R06~R30 等通用辅助任务。"""
        route = classify_task(
            task_text=prompt,
            task_hint=task_hint,
            has_images=has_images,
            file_paths=file_paths,
            force_rule=rule_id,
        )
        if route.get("decision") == "keep_agy_local":
            return {"ok": False, "status": "keep_agy_local", **route}

        rid = str(route["rule_id"])
        rule = get_rule(rid)
        channel = str(rule["channel"])

        # 防幻觉门禁 #28（禁裸编 DOI）
        if rid == "R28":
            doi_block = check_doi_hallucination_guard(prompt, verified_metadata_provided=verified_metadata_provided)
            if doi_block:
                return doi_block
            prompt = (
                "【防幻觉硬约束 #28】仅对下方已提供的参考文献条目做格式规范清洗与互转。"
                "严禁凭记忆修改、猜测或补造任何 DOI、卷期、页码或作者名；缺失字段一律输出 `[MISSING]`。\n\n"
                + prompt.strip()
            )

        # 防幻觉门禁 #29（涉中国法条必注入本地权威原文）
        effective_prompt = prompt
        if rid == "R29":
            law_check = check_cn_law_hallucination_guard(
                prompt=prompt,
                verified_law_articles=verified_law_articles,
                law_query_keywords=law_query_keywords,
                settings=self.settings,
            )
            if not law_check.get("ok"):
                return law_check
            if law_check.get("verified_law_articles"):
                effective_prompt = (
                    "【已核验本地权威中国法条原文（引用时仅限依据下方原文，禁止自行编造条号）】\n"
                    + str(law_check["verified_law_articles"])
                    + "\n\n---\n\n"
                    + prompt.strip()
                )

        # 通道 1：Canvas 源码提取（#23，内置限流退避、同级回退与护额回退）
        if channel == "chat_canvas":
            pfile = self._write_prompt_file(effective_prompt, prefix="canvas")
            model_tiers = [list(rule["primary_models"])]
            if rule.get("peer_fallback_models"):
                model_tiers.append(list(rule["peer_fallback_models"]))
            last_res: Dict[str, Any] = {}
            try:
                for tier_idx, candidates in enumerate(model_tiers):
                    attempts = 0
                    while True:
                        with self._inproc_window_lock:
                            res = self.ax.run_canvas(
                                prompt_file=pfile,
                                model_candidates=candidates,
                                prefer_code=prefer_code,
                                timeout_sec=float(timeout_sec or self.settings.get("default_timeout_sec", 300)),
                                close_window=True,
                                auto_launch=self.auto_launch,
                            )
                        last_res = res
                        if res.get("ok"):
                            self._record_savings(rid, channel, effective_prompt, str(res.get("response") or ""))
                            res["tier_used"] = "primary" if tier_idx == 0 else "peer_fallback"
                            res.setdefault("rule_id", rid)
                            res.setdefault("channel", channel)
                            return res
                        if res.get("rate_limited") and attempts < len(self.backoff_seconds):
                            self.sleep_fn(self.backoff_seconds[attempts])
                            attempts += 1
                            continue
                        if res.get("quota_exhausted"):
                            break
                        res.setdefault("rule_id", rid)
                        res.setdefault("channel", channel)
                        return res

                fb = decide_quota_exhausted_fallback(
                    estimated_total_tokens=estimate_tokens(effective_prompt, expected_output_tokens=1200),
                    channel=channel,
                    rule_id=rid,
                    micro_ceiling=self.micro_token_ceiling,
                )
                return {
                    "ok": False,
                    "code": 19,
                    "rule_id": rid,
                    "channel": channel,
                    "quota_exhausted": True,
                    "error": last_res.get("error") or "Gemini.app Canvas 模型配额已耗尽",
                    **fb,
                }
            finally:
                self._cleanup_file(pfile)

        # 通道 2：双段流水线（#25/#26/#27/#29：推理模型骨架 -> Hydrogen 润色）
        if channel == "temp_chat_pipeline" and rule.get("pipeline_stages"):
            stages = rule["pipeline_stages"]
            s1 = stages[0]
            s1_prompt = f"【阶段 1：{s1['role']}】请输出严谨、结构化、无废话的要点骨架与核心依据。\n\n{effective_prompt}"
            r1 = self.run_temp_chat_with_resilience(
                prompt=s1_prompt,
                primary_models=s1["models"][:2],
                peer_fallback_models=s1["models"][2:],
                rule_id=rid,
                channel=channel,
                timeout_sec=timeout_sec,
            )
            if not r1.get("ok"):
                return r1

            s2 = stages[1]
            s2_prompt = (
                f"【阶段 2：{s2['role']}】严格基于下方阶段 1 核实后的结构化要点撰写最终自然流畅、去 AI 腔的成稿。"
                "严禁篡改任何数据、条款号、代码标识符或技术事实。\n\n"
                f"{r1.get('response', '')}"
            )
            s2_models = list(s2["models"])
            s2_primary = s2_models[:-1] if len(s2_models) > 1 else s2_models
            s2_peer = s2_models[-1:] if len(s2_models) > 1 else []
            r2 = self.run_temp_chat_with_resilience(
                prompt=s2_prompt,
                primary_models=s2_primary,
                peer_fallback_models=s2_peer,
                rule_id=rid,
                channel=channel,
                timeout_sec=timeout_sec,
            )
            if not r2.get("ok"):
                return {
                    "ok": False,
                    "rule_id": rid,
                    "channel": channel,
                    "stage1_outline": r1.get("response"),
                    "error": r2.get("error"),
                    "fallback_action": r2.get("fallback_action"),
                }
            return {
                "ok": True,
                "rule_id": rid,
                "channel": channel,
                "stage1_model": r1.get("model_actual"),
                "stage2_model": r2.get("model_actual"),
                "stage1_outline": r1.get("response"),
                "response": r2.get("response"),
            }

        # 通道 3：6 路并发批量还原（#15 逆向伪代码）
        if channel == "temp_chat_batch_6x" and batch_items:
            items = [str(x).strip() for x in batch_items if str(x).strip()][: self.max_concurrency]
            results: List[Dict[str, Any]] = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(items), self.max_concurrency)) as pool:
                futs = {
                    pool.submit(
                        self.run_temp_chat_with_resilience,
                        f"【逆向伪代码批量语义还原 #{idx+1}/{len(items)}】\n{effective_prompt}\n\n```c\n{snippet}\n```",
                        list(rule["primary_models"]),
                        list(rule["peer_fallback_models"]),
                        rid,
                        channel,
                        timeout_sec,
                    ): idx
                    for idx, snippet in enumerate(items)
                }
                ordered: Dict[int, Dict[str, Any]] = {}
                for fut in concurrent.futures.as_completed(futs):
                    idx = futs[fut]
                    ordered[idx] = fut.result()
                for idx in sorted(ordered.keys()):
                    results.append({"index": idx, **ordered[idx]})
            any_ok = any(r.get("ok") for r in results)
            return {
                "ok": any_ok,
                "rule_id": rid,
                "channel": channel,
                "batch_count": len(results),
                "results": results,
            }

        # 通道 4：只读任务槽位（#05/#06/#18/#19/#20/#30）
        if channel == "task_readonly":
            path_hint = ""
            if file_paths:
                path_hint = "\n【目标只读文件清单】\n" + "\n".join(f"- {p}" for p in file_paths)
            return self._run_readonly_task_slot(
                prompt=effective_prompt + path_hint,
                rule_id=rid,
                workspace_dir=workspace_dir,
                models=list(rule["primary_models"]) + list(rule["peer_fallback_models"]),
                timeout_sec=timeout_sec,
            )

        # 通道 5：默认单步临时对话
        res = self.run_temp_chat_with_resilience(
            prompt=effective_prompt,
            primary_models=list(rule["primary_models"]),
            peer_fallback_models=list(rule["peer_fallback_models"]),
            rule_id=rid,
            channel=channel,
            timeout_sec=timeout_sec,
        )
        res.setdefault("rule_id", rid)
        res.setdefault("channel", channel)
        return res

    def execute_deep_research(
        self,
        topic: str,
        strategy: str = "auto",
        phase: str = "auto",
        conv_id: str = "",
        edit_plan_prompt: str = "",
        claims: Optional[List[str]] = None,
        force_local: bool = False,
        timeout_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """规则 #01/#02/#03 公网深度调研执行器。"""
        boundary = evaluate_deep_research_boundary(topic, force_local=force_local)
        if not boundary["should_offload"]:
            return {"ok": False, "status": "keep_agy_local", **boundary}

        chosen_strategy = strategy.strip().lower() if strategy and strategy != "auto" else str(boundary["recommended_strategy"] or "native")

        if chosen_strategy == "dual_blind":
            # 规则 #03：最多 3 条命题 × Confirm / Contradict 共 6 路并发盲证
            prop_list = [str(c).strip() for c in (claims or []) if str(c).strip()][:3]
            if not prop_list:
                prop_list = [topic.strip()]
            jobs: List[Dict[str, str]] = []
            for idx, prop in enumerate(prop_list):
                jobs.append({"idx": str(idx), "stance": "confirm", "claim": prop})
                jobs.append({"idx": str(idx), "stance": "contradict", "claim": prop})

            def _run_stance(job: Dict[str, str]) -> Dict[str, Any]:
                stance = job["stance"]
                instruction = (
                    "请独立检索并寻找支持/证实该命题的一手权威公开证据，给出 VERDICT: SUPPORTED 或 UNVERIFIED 及精确来源。"
                    if stance == "confirm"
                    else "请扮演严格反方核查员，独立寻找反驳、过时、限定条件或证伪该命题的一手权威公开证据，给出 VERDICT: REFUTED 或 NOT_REFUTED 及精确来源。"
                )
                p = f"【规则 #03 · 正反双盲核验 ({stance.upper()})】\n命题：{job['claim']}\n\n{instruction}"
                r = self.run_temp_chat_with_resilience(
                    prompt=p,
                    primary_models=["Carbon High", "Carbon 高"],
                    peer_fallback_models=["Neon High", "Neon 高"],
                    rule_id="R03",
                    channel="temp_chat_blind_6x",
                    timeout_sec=timeout_sec,
                )
                return {**job, **r}

            outcomes: List[Dict[str, Any]] = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(jobs), self.max_concurrency)) as pool:
                futs = [pool.submit(_run_stance, j) for j in jobs]
                for fut in concurrent.futures.as_completed(futs):
                    outcomes.append(fut.result())

            any_ok = any(o.get("ok") for o in outcomes)
            quota_hit = next((o for o in outcomes if o.get("quota_exhausted")), None)
            if not any_ok and quota_hit:
                return {
                    "ok": False,
                    "rule_id": "R03",
                    "strategy": "dual_blind",
                    "quota_exhausted": True,
                    "fallback_action": quota_hit.get("fallback_action", "pause_and_ask_user"),
                    "error": quota_hit.get("error", "Gemini.app 配额已耗尽"),
                }
            return {
                "ok": any_ok,
                "rule_id": "R03",
                "strategy": "dual_blind",
                "worker_count": len(outcomes),
                "workers": outcomes,
            }

        # 规则 #02：对话模式原生 Deep Research（默认 phase="auto" 一键自动点击开跑；按需支持 plan / confirm 两段式）
        effective_phase = (phase or "auto").strip().lower()
        if effective_phase not in ("auto", "plan", "confirm"):
            effective_phase = "auto"
        t_sec = float(timeout_sec if timeout_sec is not None else self.settings.get("deep_research_timeout_sec", 900))
        pfile = self._write_prompt_file(topic.strip(), prefix="dr_topic") if effective_phase in ("plan", "auto") else ""
        efile = self._write_prompt_file(edit_plan_prompt.strip(), prefix="dr_edit") if edit_plan_prompt.strip() else ""
        try:
            with self._inproc_window_lock:
                res = self.ax.run_deep_research(
                    phase=effective_phase,
                    prompt_file=pfile,
                    conv_id=conv_id,
                    edit_prompt_file=efile,
                    model_candidates=["Carbon High", "Carbon 高", "Neon High", "Neon 高"],
                    timeout_sec=t_sec,
                    close_window=(effective_phase != "plan"),
                    auto_launch=self.auto_launch,
                )
            if res.get("quota_exhausted"):
                fb = decide_quota_exhausted_fallback(
                    estimated_total_tokens=estimate_tokens(topic, 3000),
                    channel="deep_research_native",
                    rule_id="R02",
                    micro_ceiling=self.micro_token_ceiling,
                )
                return {**res, "rule_id": "R02", "strategy": "native", "phase": effective_phase, **fb}
            if res.get("ok") and effective_phase != "plan":
                self._record_savings("R02", "deep_research_native", topic, str(res.get("response") or ""))
            return {**res, "rule_id": "R02", "strategy": "native", "phase": effective_phase}
        finally:
            self._cleanup_file(pfile)
            self._cleanup_file(efile)

    def execute_review(
        self,
        content: str,
        stage: str = "small_diff",
        diff_lines: int = 0,
        cross_file_navigation: bool = False,
        is_merge_gate: bool = False,
        is_heavy_refactor: bool = False,
        workspace_dir: str = "",
        timeout_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """规则 #04/#05 四级代码审查准入与防过度审查盲审集群。"""
        max_diff = int(self.settings.get("review_max_diff_lines", 300))
        effective_lines = diff_lines if diff_lines > 0 else len((content or "").splitlines())
        tier = evaluate_review_tier(
            stage=stage,
            diff_lines=effective_lines,
            cross_file_navigation=cross_file_navigation,
            is_merge_gate=is_merge_gate,
            is_heavy_refactor=is_heavy_refactor,
            max_diff_lines=max_diff,
        )
        if not tier["allowed_offload"]:
            return {"ok": False, "status": "keep_agy_local", **tier}

        if tier["rule_id"] == "R05":
            prescreen_prompt = (
                f"{ANTI_OVER_REVIEW_PREAMBLE}\n\n"
                "【开发中途跨文件只读初审预筛 (#05)】仅输出高信噪比潜在缺陷与风险清单（本结果仅作预筛参考，不可替代合入终审）。\n\n"
                + content.strip()
            )
            res = self._run_readonly_task_slot(
                prompt=prescreen_prompt,
                rule_id="R05",
                workspace_dir=workspace_dir,
                models=["Carbon", "Neon"],
                timeout_sec=timeout_sec,
            )
            res["advisory_only"] = True
            return res

        # 规则 #04：3 路并发真 Carbon High 防过度审查盲审集群
        def _run_perspective(persp: Dict[str, str]) -> Dict[str, Any]:
            p = (
                f"{ANTI_OVER_REVIEW_PREAMBLE}\n\n"
                f"【审查视角：{persp['title']}】\n"
                f"聚焦重点：{persp['focus']}\n\n"
                f"待审查对象（stage={stage}, lines={effective_lines}）：\n"
                f"{content.strip()}"
            )
            r = self.run_temp_chat_with_resilience(
                prompt=p,
                primary_models=["Carbon High", "Carbon 高"],
                peer_fallback_models=["Neon High", "Neon 高"],
                rule_id="R04",
                channel="temp_chat_review_3x",
                timeout_sec=timeout_sec,
            )
            return {"perspective": persp["name"], "title": persp["title"], **r}

        reviews: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futs = [pool.submit(_run_perspective, p) for p in REVIEW_3X_PERSPECTIVES]
            for fut in concurrent.futures.as_completed(futs):
                reviews.append(fut.result())

        any_ok = any(r.get("ok") for r in reviews)
        quota_hit = next((r for r in reviews if r.get("quota_exhausted")), None)
        if not any_ok and quota_hit:
            return {
                "ok": False,
                "rule_id": "R04",
                "channel": "temp_chat_review_3x",
                "quota_exhausted": True,
                "fallback_action": quota_hit.get("fallback_action", "pause_and_ask_user"),
                "error": quota_hit.get("error", "Gemini.app 配额已耗尽"),
            }
        return {
            "ok": any_ok,
            "rule_id": "R04",
            "channel": "temp_chat_review_3x",
            "advisory_only": False,
            "diff_lines": effective_lines,
            "perspectives": reviews,
        }

    def execute_math_crosscheck(
        self,
        problem_spec: str,
        small_scale_params: Dict[str, Any],
        track_a_result: Optional[Dict[str, Any]] = None,
        track_a_python_code: str = "",
        track_a_matlab_code: str = "",
        ssh_host: str = "",
        rtol: Optional[float] = None,
        max_repair_rounds: Optional[int] = None,
        step_timeout_sec: Optional[int] = None,
    ) -> Dict[str, Any]:
        """规则 #16：CoreAI / 大型数学异构双轨盲拍校验入口。"""

        def _track_b_runner(prompt: str, models: List[str], t_sec: float) -> Dict[str, Any]:
            primary = models[:2] if len(models) >= 2 else models
            peer = models[2:] if len(models) > 2 else ["Carbon High", "Carbon 高"]
            return self.run_temp_chat_with_resilience(
                prompt=prompt,
                primary_models=primary,
                peer_fallback_models=peer,
                rule_id="R16",
                channel="math_dual_track",
                timeout_sec=t_sec,
            )

        engine = MathCrosscheckEngine(settings=self.settings, track_b_chat_runner=_track_b_runner)
        return engine.run_crosscheck(
            problem_spec=problem_spec,
            small_scale_params=small_scale_params,
            track_a_result=track_a_result,
            track_a_python_code=track_a_python_code,
            track_a_matlab_code=track_a_matlab_code,
            ssh_host=ssh_host,
            rtol=rtol,
            max_repair_rounds=max_repair_rounds,
            step_timeout_sec=step_timeout_sec,
        )

    def get_status(self, check_ax: bool = True) -> Dict[str, Any]:
        ax_info = self.ax.check(ensure_running=False) if check_ax else {"skipped": True}
        return {
            "ok": True,
            "plugin": "gemini-app-offload",
            "version": "1.3.1",
            "rules_registered": len(RULES_BY_ID),
            "chat_session_mode": self.chat_session_mode,
            "auto_delete_standard_chat": self.auto_delete_standard_chat,
            "ax_binary_source": self.ax_binary_source,
            "ax_helper": ax_info,
            "subagents_bridge": self.bridge.get_bridge_status(),
            "savings_ledger": self.load_stats(),
            "math_ssh_host_configured": bool(MathCrosscheckEngine(settings=self.settings).resolve_ssh_host()),
        }
