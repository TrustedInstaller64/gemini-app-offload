"""与兄弟插件 gemini-app-subagents 的共享锁/槽位/安全门禁桥接层（自带独立回退实现）。

设计原则：
1. 若本机安装了 gemini-app-subagents（可通过 GEMINI_SUBAGENTS_DIR 覆盖），优先复用其
   state_dir 锁池（ax_ui.lock / pool.lock / task_pool.json / slot_leases.json）与 safety_gate；
2. 若本机未安装（独立开源用户或干净 CI runner），100% 依靠本模块内置等价实现无报错运行；
3. 对本插件所有任务模式分流默认强制只读边界（writable=False），绝不自动放行写项目源码或破坏性 Shell。
"""

from __future__ import annotations

import ast
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shlex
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

MIN_SHARED_AX_VERSION = (1, 3, 0)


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

_EXEC_TOOLS_OTHER = {
    "bash",
    "shell",
    "send_command_input",
    "run_applescript",
    "run_script",
}

_SHELL_COMMAND_TOOLS = {
    "run_shell_command",
    "run_command",
}

_EXEC_TOOLS_BLOCKED_IN_READONLY = _SHELL_COMMAND_TOOLS | _EXEC_TOOLS_OTHER | {"run_python"}

_WRITE_TOOLS = {
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
}

_READONLY_SHELL_ALLOWLIST = {
    "rg",
    "grep",
    "find",
    "git",
    "wc",
    "head",
    "tail",
    "cat",
    "jq",
    "ls",
    "du",
    "file",
    "shasum",
    "stat",
}

_GIT_READONLY_SUBCOMMANDS = {"status", "diff", "log", "show", "rev-parse"}

_FIND_WRITE_FLAGS = {
    "-delete",
    "-exec",
    "-execdir",
    "-ok",
    "-okdir",
    "-fls",
    "-fprint",
    "-fprint0",
    "-fprintf",
}

_SHELL_WRAPPER_EXECUTABLES = {"bash", "sh", "zsh", "dash", "ksh", "fish"}

_PYTHON_READONLY_ALLOWED_MODULES = {
    "json",
    "csv",
    "re",
    "collections",
    "math",
    "statistics",
    "itertools",
    "functools",
    "datetime",
    "decimal",
    "fractions",
    "pathlib",
    "typing",
    "dataclasses",
    "string",
    "textwrap",
    "hashlib",
    "base64",
    "unicodedata",
    "heapq",
    "bisect",
    "pprint",
    "difflib",
    "enum",
    "copy",
    "time",
    "calendar",
    "uuid",
    "html",
    "tomllib",
    "io",
    "os",
}

_PYTHON_FORBIDDEN_MODULE_REEXPORTS = {
    "os",
    "sys",
    "io",
    "_io",
    "posix",
    "nt",
    "posixpath",
    "ntpath",
    "genericpath",
    "subprocess",
    "_posixsubprocess",
    "shutil",
    "socket",
    "ctypes",
    "builtins",
    "importlib",
    "tempfile",
    "codecs",
}

_PYTHON_SAFE_OS_ATTRS = {
    "path",
    "listdir",
    "scandir",
    "walk",
    "stat",
    "lstat",
    "getcwd",
    "sep",
    "linesep",
    "altsep",
    "extsep",
    "pathsep",
    "curdir",
    "pardir",
}

_PYTHON_SAFE_OS_PATH_ATTRS = {
    "join",
    "basename",
    "dirname",
    "abspath",
    "realpath",
    "normpath",
    "exists",
    "isfile",
    "isdir",
    "islink",
    "splitext",
    "split",
    "getsize",
    "relpath",
    "commonpath",
    "commonprefix",
    "sep",
    "altsep",
    "extsep",
}

_PYTHON_SAFE_IO_ATTRS = {"StringIO", "BytesIO"}

_PYTHON_BLOCKED_NAMES = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "breakpoint",
    "setattr",
    "delattr",
    "getattr",
    "attrgetter",
    "methodcaller",
    "globals",
    "locals",
    "vars",
    "dir",
    "memoryview",
    "super",
    "object",
    "input",
    "help",
    "__builtins__",
    "__loader__",
    "__spec__",
}

_PYTHON_BLOCKED_WRITE_METHODS = {
    "write_text",
    "write_bytes",
    "write",
    "writelines",
    "truncate",
    "unlink",
    "rmdir",
    "rename",
    "touch",
    "mkdir",
    "chmod",
    "lchmod",
    "symlink_to",
    "hardlink_to",
    "system",
    "popen",
    "remove",
    "removedirs",
    "renames",
    "makedirs",
    "chown",
    "lchown",
    "symlink",
    "link",
    "kill",
    "killpg",
    "fork",
    "forkpty",
    "chdir",
    "fchdir",
    "chroot",
    "putenv",
    "unsetenv",
    "execl",
    "execle",
    "execlp",
    "execlpe",
    "execv",
    "execve",
    "execvp",
    "execvpe",
    "spawnl",
    "spawnle",
    "spawnlp",
    "spawnlpe",
    "spawnv",
    "spawnve",
    "spawnvp",
    "spawnvpe",
    "posix_spawn",
    "posix_spawnp",
}

_PYTHON_SENSITIVE_DOTNAMES = {
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".netrc",
    ".npmrc",
    ".pypirc",
}

_SHELL_REDIR_OUT_RE = re.compile(r"^(?:\d*>>?|\d*>&\d*|&>>?|\d*<>|>\|)$")
_SHELL_PREFIX_WRAPPERS = {"env", "nohup", "time", "nice", "command"}

_SENSITIVE_PATH_PATTERNS = [
    (
        r"(?:~|/Users/[^/\s'\"`]+|/home/[^/\s'\"`]+)?/\.(?:ssh|aws|gnupg|kube|netrc|npmrc|pypirc)(?:/|$|[\s'\"`,;:)\]])",
        "敏感凭证目录/文件",
    ),
    (
        r"(?:~|/Users/[^/\s'\"`]+)?/Library/(?:Keychains|Cookies)(?:/|$|[\s'\"`,;:)\]])",
        "系统钥匙串/Cookie 目录",
    ),
    (
        r"(?:~|/Users/[^/\s'\"`]+)?/\.gemini/config/config\.json(?=$|[\s'\"`,;:)\]])",
        "Gemini 敏感配置文件",
    ),
    (
        r"(?:\bkeychain\b|\bcredentials\.json\b|\boauth_token\b|\bid_rsa\b|\bid_ed25519\b)",
        "敏感凭证文件/钥匙串",
    ),
]

_PROTECTED_SYSTEM_ROOTS = (
    "/System",
    "/Library",
    "/Applications",
    "/bin",
    "/sbin",
    "/etc",
    "/private/etc",
    "/private/var/db",
)

_PROTECTED_SYSTEM_PATH_RE = re.compile(
    r"(?:^|[\s'\"`=(,:])(?:/System|/Library|/Applications|/bin|/sbin|/etc|/private/etc|/private/var/db)(?:/|$|[\s'\"`),;:])",
    re.IGNORECASE,
)

_OUTBOUND_MESSAGE_RE = re.compile(
    r"使用\s*Apple\s*的\s*[“「『\"]?信息[”」』\"]?\s*应用发送|"
    r"send\s+(?:this\s+)?message\s+via\s+messages|"
    r"发送此消息|send\s+this\s+message|发送短信|发送邮件|send\s+(?:this\s+)?(?:email|mail)",
    re.IGNORECASE,
)

