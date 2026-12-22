"""与兄弟插件 gemini-app-subagents 的共享锁/槽位/安全门禁桥接层（自带独立回退实现）。

设计原则：
1. 若本机安装了 gemini-app-subagents（可通过 GEMINI_SUBAGENTS_DIR 覆盖），优先复用其
   state_dir 锁池（ax_ui.lock / pool.lock / task_pool.json / slot_leases.json）与 safety_gate；
2. 若本机未安装（独立开源用户或干净 CI runner），100% 依靠本模块内置等价实现无报错运行；
3. 对本插件所有任务模式分流默认强制只读边界（writable=False），绝不自动放行写项目源码或破坏性 Shell。
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from .router import load_settings

REQUIRED_AX_SUBCOMMANDS = (
    "run-temp-chat",
    "run-deep-research",
    "run-canvas",
    "dispatch-task-slot",
    "poll-task-slot",
    "test-model-match",
)

MIN_SHARED_AX_VERSION = (1, 2, 2)


def _parse_semver(raw: str) -> Tuple[int, int, int]:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", raw or "")
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))

_READONLY_TOOLS = {
    "list_dir",
    "view_file",
    "find_by_name",
    "grep_search",
    "find_folders",
    "command_status",
    "search",
    "browse",
    "read_file",
}

_PATH_SENSITIVE_READONLY_TOOLS = {
    "list_dir",
    "view_file",
    "find_by_name",
    "grep_search",
    "find_folders",
    "read_file",
}

_EXEC_TOOLS_BLOCKED_IN_READONLY = {
    "run_shell_command",
    "run_command",
    "bash",
    "shell",
    "send_command_input",
    "run_python",
}

_WRITE_TOOLS = {
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
}

_BLOCK_PATTERNS = [
    (r"(?:^|[;&|\s])sudo(?:\s|$)", "提权命令 sudo"),
    (r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r", "递归强删 rm -rf"),
    (r"\b(?:mkfs|diskutil\s+erase|dd\s+if=|shutdown|reboot|killall)\b", "系统破坏性命令"),
    (r"\bgit\s+(?:push\b[^\n]*(?:--force|-f)|reset\s+--hard|clean\s+-[a-z]*f)", "破坏性 Git 操作"),
    (r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:ba|z)?sh\b", "远程脚本管道执行"),
    (r"google\s+(?:pay|wallet)|check\s*out|结账|购买授权|验证你的身份|verify\s+it['’]s\s+you|password|共享密码", "支付/账号敏感确认"),
    (r"(?:/\.ssh|/\.aws|/\.gnupg|/\.netrc|keychain|credentials\.json|oauth_token|id_rsa|id_ed25519)", "敏感凭证路径"),
    (r"(?:^|[\s'\"`])(?:/System|/Library|/Applications|/usr|/bin|/sbin|/etc|/private/etc)(?:/|$|[\s'\"`])", "受保护系统目录"),
]


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())


def _is_pid_alive(pid: Any) -> bool:
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    try:
        os.kill(pid_int, 0)
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM


def compute_card_fingerprint(card_title: str, card_body: str = "") -> str:
    canonical = f"{(card_title or '').strip()}\n---\n{(card_body or '').strip()}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def discover_subagents_plugin(env: Optional[Dict[str, str]] = None) -> Optional[Path]:
    """发现本机已安装的 gemini-app-subagents 插件目录（未安装返回 None）。"""
    env_map = env if env is not None else os.environ
    override = (env_map.get("GEMINI_SUBAGENTS_DIR") or "").strip()
    candidates: List[Path] = []
    if override:
        candidates.append(Path(os.path.expanduser(override)).resolve())
    else:
        candidates.append((Path.home() / ".gemini" / "config" / "plugins" / "gemini-app-subagents").resolve())

    for cand in candidates:
        if (cand / "plugin.json").is_file() and (cand / "lib" / "safety_gate.py").is_file():
            return cand
    return None


def resolve_shared_state_dir(settings: Optional[Dict[str, Any]] = None) -> Path:
    """与 gemini-app-subagents 共用的锁与槽位池目录（尊重 GEMINI_SUBAGENT_STATE_DIR）。"""
    env_dir = os.environ.get("GEMINI_SUBAGENT_STATE_DIR", "").strip()
    if env_dir:
        p = Path(os.path.expanduser(env_dir)).resolve()
    else:
        cfg = settings if isinstance(settings, dict) else load_settings()
        raw = str(cfg.get("shared_state_dir") or "~/.cache/gemini-app-subagents")
        p = Path(os.path.expanduser(raw)).resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def resolve_offload_state_dir(settings: Optional[Dict[str, Any]] = None) -> Path:
    """gemini-app-offload 自身的统计账本与任务运行记录目录。"""
    env_dir = os.environ.get("GEMINI_OFFLOAD_STATE_DIR", "").strip()
    if env_dir:
        p = Path(os.path.expanduser(env_dir)).resolve()
    else:
        cfg = settings if isinstance(settings, dict) else load_settings()
        raw = str(cfg.get("offload_state_dir") or "~/.cache/gemini-app-offload")
        p = Path(os.path.expanduser(raw)).resolve()
    p.mkdir(parents=True, exist_ok=True)
    (p / "runs").mkdir(parents=True, exist_ok=True)
    (p / "prompts").mkdir(parents=True, exist_ok=True)
    return p


def probe_ax_binary_capabilities(ax_bin: Path) -> Dict[str, Any]:
    """零 GUI 依赖探测原生 AX 助手二进制是否支持全部必需子命令且满足最低版本要求（>= 1.2.2）。"""
    if not ax_bin.is_file() or not os.access(str(ax_bin), os.X_OK):
        return {"compatible": False, "missing": list(REQUIRED_AX_SUBCOMMANDS), "reason": "binary_missing_or_not_executable"}
    try:
        cp_help = subprocess.run(
            [str(ax_bin), "--help"],
            text=True,
            capture_output=True,
            timeout=5.0,
        )
        cp_ver = subprocess.run(
            [str(ax_bin), "--version"],
            text=True,
            capture_output=True,
            timeout=5.0,
        )
    except Exception as exc:
        return {"compatible": False, "missing": list(REQUIRED_AX_SUBCOMMANDS), "reason": f"probe_error:{exc}"}

    output = f"{cp_help.stdout or ''}\n{cp_help.stderr or ''}"
    missing = [sub for sub in REQUIRED_AX_SUBCOMMANDS if sub not in output]

    ver_str = ""
    raw_ver = (cp_ver.stdout or "").strip()
    if raw_ver:
        for ln in reversed(raw_ver.splitlines()):
            s = ln.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    ver_str = str(json.loads(s).get("version") or "")
                    break
                except json.JSONDecodeError:
                    pass
    if not ver_str:
        ver_str = raw_ver
    ver_tuple = _parse_semver(ver_str)
    version_ok = (cp_ver.returncode == 0) and (ver_tuple >= MIN_SHARED_AX_VERSION)
    compatible = (cp_help.returncode == 0) and (not missing) and version_ok
    return {
        "compatible": compatible,
        "version": ver_str or "0.0.0",
        "version_ok": version_ok,
        "missing": missing,
    }


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class SubagentsBridge:
    """跨插件共享锁池、只读安全门禁与槽位租约管理器。"""

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        shared_state_dir: Optional[Path] = None,
        subagents_dir: Optional[Path] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings if isinstance(settings, dict) else load_settings()
        self.shared_state_dir = (
            Path(shared_state_dir).resolve()
            if shared_state_dir is not None
            else resolve_shared_state_dir(self.settings)
        )
        self.shared_state_dir.mkdir(parents=True, exist_ok=True)
        self.subagents_dir = subagents_dir if subagents_dir is not None else discover_subagents_plugin()
        self.sleep_fn = sleep_fn
        self._external_safety_gate = self._load_external_safety_gate()
        self._ax_probe_cache: Optional[Dict[str, Any]] = None

    def _shared_subagents_ax_bin(self) -> Optional[Path]:
        if not self.subagents_dir:
            return None
        base = self.subagents_dir.resolve()
        cand = (base / "bin" / "gemini-ax-subagent").resolve()
        if not (cand == base or str(cand).startswith(str(base).rstrip("/") + "/")):
            return None
        return cand if cand.is_file() else None

    def probe_shared_ax_helper(self) -> Dict[str, Any]:
        if self._ax_probe_cache is not None:
            return dict(self._ax_probe_cache)
        shared_bin = self._shared_subagents_ax_bin()
        if shared_bin is None:
            self._ax_probe_cache = {"detected": False, "compatible": False, "missing": list(REQUIRED_AX_SUBCOMMANDS)}
            return dict(self._ax_probe_cache)
        res = probe_ax_binary_capabilities(shared_bin)
        self._ax_probe_cache = {"detected": True, **res}
        return dict(self._ax_probe_cache)

    def resolve_preferred_ax_bin(self, bundled_ax_bin: Path, prefer_shared: bool = True) -> Tuple[Path, str]:
        """按优先级选用原生 AX 控制器：环境变量覆盖 > 已升级兼容的兄弟插件 > 自带控制器。"""
        env_bin = os.environ.get("GEMINI_OFFLOAD_AX_BIN", "").strip()
        if env_bin:
            return (Path(os.path.expanduser(env_bin)), "env_override")
        if prefer_shared:
            shared_bin = self._shared_subagents_ax_bin()
            if shared_bin is not None and self.probe_shared_ax_helper().get("compatible"):
                return (shared_bin, "shared_subagents")
        return (Path(bundled_ax_bin), "bundled_offload")

    def _load_external_safety_gate(self) -> Any:
        if not self.subagents_dir:
            return None
        sg_path = self.subagents_dir / "lib" / "safety_gate.py"
        if not sg_path.is_file():
            return None
        try:
            spec = importlib.util.spec_from_file_location("_gemini_subagents_safety_gate", str(sg_path))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if hasattr(mod, "audit_confirmation_card"):
                    return mod
        except Exception:
            return None
        return None

    def get_bridge_status(self) -> Dict[str, Any]:
        pool = self.load_task_pool()
        leases = self.load_active_leases()
        ax_probe = self.probe_shared_ax_helper()
        return {
            "subagents_detected": self.subagents_dir is not None,
            "subagents_safety_gate_linked": self._external_safety_gate is not None,
            "subagents_ax_helper_detected": bool(ax_probe.get("detected")),
            "subagents_ax_helper_compatible": bool(ax_probe.get("compatible")),
            "shared_state_dir": str(self.shared_state_dir),
            "shared_ui_lock_path": str(self.shared_state_dir / "ax_ui.lock"),
            "task_pool_mounts": len(pool),
            "task_pool_total_slots": sum(len(v) for v in pool.values() if isinstance(v, list)),
            "active_slot_leases": len(leases),
        }

    @contextmanager
    def shared_ui_lock(self) -> Iterator[None]:
        lock_path = self.shared_state_dir / "ax_ui.lock"
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    @contextmanager
    def _pool_file_lock(self) -> Iterator[None]:
        lock_path = self.shared_state_dir / "pool.lock"
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def load_task_pool(self) -> Dict[str, List[str]]:
        path = self.shared_state_dir / "task_pool.json"
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): [str(x) for x in v] for k, v in data.items() if isinstance(v, list)}
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def save_task_pool(self, mount_dir: str, conv_ids: List[str]) -> Dict[str, List[str]]:
        norm_mount = str(Path(os.path.expanduser(mount_dir)).resolve())
        with self._pool_file_lock():
            pool = self.load_task_pool()
            existing = list(pool.get(norm_mount) or [])
            merged = list(dict.fromkeys([*existing, *(str(c).strip() for c in conv_ids if str(c).strip())]))
            pool[norm_mount] = merged
            _atomic_write_json(self.shared_state_dir / "task_pool.json", pool)
            return pool

    def evict_task_slot(self, conv_id: str, mount_dir: str = "") -> bool:
        """从共享 task_pool.json 中原子驱逐损坏或丢失的槽位，并同步清理其租约。"""
        cid = (conv_id or "").strip()
        if not cid:
            return False
        norm_mount = str(Path(os.path.expanduser(mount_dir)).resolve()) if mount_dir else ""
        removed = False
        with self._pool_file_lock():
            pool = self.load_task_pool()
            for key in list(pool.keys()):
                if norm_mount and key != mount_dir and str(Path(os.path.expanduser(key)).resolve()) != norm_mount:
                    continue
                slots = pool.get(key) or []
                remaining = [s for s in slots if s != cid]
                if len(remaining) != len(slots):
                    removed = True
                    if remaining:
                        pool[key] = remaining
                    else:
                        pool.pop(key, None)
            if removed:
                _atomic_write_json(self.shared_state_dir / "task_pool.json", pool)
            leases = self._load_leases_unlocked()
            if cid in leases:
                leases.pop(cid, None)
                self._save_leases_unlocked(leases)
        return removed

    def _load_leases_unlocked(self) -> Dict[str, Dict[str, Any]]:
        path = self.shared_state_dir / "slot_leases.json"
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): v for k, v in data.items() if isinstance(v, dict)}
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _save_leases_unlocked(self, leases: Dict[str, Dict[str, Any]]) -> None:
        _atomic_write_json(self.shared_state_dir / "slot_leases.json", leases)

    def load_active_leases(self) -> Dict[str, Dict[str, Any]]:
        with self._pool_file_lock():
            leases = self._load_leases_unlocked()
            alive = {cid: info for cid, info in leases.items() if _is_pid_alive(info.get("pid"))}
            if len(alive) != len(leases):
                self._save_leases_unlocked(alive)
            return alive

    def find_matching_mount(self, workspace_dir: str) -> Optional[str]:
        """查找覆盖 workspace_dir 的最深已预建任务槽位挂载根目录。"""
        if not workspace_dir:
            return None
        target = str(Path(os.path.expanduser(workspace_dir)).resolve())
        pool = self.load_task_pool()
        matches: List[str] = []
        for mount, slots in pool.items():
            if not slots:
                continue
            norm_m = str(Path(os.path.expanduser(mount)).resolve())
            if target == norm_m or target.startswith(norm_m.rstrip("/") + "/"):
                matches.append(mount)
        if not matches:
            return None
        return max(matches, key=len)

    def acquire_readonly_task_slot(
        self,
        mount_dir: str,
        run_id: str,
        agent_id: str = "offload",
        wait_timeout_sec: float = 10.0,
    ) -> Optional[str]:
        """原子租用共享槽位池中的空闲槽位（100% 兼容 gemini-app-subagents 的 slot_leases.json 协议）。"""
        norm_mount = str(Path(os.path.expanduser(mount_dir)).resolve())
        deadline = time.monotonic() + max(0.0, wait_timeout_sec)
        lease_token = uuid.uuid4().hex
        while True:
            with self._pool_file_lock():
                pool = self.load_task_pool()
                slots = pool.get(norm_mount) or pool.get(mount_dir) or []
                leases = self._load_leases_unlocked()
                pruned = False
                for cid in list(leases.keys()):
                    if not _is_pid_alive(leases[cid].get("pid")):
                        leases.pop(cid, None)
                        pruned = True
                for cid in slots:
                    if cid not in leases:
                        leases[cid] = {
                            "pid": os.getpid(),
                            "run_id": run_id,
                            "agent_id": agent_id,
                            "token": lease_token,
                            "leased_at": _now_iso(),
                            "owner": "gemini-app-offload",
                        }
                        self._save_leases_unlocked(leases)
                        return cid
                if pruned:
                    self._save_leases_unlocked(leases)
            if time.monotonic() >= deadline:
                return None
            self.sleep_fn(0.25)

    def release_readonly_task_slot(self, conv_id: Optional[str], run_id: str = "", agent_id: str = "") -> None:
        if not conv_id:
            return
        with self._pool_file_lock():
            leases = self._load_leases_unlocked()
            holder = leases.get(conv_id)
            if isinstance(holder, dict):
                if (
                    holder.get("pid") == os.getpid()
                    and (not run_id or holder.get("run_id") == run_id)
                    and (not agent_id or holder.get("agent_id") == agent_id)
                ):
                    leases.pop(conv_id, None)
                    self._save_leases_unlocked(leases)

    @staticmethod
    def _extract_candidate_paths(body: str, workspace_root: str = "") -> List[str]:
        """提取确认卡正文中的全部路径（支持含空格工作区路径、相对穿越与 ~/ 路径）。"""
        paths: List[str] = []
        ws_prefixes: List[str] = []
        if workspace_root:
            raw_ws = os.path.normpath(os.path.expanduser(workspace_root))
            real_ws = os.path.realpath(raw_ws)
            for p in (raw_ws, real_ws):
                if p and p not in ws_prefixes:
                    ws_prefixes.append(p)

        masked = body
        for prefix in sorted(ws_prefixes, key=len, reverse=True):
            pat = re.compile(re.escape(prefix) + r"(?:/[^\s\"'`<>|;&,\r\n]*)?(?=[\s\"'`<>|;&,\r\n]|$)")
            for m in pat.finditer(masked):
                paths.append(m.group(0).rstrip(".,:;!?）】」』"))
            masked = pat.sub(" ", masked)

        for m in re.finditer(r"(?:~/|\.\./|/[^\s\"'`<>|;,]+)", masked):
            tok = m.group(0).rstrip(".,:;!?）】」』")
            if tok:
                paths.append(tok)
        return paths

    def audit_readonly_card(
        self,
        card_title: str,
        card_body: str = "",
        workspace_root: str = "",
        body_truncated: bool = False,
        write_allowed_roots: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """只读任务模式确认卡双层审计：先复用 gemini-app-subagents.safety_gate，再叠加只读硬门禁。"""
        title = (card_title or "").strip()
        body = (card_body or "").strip()
        combined = f"{title}\n{body}".strip()

        if not combined or body_truncated:
            return {
                "decision": "needs_human",
                "risk_level": "high",
                "reason": "确认卡为空或正文超长截断，拒绝自动放行",
                "matched_rule": "empty_or_truncated",
            }

        tool_match = re.search(r'[“「『"]([^”」』"\r\n]+)[”」』"]', title)
        tool_name = tool_match.group(1).strip().lower() if tool_match else ""

        # 外层只读硬拦截：除明确允许的结果目录外，高危命令、支付与写文件工具一律阻断
        for pat, label in _BLOCK_PATTERNS:
            if re.search(pat, combined, re.IGNORECASE):
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "reason": f"只读分流安全门禁拦截高危操作：{label}",
                    "matched_rule": f"readonly_hard_block:{label}",
                }

        if tool_name in _WRITE_TOOLS and not write_allowed_roots:
            return {
                "decision": "block",
                "risk_level": "high",
                "reason": f"分流插件默认处于只读沙盒，严禁自动放行写文件工具 {tool_name}（代码编写必须留 Antigravity 本地）",
                "matched_rule": f"readonly_forbid_write:{tool_name}",
            }

        # 统一双环境行为：只读分流模式不对任意命令/代码执行工具（含 run_python / send_command_input）盲批放行
        if tool_name in _EXEC_TOOLS_BLOCKED_IN_READONLY:
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "reason": f"只读分流模式不对执行类工具 {tool_name} 自动放行，请人工确认或在 Gemini.app 显式配置权限",
                "matched_rule": f"readonly_exec_needs_human:{tool_name}",
            }

        if self._external_safety_gate is not None:
            ext_res = self._external_safety_gate.audit_confirmation_card(
                card_title=title,
                card_body=body,
                workspace_root=workspace_root,
                body_truncated=body_truncated,
                writable=False,
                write_allowed_roots=write_allowed_roots,
            )
            matched_rule = str(ext_res.get("matched_rule") or "")
            if ext_res.get("decision") == "allow" and (
                tool_name in _EXEC_TOOLS_BLOCKED_IN_READONLY
                or matched_rule.startswith("safe_exec_tool:")
                or matched_rule == "safe_dev_command"
            ):
                return {
                    "decision": "needs_human",
                    "risk_level": "medium",
                    "reason": f"只读分流模式不对命令/脚本执行操作（{tool_name or matched_rule}）自动放行，请人工确认",
                    "matched_rule": "readonly_exec_needs_human",
                }
            return ext_res

        # 独立回退实现（无兄弟插件时）
        if tool_name in _READONLY_TOOLS:
            if tool_name in _PATH_SENSITIVE_READONLY_TOOLS and not body:
                return {
                    "decision": "needs_human",
                    "risk_level": "medium",
                    "reason": f"路径敏感只读工具 {tool_name} 确认卡正文为空，拒绝盲批放行",
                    "matched_rule": f"missing_target_body:{tool_name}",
                }
            if workspace_root:
                real_ws = os.path.realpath(os.path.expanduser(workspace_root))
                for cand in self._extract_candidate_paths(body, workspace_root=workspace_root):
                    if cand.startswith("~/"):
                        return {
                            "decision": "needs_human",
                            "risk_level": "medium",
                            "reason": f"无法确认用户主目录路径 {cand} 归属授权工作区，转人工审核",
                            "matched_rule": "outside_workspace",
                        }
                    if cand.startswith("../") or "/../" in cand or cand.endswith("/.."):
                        resolved_rel = os.path.realpath(os.path.join(real_ws, cand)) if not cand.startswith("/") else os.path.realpath(cand)
                        if not (resolved_rel == real_ws or resolved_rel.startswith(real_ws.rstrip("/") + "/")):
                            return {
                                "decision": "needs_human",
                                "risk_level": "high",
                                "reason": f"相对路径穿越 {cand} 超出只读授权工作区 {real_ws}",
                                "matched_rule": "outside_workspace_traversal",
                            }
                        continue
                    if cand in ("/usr/bin/python3", "/bin/sh"):
                        continue
                    if cand.startswith("/"):
                        # 严格仅比较双方 realpath，彻底杜绝符号链接指向工作区外逃逸
                        cand_real = os.path.realpath(cand)
                        if not (cand_real == real_ws or cand_real.startswith(real_ws.rstrip("/") + "/")):
                            return {
                                "decision": "needs_human",
                                "risk_level": "medium",
                                "reason": f"目标路径 {cand}（真实路径 {cand_real}）超出只读授权工作区 {real_ws}",
                                "matched_rule": "outside_workspace",
                            }
            return {
                "decision": "allow",
                "risk_level": "low",
                "reason": f"命中只读白名单工具 {tool_name} 且未触犯安全红线",
                "matched_rule": f"readonly_safe_tool:{tool_name}",
            }

        return {
            "decision": "needs_human",
            "risk_level": "medium",
            "reason": "未命中只读白名单工具，按最小权限挂起等待人工确认",
            "matched_rule": "readonly_unrecognized",
        }
