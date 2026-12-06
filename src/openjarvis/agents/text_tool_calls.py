"""Recover tool calls a model wrote as plain text instead of real tool calls.

Local models sometimes print a call in their answer instead of using the
tool-calling API, e.g.::

    <use_mcp_tool><server>x</server><tool_name>file_write</tool_name>
    <arguments>{"path": "a.py", "content": "..."}</arguments></use_mcp_tool>

    <tool_call>{"name": "file_write", "arguments": {...}}</tool_call>

The agent then returned that text as its answer, and the user got markup to
copy by hand instead of the file. This module turns such blocks back into
tool calls, only for tools the agent actually has.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List

_MCP_BLOCK_RE = re.compile(r"<use_mcp_tool>(.*?)</use_mcp_tool>", re.DOTALL | re.IGNORECASE)
_MCP_NAME_RE = re.compile(r"<(?:tool_name|tool)>\s*([\w.\-]+)\s*</(?:tool_name|tool)>", re.IGNORECASE)
_MCP_ARGS_RE = re.compile(r"<arguments>(.*?)</arguments>", re.DOTALL | re.IGNORECASE)
_TOOL_CALL_RE = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL | re.IGNORECASE)
# A block that was opened but never closed (model stopped mid-call).
_UNCLOSED_RE = re.compile(r"<(use_mcp_tool|tool_call)>", re.IGNORECASE)


@dataclass
class TextToolCalls:
    calls: List[Dict[str, Any]] = field(default_factory=list)
    # Blocks naming a known tool whose arguments could not be read.
    broken: List[str] = field(default_factory=list)
    content: str = ""


def _parse_args(text: str) -> Dict[str, Any] | None:
    text = text.strip()
    if not text:
        return {}
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def extract_text_tool_calls(content: str, tool_names: Iterable[str]) -> TextToolCalls:
    """Find text tool calls for *tool_names* in *content*.

    Returns the calls as ``{"id", "name", "arguments"}`` dicts (arguments as a
    JSON string, like engine tool calls), the names of known tools whose
    call could not be parsed, and *content* with the recognised blocks removed.
    """
    known = set(tool_names)
    out = TextToolCalls(content=content or "")
    if not content or not known or "<" not in content:
        return out

    def add(name: str, args: Dict[str, Any] | None, block: str) -> bool:
        if name not in known:
            return False
        if args is None:
            out.broken.append(name)
        else:
            out.calls.append({
                "id": f"text_call_{len(out.calls)}",
                "name": name,
                "arguments": json.dumps(args, ensure_ascii=False),
            })
        out.content = out.content.replace(block, "")
        return True

    for m in _MCP_BLOCK_RE.finditer(content):
        body = m.group(1)
        name = _MCP_NAME_RE.search(body)
        args = _MCP_ARGS_RE.search(body)
        if name:
            add(name.group(1), _parse_args(args.group(1)) if args else {}, m.group(0))

    for m in _TOOL_CALL_RE.finditer(content):
        parsed = _parse_args(m.group(1))
        if parsed is not None and isinstance(parsed.get("name"), str):
            args = parsed.get("arguments", parsed.get("parameters", {}))
            if isinstance(args, str):
                args = _parse_args(args)
            add(parsed["name"], args if isinstance(args, dict) else None, m.group(0))
        else:
            # Unreadable JSON: still a broken call if it names a known tool.
            named = re.search(r'"name"\s*:\s*"([\w.\-]+)"', m.group(1))
            if named:
                add(named.group(1), None, m.group(0))

    # Opened but never closed, e.g. the model stopped mid-call.
    if not out.calls and not out.broken:
        for m in _UNCLOSED_RE.finditer(content):
            rest = content[m.end():]
            named = _MCP_NAME_RE.search(rest) or re.search(r'"name"\s*:\s*"([\w.\-]+)"', rest)
            if named and named.group(1) in known:
                out.broken.append(named.group(1))
                break

    out.content = out.content.strip()
    return out


def broken_call_feedback(names: List[str]) -> str:
    """Message telling the model to redo a malformed text call properly."""
    tools = ", ".join(sorted(set(names)))
    return (
        f"Your last answer wrote a call to {tools} as text instead of calling the "
        "tool, and its arguments are not valid JSON, so nothing was run and the "
        "user cannot use it. Call the tool through the tool-calling interface "
        "(not as text in your answer), with valid JSON arguments. Do not ask the "
        "user to copy a tool call."
    )


__all__ = ["TextToolCalls", "extract_text_tool_calls", "broken_call_feedback"]