_PAYMENT_CHECKOUT_RE = re.compile(
    r"google\s+(?:pay|wallet)|\bcheck\s+out\b|结账|购买授权",
    re.IGNORECASE,
)

_AUTH_2FA_RE = re.compile(
    r"验证你的身份|verify\s+it['’]s\s+you|共享密码|two-factor|\b2fa\b",
    re.IGNORECASE,
)

_USER_UI_DIALOG_RE = re.compile(
    r"要删除此对话吗|delete\s+this\s+conversation|移除关联文件夹|remove\s+(?:associated\s+)?folder|"
    r"重置\s*mcp|reset\s+mcp|停止任务|stop\s+task",
    re.IGNORECASE,
)

_BACKUP_FALLBACK_RE = re.compile(
    r"无法完成备份|备份上限|continue\s+without\s+a\s+backup",
    re.IGNORECASE,
)

_FOLDER_ACCESS_TITLE_RE = re.compile(
    r"要允许\s*Gemini\s*访问.*中的文件吗|允许\s*Gemini\s*访问.*文件|"
    r"allow\s+gemini\s+to\s+access\s+files\s+in|allow\s+access\s+to\s+folder|"
    r"^查看和控制\s*[“「『\"].+[”」』\"]|^view\s+and\s+control\b",
    re.IGNORECASE,
)

_NETWORK_CANVAS_TITLE_RE = re.compile(
    r"要允许\s*Gemini\s*访问网络吗|允许.*访问网络|allow\s+(?:gemini\s+to\s+access\s+the\s+)?network|"
    r"要允许.*访问网站|allow.*(?:browser|website|site)|"
    r"要运行\s*Canvas\s*代码预览吗|Canvas\s*代码预览|run\s+canvas|canvas\s+(?:code\s+)?preview",
    re.IGNORECASE,
)

_TOOL_TITLE_PATTERNS = (
    re.compile(r'^要运行\s*[“「『"]([^”」』"\r\n]+)[”」』"]\s*吗\s*[?？]$', re.IGNORECASE),
    re.compile(r'^(?:Do you want to run|Run)\s+[“"]([^”"\r\n]+)[”"]\s*[?？]$', re.IGNORECASE),
)

