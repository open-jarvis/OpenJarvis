"""Harness² improver sessions: propose, compose, select, reflect."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal, Protocol

from openjarvis.learning.harness2.config import Harness2LimitsConfig
from openjarvis.learning.harness2.evidence import RedactionError, redact_for_cloud
from openjarvis.learning.harness2.tree import _ALLOWED_TOP_LEVEL, validate_tree

KEEP_BASE = "KEEP_BASE"
Dimension = Literal["inv", "dom"]
RedactionFailure = Literal["fallback", "raise"]

_COMPLETE = Callable[[str], str]
_SECTION_RE = re.compile(
    r"(?im)^##\s+(cue|lesson|evidence|confidence)\s*$",
)


class CloudImproverError(RuntimeError):
    """Cloud improver channel unavailable (e.g. redaction failed)."""


class ImproverValidationError(ValueError):
    """Improver output failed tree validation after retry."""


@dataclass(slots=True)
class Experience:
    cue: str
    lesson: str
    evidence: str
    confidence: str = ""
    experience_md: str = ""


class ImproverClient(Protocol):
    def propose(
        self,
        dimension: Dimension,
        evidence_dir: Path,
        base_tree: dict[str, Any],
    ) -> dict[str, Any]: ...

    def compose(
        self,
        evidence_dir: Path,
        base_tree: dict[str, Any],
        inv_tree: dict[str, Any],
        dom_tree: dict[str, Any],
    ) -> dict[str, Any]: ...

    def select(self, finals: list[tuple[str, str]]) -> str: ...

    def reflect(
        self,
        *,
        evidence_dir: Path,
        adopted_tree: dict[str, Any],
        selected_label: str,
    ) -> Experience | None: ...


def resolve_evidence_channel(
    channel: str,
    evidence_dir: Path,
    *,
    on_redaction_failure: RedactionFailure = "fallback",
) -> tuple[Literal["local", "cloud"], Path]:
    """Pick improver channel and evidence root (redacted for cloud)."""
    if channel != "cloud":
        return "local", evidence_dir
    try:
        return "cloud", redact_for_cloud(evidence_dir)
    except RedactionError as exc:
        if on_redaction_failure == "raise":
            raise CloudImproverError("cloud improver refused: redaction failed") from exc
        return "local", evidence_dir


class ChannelSwitchingImprover:
    """Route improver calls through local or cloud backend after channel resolution."""

    def __init__(
        self,
        *,
        channel: str,
        local: ImproverClient,
        cloud: ImproverClient | None = None,
        on_redaction_failure: RedactionFailure = "fallback",
    ) -> None:
        self._channel = channel
        self._local = local
        self._cloud = cloud
        self._on_redaction_failure = on_redaction_failure

    def _pick(self, evidence_dir: Path) -> tuple[ImproverClient, Path]:
        effective, resolved = resolve_evidence_channel(
            self._channel,
            evidence_dir,
            on_redaction_failure=self._on_redaction_failure,
        )
        if effective == "cloud":
            if self._cloud is None:
                raise CloudImproverError("cloud improver not configured")
            return self._cloud, resolved
        return self._local, resolved

    def propose(
        self,
        dimension: Dimension,
        evidence_dir: Path,
        base_tree: dict[str, Any],
    ) -> dict[str, Any]:
        client, ev = self._pick(evidence_dir)
        return client.propose(dimension, ev, base_tree)

    def compose(
        self,
        evidence_dir: Path,
        base_tree: dict[str, Any],
        inv_tree: dict[str, Any],
        dom_tree: dict[str, Any],
    ) -> dict[str, Any]:
        client, ev = self._pick(evidence_dir)
        return client.compose(ev, base_tree, inv_tree, dom_tree)

    def select(self, finals: list[tuple[str, str]]) -> str:
        return self._local.select(finals)

    def reflect(
        self,
        *,
        evidence_dir: Path,
        adopted_tree: dict[str, Any],
        selected_label: str,
    ) -> Experience | None:
        client, ev = self._pick(evidence_dir)
        return client.reflect(
            evidence_dir=ev,
            adopted_tree=adopted_tree,
            selected_label=selected_label,
        )


class FakeImprover:
    """Deterministic improver for unit tests and PPC driver stubs."""

    def __init__(self, *, keep_base: bool = False) -> None:
        self._keep_base = keep_base

    def propose(
        self,
        dimension: Dimension,
        evidence_dir: Path,
        base_tree: dict[str, Any],
    ) -> dict[str, Any]:
        if self._keep_base:
            return copy.deepcopy(base_tree)
        out = copy.deepcopy(base_tree)
        collect = _read_collect(evidence_dir)
        if dimension == "dom":
            out["guardrails.md"] = f"{out.get('guardrails.md', '')}\n# evidence\n{collect}".strip()
        elif dimension == "inv":
            out["tools.md"] = f"{out.get('tools.md', '')}\n# inv\n{collect}".strip()
        return out

    def compose(
        self,
        evidence_dir: Path,
        base_tree: dict[str, Any],
        inv_tree: dict[str, Any],
        dom_tree: dict[str, Any],
    ) -> dict[str, Any]:
        _ = evidence_dir
        merged = copy.deepcopy(base_tree)
        merged["tools.md"] = str(inv_tree.get("tools.md", ""))
        merged["guardrails.md"] = str(dom_tree.get("guardrails.md", ""))
        return merged

    def select(self, finals: list[tuple[str, str]]) -> str:
        if not finals:
            raise ValueError("finals must not be empty")
        return finals[0][0]

    def reflect(
        self,
        *,
        evidence_dir: Path,
        adopted_tree: dict[str, Any],
        selected_label: str,
    ) -> Experience | None:
        _ = evidence_dir, adopted_tree, selected_label
        return None


class LocalChatImprover:
    """V1 local improver: structured prompts, conservative parse, validate with one retry."""

    def __init__(
        self,
        *,
        complete: _COMPLETE,
        always_on_char_cap: int | None = None,
    ) -> None:
        self._complete = complete
        self._cap = (
            always_on_char_cap
            if always_on_char_cap is not None
            else Harness2LimitsConfig().always_on_char_cap
        )

    def propose(
        self,
        dimension: Dimension,
        evidence_dir: Path,
        base_tree: dict[str, Any],
    ) -> dict[str, Any]:
        prompt = _propose_prompt(dimension, evidence_dir, base_tree)
        return self._tree_with_retry(prompt, base_tree)

    def compose(
        self,
        evidence_dir: Path,
        base_tree: dict[str, Any],
        inv_tree: dict[str, Any],
        dom_tree: dict[str, Any],
    ) -> dict[str, Any]:
        prompt = _compose_prompt(evidence_dir, base_tree, inv_tree, dom_tree)
        return self._tree_with_retry(prompt, base_tree)

    def select(self, finals: list[tuple[str, str]]) -> str:
        if not finals:
            raise ValueError("finals must not be empty")
        letter_map = _letter_labels(len(finals))
        lines = []
        for letter, (label, text) in zip(letter_map, finals):
            snippet = text.strip().replace("\n", " ")
            if len(snippet) > 400:
                snippet = snippet[:400] + "..."
            lines.append(f"{letter}: {snippet}")
        prompt = (
            "Choose the best morning digest artifact. Reply with a single letter only.\n\n"
            + "\n".join(lines)
        )
        raw = self._complete(prompt).strip()
        chosen = _parse_select_letter(raw, letter_map)
        if chosen is None:
            return finals[0][0]
        idx = letter_map.index(chosen)
        return finals[idx][0]

    def reflect(
        self,
        *,
        evidence_dir: Path,
        adopted_tree: dict[str, Any],
        selected_label: str,
    ) -> Experience | None:
        _ = adopted_tree
        prompt = (
            "Reflect on the adopted harness change. Use markdown headings "
            "## Cue, ## Lesson, ## Evidence, ## Confidence.\n"
            f"Selected final: {selected_label}\n"
            f"Evidence root: {evidence_dir}\n"
        )
        body = self._complete(prompt)
        return _parse_experience(body)

    def _tree_with_retry(self, prompt: str, base_tree: dict[str, Any]) -> dict[str, Any]:
        last_errors: list[str] = []
        current = prompt
        for _attempt in range(2):
            raw = self._complete(current)
            try:
                tree = _parse_tree_response(raw, base_tree)
            except ValueError as exc:
                last_errors = [str(exc)]
                current = (
                    f"{prompt}\n\nPrevious reply was invalid: {exc}. "
                    'Return JSON {"tree": {<object>}} or {"action":"KEEP_BASE"}. '
                    f"Tree keys must be only: {_ALLOWED_KEYS_CSV}."
                )
                continue
            if tree is None:
                return copy.deepcopy(base_tree)
            errors = validate_tree(tree, always_on_char_cap=self._cap)
            if not errors:
                return tree
            last_errors = errors
            current = (
                f"{prompt}\n\nPrevious JSON was invalid: {errors}. "
                'Return corrected {"tree": {...}} or {"action":"KEEP_BASE"}. '
                f"Tree keys must be only: {_ALLOWED_KEYS_CSV}."
            )
        raise ImproverValidationError(
            f"improver tree failed validation after retry: {last_errors}"
        )


def _read_collect(evidence_dir: Path) -> str:
    path = evidence_dir / "context" / "collect.md"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return ""


_ALLOWED_KEYS_CSV = ", ".join(sorted(_ALLOWED_TOP_LEVEL))


def _propose_prompt(
    dimension: Dimension,
    evidence_dir: Path,
    base_tree: dict[str, Any],
) -> str:
    axis = "procedure/tool discipline (INV)" if dimension == "inv" else "digest craft (DOM)"
    return (
        f"Propose a harness tree edit for {axis}. Cite trajectory evidence. "
        f"{KEEP_BASE} is allowed.\n"
        "Reply with JSON either {\"action\":\"KEEP_BASE\"} or "
        '{"tree": {<full component tree>}}.\n'
        f"The tree object may use ONLY these top-level keys: {_ALLOWED_KEYS_CSV}.\n"
        "Do not put evidence, diffs, action, or rationale inside the tree object.\n"
        f"Evidence: {evidence_dir}\n"
        f"Base tree JSON:\n{json.dumps(base_tree, indent=2)}\n"
    )


def _compose_prompt(
    evidence_dir: Path,
    base_tree: dict[str, Any],
    inv_tree: dict[str, Any],
    dom_tree: dict[str, Any],
) -> str:
    return (
        "Compose INV and DOM candidates into one harness tree.\n"
        "Reply with JSON {\"tree\": {...}} or {\"action\":\"KEEP_BASE\"}.\n"
        f"The tree object may use ONLY these top-level keys: {_ALLOWED_KEYS_CSV}.\n"
        "Do not wrap the tree as \"harness\" or add evidence/diffs keys at the top level.\n"
        f"Evidence dir: {evidence_dir}\n"
        f"Base:\n{json.dumps(base_tree, indent=2)}\n"
        f"INV:\n{json.dumps(inv_tree, indent=2)}\n"
        f"DOM:\n{json.dumps(dom_tree, indent=2)}\n"
    )


def _parse_tree_response(raw: str, base_tree: dict[str, Any]) -> dict[str, Any] | None:
    data = _extract_json(raw)
    if data is None:
        if KEEP_BASE.casefold() in raw.casefold():
            return None
        raise ValueError("improver response missing JSON")
    if not isinstance(data, dict):
        raise ValueError("unrecognized improver JSON shape")
    if data.get("action") == KEEP_BASE:
        return None

    candidate: dict[str, Any] | None = None
    if "tree" in data:
        candidate = _coerce_tree_object(data["tree"])
        if candidate is None:
            raise ValueError("tree field must be an object")
    elif "harness" in data:
        candidate = _coerce_tree_object(data["harness"])
        if candidate is None:
            raise ValueError("harness field must be an object")
    elif _looks_like_tree(data):
        candidate = data
    else:
        raise ValueError(
            "improver JSON must be {\"tree\": {...}}, {\"harness\": {...}}, "
            "a bare component tree, or {\"action\":\"KEEP_BASE\"}"
        )
    return _normalize_tree(candidate, base_tree)


def _looks_like_tree(data: dict[str, Any]) -> bool:
    """True when the dict overlaps the component-tree schema (not a proposal envelope)."""
    return bool(set(data.keys()) & _ALLOWED_TOP_LEVEL)


def _coerce_tree_object(value: Any) -> dict[str, Any] | None:
    """Accept a dict, or a JSON string that decodes to a dict (common LLM slip)."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict):
            return parsed
    return None


