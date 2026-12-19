#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_TARGET="${HOME}/.gemini/config/plugins/gemini-app-offload"
TARGET="${DEFAULT_TARGET}"
DRY_RUN=0
SKIP_BUILD=0

usage() {
  cat <<'EOF'
用法: bash install.sh [--target <目录>] [--dry-run] [--skip-build]
说明: 安全部署 gemini-app-offload 至 Antigravity 插件目录，并在目标目录现场编译原生无焦点 Swift 控制器。
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)
      [[ $# -ge 2 ]] || { echo "[ERROR] --target 缺少路径参数" >&2; exit 2; }
      TARGET="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --skip-build)
      SKIP_BUILD=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[ERROR] 未知参数: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

normalize_path() {
  local raw="$1"
  raw="${raw/#\~/$HOME}"
  python3 -c 'import os, sys; print(os.path.realpath(os.path.abspath(sys.argv[1])))' "$raw"
}

is_dangerous_path() {
  local p="$1"
  local h
  h="$(normalize_path "$HOME")"
  case "$p" in
    ""|"/"|"$h"|"$h/.gemini"|"$h/.gemini/config"|"$h/.gemini/config/plugins"|"/tmp"|"/var"|"/etc"|"/usr"|"/bin"|"/sbin"|"/System"|"/Library"|"/Applications")
      return 0
      ;;
  esac
  # 拒绝深度过浅的根级目录（如 /Users 或 /Users/YOUR_USERNAME）
  local depth
  depth="$(python3 -c 'import pathlib, sys; print(len(pathlib.Path(sys.argv[1]).parts))' "$p")"
  if [[ "$depth" -le 3 ]]; then
    return 0
  fi
  return 1
}

NORM_REPO="$(normalize_path "$REPO_ROOT")"
NORM_TARGET="$(normalize_path "$TARGET")"
if is_dangerous_path "$NORM_TARGET"; then
  echo "[ERROR] 拒绝危险目标路径: ${NORM_TARGET}" >&2
  exit 2
fi

if [[ "$NORM_TARGET" == "$NORM_REPO" ]]; then
  echo "[ERROR] 目标目录不可与源仓库相同: ${NORM_TARGET}" >&2
  exit 2
fi

# 若目标目录已存在且非空，强制核验其归属为 gemini-app-offload，彻底杜绝 rsync --delete 误清空非空无关目录
if [[ -d "$NORM_TARGET" ]] && [[ -n "$(ls -A "$NORM_TARGET" 2>/dev/null)" ]]; then
  if [[ ! -f "${NORM_TARGET}/plugin.json" ]]; then
    echo "[ERROR] 目标目录已存在且非空，但缺少 plugin.json，拒绝覆盖清空: ${NORM_TARGET}" >&2
    exit 2
  fi
  EXISTING_NAME="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("name", ""))' "${NORM_TARGET}/plugin.json" 2>/dev/null || true)"
  if [[ "$EXISTING_NAME" != "gemini-app-offload" ]]; then
    echo "[ERROR] 目标目录归属 '${EXISTING_NAME:-unknown}' 而非 'gemini-app-offload'，拒绝覆盖清空: ${NORM_TARGET}" >&2
    exit 2
  fi
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[DRY-RUN] 源目录: ${REPO_ROOT}"
  echo "[DRY-RUN] 目标目录: ${NORM_TARGET}"
  echo "[DRY-RUN] 将同步源码与配置（排除 .git、__pycache__、bin/gemini-ax-offload），并在目标目录现场编译 Swift 助手。"
  exit 0
fi

mkdir -p "$NORM_TARGET"
rsync -a --delete \
  --exclude '.git' \
  --exclude '.github' \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude '*.skill' \
  --exclude '.DS_Store' \
  --exclude 'bin/gemini-ax-offload' \
  "${REPO_ROOT}/" "${NORM_TARGET}/"

chmod +x \
  "${NORM_TARGET}/bin/gemini-offload-mcp" \
  "${NORM_TARGET}/bin/gemini-offload" \
  "${NORM_TARGET}/hooks/pre_tool_guard.py" \
  "${NORM_TARGET}/scripts/setup.sh" \
  "${NORM_TARGET}/scripts/doctor.sh" \
  "${NORM_TARGET}/scripts/release_audit.py" \
  "${NORM_TARGET}/install.sh" \
  "${NORM_TARGET}/uninstall.sh"

if [[ "$SKIP_BUILD" -eq 0 ]]; then
  bash "${NORM_TARGET}/scripts/setup.sh" --compile-only
fi

echo "[OK] gemini-app-offload 已安装至: ${NORM_TARGET}"
echo "[TIP] 运行健康诊断: bash \"${NORM_TARGET}/scripts/doctor.sh\""
