#!/usr/bin/env bash
set -euo pipefail

PLUGIN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPILE_ONLY=0
PREPARE_POOL=0
MOUNT_DIR=""
POOL_COUNT=6

usage() {
  cat <<'EOF'
用法: bash scripts/setup.sh [--compile-only] [--prepare-pool --mount-dir <目录> [--count <1..6>]]
说明: 编译原生无焦点 Swift 控制器 bin/gemini-ax-offload，初始化缓存目录，并可选预建只读任务槽位池。
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --compile-only)
      COMPILE_ONLY=1
      shift
      ;;
    --prepare-pool)
      PREPARE_POOL=1
      shift
      ;;
    --mount-dir)
      [[ $# -ge 2 ]] || { echo "[ERROR] --mount-dir 缺少目录参数" >&2; exit 2; }
      MOUNT_DIR="$2"
      shift 2
      ;;
    --count)
      [[ $# -ge 2 ]] || { echo "[ERROR] --count 缺少数字参数" >&2; exit 2; }
      POOL_COUNT="$2"
      shift 2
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

mkdir -p "${PLUGIN_ROOT}/bin" "${HOME}/.cache/gemini-app-offload/runs" "${HOME}/.cache/gemini-app-offload/prompts" "${HOME}/.cache/gemini-app-subagents"

echo "[STEP] 正在编译原生无焦点 Swift AX 控制器 (-O -warnings-as-errors)..."
swiftc -O -warnings-as-errors \
  -framework Cocoa \
  -framework ApplicationServices \
  "${PLUGIN_ROOT}/src/ax_offload_helper.swift" \
  -o "${PLUGIN_ROOT}/bin/gemini-ax-offload"

chmod +x "${PLUGIN_ROOT}/bin/gemini-ax-offload"
echo "[OK] 已编译: ${PLUGIN_ROOT}/bin/gemini-ax-offload"

if [[ "$COMPILE_ONLY" -eq 1 ]]; then
  exit 0
fi

if [[ "$PREPARE_POOL" -eq 1 ]]; then
  if [[ -z "$MOUNT_DIR" ]]; then
    echo "[ERROR] --prepare-pool 必须配合 --mount-dir <目录> 使用" >&2
    exit 2
  fi
  echo "[STEP] 正在预建 ${POOL_COUNT} 个后台只读任务槽位 (mount=${MOUNT_DIR})..."
  OUT_JSON="$("${PLUGIN_ROOT}/bin/gemini-ax-offload" prepare-task-pool --dir "$MOUNT_DIR" --count "$POOL_COUNT")"
  echo "$OUT_JSON"
  python3 - "$PLUGIN_ROOT" "$MOUNT_DIR" "$OUT_JSON" <<'PY'
import json, sys
from pathlib import Path
root, mount_dir, raw = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, root)
from lib.subagents_bridge import SubagentsBridge
data = json.loads(raw)
cids = data.get("conv_ids") or []
if cids:
    bridge = SubagentsBridge()
    bridge.save_task_pool(mount_dir, cids)
    print(f"[OK] 已写入共享槽位池 ({len(cids)} 个槽位): {bridge.shared_state_dir / 'task_pool.json'}")
PY
fi