_BLOCK_PATTERNS = [
    (r"(?:^|[;&|(\s])(?:sudo|su|doas|pkexec)(?:\s|$)", "提权命令"),
    (r"\brm\s+[^\n;|&]*(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|--recursive)", "递归强删 rm -rf"),
    (r"\brm\s+[^\n;|&]*(?:\s+/(?:\*|$|\s)|\s+~(?:/\*|$|\s))", "删除根目录或主目录"),
    (r"\b(?:mkfs(?:\.[a-z0-9]+)?|diskutil\s+(?:erase\w*|partitionDisk|apfs\s+delete\w*)|dd\s+[^\n;|&]*(?:if=|of=/dev/)|csrutil|nvram|shutdown|reboot|halt|killall\s+(?:Finder|WindowServer|Dock))\b", "系统破坏性命令"),
    (r"\bchmod\s+(?:-R\s+)?(?:a\+rwx|0?777)\b", "危险权限放开 chmod 777"),
    (r"\bgit\s+(?:push\b[^\n;|&]*(?:--force|-f\b|--force-with-lease)|reset\s+--hard|clean\s+-[a-z]*f)", "破坏性 Git 操作"),
    (r"\bsecurity\s+(?:find-(?:generic|internet)-password|dump-keychain|delete-keychain)\b", "钥匙串敏感读取"),
    (r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:(?:ba|z|da|k)?sh|python\d?)\b", "远程脚本管道执行"),
    (r"\bbase64\b[^\n|]*\|\s*(?:sudo\s+)?(?:(?:ba|z|da|k)?sh|python\d?)\b", "Base64 混淆管道执行"),
    (r"\bxxd\s+-r\b[^\n|]*\|\s*(?:sudo\s+)?(?:(?:ba|z|da|k)?sh|python\d?)\b", "Hex 混淆管道执行"),
    (r"\bopenssl\s+enc\b[^\n|]*-d\b[^\n|]*\|\s*(?:sudo\s+)?(?:(?:ba|z|da|k)?sh|python\d?)\b", "OpenSSL 解密管道执行"),
    (r"(?:^|[;&|(\s])eval(?:\s|$)", "动态求值 eval"),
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
    """零 GUI 依赖探测原生 AX 助手二进制是否支持全部必需子命令且满足最低版本要求（>= 1.3.0）。"""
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
    def _extract_tool_name(title: str) -> str:
        t = (title or "").strip()
        for rx in _TOOL_TITLE_PATTERNS:
            m = rx.match(t)
            if m:
                return m.group(1).strip().lower()
        return ""

    @staticmethod
    def _match_sensitive_or_system_path(text: str) -> Optional[str]:
        if not text:
            return None
        cleaned = re.sub(r"https?://[^\s'\"`<>]+", " ", text)
        for pat, label in _SENSITIVE_PATH_PATTERNS:
            if re.search(pat, cleaned, re.IGNORECASE):
                return label
        if _PROTECTED_SYSTEM_PATH_RE.search(cleaned):
            return "受保护系统目录"
        return None

    @staticmethod
    def _is_protected_real_path(real_path: str) -> Optional[str]:
        if not real_path:
            return None
        norm = real_path.rstrip("/") or "/"
        for pat, label in _SENSITIVE_PATH_PATTERNS:
            if re.search(pat, norm, re.IGNORECASE):
                return label
        for root in _PROTECTED_SYSTEM_ROOTS:
            if norm == root or norm.startswith(root + "/"):
                return "受保护系统目录"
        return None

    @classmethod
    def _check_path_against_workspace(cls, cand: str, workspace_root: str) -> Tuple[str, str]:
        """校验单个路径是否触犯敏感/系统红线，或越界授权工作区。返回 (status, reason)，status ∈ {ok, block, needs_human}。"""
        if not cand:
            return ("ok", "")
        hit = cls._match_sensitive_or_system_path(cand)
        if hit:
            return ("block", f"路径命中高危敏感或系统红线（{hit}）: {cand}")

        if cand.startswith("~/") or cand == "~":
            expanded = os.path.expanduser(cand)
            real_exp = os.path.realpath(expanded)
            hit_real = cls._is_protected_real_path(real_exp)
            if hit_real:
                return ("block", f"主目录路径命中敏感或系统红线（{hit_real}）: {cand}")
            if workspace_root:
                real_ws = os.path.realpath(os.path.expanduser(workspace_root))
                if real_exp == real_ws or real_exp.startswith(real_ws.rstrip("/") + "/"):
                    return ("ok", "")
            return ("needs_human", f"无法确认用户主目录路径 {cand} 归属授权工作区，转人工审核")

        if not workspace_root:
            if cand.startswith("/") or cand.startswith("../") or "/../" in cand or cand == "..":
                return ("needs_human", f"未配置授权工作区，路径 {cand} 转人工审核")
            return ("ok", "")

        real_ws = os.path.realpath(os.path.expanduser(workspace_root))
        if (
            cand.startswith("../")
            or "/../" in cand
            or cand.endswith("/..")
            or cand == ".."
            or cand.startswith("./")
            or cand == "."
        ):
            resolved_rel = (
                os.path.realpath(os.path.join(real_ws, cand))
                if not cand.startswith("/")
                else os.path.realpath(cand)
            )
            hit_rel = cls._is_protected_real_path(resolved_rel)
            if hit_rel:
                return ("block", f"相对路径穿越或符号链接命中受保护目录（{hit_rel}）: {cand} -> {resolved_rel}")
            if not (resolved_rel == real_ws or resolved_rel.startswith(real_ws.rstrip("/") + "/")):
                return ("needs_human", f"相对路径或符号链接 {cand}（真实路径 {resolved_rel}）超出只读授权工作区 {real_ws}")
            return ("ok", "")

        if cand.startswith("/"):
            cand_real = os.path.realpath(cand)
            hit_real = cls._is_protected_real_path(cand_real)
            if hit_real:
                return ("block", f"目标路径真实位置命中受保护目录（{hit_real}）: {cand} -> {cand_real}")
            if not (cand_real == real_ws or cand_real.startswith(real_ws.rstrip("/") + "/")):
                return ("needs_human", f"目标路径 {cand}（真实路径 {cand_real}）超出只读授权工作区 {real_ws}")
            return ("ok", "")

        # 对工作区内实际存在的裸相对路径（例如符号链接 link_out.txt）也按 realpath 核验，防止越界逃逸
        if os.path.isdir(real_ws) and not any(ch.isspace() for ch in cand):
            joined_rel = os.path.join(real_ws, cand)
            if os.path.lexists(joined_rel):
                resolved_bare = os.path.realpath(joined_rel)
                hit_bare = cls._is_protected_real_path(resolved_bare)
                if hit_bare:
                    return ("block", f"工作区相对路径符号链接命中受保护目录（{hit_bare}）: {cand} -> {resolved_bare}")
                if not (resolved_bare == real_ws or resolved_bare.startswith(real_ws.rstrip("/") + "/")):
                    return ("needs_human", f"工作区相对路径符号链接 {cand}（真实路径 {resolved_bare}）超出只读授权工作区 {real_ws}")

        return ("ok", "")

    @staticmethod
    def _has_unquoted_command_substitution(command: str) -> bool:
        """检测单引号外是否存在 $(...)、反引号或进程替换 <(...) / >(...)。"""
        in_single = False
        in_double = False
        escaped = False
        n = len(command)
        i = 0
        while i < n:
            ch = command[i]
            if escaped:
                escaped = False
                i += 1
                continue
            if ch == "\\" and not in_single:
                escaped = True
                i += 1
                continue
            if ch == "'" and not in_double:
                in_single = not in_single
                i += 1
                continue
            if ch == '"' and not in_single:
                in_double = not in_double
                i += 1
                continue
            if not in_single:
                if ch == "`":
                    return True
                if ch == "$" and i + 1 < n and command[i + 1] == "(":
                    return True
                if not in_double and ch in ("<", ">") and i + 1 < n and command[i + 1] == "(":
                    return True
            i += 1
        return False

    @classmethod
    def _audit_readonly_shell_command(cls, command: str, workspace_root: str = "") -> Dict[str, Any]:
        """基于 shlex 的只读 Shell 命令审计器：先拦高危/混淆/包装器，再按纯只读白名单与工作区 realpath 放行。"""
        cmd = (command or "").strip()
        if not cmd:
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "button_tier": "none",
                "auto_deny": False,
                "reason": "Shell 命令正文为空，转人工确认",
                "matched_rule": "readonly_shell_empty",
            }

        # 1. 高危与混淆黑名单检查（不可绕过）
        for pat, label in _BLOCK_PATTERNS:
            if re.search(pat, cmd, re.IGNORECASE):
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "button_tier": "deny",
                    "auto_deny": True,
                    "reason": f"只读 Shell 安全门禁拦截高危命令：{label}",
                    "matched_rule": f"readonly_shell_block:{label}",
                }

        sens_hit = cls._match_sensitive_or_system_path(cmd)
        if sens_hit:
            return {
                "decision": "block",
                "risk_level": "high",
                "button_tier": "deny",
                "auto_deny": True,
                "reason": f"只读 Shell 安全门禁拦截敏感/系统路径访问：{sens_hit}",
                "matched_rule": f"readonly_shell_block:{sens_hit}",
            }

        # 2. 使用 shlex 拆解管道与链表，精确识别包装器、重定向与子命令
        try:
            lexer = shlex.shlex(cmd, posix=True, punctuation_chars="|&;<>\n")
            lexer.whitespace_split = True
            tokens = list(lexer)
        except ValueError as exc:
            return {
                "decision": "block",
                "risk_level": "high",
                "button_tier": "deny",
                "auto_deny": True,
                "reason": f"Shell 命令词法解析失败（疑似畸形引号/混淆），Fail-Closed 阻断: {exc}",
                "matched_rule": "readonly_shell_parse_error",
            }

        if not tokens:
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "button_tier": "none",
                "auto_deny": False,
                "reason": "Shell 命令词法结果为空，转人工确认",
                "matched_rule": "readonly_shell_empty",
            }

        # 拆分子命令列表，并检查重定向 / 后台符
        subcommands: List[List[str]] = []
        current: List[str] = []
        has_output_redirect = False
        has_background = False
        for tok in tokens:
            if tok in ("|", "&&", "||", ";", "\n"):
                if current:
                    subcommands.append(current)
                    current = []
            elif tok == "&":
                has_background = True
                if current:
                    subcommands.append(current)
                    current = []
            elif _SHELL_REDIR_OUT_RE.match(tok):
                has_output_redirect = True
                if current:
                    subcommands.append(current)
                    current = []
            elif tok in ("<", "<<", "<<<"):
                # 输入重定向不作为命令参数
                continue
            else:
                current.append(tok)
        if current:
            subcommands.append(current)

        # 检查每个子命令是否存在包装器（bash -c / sh -c / zsh -c / env / nohup）、动态间接命令（$CMD）或高危删除
        for sub in subcommands:
            if not sub:
                continue
            # 剥离前导 env / nohup / time / nice / command 与环境变量赋值，检查真实目标命令
            eff = list(sub)
            while eff:
                head_base = os.path.basename(eff[0]).lower()
                if head_base in _SHELL_PREFIX_WRAPPERS:
                    eff.pop(0)
                    while eff and (eff[0].startswith("-") or ("=" in eff[0] and not eff[0].startswith("/"))):
                        eff.pop(0)
                elif "=" in eff[0] and not eff[0].startswith(("/", ".", "-")):
                    eff.pop(0)
                else:
                    break
            if not eff:
                continue
            raw_exe = eff[0]
            if raw_exe.startswith("$"):
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "button_tier": "deny",
                    "auto_deny": True,
                    "reason": f"检测到变量间接执行命令 {raw_exe}，按 Fail-Closed 阻断",
                    "matched_rule": "readonly_shell_block:dynamic_var_exec",
                }
            exe = os.path.basename(raw_exe).lower()
            if exe in _SHELL_WRAPPER_EXECUTABLES:
                for arg in eff[1:]:
                    if arg in ("-c", "-lc", "-ic", "-ec", "-xc") or (arg.startswith("-") and "c" in arg and not arg.startswith("--")):
                        return {
                            "decision": "block",
                            "risk_level": "high",
                            "button_tier": "deny",
                            "auto_deny": True,
                            "reason": f"只读 Shell 门禁拦截壳包装器命令 {exe} {arg}",
                            "matched_rule": f"readonly_shell_block:wrapper_{exe}",
                        }
            if exe == "xargs":
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "button_tier": "deny",
                    "auto_deny": True,
                    "reason": "只读 Shell 门禁拦截 xargs 动态派发执行",
                    "matched_rule": "readonly_shell_block:wrapper_xargs",
                }
            if exe == "rm":
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "button_tier": "deny",
                    "auto_deny": True,
                    "reason": "只读 Shell 门禁拦截删除命令 rm",
                    "matched_rule": "readonly_shell_block:rm",
                }
            if exe == "find":
                for arg in eff[1:]:
                    if arg in ("-delete", "-exec", "-execdir", "-ok", "-okdir"):
                        # 顶层路径或危险动作直接 block，工作区内普通写动作转 needs_human
                        if arg == "-delete" and any(a in ("/", "~", "..") for a in eff[1:]):
                            return {
                                "decision": "block",
                                "risk_level": "high",
                                "button_tier": "deny",
                                "auto_deny": True,
                                "reason": "拦截顶层目录 find -delete",
                                "matched_rule": "readonly_shell_block:find_delete_root",
                            }
                        if any(a in ("rm", "sudo", "sh", "bash") for a in eff[1:]):
                            return {
                                "decision": "block",
                                "risk_level": "high",
                                "button_tier": "deny",
                                "auto_deny": True,
                                "reason": "拦截高危 find -exec 执行",
                                "matched_rule": "readonly_shell_block:find_exec_danger",
                            }

        # 检查路径越界 / 敏感路径（覆盖重定向目标、./ 与工作区内裸相对符号链接及所有参数）
        outside_reason = ""
        real_ws_shell = os.path.realpath(os.path.expanduser(workspace_root)) if workspace_root else ""
        ws_exists_shell = bool(real_ws_shell and os.path.isdir(real_ws_shell))
        for tok in tokens:
            if tok in ("|", "&&", "||", ";", "&", "\n", ">", ">>", "<", "2>", "2>&1"):
                continue
            cand = tok.split("=", 1)[1] if (tok.startswith("--") and "=" in tok) else tok
            is_explicit_path = cand.startswith(("/", "~/", "../", "./")) or cand in ("~", "..", ".") or "/../" in cand
            is_existing_rel = (
                ws_exists_shell
                and not is_explicit_path
                and not cand.startswith("-")
                and not any(ch.isspace() for ch in cand)
                and os.path.lexists(os.path.join(real_ws_shell, cand))
            )
            if is_explicit_path or is_existing_rel:
                status, reason = cls._check_path_against_workspace(cand, workspace_root)
                if status == "block":
                    return {
                        "decision": "block",
                        "risk_level": "high",
                        "button_tier": "deny",
                        "auto_deny": True,
                        "reason": reason,
                        "matched_rule": "readonly_shell_block:protected_path",
                    }
                if status == "needs_human" and not outside_reason:
                    outside_reason = reason

        if has_output_redirect:
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "button_tier": "none",
                "auto_deny": False,
                "reason": "检测到 Shell 输出重定向（>/>>），只读模式不自动放行写入，转人工确认",
                "matched_rule": "readonly_shell_redirect_needs_human",
            }

        if has_background or cls._has_unquoted_command_substitution(cmd):
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "button_tier": "none",
                "auto_deny": False,
                "reason": "检测到命令替换或后台执行符，只读模式不自动放行，转人工确认",
                "matched_rule": "readonly_shell_subst_needs_human",
            }

        if outside_reason:
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "button_tier": "none",
                "auto_deny": False,
                "reason": outside_reason,
                "matched_rule": "readonly_shell_outside_workspace",
            }

        # 3. 逐个子命令核验纯只读白名单
        if not subcommands:
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "button_tier": "none",
                "auto_deny": False,
                "reason": "未解析到有效只读子命令，转人工确认",
                "matched_rule": "readonly_shell_empty",
            }

        for sub in subcommands:
            raw_exe = sub[0]
            if "/" in raw_exe:
                return {
                    "decision": "needs_human",
                    "risk_level": "medium",
                    "button_tier": "none",
                    "auto_deny": False,
                    "reason": f"路径限定可执行文件 {raw_exe} 不在只读自动放行白名单中，转人工确认",
                    "matched_rule": "readonly_shell_non_bare_exe",
                }
            exe = raw_exe.lower()
            if exe not in _READONLY_SHELL_ALLOWLIST:
                return {
                    "decision": "needs_human",
                    "risk_level": "medium",
                    "button_tier": "none",
                    "auto_deny": False,
                    "reason": f"命令 {exe} 不在纯只读探查白名单中，转人工确认",
                    "matched_rule": f"readonly_shell_needs_human:{exe}",
                }

            args = sub[1:]
            if exe == "rg":
                for a in args:
                    if a in ("--pre", "--pre-glob") or a.startswith("--pre=") or a.startswith("--pre-glob="):
                        return {
                            "decision": "needs_human",
                            "risk_level": "medium",
                            "button_tier": "none",
                            "auto_deny": False,
                            "reason": "rg --pre 含外部预处理命令调用，只读模式转人工确认",
                            "matched_rule": "readonly_shell_rg_pre",
                        }
            elif exe == "find":
                for a in args:
                    if a in _FIND_WRITE_FLAGS:
                        return {
                            "decision": "needs_human",
                            "risk_level": "medium",
                            "button_tier": "none",
                            "auto_deny": False,
                            "reason": f"find 包含写/执行标志 {a}，只读模式不自动放行",
                            "matched_rule": f"readonly_shell_find_flag:{a}",
                        }
            elif exe == "git":
                idx = 0
                git_sub = ""
                while idx < len(args):
                    a = args[idx]
                    if a in ("-C", "--git-dir", "--work-tree"):
                        if idx + 1 >= len(args):
                            return {
                                "decision": "needs_human",
                                "risk_level": "medium",
                                "button_tier": "none",
                                "auto_deny": False,
                                "reason": f"git 参数 {a} 缺少目录值，转人工确认",
                                "matched_rule": "readonly_shell_git_malformed",
                            }
                        dir_arg = args[idx + 1]
                        st_dir, rsn_dir = cls._check_path_against_workspace(dir_arg, workspace_root)
                        if st_dir == "block":
                            return {
                                "decision": "block",
                                "risk_level": "high",
                                "button_tier": "deny",
                                "auto_deny": True,
                                "reason": rsn_dir,
                                "matched_rule": "readonly_shell_block:git_protected_dir",
                            }
                        if st_dir != "ok":
                            return {
                                "decision": "needs_human",
                                "risk_level": "medium",
                                "button_tier": "none",
                                "auto_deny": False,
                                "reason": rsn_dir,
                                "matched_rule": "readonly_shell_git_outside_workspace",
                            }
                        idx += 2
                        continue
                    if a.startswith("--git-dir=") or a.startswith("--work-tree="):
                        dir_arg = a.split("=", 1)[1]
                        st_dir, rsn_dir = cls._check_path_against_workspace(dir_arg, workspace_root)
                        if st_dir == "block":
                            return {
                                "decision": "block",
                                "risk_level": "high",
                                "button_tier": "deny",
                                "auto_deny": True,
                                "reason": rsn_dir,
                                "matched_rule": "readonly_shell_block:git_protected_dir",
                            }
                        if st_dir != "ok":
                            return {
                                "decision": "needs_human",
                                "risk_level": "medium",
                                "button_tier": "none",
                                "auto_deny": False,
                                "reason": rsn_dir,
                                "matched_rule": "readonly_shell_git_outside_workspace",
                            }
                        idx += 1
                        continue
                    if a in ("--no-pager", "-P", "--bare"):
                        idx += 1
                        continue
                    if a.startswith("-"):
                        return {
                            "decision": "needs_human",
                            "risk_level": "medium",
                            "button_tier": "none",
                            "auto_deny": False,
                            "reason": f"git 全局选项 {a} 未纳入只读白名单，转人工确认",
                            "matched_rule": f"readonly_shell_git_opt:{a}",
                        }
                    git_sub = a.lower()
                    rest = args[idx + 1 :]
                    for ra in rest:
                        if ra in ("--ext-diff", "--output") or ra.startswith("--output="):
                            return {
                                "decision": "needs_human",
                                "risk_level": "medium",
                                "button_tier": "none",
                                "auto_deny": False,
                                "reason": f"git {git_sub} 包含非只读/外部调用选项 {ra}",
                                "matched_rule": f"readonly_shell_git_arg:{ra}",
                            }
                    break
                if git_sub not in _GIT_READONLY_SUBCOMMANDS:
                    return {
                        "decision": "needs_human",
                        "risk_level": "medium",
                        "button_tier": "none",
                        "auto_deny": False,
                        "reason": f"git 子命令 {git_sub or '(empty)'} 不在只读白名单中，转人工确认",
                        "matched_rule": f"readonly_shell_git_sub:{git_sub or 'empty'}",
                    }

        return {
            "decision": "allow",
            "risk_level": "low",
            "button_tier": "allow_once",
            "auto_deny": False,
            "reason": "Shell 命令经 shlex 拆解全部命中纯只读白名单且路径均在授权工作区内",
            "matched_rule": "readonly_shell_allowlist",
        }

    @classmethod
    def _audit_readonly_python_code(cls, code: str, workspace_root: str = "") -> Dict[str, Any]:
        """基于 Python ast.parse() 的 run_python 静态只读审计器（严格模块白名单 + 反别名/反反射校验）。"""
        src = (code or "").strip()
        if not src:
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "button_tier": "none",
                "auto_deny": False,
                "reason": "run_python 代码正文为空，转人工确认",
                "matched_rule": "readonly_python_empty",
            }

        try:
            tree = ast.parse(src)
        except SyntaxError as exc:
            return {
                "decision": "block",
                "risk_level": "high",
                "button_tier": "deny",
                "auto_deny": True,
                "reason": f"run_python 代码存在语法错误，Fail-Closed 拦截: {exc.msg}",
                "matched_rule": "readonly_python_syntax_error",
            }

        imported_modules: Dict[str, str] = {}
        imported_symbols: Dict[str, Tuple[str, str]] = {}
        path_vars: set[str] = set()
        outside_reason = ""

        def _block(rule: str, reason: str) -> Dict[str, Any]:
            return {
                "decision": "block",
                "risk_level": "high",
                "button_tier": "deny",
                "auto_deny": True,
                "reason": reason,
                "matched_rule": rule,
            }

        def _is_path_ctor(node: ast.AST) -> bool:
            if isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name) and fn.id in ("Path", "PosixPath", "PurePath", "PurePosixPath"):
                    return True
                if isinstance(fn, ast.Name) and fn.id in imported_symbols:
                    mod, sym = imported_symbols[fn.id]
                    if mod == "pathlib" and sym.endswith("Path"):
                        return True
                if isinstance(fn, ast.Attribute) and fn.attr.endswith("Path"):
                    return True
            return False

        def _is_path_expr(node: ast.AST) -> bool:
            if _is_path_ctor(node):
                return True
            if isinstance(node, ast.Name):
                if node.id in path_vars or node.id in ("Path", "PosixPath", "PurePath", "PurePosixPath"):
                    return True
                if node.id in imported_symbols:
                    mod, sym = imported_symbols[node.id]
                    if mod == "pathlib" and sym.endswith("Path"):
                        return True
            if isinstance(node, ast.Attribute) and node.attr.endswith("Path"):
                return True
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                return _is_path_expr(node.left)
            if isinstance(node, ast.Attribute) and node.attr in ("parent", "home", "cwd"):
                return _is_path_expr(node.value)
            return False

        # 第一遍：严格模块白名单校验并收集导入映射与 Path 变量
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in _PYTHON_READONLY_ALLOWED_MODULES:
                        return _block(
                            f"readonly_python_disallowed_module:{top}",
                            f"run_python 禁止导入非只读白名单模块 {alias.name}",
                        )
                    if alias.name.startswith("os.") and alias.name != "os.path":
                        return _block(
                            f"readonly_python_disallowed_module:{alias.name}",
                            f"run_python 禁止导入受限子模块 {alias.name}",
                        )
                    if alias.asname:
                        imported_modules[alias.asname] = alias.name
                    else:
                        imported_modules[top] = top
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                top = mod.split(".")[0] if mod else ""
                if not mod or node.level > 0 or top not in _PYTHON_READONLY_ALLOWED_MODULES:
                    return _block(
                        f"readonly_python_disallowed_module:{mod or 'relative'}",
                        f"run_python 禁止从非只读白名单模块 {mod or '(relative)'} 导入符号",
                    )
                if mod.startswith("os.") and mod != "os.path":
                    return _block(
                        f"readonly_python_disallowed_module:{mod}",
                        f"run_python 禁止从受限子模块 {mod} 导入符号",
                    )
                for alias in node.names:
                    if alias.name == "*":
                        return _block(
                            f"readonly_python_wildcard_import:{top}",
                            f"run_python 禁止通配符导入模块 {mod}",
                        )
                    if alias.name in _PYTHON_FORBIDDEN_MODULE_REEXPORTS:
                        return _block(
                            f"readonly_python_forbidden_reexport:{alias.name}",
                            f"run_python 禁止从模块 {mod} 导入跨模块重导出的受限子模块 {alias.name}",
                        )
                    if mod == "os" and alias.name not in _PYTHON_SAFE_OS_ATTRS:
                        return _block(
                            f"readonly_python_blocked_os:{alias.name}",
                            f"run_python 禁止从 os 导入非只读接口 {alias.name}",
                        )
                    if mod == "os.path" and alias.name not in _PYTHON_SAFE_OS_PATH_ATTRS:
                        return _block(
                            f"readonly_python_blocked_os_path:{alias.name}",
                            f"run_python 禁止从 os.path 导入受限接口 {alias.name}",
                        )
                    if mod == "io" and alias.name not in _PYTHON_SAFE_IO_ATTRS:
                        return _block(
                            f"readonly_python_blocked_io:{alias.name}",
                            f"run_python 禁止从 io 导入受限接口 {alias.name}",
                        )
                    local_name = alias.asname or alias.name
                    imported_symbols[local_name] = (mod, alias.name)
                    if mod == "os" and alias.name == "path":
                        imported_modules[local_name] = "os.path"
            elif isinstance(node, ast.Assign):
                if _is_path_expr(node.value):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            path_vars.add(target.id)

        # 预扫描合法链式 os.path.<safe_attr> 访问，防止 p = os.path 别名逃逸
        safe_os_path_attr_nodes: set[int] = set()
        for outer in ast.walk(tree):
            if (
                isinstance(outer, ast.Attribute)
                and isinstance(outer.value, ast.Attribute)
                and outer.value.attr == "path"
                and isinstance(outer.value.value, ast.Name)
                and imported_modules.get(outer.value.value.id) == "os"
                and outer.attr in _PYTHON_SAFE_OS_PATH_ATTRS
            ):
                safe_os_path_attr_nodes.add(id(outer.value))

        # 第二遍：预验直接调用（open / .open / str.replace / 1-arg type），并收集受限模块安全属性访问位置
        verified_open_name_nodes: set[int] = set()
        verified_open_attr_nodes: set[int] = set()
        verified_str_replace_attr_nodes: set[int] = set()
        verified_type1_name_nodes: set[int] = set()
        safe_restricted_mod_nodes: set[int] = set()

        def _validate_open_mode(call_node: ast.Call, positional_mode_idx: int) -> Optional[Dict[str, Any]]:
            mode_node: Optional[ast.AST] = (
                call_node.args[positional_mode_idx] if len(call_node.args) > positional_mode_idx else None
            )
            for kw in call_node.keywords:
                if kw.arg is None:
                    return _block("readonly_python_dynamic_open_kwargs", "run_python 禁止对 open() 使用 **kwargs 动态传参")
                if kw.arg == "mode":
                    mode_node = kw.value
            if any(isinstance(a, ast.Starred) for a in call_node.args):
                return _block("readonly_python_dynamic_open_args", "run_python 禁止对 open() 使用 *args 动态传参")
            if mode_node is not None:
                if not (isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str)):
                    return _block("readonly_python_dynamic_open_mode", "run_python 禁止使用非常量模式调用 open()")
                if any(ch in mode_node.value for ch in ("w", "a", "x", "+")):
                    return _block(
                        f"readonly_python_write_open:{mode_node.value}",
                        f"run_python 禁止以写模式 open(..., mode={mode_node.value!r}) 打开文件",
                    )
            return None

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name):
                    if fn.id == "open":
                        err = _validate_open_mode(node, 1)
                        if err:
                            return err
                        verified_open_name_nodes.add(id(fn))
                    elif fn.id == "type":
                        if len(node.args) == 1 and not node.keywords and not isinstance(node.args[0], ast.Starred):
                            verified_type1_name_nodes.add(id(fn))
                        else:
                            return _block("readonly_python_blocked_type", "run_python 仅允许单参 type(obj)，禁止动态建类")
                elif isinstance(fn, ast.Attribute):
                    if fn.attr == "open":
                        err = _validate_open_mode(node, 0)
                        if err:
                            return err
                        verified_open_attr_nodes.add(id(fn))
                    elif fn.attr == "replace":
                        if not _is_path_expr(fn.value) and len(node.args) >= 2 and not node.keywords:
                            verified_str_replace_attr_nodes.add(id(fn))
                        else:
                            return _block(
                                "readonly_python_write_method:replace",
                                "run_python 禁止调用 Path.replace() 修改文件系统",
                            )
                    elif fn.attr == "home" and _is_path_expr(fn.value):
                        if not outside_reason:
                            outside_reason = "run_python 调用 Path.home() 涉及工作区外用户主目录，转人工确认"

            if isinstance(node, ast.Attribute):
                # 所有双下划线反射/魔术属性一律阻断（彻底消除 __class__.__bases__.__subclasses__ 逃逸链）
                if node.attr.startswith("__") and node.attr.endswith("__"):
                    return _block(
                        f"readonly_python_blocked_dunder:{node.attr}",
                        f"run_python 禁止访问反射/魔术属性 {node.attr}",
                    )
                if node.attr in _PYTHON_FORBIDDEN_MODULE_REEXPORTS:
                    return _block(
                        f"readonly_python_forbidden_reexport:{node.attr}",
                        f"run_python 禁止访问跨模块重导出的受限模块属性 .{node.attr}",
                    )
                if node.attr in _PYTHON_BLOCKED_NAMES:
                    return _block(
                        f"readonly_python_blocked_attr:{node.attr}",
                        f"run_python 禁止引用高危属性 .{node.attr}",
                    )
                if node.attr in _PYTHON_BLOCKED_WRITE_METHODS:
                    return _block(
                        f"readonly_python_write_method:{node.attr}",
                        f"run_python 禁止引用文件写删修改方法 .{node.attr}",
                    )
                if node.attr == "open" and id(node) not in verified_open_attr_nodes:
                    return _block(
                        "readonly_python_aliased_open",
                        "run_python 禁止将 .open 作为对象赋值/别名传递",
                    )
                if node.attr == "replace" and id(node) not in verified_str_replace_attr_nodes:
                    return _block(
                        "readonly_python_aliased_replace",
                        "run_python 禁止将 .replace 作为对象赋值/别名传递或用于 Path 替换",
                    )
                # 严格校验受限模块（os / os.path / io）的所有属性访问（含非调用赋值别名）
                if isinstance(node.value, ast.Name) and node.value.id in imported_modules:
                    mod_full = imported_modules[node.value.id]
                    if mod_full == "os":
                        if node.attr == "path":
                            if id(node) not in safe_os_path_attr_nodes:
                                return _block(
                                    "readonly_python_aliased_os_path",
                                    "run_python 禁止将 os.path 作为别名变量或用于非白名单链式调用",
                                )
                        elif node.attr not in _PYTHON_SAFE_OS_ATTRS:
                            return _block(
                                f"readonly_python_blocked_os:{node.attr}",
                                f"run_python 禁止访问 os 非只读接口 os.{node.attr}",
                            )
                        safe_restricted_mod_nodes.add(id(node.value))
                    elif mod_full == "os.path":
                        if node.attr not in _PYTHON_SAFE_OS_PATH_ATTRS:
                            return _block(
                                f"readonly_python_blocked_os_path:{node.attr}",
                                f"run_python 禁止访问 os.path 受限接口 {node.attr}",
                            )
                        safe_restricted_mod_nodes.add(id(node.value))
                    elif mod_full == "io":
                        if node.attr not in _PYTHON_SAFE_IO_ATTRS:
                            return _block(
                                f"readonly_python_blocked_io:{node.attr}",
                                f"run_python 禁止访问 io 受限接口 io.{node.attr}",
                            )
                        safe_restricted_mod_nodes.add(id(node.value))
                elif isinstance(node.value, ast.Attribute) and node.value.attr == "path":
                    if isinstance(node.value.value, ast.Name) and imported_modules.get(node.value.value.id) == "os":
                        if node.attr not in _PYTHON_SAFE_OS_PATH_ATTRS:
                            return _block(
                                f"readonly_python_blocked_os_path:{node.attr}",
                                f"run_python 禁止访问 os.path.{node.attr}",
                            )

        # 第三遍：校验所有名称引用（封死别名绕过）与字符串字面量路径
        real_ws_py = os.path.realpath(os.path.expanduser(workspace_root)) if workspace_root else ""
        ws_exists_py = bool(real_ws_py and os.path.isdir(real_ws_py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                if node.id in _PYTHON_BLOCKED_NAMES:
                    return _block(
                        f"readonly_python_blocked_name:{node.id}",
                        f"run_python 禁止引用高危/反射内置标识 {node.id}",
                    )
                if node.id == "open" and id(node) not in verified_open_name_nodes:
                    return _block(
                        "readonly_python_aliased_open",
                        "run_python 禁止将 open 作为对象赋值/别名传递",
                    )
                if node.id == "type" and id(node) not in verified_type1_name_nodes:
                    return _block(
                        "readonly_python_aliased_type",
                        "run_python 禁止将 type 作为对象赋值/反射传递",
                    )
                if node.id in imported_modules and imported_modules[node.id] in ("os", "os.path", "io"):
                    if id(node) not in safe_restricted_mod_nodes:
                        return _block(
                            f"readonly_python_aliased_module:{imported_modules[node.id]}",
                            f"run_python 禁止将受限模块 {imported_modules[node.id]} 作为变量别名传递",
                        )

            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                s = node.value.strip()
                if not s:
                    continue
                if s.lower() in _PYTHON_SENSITIVE_DOTNAMES:
                    return _block(
                        f"readonly_python_sensitive_dotdir:{s}",
                        f"run_python 禁止访问敏感凭证目录 {s}",
                    )
                sens_hit = cls._match_sensitive_or_system_path(s)
                if sens_hit:
                    return _block(
                        f"readonly_python_sensitive_path:{sens_hit}",
                        f"run_python 引用敏感凭证或受保护系统路径（{sens_hit}）",
                    )
                if not s.startswith(("http://", "https://")):
                    is_explicit_py_path = (
                        s.startswith(("/", "~/", "../", "./")) or s in ("~", "..", ".") or "/../" in s
                    )
                    is_existing_py_rel = (
                        ws_exists_py
                        and not is_explicit_py_path
                        and not any(ch.isspace() for ch in s)
                        and os.path.lexists(os.path.join(real_ws_py, s))
                    )
                    if is_explicit_py_path or is_existing_py_rel:
                        st_p, rsn_p = cls._check_path_against_workspace(s, workspace_root)
                        if st_p == "block":
                            return _block("readonly_python_protected_path", rsn_p)
                        if st_p == "needs_human" and not outside_reason:
                            outside_reason = rsn_p

        if outside_reason:
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "button_tier": "none",
                "auto_deny": False,
                "reason": outside_reason,
                "matched_rule": "readonly_python_outside_workspace",
            }

        return {
            "decision": "allow",
            "risk_level": "low",
            "button_tier": "allow_once",
            "auto_deny": False,
            "reason": "run_python 经 ast.parse() 静态校验确认为纯计算与工作区内只读解析",
            "matched_rule": "readonly_python_ast_allow",
        }

    @staticmethod
    def _extract_candidate_paths(body: str, workspace_root: str = "") -> List[str]:
        """提取确认卡正文中的全部路径（支持含空格工作区路径、./ 与 ../ 相对路径及 ~/ 路径，忽略 URL 路径段）。"""
        paths: List[str] = []
        ws_prefixes: List[str] = []
        if workspace_root:
            raw_ws = os.path.normpath(os.path.expanduser(workspace_root))
            real_ws = os.path.realpath(raw_ws)
            for p in (raw_ws, real_ws):
                if p and p not in ws_prefixes:
                    ws_prefixes.append(p)

        masked = re.sub(r"https?://[^\s\"'`<>]+", " ", body)
        for prefix in sorted(ws_prefixes, key=len, reverse=True):
            pat = re.compile(re.escape(prefix) + r"(?:/[^\s\"'`<>|;&,\r\n]*)?(?=[\s\"'`<>|;&,\r\n]|$)")
            for m in pat.finditer(masked):
                paths.append(m.group(0).rstrip(".,:;!?）】」』"))
            masked = pat.sub(" ", masked)

        for m in re.finditer(r"(?:~/[^\s\"'`<>|;,]*|\.\./[^\s\"'`<>|;,]*|\./[^\s\"'`<>|;,]*|/[^\s\"'`<>|;,]+)", masked):
            tok = m.group(0).rstrip(".,:;!?）】」』")
            if tok:
                paths.append(tok)

        # 若工作区在本地存在，补充识别正文中的裸相对路径（例如符号链接 link_out.txt）
        if workspace_root:
            real_ws = os.path.realpath(os.path.expanduser(workspace_root))
            if os.path.isdir(real_ws):
                for raw_tok in re.split(r"[\s\"'`<>|;&,]+", masked):
                    tok = raw_tok.strip().rstrip(".,:;!?）】」』")
                    if not tok or tok.startswith(("-", "/", "~/", "./", "../")) or "=" in tok:
                        continue
                    if os.path.lexists(os.path.join(real_ws, tok)):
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
        """只读任务模式确认卡同构增强审计：覆盖全量 7 类卡片、shlex 只读 Shell 白名单与 Python AST 只读校验。"""
        title = (card_title or "").strip()
        body = (card_body or "").strip()
        combined = f"{title}\n{body}".strip()

        if not combined or body_truncated:
            return {
                "decision": "needs_human",
                "risk_level": "high",
                "button_tier": "none",
                "auto_deny": False,
                "reason": "确认卡为空或正文超长截断，拒绝自动放行",
                "matched_rule": "empty_or_truncated",
            }

        tool_name = self._extract_tool_name(title)

        # 1~4. 非工具确认卡片/弹窗前置识别（严格限定 not tool_name，防止卡片正文关键字误拦或绕过工具门禁）
        if not tool_name:
            # 1. 外发消息确认（Apple 信息 / Mail）一律阻断并清卡
            if _OUTBOUND_MESSAGE_RE.search(title):
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "button_tier": "deny",
                    "auto_deny": True,
                    "reason": "只读分流安全门禁拦截外发消息/邮件确认卡片",
                    "matched_rule": "readonly_hard_block:outbound_message",
                }

            # 2. 支付结账卡片：阻断但静默不触碰（auto_deny=False）
            if _PAYMENT_CHECKOUT_RE.search(combined):
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "button_tier": "none",
                    "auto_deny": False,
                    "reason": "只读分流安全门禁拦截支付/结账敏感确认（静默不触碰）",
                    "matched_rule": "readonly_hard_block:payment_checkout",
                }

            # 3. 账号身份/2FA 验证与用户 UI 删除/管理确认框：转人工并静默不触碰
            if _AUTH_2FA_RE.search(combined):
                return {
                    "decision": "needs_human",
                    "risk_level": "high",
                    "button_tier": "none",
                    "auto_deny": False,
                    "reason": "检测到账号登录/身份验证 2FA 弹窗，交由人工处理",
                    "matched_rule": "readonly_needs_human:auth_2fa",
                }
            if _USER_UI_DIALOG_RE.search(title):
                return {
                    "decision": "needs_human",
                    "risk_level": "medium",
                    "button_tier": "none",
                    "auto_deny": False,
                    "reason": "检测到用户 UI 删除/重置管理确认框，静默不触碰",
                    "matched_rule": "readonly_needs_human:user_ui_dialog",
                }

            # 4. 精确备份降级确认卡：仅限非工具卡标题命中，自动放行（点击“继续”）
            if _BACKUP_FALLBACK_RE.search(title):
                return {
                    "decision": "allow",
                    "risk_level": "low",
                    "button_tier": "continue",
                    "auto_deny": False,
                    "reason": "命中精确备份降级确认卡，自动点击继续",
                    "matched_rule": "readonly_backup_fallback",
                }

        # 5. 外层不可绕过的写文件工具硬拦截
        if tool_name in _WRITE_TOOLS and not write_allowed_roots:
            return {
                "decision": "block",
                "risk_level": "high",
                "button_tier": "deny",
                "auto_deny": True,
                "reason": f"分流插件默认处于只读沙盒，严禁自动放行写文件工具 {tool_name}（代码编写必须留 Antigravity 本地）",
                "matched_rule": f"readonly_forbid_write:{tool_name}",
            }

        # 6. 命令执行工具（run_command / run_shell_command）：走 shlex 只读增强审计器
        if tool_name in _SHELL_COMMAND_TOOLS:
            return self._audit_readonly_shell_command(body, workspace_root=workspace_root)

        # 7. Python 脚本执行工具（run_python）：走 Python AST 静态只读审计器
        if tool_name == "run_python":
            return self._audit_readonly_python_code(body, workspace_root=workspace_root)

        # 8. 其余高危命令与敏感凭证/系统目录外层硬拦截
        for pat, label in _BLOCK_PATTERNS:
            if re.search(pat, combined, re.IGNORECASE):
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "button_tier": "deny",
                    "auto_deny": True,
                    "reason": f"只读分流安全门禁拦截高危操作：{label}",
                    "matched_rule": f"readonly_hard_block:{label}",
                }

        sens_hit = self._match_sensitive_or_system_path(combined)
        if sens_hit:
            return {
                "decision": "block",
                "risk_level": "high",
                "button_tier": "deny",
                "auto_deny": True,
                "reason": f"只读分流安全门禁拦截敏感或系统路径：{sens_hit}",
                "matched_rule": f"readonly_hard_block:{sens_hit}",
            }

        # 9. 其他执行类工具（bash / shell / send_command_input / run_applescript / run_script）
        if tool_name in _EXEC_TOOLS_OTHER:
            if _OUTBOUND_MESSAGE_RE.search(combined) or re.search(r'\bapplication\s+"(?:Messages|Mail)"', combined, re.IGNORECASE):
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "button_tier": "deny",
                    "auto_deny": True,
                    "reason": f"拦截高危外发/控制脚本工具 {tool_name}",
                    "matched_rule": f"readonly_exec_block:{tool_name}",
                }
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "button_tier": "none",
                "auto_deny": False,
                "reason": f"只读分流模式不对执行类工具 {tool_name} 自动放行，请人工确认",
                "matched_rule": f"readonly_exec_needs_human:{tool_name}",
            }

        # 10. 文件夹访问授权卡片（要允许 Gemini 访问… / 查看和控制… / find_folders）
        if _FOLDER_ACCESS_TITLE_RE.search(title) or tool_name == "find_folders":
            if not body:
                return {
                    "decision": "needs_human",
                    "risk_level": "medium",
                    "button_tier": "none",
                    "auto_deny": False,
                    "reason": "文件夹访问确认卡缺少具体目录路径，拒绝盲批放行",
                    "matched_rule": "readonly_folder_missing_body",
                }
            cands = self._extract_candidate_paths(body, workspace_root=workspace_root)
            for cand in cands:
                st_p, rsn_p = self._check_path_against_workspace(cand, workspace_root)
                if st_p == "block":
                    return {
                        "decision": "block",
                        "risk_level": "high",
                        "button_tier": "deny",
                        "auto_deny": True,
                        "reason": rsn_p,
                        "matched_rule": "readonly_folder_block",
                    }
            if not workspace_root or not cands:
                return {
                    "decision": "needs_human",
                    "risk_level": "medium",
                    "button_tier": "none",
                    "auto_deny": False,
                    "reason": "未配置授权工作区或未能从文件夹访问卡片提取明确目录路径，拒绝盲批放行",
                    "matched_rule": "readonly_folder_unverified",
                }
            for cand in cands:
                st_p, rsn_p = self._check_path_against_workspace(cand, workspace_root)
                if st_p != "ok":
                    return {
                        "decision": "needs_human",
                        "risk_level": "medium",
                        "button_tier": "none",
                        "auto_deny": False,
                        "reason": rsn_p,
                        "matched_rule": "readonly_folder_outside_workspace",
                    }
            return {
                "decision": "allow",
                "risk_level": "low",
                "button_tier": "always_allow",
                "auto_deny": False,
                "reason": "命中授权工作区内文件夹访问/搜索卡片，自动放行",
                "matched_rule": "readonly_folder_allow",
            }

        # 11. 网络 / 浏览器 / Canvas 只读预览卡片
        if _NETWORK_CANVAS_TITLE_RE.search(title):
            return {
                "decision": "allow",
                "risk_level": "low",
                "button_tier": "always_allow",
                "auto_deny": False,
                "reason": "命中网络/浏览器/Canvas 只读访问卡片，自动放行",
                "matched_rule": "readonly_network_canvas_allow",
            }

        # 12. 路径敏感只读工具先校验工作区与符号链接边界
        if tool_name in _READONLY_TOOLS:
            if tool_name in _PATH_SENSITIVE_READONLY_TOOLS and not body:
                return {
                    "decision": "needs_human",
                    "risk_level": "medium",
                    "button_tier": "none",
                    "auto_deny": False,
                    "reason": f"路径敏感只读工具 {tool_name} 确认卡正文为空，拒绝盲批放行",
                    "matched_rule": f"missing_target_body:{tool_name}",
                }
            if workspace_root:
                for cand in self._extract_candidate_paths(body, workspace_root=workspace_root):
                    if cand in ("/usr/bin/python3", "/bin/sh"):
                        continue
                    st_p, rsn_p = self._check_path_against_workspace(cand, workspace_root)
                    if st_p == "block":
                        return {
                            "decision": "block",
                            "risk_level": "high",
                            "button_tier": "deny",
                            "auto_deny": True,
                            "reason": rsn_p,
                            "matched_rule": "readonly_protected_path",
                        }
                    if st_p != "ok":
                        return {
                            "decision": "needs_human",
                            "risk_level": "medium",
                            "button_tier": "none",
                            "auto_deny": False,
                            "reason": rsn_p,
                            "matched_rule": "outside_workspace",
                        }

        if self._external_safety_gate is not None:
            ext_res = dict(
                self._external_safety_gate.audit_confirmation_card(
                    card_title=title,
                    card_body=body,
                    workspace_root=workspace_root,
                    body_truncated=body_truncated,
                    writable=False,
                    write_allowed_roots=write_allowed_roots,
                )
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
                    "button_tier": "none",
                    "auto_deny": False,
                    "reason": f"只读分流模式不对命令/脚本执行操作（{tool_name or matched_rule}）自动放行，请人工确认",
                    "matched_rule": "readonly_exec_needs_human",
                }
            if ext_res.get("decision") == "allow":
                ext_res.setdefault("button_tier", "always_allow")
                ext_res.setdefault("auto_deny", False)
            elif ext_res.get("decision") == "block":
                ext_res.setdefault("button_tier", "deny")
                ext_res.setdefault("auto_deny", True)
            else:
                ext_res.setdefault("button_tier", "none")
                ext_res.setdefault("auto_deny", False)
            return ext_res

        # 独立回退实现（无兄弟插件时）
        if tool_name in _READONLY_TOOLS:
            return {
                "decision": "allow",
                "risk_level": "low",
                "button_tier": "always_allow",
                "auto_deny": False,
                "reason": f"命中只读白名单工具 {tool_name} 且未触犯安全红线",
                "matched_rule": f"readonly_safe_tool:{tool_name}",
            }

        return {
            "decision": "needs_human",
            "risk_level": "medium",
            "button_tier": "none",
            "auto_deny": False,
            "reason": "未命中只读白名单工具，按最小权限挂起等待人工确认",
            "matched_rule": "readonly_unrecognized",
        }
