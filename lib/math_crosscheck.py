"""规则 #16：CoreAI / 大型数学运算异构双轨盲拍对拍引擎。

核心安全与严谨机制：
1. 盲拍代码物理隔离：发给 Gemini.app 轨道 B 的提示词严禁包含轨道 A（MATLAB / Python）源码，防顺着同一笔误得出一致假阳性；
2. 小尺度先导门禁：强制校验 dim <= 16 且 steps <= 50，小尺度实测 max_rel_err <= rtol (默认 1e-6) 后才放行全量；
3. 三重物理硬熔断：① 单步 subprocess 超时上限；② 最多 2 轮误差定位纠偏，超限立即挂起返回 needs_human_review；③ stdout 字节上限截断保护。
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import shlex
import subprocess
from typing import Any, Callable, Dict, List, Optional, Tuple

from .router import load_settings

_SAFE_SSH_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_ssh_host(ssh_host: str) -> bool:
    """严格校验 SSH 主机别名：禁止前导 '-' 选项注入及任何 Shell 元字符。"""
    return bool(_SAFE_SSH_HOST_RE.match((ssh_host or "").strip()))


def build_remote_matlab_command(
    track_a_matlab_code: str,
    ssh_host: str,
    remote_shell: str = "cmd",
    matlab_cmd: str = "matlab -batch",
) -> List[str]:
    """零注入封装远端 MATLAB 执行命令。

    - Windows cmd 远端：UTF-8 Base64 编码脚本并通过 PowerShell -EncodedCommand 解码后数组传参，
      彻底杜绝 cmd.exe 双引号/%ENV%/&/|/换行逃逸注入；
    - POSIX 远端：使用 shlex.quote 逐参数安全封装；
    - SSH 主机名前强制使用 '--' 选项终止符。
    """
    parts = shlex.split(matlab_cmd) if matlab_cmd.strip() else ["matlab", "-batch"]
    if not parts:
        parts = ["matlab", "-batch"]

    if not ssh_host:
        return [*parts, track_a_matlab_code]

    if remote_shell.lower() == "cmd":
        code_b64 = base64.b64encode(track_a_matlab_code.encode("utf-8")).decode("ascii")
        exe_ps = parts[0].replace("'", "''")
        extra_args = ", ".join("'" + p.replace("'", "''") + "'" for p in parts[1:])
        ps_script = (
            f"$code = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{code_b64}')); "
            + (f"$argsList = @({extra_args}, $code); " if extra_args else "$argsList = @($code); ")
            + f"& '{exe_ps}' @argsList"
        )
        ps_b64 = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
        return ["ssh", "-n", "--", ssh_host, f"powershell -NoProfile -NonInteractive -EncodedCommand {ps_b64}"]

    quoted_cmd = " ".join(shlex.quote(p) for p in parts)
    return ["ssh", "-n", "--", ssh_host, f"{quoted_cmd} {shlex.quote(track_a_matlab_code)}"]


def _extract_last_json_object(text: str) -> Optional[Dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    # 优先尝试 fenced json block
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL | re.IGNORECASE)
    for block in reversed(fenced):
        try:
            obj = json.loads(block)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    # 其次尝试逐行或尾部大括号扫描
    for line in reversed(raw.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    return None


def _flatten_numeric_tree(obj: Any, prefix: str = "") -> Dict[str, float]:
    """将嵌套 dict/list 中的数值张量摊平为 path -> float，便于精确比对相对误差。"""
    out: Dict[str, float] = {}
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out[prefix or "value"] = float(obj)
        return out
    if isinstance(obj, list):
        for i, item in enumerate(obj):
            out.update(_flatten_numeric_tree(item, f"{prefix}[{i}]"))
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            nxt = f"{prefix}.{k}" if prefix else str(k)
            out.update(_flatten_numeric_tree(v, nxt))
    return out


def compare_numeric_outputs(
    track_a: Dict[str, Any],
    track_b: Dict[str, Any],
    rtol: float = 1e-6,
    atol: float = 1e-9,
) -> Dict[str, Any]:
    """逐字段比对双轨数值结果，输出最大相对误差与超差位置明细。"""
    flat_a = _flatten_numeric_tree(track_a)
    flat_b = _flatten_numeric_tree(track_b)
    if not flat_a or not flat_b:
        return {
            "matched": False,
            "reason": "轨道 A 或轨道 B 缺少可比对的数值字段",
            "max_rel_err": float("inf"),
            "mismatches": [],
        }

    keys_a = set(flat_a.keys())
    keys_b = set(flat_b.keys())
    missing_in_b = sorted(keys_a - keys_b)
    missing_in_a = sorted(keys_b - keys_a)
    common = sorted(keys_a & keys_b)
    if not common:
        return {
            "matched": False,
            "reason": f"双轨键名无交集（A 独有 {missing_in_b[:5]}，B 独有 {missing_in_a[:5]}）",
            "max_rel_err": float("inf"),
            "mismatches": [],
        }

    max_rel = 0.0
    mismatches: List[Dict[str, Any]] = []
    for k in common:
        va = flat_a[k]
        vb = flat_b[k]
        if math.isnan(va) or math.isnan(vb) or math.isinf(va) or math.isinf(vb):
            mismatches.append({"key": k, "track_a": va, "track_b": vb, "rel_err": None, "reason": "NaN/Inf 异常"})
            max_rel = float("inf")
            continue
        abs_err = abs(va - vb)
        denom = max(abs(va), abs(vb), 1e-12)
        rel_err = abs_err / denom
        if rel_err > max_rel:
            max_rel = rel_err
        if abs_err > (atol + rtol * max(abs(va), abs(vb))):
            mismatches.append(
                {
                    "key": k,
                    "track_a": va,
                    "track_b": vb,
                    "abs_err": abs_err,
                    "rel_err": rel_err,
                }
            )

    matched = (not mismatches) and (not missing_in_b) and (not missing_in_a)
    return {
        "matched": matched,
        "compared_scalars": len(common),
        "max_rel_err": max_rel,
        "rtol_threshold": rtol,
        "missing_in_b": missing_in_b[:10],
        "missing_in_a": missing_in_a[:10],
        "mismatches": mismatches[:10],
    }


def _detect_track_a_code_leak(problem_spec: str, track_a_code: str) -> bool:
    """检查 problem_spec 是否误把轨道 A 实现源码完整粘贴进去了（违背盲拍隔离）。"""
    if not track_a_code or len(track_a_code.strip()) < 40:
        return False
    code_lines = [ln.strip() for ln in track_a_code.splitlines() if len(ln.strip()) >= 20]
    if not code_lines:
        return False
    hits = sum(1 for ln in code_lines if ln in (problem_spec or ""))
    return hits >= max(2, int(len(code_lines) * 0.5))


def build_blind_track_b_prompt(
    problem_spec: str,
    small_scale_params: Dict[str, Any],
    invariants_checklist: str = "",
    previous_mismatch_summary: str = "",
) -> str:
    """构造严格盲拍的轨道 B 提示词（物理不包含任何轨道 A 源码）。"""
    parts = [
        "【规则 #16 异构双轨数学盲拍 · 轨道 B 独立求解】",
        "请严格依据下方纯数学定义，从零独立推导并数值求解（使用与常见参考解不同的等价算法/分解思路进行交叉验证）。",
        "你必须先校验解析不变量（守恒律、对称性、正定性、维数一致性），再按小尺度参数精确计算并仅输出一个 JSON 对象作为最终结果块。",
        "",
        "## 纯数学定义与输入输出 JSON 契约",
        problem_spec.strip(),
        "",
        "## 小尺度验收参数",
        json.dumps(small_scale_params, ensure_ascii=False, indent=2),
    ]
    if invariants_checklist:
        parts.extend(["", "## 解析不变量与守恒律检查清单", invariants_checklist.strip()])
    if previous_mismatch_summary:
        parts.extend(
            [
                "",
                "## 上一轮对拍超差定位（仅提供误差发生位置与不变量偏差，请独立重新审视你的推导与数值实现）",
                previous_mismatch_summary.strip(),
            ]
        )
    parts.extend(
        [
            "",
            "## 输出格式（硬性要求）",
            "末尾必须包含一个 ```json ... ``` 代码块，仅含契约约定的数值键值对（禁止输出 NaN 或非标准 JSON）。",
        ]
    )
    return "\n".join(parts)


class MathCrosscheckEngine:
    """规则 #16 异构双轨盲拍对拍器。"""

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        track_a_runner: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        track_b_chat_runner: Optional[Callable[[str, List[str], float], Dict[str, Any]]] = None,
    ) -> None:
        self.settings = settings if isinstance(settings, dict) else load_settings()
        self.cfg = dict(self.settings.get("math_crosscheck") or {})
        self.track_a_runner = track_a_runner
        self.track_b_chat_runner = track_b_chat_runner

    def resolve_ssh_host(self, explicit_ssh_host: str = "") -> str:
        if explicit_ssh_host and explicit_ssh_host.strip():
            return explicit_ssh_host.strip()
        env_host = os.environ.get("GEMINI_OFFLOAD_MATH_SSH_HOST", "").strip()
        if env_host:
            return env_host
        return str(self.cfg.get("default_ssh_host") or "").strip()

    def _run_track_a_subprocess(
        self,
        track_a_python_code: str = "",
        track_a_matlab_code: str = "",
        ssh_host: str = "",
        timeout_sec: int = 180,
        max_stdout_bytes: int = 65536,
    ) -> Dict[str, Any]:
        """在本地或配置的 SSH 远端安全执行轨道 A，强制施加超时与输出字节截断上限。"""
        remote_shell = str(self.cfg.get("remote_shell") or "cmd").lower()
        if ssh_host and not validate_ssh_host(ssh_host):
            return {"ok": False, "error": f"非法 SSH 主机别名（禁止前导 '-' 或非法字符）: {ssh_host!r}"}

        if track_a_matlab_code:
            matlab_cmd = str(self.cfg.get("matlab_cmd") or "matlab -batch")
            cmd = build_remote_matlab_command(
                track_a_matlab_code=track_a_matlab_code,
                ssh_host=ssh_host,
                remote_shell=remote_shell,
                matlab_cmd=matlab_cmd,
            )
            stdin_data = None
        elif track_a_python_code:
            if ssh_host:
                py_bin = "python" if remote_shell == "cmd" else "python3"
                cmd = ["ssh", "--", ssh_host, f"{py_bin} -"]
            else:
                cmd = [os.environ.get("PYTHON", "python3"), "-"]
            stdin_data = track_a_python_code
        else:
            return {"ok": False, "error": "轨道 A 需要提供 track_a_result、track_a_python_code 或 track_a_matlab_code"}

        try:
            cp = subprocess.run(
                cmd,
                input=stdin_data.encode("utf-8") if isinstance(stdin_data, str) else None,
                capture_output=True,
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": 124, "error": f"轨道 A 执行超时（>{timeout_sec}s），已硬熔断"}
        except Exception as exc:
            return {"ok": False, "code": 1, "error": f"轨道 A 启动失败: {exc}"}

        raw_out = cp.stdout or b""
        truncated = len(raw_out) > max_stdout_bytes
        if truncated:
            raw_out = raw_out[:max_stdout_bytes]
        stdout_text = raw_out.decode("utf-8", errors="replace")
        stderr_text = (cp.stderr or b"")[:4096].decode("utf-8", errors="replace")

        if cp.returncode != 0:
            return {
                "ok": False,
                "code": cp.returncode,
                "stdout_truncated": truncated,
                "error": f"轨道 A 退出码 {cp.returncode}: {stderr_text or stdout_text}",
            }

        parsed = _extract_last_json_object(stdout_text)
        if parsed is None:
            return {
                "ok": False,
                "code": 1,
                "stdout_truncated": truncated,
                "stdout_preview": stdout_text[:500],
                "error": "轨道 A 输出未包含合法 JSON 结果对象",
            }
        return {"ok": True, "result": parsed, "stdout_truncated": truncated}

    def run_crosscheck(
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
        """执行异构双轨小尺度盲拍对拍，内置盲拍隔离 + 小尺度门禁 + 2 轮硬熔断。"""
        max_dim = int(self.cfg.get("small_scale_max_dim", 16))
        max_steps = int(self.cfg.get("small_scale_max_steps", 50))
        rtol_val = float(rtol if rtol is not None else self.cfg.get("rtol_threshold", 1e-6))
        max_rounds = min(2, max(1, int(max_repair_rounds if max_repair_rounds is not None else self.cfg.get("max_repair_rounds", 2))))
        timeout_val = int(step_timeout_sec if step_timeout_sec is not None else self.cfg.get("step_timeout_sec", 180))
        max_bytes = int(self.cfg.get("max_stdout_bytes", 65536))

        # 1. 小尺度先导门禁校验
        dim = int(small_scale_params.get("dim", 0) or 0)
        steps = int(small_scale_params.get("steps", 0) or 0)
        if dim > max_dim or steps > max_steps:
            return {
                "ok": False,
                "rule_id": "R16",
                "status": "blocked_small_scale_gate",
                "error": f"小尺度先导门禁拦截：当前 dim={dim}, steps={steps} 超出硬上限 (dim<={max_dim}, steps<={max_steps})，请先缩微验证通过后再放行全量计算。",
            }

        # 2. 盲拍代码防泄露校验
        source_a = track_a_matlab_code or track_a_python_code
        if _detect_track_a_code_leak(problem_spec, source_a):
            return {
                "ok": False,
                "rule_id": "R16",
                "status": "blocked_blind_isolation",
                "error": "盲拍隔离拦截：检测到 problem_spec 中直接粘贴了轨道 A 源码。请仅提供纯数学定义、维度与 JSON 契约，杜绝轨道 B 抄袭同一实现笔误。",
            }

        # 3. 执行轨道 A 基准求解
        resolved_host = self.resolve_ssh_host(ssh_host)
        if track_a_result is not None:
            a_val = track_a_result
        elif self.track_a_runner is not None:
            a_resp = self.track_a_runner(
                {
                    "problem_spec": problem_spec,
                    "small_scale_params": small_scale_params,
                    "track_a_python_code": track_a_python_code,
                    "track_a_matlab_code": track_a_matlab_code,
                    "ssh_host": resolved_host,
                    "timeout_sec": timeout_val,
                    "max_stdout_bytes": max_bytes,
                }
            )
            if not a_resp.get("ok"):
                return {"ok": False, "rule_id": "R16", "status": "track_a_failed", "error": a_resp.get("error", "轨道 A 失败")}
            a_val = a_resp.get("result")
        else:
            a_resp = self._run_track_a_subprocess(
                track_a_python_code=track_a_python_code,
                track_a_matlab_code=track_a_matlab_code,
                ssh_host=resolved_host,
                timeout_sec=timeout_val,
                max_stdout_bytes=max_bytes,
            )
            if not a_resp.get("ok"):
                return {"ok": False, "rule_id": "R16", "status": "track_a_failed", "error": a_resp.get("error", "轨道 A 失败")}
            a_val = a_resp.get("result")

        if not isinstance(a_val, dict):
            return {"ok": False, "rule_id": "R16", "status": "track_a_failed", "error": "轨道 A 结果必须是 JSON 对象"}

        if self.track_b_chat_runner is None:
            return {"ok": False, "rule_id": "R16", "status": "missing_track_b_runner", "error": "未配置轨道 B 执行器"}

        # 4. 轨道 B 第一阶段：Neon High 推导解析不变量与守恒律检查清单（零源码泄露）
        inv_prompt = (
            "【规则 #16 · 解析不变量推导】请仅依据以下纯数学定义，列出 3~5 条可数值检验的解析不变量"
            "（如对称性、守恒量、单调性、边界值、特征值范围或渐近极限），不要写长篇寒暄。\n\n"
            + problem_spec.strip()
        )
        inv_res = self.track_b_chat_runner(inv_prompt, ["Neon High", "Neon 高", "Carbon High", "Carbon 高"], float(timeout_val))
        invariants_text = str(inv_res.get("response") or "") if inv_res.get("ok") else ""

        # 5. 轨道 B 数值盲拍与最多 2 轮误差对拍熔断循环
        rounds_history: List[Dict[str, Any]] = []
        mismatch_feedback = ""
        for round_idx in range(1, max_rounds + 1):
            b_prompt = build_blind_track_b_prompt(
                problem_spec=problem_spec,
                small_scale_params=small_scale_params,
                invariants_checklist=invariants_text,
                previous_mismatch_summary=mismatch_feedback,
            )
            b_res = self.track_b_chat_runner(b_prompt, ["Neon High", "Neon 高", "Carbon High", "Carbon 高"], float(timeout_val))
            if not b_res.get("ok"):
                rounds_history.append({"round": round_idx, "ok": False, "error": b_res.get("error")})
                return {
                    "ok": False,
                    "rule_id": "R16",
                    "status": "track_b_failed",
                    "round": round_idx,
                    "error": b_res.get("error", "轨道 B 求解失败"),
                    "fallback_action": b_res.get("fallback_action"),
                    "rounds": rounds_history,
                }

            b_parsed = _extract_last_json_object(str(b_res.get("response") or ""))
            if b_parsed is None:
                cmp_res = {
                    "matched": False,
                    "reason": "轨道 B 回复中未解析到合法 JSON 数值块",
                    "max_rel_err": float("inf"),
                    "mismatches": [],
                }
            else:
                cmp_res = compare_numeric_outputs(a_val, b_parsed, rtol=rtol_val)

            rounds_history.append(
                {
                    "round": round_idx,
                    "model_actual": b_res.get("model_actual"),
                    "comparison": cmp_res,
                }
            )
            if cmp_res.get("matched"):
                return {
                    "ok": True,
                    "rule_id": "R16",
                    "status": "verified_ready_for_full_scale",
                    "rounds_used": round_idx,
                    "max_rel_err": cmp_res.get("max_rel_err"),
                    "rtol_threshold": rtol_val,
                    "invariants_checklist": invariants_text,
                    "track_a_result": a_val,
                    "track_b_result": b_parsed,
                    "rounds": rounds_history,
                    "message": f"小尺度异构双轨盲拍通过（第 {round_idx} 轮，max_rel_err={cmp_res.get('max_rel_err'):.2e} <= {rtol_val:.1e}），已解锁全量计算放行。",
                }

            # 仅向下一轮反馈误差发生位置，绝不透漏轨道 A 源码
            mismatch_feedback = json.dumps(
                {
                    "reason": cmp_res.get("reason", "数值相对误差超出阈值"),
                    "max_rel_err": cmp_res.get("max_rel_err"),
                    "mismatches": cmp_res.get("mismatches", [])[:5],
                    "missing_in_b": cmp_res.get("missing_in_b", []),
                },
                ensure_ascii=False,
                indent=2,
            )

        return {
            "ok": False,
            "rule_id": "R16",
            "status": "needs_human_review",
            "rounds_used": max_rounds,
            "max_repair_rounds": max_rounds,
            "invariants_checklist": invariants_text,
            "track_a_result": a_val,
            "rounds": rounds_history,
            "error": f"已达最大纠偏上限（{max_rounds} 轮）仍存在超差，已触发硬熔断挂起，请人工核查数学模型或边界条件。",
        }
