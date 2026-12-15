"""GuardrailsEngine — security-aware inference engine wrapper."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from typing import Any, Dict, List, Optional, Sequence

from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import Message
from openjarvis.engine._stubs import InferenceEngine, StreamChunk
from openjarvis.engine.streaming import (
    SentenceChunker,
    current_engine_sink,
    engine_text_sink,
)
from openjarvis.security._stubs import BaseScanner
from openjarvis.security.scanner import PIIScanner, SecretScanner
from openjarvis.security.types import RedactionMode, ScanResult


class SecurityBlockError(Exception):
    """Raised when mode is BLOCK and security findings are detected."""


# A scanner match can span a sentence/newline cut.  Keywords mirror the
# password_assignment and generic_api_key patterns in security/scanner.py.
_OPEN_ASSIGNMENT = re.compile(
    r"""(?:password|passwd|pwd|api_key|secret_key|auth_token)\s*[=:]\s*"""
    r"""(?:(['"])(?:(?!\1).)*\Z|\Z)""",
    re.DOTALL,
)
# Digit or ")" then a newline: a card or phone number may continue next line.
_NUMBER_THEN_NEWLINE = re.compile(r"[\d)][^\S\n]*\n\s*\Z")


def _may_continue_match(text: str) -> bool:
    """True if *text* could be the first half of a scanner match."""
    return bool(_OPEN_ASSIGNMENT.search(text) or _NUMBER_THEN_NEWLINE.search(text))


class GuardrailsEngine(InferenceEngine):
    """Wraps an existing ``InferenceEngine`` with security scanning.

    Not registered in ``EngineRegistry`` — instantiated dynamically to wrap
    any engine at runtime.

    Parameters
    ----------
    engine:
        The wrapped inference engine.
    scanners:
        List of scanners to run.  Defaults to ``SecretScanner`` + ``PIIScanner``.
    mode:
        Action taken on findings: WARN, REDACT, or BLOCK.
    scan_input:
        Whether to scan input messages.
    scan_output:
        Whether to scan output content.
    bus:
        Optional event bus for publishing security events.
    """

    def __init__(
        self,
        engine: InferenceEngine,
        *,
        scanners: Optional[List[BaseScanner]] = None,
        mode: RedactionMode = RedactionMode.WARN,
        scan_input: bool = True,
        scan_output: bool = True,
        bus: Optional[EventBus] = None,
    ) -> None:
        self._engine = engine
        self._scanners: List[BaseScanner] = (
            scanners
            if scanners is not None
            else [
                SecretScanner(),
                PIIScanner(),
            ]
        )
        self._mode = mode
        self._scan_input = scan_input
        self._scan_output = scan_output
        self._bus = bus

    # -- properties ----------------------------------------------------------

    @property
    def engine_id(self) -> str:  # type: ignore[override]
        """Delegate to the wrapped engine."""
        return self._engine.engine_id

    # -- scanning helpers ----------------------------------------------------

    def _scan_text(self, text: str) -> ScanResult:
        """Run all scanners on *text* and merge findings."""
        merged = ScanResult()
        for scanner in self._scanners:
            result = scanner.scan(text)
            merged.findings.extend(result.findings)
        return merged

    def _redact_text(self, text: str) -> str:
        """Run all scanners' redact() on *text*."""
        result = text
        for scanner in self._scanners:
            result = scanner.redact(result)
        return result

    def _handle_findings(
        self,
        text: str,
        result: ScanResult,
        direction: str,
    ) -> str:
        """Apply the configured mode to findings.

        Parameters
        ----------
        text:
            The original text.
        result:
            Scan result containing findings.
        direction:
            ``"input"`` or ``"output"`` — used in event data.

        Returns
        -------
        str
            Possibly modified text (unchanged for WARN, redacted for REDACT).

        Raises
        ------
        SecurityBlockError
            If mode is BLOCK.
        """
        finding_dicts = [
            {
                "pattern": f.pattern_name,
                "threat": f.threat_level.value,
                "description": f.description,
            }
            for f in result.findings
        ]

        if self._mode == RedactionMode.WARN:
            if self._bus:
                self._bus.publish(
                    EventType.SECURITY_ALERT,
                    {
                        "direction": direction,
                        "findings": finding_dicts,
                        "mode": "warn",
                    },
                )
            return text

        if self._mode == RedactionMode.REDACT:
            if self._bus:
                self._bus.publish(
                    EventType.SECURITY_ALERT,
                    {
                        "direction": direction,
                        "findings": finding_dicts,
                        "mode": "redact",
                    },
                )
            return self._redact_text(text)

        # BLOCK mode
        if self._bus:
            self._bus.publish(
                EventType.SECURITY_BLOCK,
                {
                    "direction": direction,
                    "findings": finding_dicts,
                    "mode": "block",
                },
            )
        raise SecurityBlockError(
            f"Security scan blocked {direction}: "
            f"{len(result.findings)} finding(s) detected"
        )

    def _prepare_messages(self, messages: Sequence[Message]) -> Sequence[Message]:
        """Apply input policy without mutating the caller's messages."""
        # Scan input messages
        if self._scan_input:
            processed = list(messages)
            for i, msg in enumerate(processed):
                if msg.content:
                    result = self._scan_text(msg.content)
                    if not result.clean:
                        processed[i] = Message(
                            role=msg.role,
                            content=self._handle_findings(
                                msg.content,
                                result,
                                "input",
                            ),
                            name=msg.name,
                            tool_calls=msg.tool_calls,
                            tool_call_id=msg.tool_call_id,
                            metadata=msg.metadata,
                            images=msg.images,
                        )
            return processed

        return messages

    # -- InferenceEngine interface -------------------------------------------

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Scan input, call wrapped engine, scan output."""
        messages = self._prepare_messages(messages)

        call_kwargs = dict(
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )
        outer_sink = current_engine_sink() if self._scan_output else None

        # Call wrapped engine
        if outer_sink is None:
            response = self._engine.generate(messages, **call_kwargs)
        elif self._mode == RedactionMode.BLOCK:
            # Nothing may leave before the whole reply is scanned.
            with engine_text_sink(None):
                response = self._engine.generate(messages, **call_kwargs)
        else:
            response = self._generate_streaming(messages, outer_sink, call_kwargs)

        # Scan output
        if self._scan_output:
            content = response.get("content", "")
            if content:
                result = self._scan_text(content)
                if not result.clean:
                    response["content"] = self._handle_findings(
                        content, result, "output"
                    )
            if (
                outer_sink is not None
                and self._mode == RedactionMode.BLOCK
                and response.get("content")
            ):
                outer_sink(response["content"])

        return response

    def _generate_streaming(
        self,
        messages: Sequence[Message],
        outer_sink: Any,
        call_kwargs: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Run the inner call, scanning each streamed sentence before it leaves."""

        held = ""

        def release(text: str) -> None:
            result = self._scan_text(text)
            if not result.clean:
                text = self._handle_findings(text, result, "output")
            outer_sink(text)

        def emit(piece: str) -> None:
            nonlocal held
            text = held + piece
            if _may_continue_match(text):
                held = text  # wait: a match may straddle this cut
                return
            held = ""
            release(text)

        chunker = SentenceChunker(emit)
        with engine_text_sink(chunker.feed):
            response = self._engine.generate(messages, **call_kwargs)
        # Flush only on success: if the inner call raised, the reply is
        # abandoned and a partial sentence must not be spoken or shown.
        chunker.flush()
        if held:
            text, held = held, ""
            release(text)
        return response

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Scan input before yielding tokens; scan output post-hoc for alerts."""
        messages = self._prepare_messages(messages)
        accumulated = []
        async for token in self._engine.stream(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        ):
            accumulated.append(token)
            yield token

        # Post-hoc scan of accumulated output for logging only
        if self._scan_output:
            full_output = "".join(accumulated)
            if full_output:
                result = self._scan_text(full_output)
                if not result.clean and self._bus:
                    finding_dicts = [
                        {
                            "pattern": f.pattern_name,
                            "threat": f.threat_level.value,
                            "description": f.description,
                        }
                        for f in result.findings
                    ]
                    self._bus.publish(
                        EventType.SECURITY_ALERT,
                        {
                            "direction": "output",
                            "findings": finding_dicts,
                            "mode": "stream_post_hoc",
                        },
                    )

    async def stream_full(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator["StreamChunk"]:
        """Scan input before yielding chunks; scan output post-hoc for alerts."""
        messages = self._prepare_messages(messages)
        accumulated: list[str] = []
        async for chunk in self._engine.stream_full(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        ):
            if chunk.content:
                accumulated.append(chunk.content)
            yield chunk

        # Post-hoc scan of accumulated output
        if self._scan_output:
            full_output = "".join(accumulated)
            if full_output:
                result = self._scan_text(full_output)
                if not result.clean and self._bus:
                    finding_dicts = [
                        {
                            "pattern": f.pattern_name,
                            "threat": f.threat_level.value,
                            "description": f.description,
                        }
                        for f in result.findings
                    ]
                    self._bus.publish(
                        EventType.SECURITY_ALERT,
                        {
                            "direction": "output",
                            "findings": finding_dicts,
                            "mode": "stream_full_post_hoc",
                        },
                    )

    def list_models(self) -> List[str]:
        """Delegate to wrapped engine."""
        return self._engine.list_models()

    def health(self) -> bool:
        """Delegate to wrapped engine."""
        return self._engine.health()

    def close(self) -> None:
        """Release resources held by the wrapped engine."""
        self._engine.close()


__all__ = ["GuardrailsEngine", "SecurityBlockError"]
