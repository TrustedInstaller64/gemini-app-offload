#!/usr/bin/env bash
set -euo pipefail

DEFAULT_TARGET="${HOME}/.gemini/config/plugins/gemini-app-offload"
TARGET="${DEFAULT_TARGET}"
DRY_RUN=0
PURGE_STATE=0

usage() {
  cat <<'EOF'
用法: bash uninstall.sh [--target <目录>] [--purge-state] [--dry-run]
说明: 安全卸载 gemini-app-offload 插件（严格校验 plugin.json 归属，防止误删其他目录）。
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)
      [[ $# -ge 2 ]] || { echo "[ERROR] --target 缺少路径参数" >&2; exit 2; }
      TARGET="$2"
      shift 2
      ;;
    --purge-state)
      PURGE_STATE=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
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
  local depth
  depth="$(python3 -c 'import pathlib, sys; print(len(pathlib.Path(sys.argv[1]).parts))' "$p")"
  if [[ "$depth" -le 3 ]]; then
    return 0
  fi
  return 1
}

NORM_TARGET="$(normalize_path "$TARGET")"
if is_dangerous_path "$NORM_TARGET"; then
  echo "[ERROR] 拒绝卸载危险路径: ${NORM_TARGET}" >&2
  exit 2
fi

if [[ -d "$NORM_TARGET" ]]; then
  if [[ ! -f "${NORM_TARGET}/plugin.json" ]]; then
    echo "[ERROR] 目标目录缺少 plugin.json，无法确认归属，拒绝删除: ${NORM_TARGET}" >&2
    exit 2
  fi
  OWNER_NAME="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("name", ""))' "${NORM_TARGET}/plugin.json" 2>/dev/null || true)"
  if [[ "$OWNER_NAME" != "gemini-app-offload" ]]; then
    echo "[ERROR] 目标目录归属插件为 '${OWNER_NAME}' 而非 'gemini-app-offload'，拒绝删除。" >&2
    exit 2
  fi
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[DRY-RUN] 将卸载插件目录: ${NORM_TARGET}"
  if [[ "$PURGE_STATE" -eq 1 ]]; then
    echo "[DRY-RUN] 将同时清理统计状态目录: ${HOME}/.cache/gemini-app-offload"
  fi
  exit 0
fi

if [[ -d "$NORM_TARGET" ]]; then
  rm -rf "$NORM_TARGET"
  echo "[OK] 已卸载插件目录: ${NORM_TARGET}"
else
  echo "[INFO] 插件目录不存在，无需卸载: ${NORM_TARGET}"
fi

if [[ "$PURGE_STATE" -eq 1 ]]; then
  rm -rf "${HOME}/.cache/gemini-app-offload"
  echo "[OK] 已清理状态目录: ${HOME}/.cache/gemini-app-offload"
fi
