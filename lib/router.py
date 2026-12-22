"""核心分流路由、四边界判定、四级代码审查门禁、精确模型匹配与护额分级回退器。"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .rules_catalog import HEAVY_CHANNELS, RULES_BY_ID, get_rule

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS_PATH = PLUGIN_ROOT / "config" / "settings.json"


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def load_settings(settings_path: Optional[Path] = None) -> Dict[str, Any]:
    """加载仓库默认配置，并合并用户私有本地覆盖（~/.config/gemini-app-offload/local.json）与环境变量。"""
    path = settings_path or DEFAULT_SETTINGS_PATH
    cfg: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))

    local_override_env = os.environ.get("GEMINI_OFFLOAD_LOCAL_CONFIG", "").strip()
    local_override_raw = local_override_env or str(cfg.get("local_override_path") or "~/.config/gemini-app-offload/local.json")
    local_path = Path(os.path.expanduser(local_override_raw))
    if local_path.is_file():
        try:
            override_data = json.loads(local_path.read_text(encoding="utf-8"))
            if isinstance(override_data, dict):
                cfg = _deep_merge(cfg, override_data)
        except (OSError, json.JSONDecodeError):
            pass

    env_ssh = os.environ.get("GEMINI_OFFLOAD_MATH_SSH_HOST", "").strip()
    if env_ssh:
        cfg.setdefault("math_crosscheck", {})["default_ssh_host"] = env_ssh

    env_chat_mode = os.environ.get("GEMINI_OFFLOAD_CHAT_MODE", "").strip().lower()
    if env_chat_mode in ("standard", "temporary"):
        cfg["chat_session_mode"] = env_chat_mode

    env_auto_del = os.environ.get("GEMINI_OFFLOAD_AUTO_DELETE_CHAT", "").strip().lower()
    if env_auto_del in ("1", "true", "yes", "on"):
        cfg["auto_delete_standard_chat"] = True
    elif env_auto_del in ("0", "false", "no", "off"):
        cfg["auto_delete_standard_chat"] = False
    return cfg


# MARK: - 精确模型思考档位匹配（与 Swift ax_offload_helper.swift 完全同构）

_ZH_TIER_MAP = [
    ("极高", " xhigh "),
    ("超高", " xhigh "),
    ("最高", " xhigh "),
    ("高", " high "),
    ("中", " medium "),
    ("低", " low "),
    ("标准", " low "),
    ("自动", " auto "),
    ("碳", " carbon "),
    ("氖", " neon "),
    ("氢", " hydrogen "),
    ("氦", " helium "),
]
_KNOWN_FAMILIES = {"carbon", "neon", "hydrogen", "helium", "auto", "pro", "flash", "ultra"}
_CANONICAL_FAMILY_DISPLAY = {
    "carbon": "Carbon",
    "neon": "Neon",
    "hydrogen": "Hydrogen",
    "helium": "Helium",
    "pro": "Pro",
    "flash": "Flash",
    "ultra": "Ultra",
}


def parse_model_spec(raw: str) -> Tuple[str, str]:
    s = (raw or "").strip().lower()
    for zh, en in _ZH_TIER_MAP:
        s = s.replace(zh, en)
    tokens = [tok for tok in re.split(r"[\s\-_/()\[\]（）·,:，]+", s) if tok]
    if not tokens:
        return ("", "default")

    family = ""
    for tok in tokens:
        if tok in _KNOWN_FAMILIES:
            family = tok
            break
    if not family:
        family = tokens[0]

    tier = "default"
    for tok in tokens:
        if tok in ("xhigh", "extra"):
            tier = "xhigh"
            break
        if tok == "high":
            tier = "high"
            break
        if tok in ("medium", "med"):
            tier = "medium"
            break
        if tok in ("low", "standard", "base"):
            tier = "low"
            break
    return (family, tier)


def model_matches_target(actual: str, target: str, is_task_mode: bool = False) -> bool:
    a_fam, a_tier = parse_model_spec(actual)
    t_fam, t_tier = parse_model_spec(target)
    if not a_fam or not t_fam or a_fam != t_fam:
        return False
    if is_task_mode or t_fam == "auto":
        return True
    if t_tier in ("high", "medium", "xhigh"):
        return a_tier == t_tier
    return a_tier in ("default", "low")


def normalize_task_mode_candidates(candidates: Optional[List[str]]) -> List[str]:
    """任务模式强制剥离思考深度后缀、过滤 auto 并按模型族保序去重为纯模型名。"""
    result: List[str] = []
    seen: set[str] = set()
    for raw in candidates or []:
        fam, _tier = parse_model_spec(str(raw or ""))
        if not fam or fam == "auto" or fam in seen:
            continue
        seen.add(fam)
        result.append(_CANONICAL_FAMILY_DISPLAY.get(fam, fam.capitalize()))
    return result


# MARK: - 口头强制覆盖指令解析

_FORCE_LOCAL_PATTERNS = [
    r"本地跑",
    r"用\s*agy\s*跑",
    r"用\s*antigravity\s*跑",
    r"不要分流",
    r"别分流",
    r"留在本地",
    r"force[_\s-]?local",
    r"run\s+locally",
]

_FORCE_OFFLOAD_PATTERNS = [
    r"丢给\s*gemini\s*跑",
    r"用\s*gemini\s*app\s*跑",
    r"分流给\s*gemini",
    r"强制分流",
    r"force[_\s-]?offload",
    r"offload\s+to\s+gemini",
]


def parse_verbal_override(text: str) -> str:
    """返回 'force_local' | 'force_offload' | 'auto'。"""
    low = (text or "").lower()
    for pat in _FORCE_LOCAL_PATTERNS:
        if re.search(pat, low):
            return "force_local"
    for pat in _FORCE_OFFLOAD_PATTERNS:
        if re.search(pat, low):
            return "force_offload"
    return "auto"


# MARK: - 规则 #01：/deep-research 四项物理硬边界判定

_PRIVATE_MCP_PATTERNS = [
    r"私有仓|私有库|private\s+repo",
    r"\bsentry\b|线上告警|sentry\s+issue",
    r"我的\s*(?:gmail|邮件|邮箱|日历|日程|google\s*drive|云盘|google\s*docs|文档|表格)",
    r"\b(?:gcalendar|gmail|gdrive|gdocs|gsheets|gslides)\b",
    r"内部\s*(?:pr|issue|工单|邮件|文档)",
]

_LOCAL_WORKSPACE_BINARY_PATTERNS = [
    r"(?:^|[\s'\"`])(?:\./|\.\./|~/|/Users/|/Applications/|/tmp/|file://)",
    r"当前工作区|本机代码|本地源码|当前仓库|这个仓库|此仓库|本项目源码",
    r"\b(?:rea|craft-anything|frida|ghidra|ida|objdump|mach-o|\.dylib|\.ipa|\.apk)\b",
    r"二进制逆向|动态调试|抓包分析|实机验证|本地实跑|ssh\s+[a-z0-9._-]+",
]

_LOCAL_OFFLINE_DB_PATTERNS = [
    r"query_cn_law\.py|离线法条库|中国法律库|查法条原文",
    r"\bduckdb\b|本地\s*(?:parquet|sqlite|数据库)",
    r"doi\s*(?:核验|验证|查重|真伪)|academic-citation-verifier|crossref\s+脚本",
]

_DUAL_BLIND_CONTROVERSY_PATTERNS = [
    r"政策|条款|tos|用户守则|合规|封号|限额|配额|quota|弃用|停服|deprecation|pricing|计费|收费",
    r"真伪|辟谣|证伪|是否属实|到底是不是|争议|fact[\s-]?check|对比验证|真的吗",
]


def evaluate_deep_research_boundary(
    question: str,
    last_user_input: str = "",
    force_local: bool = False,
) -> Dict[str, Any]:
    """规则 #01 核心：按四项物理硬边界判定 /deep-research 走 AGY 本地还是分流至 Gemini.app。"""
    combined = f"{question or ''}\n{last_user_input or ''}".strip()
    low = combined.lower()
    reasons: List[Dict[str, str]] = []

    override = parse_verbal_override(combined)
    if force_local or override == "force_local":
        reasons.append({"boundary": "explicit_local_override", "detail": "检测到 force_local 参数或用户口头指定本地跑"})

    if any(re.search(p, low) for p in _PRIVATE_MCP_PATTERNS):
        reasons.append({"boundary": "private_mcp_auth", "detail": "涉及私有鉴权 MCP（私有仓/Sentry/个人邮件日历云盘）"})

    if any(re.search(p, combined, re.IGNORECASE) for p in _LOCAL_WORKSPACE_BINARY_PATTERNS):
        reasons.append({"boundary": "local_workspace_or_binary", "detail": "涉及本机工作区源码、二进制逆向或本地/SSH 命令实测"})

    if any(re.search(p, low) for p in _LOCAL_OFFLINE_DB_PATTERNS):
        reasons.append({"boundary": "local_offline_authority_db", "detail": "涉及本机离线权威数据库或本地校验脚本（如中国法条库/DuckDB/DOI核验）"})

    if reasons:
        return {
            "rule_id": "R01",
            "route": "keep_agy_local",
            "should_offload": False,
            "recommended_strategy": None,
            "reasons": reasons,
        }

    is_controversy = any(re.search(p, low) for p in _DUAL_BLIND_CONTROVERSY_PATTERNS)
    strategy = "dual_blind" if is_controversy else "native"
    target_rule = "R03" if is_controversy else "R02"
    return {
        "rule_id": target_rule,
        "route": "offload_gemini_app",
        "should_offload": True,
        "recommended_strategy": strategy,
        "recommended_tool": "offload_deep_research",
        "reasons": [
            {
                "boundary": "public_web_only",
                "detail": "纯公网调研课题，未命中任何本地物理耦合边界，自动分流以节省 AGY 额度",
            }
        ],
    }


