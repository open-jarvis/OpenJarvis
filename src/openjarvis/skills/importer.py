"""SkillImporter — install ResolvedSkill instances into ~/.openjarvis/skills/.

Steps performed by ``import_skill``:

1. Parse the source SKILL.md through SkillParser (strict + tolerant).
2. Reject symlinks in directories that would be copied into the install.
3. Translate tool references in the markdown body via ToolTranslator.
4. Decide on scripts (default-skip; opt-in via with_scripts=True).
5. Write to disk at <target_root>/<source>/<name>/:
   - translated SKILL.md
   - references/, assets/, templates/ (always copied)
   - scripts/ (only if approved)
   - .source metadata file
6. Return ImportResult with status, warnings, translated/missing tools.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List

import yaml

from openjarvis.core.paths import get_config_dir
from openjarvis.security.injection_scanner import InjectionScanner
from openjarvis.security.types import ThreatLevel
from openjarvis.skills.parser import SkillParser
from openjarvis.skills.security import (
    TrustTier,
    classify_trust_tier,
    has_dangerous_capabilities,
)
from openjarvis.skills.sources.base import ResolvedSkill
from openjarvis.skills.tool_translator import ToolTranslator

# Subdirectories of a skill that are always copied (never gated by --with-scripts)
COPIED_SUBDIRS = ("references", "assets", "templates")


@dataclass(slots=True)
class ImportResult:
    """Result of importing a single skill."""

    success: bool = True
    skipped: bool = False
    target_path: Path | None = None
    translated_tools: List[str] = field(default_factory=list)
    untranslated_tools: List[str] = field(default_factory=list)
    scripts_imported: bool = False
    warnings: List[str] = field(default_factory=list)
    trust_tier: TrustTier = TrustTier.UNREVIEWED
    dangerous_capabilities: List[str] = field(default_factory=list)
    injection_findings: List[str] = field(default_factory=list)
    requires_confirmation: bool = False


class SkillImporter:
    """Install resolved skills into the user skills directory."""

    def __init__(
        self,
        parser: SkillParser,
        tool_translator: ToolTranslator,
        target_root: Path | None = None,
    ) -> None:
        self._parser = parser
        self._translator = tool_translator
        if target_root is None:
            target_root = get_config_dir() / "skills"
        self._target_root = Path(target_root)
        self._injection_scanner = InjectionScanner()

    def import_skill(
        self,
        resolved: ResolvedSkill,
        *,
        with_scripts: bool = False,
        force: bool = False,
        confirm_dangerous: bool = False,
    ) -> ImportResult:
        """Install *resolved* into ``<target_root>/<source>/<name>/``.

        Returns an :class:`ImportResult` with status, paths, translated
        tools, untranslated tools, and warnings.
        """
        result = ImportResult()
        target_dir = self._target_root / resolved.source / resolved.name
        result.target_path = target_dir

        # Skip if already installed and force is False
        if target_dir.exists() and not force:
            result.skipped = True
            result.warnings.append(
                f"Skill already installed at {target_dir} (use force=True to overwrite)"
            )
            return result

        # 1. Parse source SKILL.md
        source_md = resolved.path / "SKILL.md"
        if not source_md.exists() and not source_md.is_symlink():
            source_md = resolved.path / "skill.md"
        if source_md.is_symlink():
            result.success = False
            result.warnings.append("Refusing to install a symlinked SKILL.md.")
            return result
        if not source_md.exists():
            result.success = False
            result.warnings.append(f"No SKILL.md found in {resolved.path}")
            return result

        try:
            source_text = source_md.read_text(encoding="utf-8")
            frontmatter, body = self._parse_skill_md(source_text)
            manifest = self._parser.parse_frontmatter(
                frontmatter, markdown_content=body
            )
        except Exception as exc:
            result.success = False
            result.warnings.append(f"Parse error: {exc}")
            return result

        # 1a. Classify trust and check for dangerous capabilities *before*
        # writing anything to disk. Everything the importer handles comes from
        # an external source (github/hermes/openclaw), so the BUNDLED and
        # WORKSPACE tiers never apply here, and no resolver verifies index
        # membership yet — a signature alone still classifies as UNREVIEWED.
        # Community skills get no special treatment just because they came
        # from a named source.
        result.trust_tier = classify_trust_tier(
            has_signature=bool(manifest.signature),
        )
        result.dangerous_capabilities = has_dangerous_capabilities(manifest)

        if result.dangerous_capabilities and result.trust_tier == TrustTier.UNREVIEWED:
            result.requires_confirmation = True
            if not confirm_dangerous:
                result.success = False
                result.warnings.append(
                    "Refusing to install: this unreviewed skill requests "
                    f"dangerous capabilities {result.dangerous_capabilities}. "
                    "Re-run with confirm_dangerous=True (or `--yes-dangerous` "
                    "on the CLI) only if you trust the source and have "
                    "reviewed what it does."
                )
                return result
            result.warnings.append(
                "Installed with dangerous capabilities "
                f"{result.dangerous_capabilities} — confirmed by caller. "
                "This skill can run shell commands, open network listeners, "
                "and/or write to the filesystem."
            )

        # 1b. Scan inbound SKILL.md for prompt-injection patterns before
        # writing anything to disk.
        if not self._check_injection(
            source_text, result, confirm_dangerous=confirm_dangerous
        ):
            return result

        # 2. Validate copied resources and translate tool references
        copied_subdirs = list(COPIED_SUBDIRS)
        if with_scripts:
            copied_subdirs.append("scripts")
        symlinks = [
            link
            for subdir in copied_subdirs
            for link in self._find_symlinks(resolved.path / subdir)
        ]
        if symlinks:
            names = ", ".join(
                str(link.relative_to(resolved.path)) for link in symlinks[:3]
            )
            if len(symlinks) > 3:
                names += f", and {len(symlinks) - 3} more"
            result.success = False
            result.warnings.append(
                "Refusing to install: skill contains symlinked entries in "
                f"copied directories ({names}). Imported skills must not "
                "read files outside their source package."
            )
            return result

        translated_body, untranslated = self._translator.translate_markdown(body)
        result.untranslated_tools = untranslated
        # Compute the list of translations actually applied
        applied: List[str] = []
        for ext, internal in self._translator._table.items():
            if ext in body and ext not in translated_body:
                applied.append(f"{ext}->{internal}")
        result.translated_tools = applied

        # 3. Write the target directory
        if target_dir.exists():
            shutil.rmtree(target_dir)
        target_dir.mkdir(parents=True)

        # 3a. Translated SKILL.md
        new_md = self._render_skill_md(frontmatter, translated_body)
        (target_dir / "SKILL.md").write_text(new_md, encoding="utf-8")

        # 3b. Always-copied subdirs
        for subdir in COPIED_SUBDIRS:
            src_sub = resolved.path / subdir
            if src_sub.exists():
                shutil.copytree(src_sub, target_dir / subdir)

        # 3c. Scripts (gated by with_scripts)
        scripts_src = resolved.path / "scripts"
        if scripts_src.exists() and with_scripts:
            shutil.copytree(scripts_src, target_dir / "scripts")
            result.scripts_imported = True
        elif scripts_src.exists():
            result.warnings.append(
                "Skipped scripts/ directory (use with_scripts=True to import)"
            )

        # 4. Write .source metadata
        self._write_source_metadata(target_dir, resolved, result)

        return result

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _check_injection(
        self,
        source_text: str,
        result: ImportResult,
        *,
        confirm_dangerous: bool,
    ) -> bool:
        """Scan inbound SKILL.md for prompt-injection patterns.

        Returns ``False`` when installation should be refused (unreviewed skill
        with HIGH/CRITICAL findings and ``confirm_dangerous=False``).
        """
        try:
            scan_result = self._injection_scanner.scan(source_text)
        except Exception as exc:
            result.success = False
            result.warnings.append(
                f"Refusing to install: skill scan failed ({type(exc).__name__})."
            )
            return False
        if scan_result.is_clean:
            return True

        result.injection_findings = [
            f"{f.threat_level.value}:{f.pattern_name}: {f.description}"
            for f in scan_result.findings
        ]
        summary = ", ".join(result.injection_findings[:3])
        if len(result.injection_findings) > 3:
            summary += f", and {len(result.injection_findings) - 3} more"

        high_or_critical = any(
            f.threat_level in (ThreatLevel.HIGH, ThreatLevel.CRITICAL)
            for f in scan_result.findings
        )
        if high_or_critical and result.trust_tier == TrustTier.UNREVIEWED:
            result.requires_confirmation = True
            if not confirm_dangerous:
                result.success = False
                result.warnings.append(
                    "Refusing to install: this unreviewed skill triggered "
                    f"prompt-injection findings ({summary}). "
                    "Re-run with confirm_dangerous=True (or `--yes-dangerous` "
                    "on the CLI) only if you trust the source and have "
                    "reviewed what it does."
                )
                return False
            result.warnings.append(
                f"Installed with prompt-injection findings ({summary}) "
                "— confirmed by caller."
            )
            return True

        result.warnings.append(
            f"Prompt-injection scan warnings ({summary}); review SKILL.md before use."
        )
        return True

    @staticmethod
    def _find_symlinks(root: Path) -> list[Path]:
        """Return symlinks below *root* without following them."""
        if not root.exists() and not root.is_symlink():
            return []
        if root.is_symlink():
            return [root]
        return [path for path in root.rglob("*") if path.is_symlink()]

    def _parse_skill_md(self, raw: str) -> tuple[dict, str]:
        """Parse the same SKILL.md text snapshot used by the scanner."""
        if not raw.startswith("---"):
            return {}, raw
        rest = raw[3:].lstrip("\n")
        end = rest.find("\n---")
        if end == -1:
            return {}, raw
        fm_text = rest[:end]
        body = rest[end + 4 :].lstrip("\n")
        try:
            fm = yaml.safe_load(fm_text)
            if not isinstance(fm, dict):
                fm = {}
        except yaml.YAMLError:
            fm = {}
        return fm, body

    def _render_skill_md(self, frontmatter: dict, body: str) -> str:
        """Re-serialize a SKILL.md file from frontmatter dict + body."""
        fm_text = yaml.safe_dump(frontmatter, sort_keys=False, default_flow_style=False)
        return f"---\n{fm_text}---\n\n{body}"

    def _write_source_metadata(
        self,
        target_dir: Path,
        resolved: ResolvedSkill,
        result: ImportResult,
    ) -> None:
        """Write the .source TOML provenance file."""
        installed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        translated_str = ", ".join(f'"{t}"' for t in result.translated_tools)
        missing_str = ", ".join(f'"{t}"' for t in result.untranslated_tools)
        scripts_lower = "true" if result.scripts_imported else "false"
        dangerous_str = ", ".join(f'"{c}"' for c in result.dangerous_capabilities)

        content = (
            f'source = "{resolved.source}:{resolved.name}"\n'
            f'commit = "{resolved.commit}"\n'
            f'category = "{resolved.category}"\n'
            f'installed_at = "{installed_at}"\n'
            f"translated_tools = [{translated_str}]\n"
            f"missing_tools = [{missing_str}]\n"
            f"scripts_imported = {scripts_lower}\n"
            f'trust_tier = "{result.trust_tier.value}"\n'
            f"dangerous_capabilities = [{dangerous_str}]\n"
        )
        (target_dir / ".source").write_text(content, encoding="utf-8")


__all__ = ["ImportResult", "SkillImporter"]