def _normalize_tree(tree: dict[str, Any], base_tree: dict[str, Any]) -> dict[str, Any]:
    """Merge allowed keys onto base; drop envelope/metadata keys the model invents."""
    normalized = copy.deepcopy(base_tree)
    for key, value in tree.items():
        if key not in _ALLOWED_TOP_LEVEL:
            continue
        normalized[key] = copy.deepcopy(value)
    return normalized


def _extract_json(raw: str) -> Any | None:
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    return None


def _letter_labels(count: int) -> list[str]:
    return [chr(ord("A") + i) for i in range(count)]


def _parse_select_letter(raw: str, letter_map: list[str]) -> str | None:
    """Parse improver choice: lone line, choice:/CHOICE/choose, else standalone letter."""
    allowed = set(letter_map)
    for line in raw.splitlines():
        token = line.strip().upper()
        if len(token) == 1 and token in allowed:
            return token

    choice_pat = re.search(r"(?i)\b(?:choice|choose)\s*:?\s*([A-Z])\b", raw)
    if choice_pat:
        letter = choice_pat.group(1).upper()
        if letter in allowed:
            return letter
        return None

    for match in re.finditer(r"\b([A-Z])\b", raw.upper()):
        letter = match.group(1)
        if letter in allowed:
            return letter
    return None


def _parse_experience(body: str) -> Experience | None:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in body.splitlines():
        heading = _SECTION_RE.match(line.strip())
        if heading:
            current = heading.group(1).casefold()
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    cue = "\n".join(sections.get("cue", [])).strip()
    lesson = "\n".join(sections.get("lesson", [])).strip()
    evidence = "\n".join(sections.get("evidence", [])).strip()
    confidence = "\n".join(sections.get("confidence", [])).strip()
    if not (cue and lesson and evidence):
        return None
    md = body.strip()
    if not md:
        md = (
            f"## Cue\n{cue}\n\n## Lesson\n{lesson}\n\n"
            f"## Evidence\n{evidence}\n\n## Confidence\n{confidence}\n"
        )
    return Experience(
        cue=cue,
        lesson=lesson,
        evidence=evidence,
        confidence=confidence,
        experience_md=md,
    )