# MARK: - 规则 #04/#05：四级代码审查准入门禁

def evaluate_review_tier(
    stage: str,
    diff_lines: int = 0,
    cross_file_navigation: bool = False,
    is_merge_gate: bool = False,
    is_heavy_refactor: bool = False,
    max_diff_lines: int = 300,
) -> Dict[str, Any]:
    """严格强制四级代码审查分层边界，杜绝合入终审被误外包。"""
    st = (stage or "small_diff").strip().lower()
    if is_heavy_refactor or st in ("heavy_refactor", "major_refactor", "cluster_16x"):
        return {
            "allowed_offload": False,
            "route": "keep_agy_local",
            "target_executor": "agy_16x_review_cluster",
            "rule_id": None,
            "reason": "大型跨模块架构重构审查必须留在 Antigravity 本地 16 路代码审查集群。",
        }

    if is_merge_gate or st in ("final", "pre_merge", "fork_merge", "release_gate", "merge"):
        return {
            "allowed_offload": False,
            "route": "keep_agy_local",
            "target_executor": "agy_code_reviewer",
            "rule_id": None,
            "reason": "常规结案审查与 Fork 合入 main 终审必须留在 Antigravity 本地 code-reviewer，严禁外包给 Gemini.app。",
        }

    if cross_file_navigation or st in ("mid_dev_prescreen", "prescreen", "static_walkthrough"):
        return {
            "allowed_offload": True,
            "route": "offload_task_readonly",
            "rule_id": "R05",
            "channel": "task_readonly",
            "models": ["Carbon", "Neon"],
            "advisory_only": True,
            "reason": "跨多文件开发中途初审预筛走任务模式只读槽位（Carbon 标准档），结果仅作预筛参考，不可替代合入终审。",
        }

    if st in ("plan_critique", "design_critique", "architecture_critique"):
        return {
            "allowed_offload": True,
            "route": "offload_temp_3x_cluster",
            "rule_id": "R04",
            "channel": "temp_chat_review_3x",
            "models": ["Carbon High", "Carbon 高", "Neon High", "Neon 高"],
            "advisory_only": False,
            "reason": "编码前架构方案挑刺走 3 路临时对话真 Carbon High 盲审集群（已注入防过度审查校准）。",
        }

    # small_diff
    if diff_lines > max_diff_lines:
        return {
            "allowed_offload": False,
            "route": "keep_agy_local",
            "target_executor": "agy_code_reviewer",
            "rule_id": "R04",
            "reason": f"Diff 行数 ({diff_lines}) 超过自包含小 Diff 上限 ({max_diff_lines})，请改用 Antigravity 本地 code-reviewer 或跨文件任务模式初审预筛（stage='mid_dev_prescreen'）。",
        }

    return {
        "allowed_offload": True,
        "route": "offload_temp_3x_cluster",
        "rule_id": "R04",
        "channel": "temp_chat_review_3x",
        "models": ["Carbon High", "Carbon 高", "Neon High", "Neon 高"],
        "advisory_only": False,
        "reason": f"自包含小 Diff（{diff_lines} <= {max_diff_lines} 行）命中规则 #04，走 3 路临时对话真 Carbon High 盲审集群。",
    }


