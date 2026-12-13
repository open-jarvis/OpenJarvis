"""Nightly Harness² runner: select digest tasks, PPC, reflect, adopt."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from openjarvis.agents.digest_store import DigestArtifact, DigestStore
from openjarvis.core.config import load_config
from openjarvis.core.paths import get_config_dir
from openjarvis.learning.harness2.adopt import active_tree_path, adopt_tree
from openjarvis.learning.harness2.audit import append_audit
from openjarvis.learning.harness2.bootstrap import bootstrap_tree
from openjarvis.learning.harness2.improver import (
    ChannelSwitchingImprover,
    ImproverClient,
    ImproverValidationError,
    LocalChatImprover,
)
from openjarvis.learning.harness2.library import domain_library_dir, store_experience
from openjarvis.learning.harness2.lock import NightLock
from openjarvis.learning.harness2.paths import harness2_root
from openjarvis.learning.harness2.recursion import run_parallel_ppc
from openjarvis.learning.harness2.tree import load_tree, write_tree

_CollectFn = Callable[[], str]
_Solver = Callable[[list[dict[str, str]]], str]


@dataclass(slots=True)
class NightResult:
    outcome: str
    detail: str = ""
    adopted: bool = False
    dry_night: bool = False
    night_id: str = ""
    after_fp: str = ""


class Harness2NightRunner:
    def __init__(
        self,
        *,
        root: Path | None = None,
        store: DigestStore | None = None,
        collect_fn: _CollectFn | None = None,
        improver: ImproverClient | None = None,
        solver: _Solver | None = None,
        lock: NightLock | None = None,
    ) -> None:
        self._root = root if root is not None else harness2_root()
        self._store = store
        self._collect_fn = collect_fn
        self._improver = improver
        self._solver = solver
        self._lock = lock if lock is not None else NightLock(root=self._root)

    def run_night(self, *, dry_night: bool = False, force: bool = False) -> NightResult:
        night_id = uuid.uuid4().hex
        acquired = False
        try:
            if not self._lock.acquire():
                append_audit({"op": "skipped", "reason": "lock_held"}, self._root)
                return NightResult(
                    outcome="skipped",
                    detail="skipped:lock_held",
                    dry_night=dry_night,
                    night_id=night_id,
                )
            acquired = True

            cfg = load_config().learning.harness2
            if not cfg.enabled and not force:
                append_audit({"op": "skipped", "reason": "disabled"}, self._root)
                return NightResult(
                    outcome="skipped",
                    detail="skipped:disabled",
                    dry_night=dry_night,
                    night_id=night_id,
                )

            if cfg.mode != "parallel":
                raise NotImplementedError(
                    f"harness2 mode {cfg.mode!r} is not implemented; use 'parallel'",
                )

            store = self._store if self._store is not None else DigestStore()
            artifacts = _select_artifacts(store, cfg.lookback_days, cfg.max_tasks)
            if not artifacts:
                append_audit({"op": "skipped", "reason": "no_task"}, self._root)
                return NightResult(
                    outcome="skipped",
                    detail="skipped:no_task",
                    dry_night=dry_night,
                    night_id=night_id,
                )

            collect_fn = self._collect_fn or _default_collect_fn
            collect_payload = collect_fn().strip()
            if not collect_payload:
                append_audit({"op": "skipped", "reason": "no_task"}, self._root)
                return NightResult(
                    outcome="skipped",
                    detail="skipped:no_task",
                    dry_night=dry_night,
                    night_id=night_id,
                )

            base_tree = _load_or_bootstrap_base_tree(self._root)
            improver = self._improver if self._improver is not None else _default_improver()
            solver = self._solver if self._solver is not None else _default_solver()

            work_dir = self._root / "nights" / night_id
            reference_text = (artifacts[0].text or "").strip() or None
            library_dir = domain_library_dir(cfg.domain, home=get_config_dir())
            try:
                ppc = run_parallel_ppc(
                    k=cfg.k,
                    base_tree=base_tree,
                    collect_payload=collect_payload,
                    work_dir=work_dir / "ppc",
                    improver=improver,
                    solver=solver,
                    always_on_char_cap=cfg.limits.always_on_char_cap,
                    reference_artifact_text=reference_text,
                    library_dir=library_dir,
                )
            except (ImproverValidationError, AssertionError, ValueError, TypeError) as exc:
                append_audit(
                    {"op": "kept_base", "reason": "ppc_failed", "detail": str(exc), "night_id": night_id},
                    self._root,
                )
                return NightResult(
                    outcome="kept_base",
                    detail=f"kept_base:{exc}",
                    dry_night=dry_night,
                    night_id=night_id,
                )

            evidence_dir = work_dir / "ppc" / "evidence"
            experience = improver.reflect(
                evidence_dir=evidence_dir,
                adopted_tree=ppc.adopted_tree,
                selected_label=ppc.selected_label,
            )
            if experience and experience.experience_md:
                store_experience(
                    cfg.domain,
                    ppc.adopted_tree,
                    experience.experience_md,
                    home=get_config_dir(),
                )

            after_fp = ""
            adopted = False
            if not dry_night:
                candidate = work_dir / "candidate"
                write_tree(candidate, ppc.adopted_tree)
                after_fp = adopt_tree(
                    candidate,
                    reason="night_ppc",
                    night_id=night_id,
                    mode=cfg.mode,
                    k=cfg.k,
                    root=self._root,
                )
                adopted = True

            return NightResult(
                outcome="completed",
                detail="completed",
                adopted=adopted,
                dry_night=dry_night,
                night_id=night_id,
                after_fp=after_fp,
            )
        finally:
            if acquired:
                self._lock.release()


def _select_artifacts(
    store: DigestStore,
    lookback_days: int,
    max_tasks: int,
) -> list[DigestArtifact]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    selected: list[DigestArtifact] = []
    for artifact in store.history(limit=max(50, max_tasks * 5)):
        generated = artifact.generated_at
        if generated.tzinfo is None:
            generated = generated.replace(tzinfo=timezone.utc)
        if generated >= cutoff:
            selected.append(artifact)
        if len(selected) >= max_tasks:
            break
    return selected


def _load_or_bootstrap_base_tree(root: Path) -> dict[str, Any]:
    active = active_tree_path(root)
    if active.is_dir():
        return load_tree(active)
    digest = load_config().digest
    return bootstrap_tree(
        digest.persona,
        list(digest.sections),
        digest.honorific,
    )


def _digest_sources() -> list[str]:
    digest = load_config().digest
    default_source_map = {
        "messages": [
            "gmail",
            "slack",
            "google_tasks",
            "imessage",
            "github_notifications",
        ],
        "calendar": ["gcalendar"],
        "whatsapp": ["whatsapp_desktop"],
        "health": ["oura", "apple_health"],
        "world": ["weather", "hackernews", "news_rss"],
        "music": ["spotify", "apple_music"],
    }
    sources: set[str] = set()
    for section in digest.sections:
        section_cfg = getattr(digest, section, None)
        if section_cfg is not None and getattr(section_cfg, "sources", None):
            sources.update(section_cfg.sources)
        else:
            sources.update(default_source_map.get(str(section).casefold(), []))
    collect_sources = [s for s in sources if s != "whatsapp_desktop"]
    return collect_sources or list(default_source_map["calendar"])


def _default_collect_fn() -> str:
    import openjarvis.connectors  # noqa: F401
    from openjarvis.tools.digest_collect import DigestCollectTool

    result = DigestCollectTool().execute(
        sources=_digest_sources(),
        hours_back=24,
    )
    return str(result.content or "")


def _default_solver() -> _Solver:
    complete = _default_complete_fn()

    def _solve(messages: list[dict[str, str]]) -> str:
        prompt = "\n\n".join(f"{m['role']}: {m['content']}" for m in messages)
        return complete(prompt).strip()

    return _solve


def _default_complete_fn() -> Callable[[str], str]:
    import openjarvis.engine  # noqa: F401
    from openjarvis.core.types import Message, Role
    from openjarvis.engine._discovery import get_engine

    config = load_config()
    resolved = get_engine(config, config.intelligence.preferred_engine or None)
    if resolved is None:
        raise RuntimeError("no inference engine available for harness2 night run")
    _, engine = resolved
    model = config.intelligence.default_model or None

    def complete(prompt: str) -> str:
        messages = [Message(role=Role.USER, content=prompt)]
        out = engine.generate(messages, model=model)
        return str(out.get("content", ""))

    return complete


def _default_improver() -> ImproverClient:
    cfg = load_config().learning.harness2
    complete = _default_complete_fn()
    local = LocalChatImprover(
        complete=complete,
        always_on_char_cap=cfg.limits.always_on_char_cap,
    )
    return ChannelSwitchingImprover(channel=cfg.improver.channel, local=local)