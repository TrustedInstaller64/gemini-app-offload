"""MCP JSON Schema 扁平化清洗与兼容性校验工具。

确保暴露给 Antigravity 与各客户端的 6 个 MCP 工具 Schema 简洁、紧凑且不含易触发不兼容的冗余字段。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

STRIP_KEYS = {"$schema", "additionalProperties", "default", "title", "examples"}
FORBIDDEN_TOP_COMBINATORS = {"anyOf", "oneOf", "allOf"}
MAX_TOOL_SCHEMA_BYTES = 4096


def sanitize_schema(obj: Any) -> Any:
    """递归移除冗余 Schema 关键字，保持扁平、稳定。"""
    if isinstance(obj, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in obj.items():
            if k in STRIP_KEYS:
                continue
            cleaned[k] = sanitize_schema(v)
        return cleaned
    if isinstance(obj, list):
        return [sanitize_schema(x) for x in obj]
    return obj


def sanitize_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """返回经清洗的 MCP 工具列表副本。"""
    out: List[Dict[str, Any]] = []
    for tool in tools:
        t = dict(tool)
        if "inputSchema" in t:
            t["inputSchema"] = sanitize_schema(t["inputSchema"])
        out.append(t)
    return out


def validate_mcp_tools_schema(tools: List[Dict[str, Any]]) -> List[str]:
    """校验 MCP tools/list 返回的工具定义是否满足扁平化与体积约束。"""
    errors: List[str] = []
    if not isinstance(tools, list) or not tools:
        return ["tools 列表为空或类型非法"]

    seen_names = set()
    for idx, tool in enumerate(tools):
        if not isinstance(tool, dict):
            errors.append(f"tools[{idx}] 非对象类型")
            continue
        name = str(tool.get("name") or "").strip()
        desc = str(tool.get("description") or "").strip()
        schema = tool.get("inputSchema")
        if not name:
            errors.append(f"tools[{idx}] 缺少 name")
        elif name in seen_names:
            errors.append(f"工具名重复: {name}")
        else:
            seen_names.add(name)
        if not desc:
            errors.append(f"工具 {name or idx} 缺少 description")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            errors.append(f"工具 {name or idx} 的 inputSchema.type 必须为 object")
            continue
        for comb in FORBIDDEN_TOP_COMBINATORS:
            if comb in schema:
                errors.append(f"工具 {name} 顶层 inputSchema 禁止使用 {comb}")
        raw_bytes = len(json.dumps(tool, ensure_ascii=False).encode("utf-8"))
        if raw_bytes > MAX_TOOL_SCHEMA_BYTES:
            errors.append(f"工具 {name} 定义过大 ({raw_bytes} > {MAX_TOOL_SCHEMA_BYTES} bytes)")
    return errors