# MARK: - 护额式分级回退决策（< 2,000 tokens 兜底 vs >= 2,000 tokens 暂停请示）

def estimate_tokens(text: str, expected_output_tokens: int = 600) -> int:
    """零依赖中英混合 Token 估算（中文约 1.5 char/token，英文约 4 char/token）。"""
    s = text or ""
    if not s:
        return max(0, int(expected_output_tokens))
    cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    other = len(s) - cjk
    input_est = int(cjk / 1.4 + other / 3.8) + 1
    return input_est + max(0, int(expected_output_tokens))


def decide_quota_exhausted_fallback(
    estimated_total_tokens: int,
    channel: str,
    rule_id: Optional[str] = None,
    micro_ceiling: int = 2000,
) -> Dict[str, Any]:
    """当 Gemini.app 全部同级模型配额均耗尽时的护额式分级回退判定。"""
    is_heavy = (channel in HEAVY_CHANNELS) or (rule_id in {"R02", "R03", "R04", "R15", "R16", "R19", "R20"})
    if not is_heavy and estimated_total_tokens < micro_ceiling:
        return {
            "fallback_action": "allow_agy_local_micro_fallback",
            "estimated_total_tokens": estimated_total_tokens,
            "micro_ceiling": micro_ceiling,
            "reason": f"Gemini.app 配额已耗尽，但本次属于估算 {estimated_total_tokens} (< {micro_ceiling}) tokens 的轻量单步文本任务，允许由 Antigravity 本地无感兜底完成。",
        }
    return {
        "fallback_action": "pause_and_ask_user",
        "estimated_total_tokens": estimated_total_tokens,
        "micro_ceiling": micro_ceiling,
        "reason": f"Gemini.app 配额池已耗尽，且本次任务估算 {estimated_total_tokens} tokens（或属重型通道 {channel}）。为保护 Antigravity 额度，已暂停执行，请确认是等待 Gemini 配额刷新还是授权动用 Antigravity 额度。",
    }


