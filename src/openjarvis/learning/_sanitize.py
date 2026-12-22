"""Sanitize trace text before it is used as training data or few-shot examples.

Traces can contain secrets (API keys echoed back by a tool) and untrusted
content (web pages, e-mails) that includes prompt-injection text.  Neither
should be baked into a LoRA adapter or a skill overlay that is later injected
into prompts.
"""

from __future__ import annotations

import logging
from typing import Optional

from openjarvis.security.injection_scanner import InjectionScanner
from openjarvis.security.scanner import SecretScanner
from openjarvis.security.types import ThreatLevel

logger = logging.getLogger(__name__)

_BLOCKING = (ThreatLevel.HIGH, ThreatLevel.CRITICAL)


class TextSanitizer:
    """Redact secrets and reject text with high-severity injection patterns."""

    def __init__(self) -> None:
        self._secrets = SecretScanner()
        self._injection = InjectionScanner()

    def redact(self, text: str) -> str:
        """Return *text* with detected secrets replaced."""
        return self._secrets.redact(text) if text else text

    def has_injection(self, text: str) -> bool:
        """True when *text* triggers a HIGH or CRITICAL injection finding.

        Fails closed: a scanner error counts as a finding.
        """
        if not text:
            return False
        try:
            res = self._injection.scan(text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Injection scan failed (%s); treating as unsafe", exc)
            return True
        return any(f.threat_level in _BLOCKING for f in res.findings)

    def clean_pair(self, query: str, result: str) -> Optional[tuple[str, str]]:
        """Return ``(query, result)`` redacted, or ``None`` if it must be dropped."""
        if self.has_injection(query) or self.has_injection(result):
            return None
        return self.redact(query), self.redact(result)
