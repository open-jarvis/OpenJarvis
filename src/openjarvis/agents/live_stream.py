"""Request-scoped live GUI generation without replacing the agent tool loop."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import json
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable


class LiveCancelled(RuntimeError):
    pass


@dataclass
class LiveRun:
    loop: asyncio.AbstractEventLoop
    emit: Callable[[str, dict], None]
    cancelled: threading.Event
    show_tool_details: bool = False

    def check(self):
        if self.cancelled.is_set():
            raise LiveCancelled("Generation stopped by user")

    def event(self, name, **data):
        self.check()
        self.emit(name, data)


current_live: contextvars.ContextVar[LiveRun | None] = contextvars.ContextVar(
    "jarvis_gui_live", default=None
)


def supports_preview(engine, model):
    # Opt in only to Ollama Qwen3.5: its native protocol separates thinking
    # from message.content. Other models keep the existing buffered behavior.
    if not model.lower().startswith("qwen3.5:"):
        return False
    from openjarvis.engine.multi import MultiEngine
    from openjarvis.engine.ollama import OllamaEngine
    from openjarvis.security.guardrails import GuardrailsEngine
    from openjarvis.security.types import RedactionMode
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    while True:
        if isinstance(engine, GuardrailsEngine):
            # stream_full scans output post-hoc; never weaken redact/block.
            if engine._scan_output and engine._mode != RedactionMode.WARN:
                return False
            engine = engine._engine
        elif isinstance(engine, InstrumentedEngine):
            engine = engine._inner
        elif isinstance(engine, MultiEngine):
            engine = engine._model_map.get(model)
            if engine is None:
                return False
        else:
            return isinstance(engine, OllamaEngine)


async def collect_stream(engine, messages, live, **kwargs):
    content = []
    calls = []
    usage = {}
    finish = None
    emitted = 0
    preview_allowed = True
    async for chunk in engine.stream_full(messages, **kwargs):
        live.check()
        if chunk.content:
            content.append(chunk.content)
            # Ollama emits reasoning separately. As a secondary precaution,
            # suppress explicit think-tag text and keep a short marker tail.
            text = "".join(content)
            if "<think" in text.lower() or "</think" in text.lower():
                preview_allowed = False
                live.event("agent_preview_reset")
            if preview_allowed and not calls:
                end = max(emitted, len(text) - 8)
                if end > emitted:
                    live.event("agent_preview", delta=text[emitted:end])
                    emitted = end
        if chunk.tool_calls:
            live.event("agent_preview_reset")
            # Ollama stream_full produces complete calls (not fragments).
            # Assign unique message IDs even if Ollama reuses a per-chunk index.
            for call in chunk.tool_calls:
                fn = call.get("function") or {}
                arguments = fn.get("arguments", "{}")
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments)
                calls.append(
                    {
                        "id": f"call_{len(calls)}",
                        "name": fn.get("name", ""),
                        "arguments": arguments,
                    }
                )
        if chunk.usage is not None:
            usage = chunk.usage
        if chunk.finish_reason is not None:
            finish = chunk.finish_reason
    live.check()
    if finish is None or (finish == "tool_calls" and not calls):
        raise RuntimeError("Incomplete model stream; no tools executed")
    text = "".join(content)
    if preview_allowed and not calls and len(text) > emitted:
        live.event("agent_preview", delta=text[emitted:])
    return {
        "content": text,
        "tool_calls": calls,
        "usage": usage,
        "finish_reason": finish,
    }


def generate(agent, messages, **kwargs: Any):
    live = current_live.get()
    if live is None:
        return agent._generate(messages, **kwargs)
    live.event("agent_preview_reset")
    live.event("inference_start")
    if not supports_preview(agent._engine, agent._model):
        result = agent._generate(messages, **kwargs)
        live.check()
        return result
    from openjarvis.agents._stubs import _ALLOWED_ENGINE_OPTION_KEYS

    options = {
        k: v
        for k, v in agent._engine_options.items()
        if k in _ALLOWED_ENGINE_OPTION_KEYS
    }
    options.update(kwargs)
    options["think"] = False
    future = asyncio.run_coroutine_threadsafe(
        collect_stream(
            agent._engine,
            messages,
            live,
            model=agent._model,
            temperature=agent._temperature,
            max_tokens=agent._max_tokens,
            **options,
        ),
        live.loop,
    )
    try:
        while True:
            live.check()
            try:
                return future.result(timeout=0.1)
            except concurrent.futures.TimeoutError:
                continue
    finally:
        if not future.done():
            future.cancel()


# Display-only redaction: never feed modified arguments to the executor.
_SECRET_FIELDS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "secret",
        "secretkey",
        "apikey",
        "accesskey",
        "accesskeyid",
        "privatekey",
        "token",
        "authtoken",
        "accesstoken",
        "refreshtoken",
        "idtoken",
        "authorization",
        "cookie",
        "setcookie",
        "clientsecret",
        "credentials",
        "credential",
        "otp",
        "pin",
    }
)
_MAX_DISPLAY_CHARS = 16_384


def display_args(raw):
    """Return a bounded, best-effort credential-redacted display copy."""
    from openjarvis.security.scanner import SecretScanner

    try:
        if isinstance(raw, str):
            if len(raw) > 65_536:
                return "[Arguments too large to display safely]"
            try:
                value = json.loads(raw)
            except (ValueError, RecursionError):
                value = raw
        else:
            value = raw
        scanner = SecretScanner()

        def scrub_text(value):
            if len(value) > 65_536:
                return "[Value too large to display safely]"
            # A header or PEM marker alone is not enough: remove the value too.
            value = re.sub(
                r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----[\s\S]*?"
                r"(?:-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\Z)",
                "[REDACTED:private_key]",
                value,
            )
            value = re.sub(
                r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9+/_.=~%-]+",
                "[REDACTED:authorization]",
                value,
            )
            value = re.sub(
                r"(?i)\b(?:password|passwd|pwd|passphrase|api[_-]?key|secret[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|client[_-]?secret)\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;&]+)",
                "[REDACTED:credential]",
                value,
            )
            value = re.sub(
                r"(?i)\b(?:https?|ssh|ftp)://[^\s/@:]+:[^\s/@]+@",
                "[REDACTED:url_credentials]@",
                value,
            )
            return scanner.redact(value)

        def clean(value, depth=0):
            if depth > 24:
                return "[Nested value omitted]"
            if isinstance(value, dict):
                return {
                    scrub_text(str(k)): (
                        "[REDACTED]"
                        if re.sub(r"[^a-z0-9]", "", str(k).lower()) in _SECRET_FIELDS
                        else clean(v, depth + 1)
                    )
                    for k, v in value.items()
                }
            if isinstance(value, list):
                return [clean(v, depth + 1) for v in value]
            return scrub_text(value) if isinstance(value, str) else value

        safe = clean(value)
        text = safe if isinstance(safe, str) else json.dumps(safe, ensure_ascii=False)
        if len(text) > _MAX_DISPLAY_CHARS:
            return text[:_MAX_DISPLAY_CHARS] + "\n[Display truncated]"
        return text
    except Exception:
        # Rendering a diagnostic must not break or alter an approved tool call.
        return "[Arguments unavailable: redaction failed]"


def execute(executor, call):
    live = current_live.get()
    if live is None:
        return executor.execute(call)
    live.event("agent_preview_reset")
    # Arguments are copied and sanitized for the UI, not modified for execution.
    live.event(
        "tool_call_start",
        tool=call.name,
        arguments=display_args(call.arguments)
        if live.show_tool_details
        else "(hidden)",
    )
    result = executor.execute(call)
    live.event(
        "tool_call_end",
        tool=call.name,
        success=result.success,
        latency=result.latency_seconds * 1000,
    )
    return result