# MARK: - 全量 30 条规则自动分类器

_CORE_CODING_KEEP_LOCAL_PATTERNS = [
    r"(?:直接|帮我)?(?:修改|重构|编写|实现|修复).{0,16}(?:业务源码|核心代码|主线功能|当前文件|这个仓库)",
    r"合入\s*main|merge\s+(?:to|into)\s+main|fork\s*终审|发版终审",
    r"claude-verifier|对抗验收|运行全量测试并修复|tdd\s*闭环",
]

_RULE_MATCHERS: List[Tuple[str, List[str]]] = [
    ("R16", [r"双轨对拍|异构对拍|coreai|matlab\s*-batch|偏微分|数值求解|张量验证|math[_\s-]?crosscheck"]),
    ("R28", [r"参考文献|bibtex|gb/t\s*7714|gbt7714|引用格式|apa\s*格式|文献清洗"]),
    ("R29", [r"商业合同|合同风险|合同审查|法律文书|起诉状|律师函|维权文书|12315|法条"]),
    ("R27", [r"reviewer\s*#?2|rebuttal|审稿人挑刺|审稿回复信|学术论文审稿"]),
    ("R23", [r"\btikz\b|三线表|latex\s*(?:公式|排版|表格|绘图)|单文件\s*html\s*原型|canvas\s*(?:原型|源码)"]),
    ("R15", [r"反编译|伪代码.*还原|未命名函数|逆向.*语义|decompile|hex-rays"]),
    ("R18", [r"截图.*(?:ocr|防丑|审计)|anti-slop|报错图|视觉审计|ui\s*截图"]),
    ("R19", [r"大\s*pdf|几百页|长录音|长视频|多模态精读|office\s*文档包|免上传"]),
    ("R20", [r"jsonl|大体积日志|超大\s*csv|日志聚合|一次性清洗统计"]),
    ("R17", [r"\bvram\b|显存核算|colab.*显存|loss\s*发散|训练异常日志"]),
    ("R14", [r"\bexplain\b|慢查询|零停机迁移|复合索引|sql\s*调优"]),
    ("R13", [r"\bfuzz(?:ing)?\b|畸形语料|安全对抗\s*payload|边界\s*payload"]),
    ("R12", [r"跨语言移植|代码移植|转写成\s*(?:rust|swift|python|typescript|c\+\+|matlab)"]),
    ("R11", [r"正则表达式|复杂\s*(?:regex|sql|jq|awk)|jq\s*表达式|awk\s*脚本"]),
    ("R10", [r"openapi.*(?:ts|pydantic|swift)|强类型样板|mock\s*数据|json\s*转\s*(?:pydantic|ts|swift)"]),
    ("R08", [r"单元测试.*草拟|测试矩阵|边界测试用例.*草拟"]),
    ("R09", [r"微架构推演|状态机权衡|接口契约.*权衡|方案对比.*2~3"]),
    ("R07", [r"报错堆栈|堆栈预诊|编译失败日志|ci\s*长日志|stack\s*trace|traceback"]),
    ("R04", [r"方案挑刺|设计挑刺|小\s*diff\s*盲审|架构挑刺"]),
    ("R05", [r"中途初审|预筛|历史静态走查|跨文件初审"]),
    ("R06", [r"代码仓侦察|浅层侦察|摸清目录结构|quick\s*explore"]),
    ("R25", [r"pr\s*描述|changelog|release\s*notes|技术方案摘要"]),
    ("R26", [r"skill\.md|system\s*prompt|提示词工程|提示词起草|压测提示词"]),
    ("R21", [r"(?:逐字稿|会议纪要|研究日志).*(?:压缩|提炼摘要)|(?:压缩|前置压缩).*(?:逐字稿|会议纪要|研究日志)|前置高信噪比压缩"]),
    ("R22", [r"陌生\s*sdk|长网页.*mwe|最小可用示例|api\s*官方文档提炼"]),
    ("R24", [r"去\s*ai\s*腔|降\s*ai\s*率|aigc|说人话|文案润色|中英技术翻译|注释润色"]),
    ("R30", [r"workspace.*导入导出|obsidian|apple\s*(?:备忘录|日历)|舆情聚类|图标素材|配图生成"]),
    ("R01", [r"/deep-research|deep\s*research|深度调研|全景摸底|竞品横评|文献综述|配额弃用|政策条款核查"]),
]


def classify_task(
    task_text: str,
    task_hint: str = "",
    diff_lines: int = 0,
    has_images: bool = False,
    file_paths: Optional[List[str]] = None,
    force_rule: str = "",
) -> Dict[str, Any]:
    """将任意任务分类至 R01~R30 或决定留在 Antigravity 本地。"""
    text = (task_text or "").strip()
    combined = f"{task_hint} {text}".strip()
    override = parse_verbal_override(combined)

    if override == "force_local":
        return {
            "decision": "keep_agy_local",
            "override": "force_local",
            "rule_id": None,
            "channel": "agy_local",
            "reason": "检测到用户口头强制本地指令，留在 Antigravity 本地执行。",
        }

    if force_rule:
        rule = get_rule(force_rule)
        return {
            "decision": "offload_gemini_app",
            "override": override,
            "rule_id": rule["rule_id"],
            "rule_number": rule["number"],
            "title": rule["title"],
            "channel": rule["channel"],
            "primary_models": rule["primary_models"],
            "peer_fallback_models": rule["peer_fallback_models"],
            "guards": rule["guards"],
            "keep_local_boundary": rule["keep_local_boundary"],
        }

    if override != "force_offload":
        for pat in _CORE_CODING_KEEP_LOCAL_PATTERNS:
            if re.search(pat, combined, re.IGNORECASE):
                return {
                    "decision": "keep_agy_local",
                    "override": "auto",
                    "rule_id": None,
                    "channel": "agy_local",
                    "reason": "命中核心业务编码、合入终审或本地对抗验证红线，必须留在 Antigravity 本地执行。",
                }

    if has_images:
        rule = RULES_BY_ID["R18"]
        return _build_rule_decision(rule, override)

    if file_paths and any(str(p).lower().endswith((".pdf", ".mp4", ".mp3", ".m4a", ".wav", ".docx", ".pptx", ".xlsx")) for p in file_paths):
        rule = RULES_BY_ID["R19"]
        return _build_rule_decision(rule, override)

    if file_paths and any(str(p).lower().endswith((".jsonl", ".csv", ".log")) for p in file_paths):
        rule = RULES_BY_ID["R20"]
        return _build_rule_decision(rule, override)

    for rule_id, patterns in _RULE_MATCHERS:
        if any(re.search(p, combined, re.IGNORECASE) for p in patterns):
            if rule_id == "R01":
                dr = evaluate_deep_research_boundary(text, combined)
                if not dr["should_offload"]:
                    return {
                        "decision": "keep_agy_local",
                        "override": override,
                        "rule_id": "R01",
                        "channel": "agy_local",
                        "reasons": dr["reasons"],
                        "reason": "命中 /deep-research 本地物理硬边界，保留在 Antigravity 本地执行。",
                    }
                rule = RULES_BY_ID[dr["rule_id"]]
                out = _build_rule_decision(rule, override)
                out["recommended_strategy"] = dr["recommended_strategy"]
                return out

            if rule_id == "R04" and diff_lines > 0:
                rev = evaluate_review_tier("small_diff", diff_lines=diff_lines)
                if not rev["allowed_offload"]:
                    return {
                        "decision": "keep_agy_local",
                        "override": override,
                        "rule_id": "R04",
                        "channel": "agy_local",
                        "reason": rev["reason"],
                    }

            return _build_rule_decision(RULES_BY_ID[rule_id], override)

    if override == "force_offload":
        rule = RULES_BY_ID["R09"]
        out = _build_rule_decision(rule, override)
        out["reason"] = "用户强制要求分流给 Gemini.app，默认走高思考深度临时对话。"
        return out

    return {
        "decision": "keep_agy_local",
        "override": "auto",
        "rule_id": None,
        "channel": "agy_local",
        "reason": "未命中 30 条辅助分流规则，默认留在 Antigravity 本地以保证最高工程可靠性。",
    }


def _build_rule_decision(rule: Dict[str, Any], override: str) -> Dict[str, Any]:
    return {
        "decision": "offload_gemini_app",
        "override": override,
        "rule_id": rule["rule_id"],
        "rule_number": rule["number"],
        "title": rule["title"],
        "category": rule["category"],
        "channel": rule["channel"],
        "primary_models": list(rule["primary_models"]),
        "peer_fallback_models": list(rule["peer_fallback_models"]),
        "pipeline_stages": list(rule["pipeline_stages"]),
        "guards": list(rule["guards"]),
        "keep_local_boundary": rule["keep_local_boundary"],
    }
