"""Kokoro TTS backend — fully open-source, runs locally.

Requires the kokoro package: pip install kokoro
Falls back gracefully if not installed.

Kokoro v1.x supports multiple languages. Each language has its own
``KPipeline`` (the model loads language-specific G2P resources at init).
This backend lazily creates one pipeline per language code, derived from
the voice ID prefix per Kokoro's naming convention
``{lang_prefix}{gender}_{name}`` — e.g. ``zf_xiaoxiao`` is Mandarin
female (prefix ``z`` → ``lang_code="z"``).
"""

from __future__ import annotations

import builtins
import io
import logging
import sys
import threading
import types
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from openjarvis.core.registry import TTSRegistry
from openjarvis.speech.tts import TTSBackend, TTSResult

logger = logging.getLogger(__name__)

# Kokoro's voice-prefix → ``lang_code`` mapping. Keep this in sync with
# ``kokoro.pipeline.LANG_CODES``: Kokoro 0.9.x does not expose a Korean
# pipeline, even though Korean voice files have appeared in some catalogs.
_VOICE_PREFIX_TO_LANG: Dict[str, str] = {
    "a": "a",  # American English
    "b": "b",  # British English
    "z": "z",  # Mandarin Chinese
    "j": "j",  # Japanese
    "f": "f",  # French
    "i": "i",  # Italian
    "p": "p",  # Brazilian Portuguese
    "h": "h",  # Hindi
    "e": "e",  # Spanish
}

_DEFAULT_LANG_CODE = "a"
_DEFAULT_VOICE_ID = "af_heart"
# Passed explicitly: KModel and KPipeline both print a "Defaulting repo_id"
# warning to stdout when it is omitted, which lands mid-conversation in voice mode.
_KOKORO_REPO_ID = "hexgrad/Kokoro-82M"
_IMPORT_LOCK = threading.RLock()


def _import_kokoro() -> Any:
    """Import ``kokoro``, tolerating a spaCy install that cannot be loaded.

    ``kokoro.pipeline`` imports ``misaki.en`` -- and with it spaCy -- for every
    language, but only the English G2P (voices ``a*``/``b*``) uses spaCy.
    Windows Smart App Control, for one, can refuse to load spaCy's unsigned
    extension DLLs, which would otherwise take every Kokoro voice down with
    it. When spaCy is the culprit, stub it so espeak-based voices (e.g.
    ``pf_dora``) keep working; English pipelines then fail on first use.
    """
    # Serialize hook installation across backend instances. The replacement
    # module is visible only to this thread, never through sys.modules.
    with _IMPORT_LOCK:
        try:
            import kokoro
        except ImportError as exc:
            if exc.name == "kokoro" or sys.modules.get("spacy") is not None:
                raise
            try:
                import spacy  # noqa: F401
            except ImportError as spacy_exc:
                spacy_error = spacy_exc
            else:
                raise exc from None
            shim = types.ModuleType("spacy")
            owner = threading.get_ident()
            original_import = builtins.__import__
            active = True

            def fallback_import(name, globals=None, locals=None, fromlist=(), level=0):
                if (
                    active
                    and threading.get_ident() == owner
                    and name == "spacy"
                    and level == 0
                ):
                    return shim
                return original_import(name, globals, locals, fromlist, level)

            builtins.__import__ = fallback_import
            try:
                import kokoro
            finally:
                # misaki.en may retain the private shim for non-English use,
                # while unrelated threads always use the original importer.
                # Deactivate even if another hook retained this wrapper.
                active = False
                if builtins.__import__ is fallback_import:
                    builtins.__import__ = original_import
            kokoro._openjarvis_spacy_error = str(spacy_error)
            logger.warning(
                "spaCy unavailable (%s); English Kokoro voices disabled, "
                "other languages still work",
                spacy_error,
            )
        return kokoro


@TTSRegistry.register("kokoro")
class KokoroTTSBackend(TTSBackend):
    """Kokoro TTS — local open-source voice synthesis, multilingual."""

    backend_id = "kokoro"

    def __init__(
        self,
        *,
        model_path: str = "",
        device: str = "auto",
        max_cached_pipelines: int = 4,
    ) -> None:
        if max_cached_pipelines < 1:
            raise ValueError("max_cached_pipelines must be at least 1")
        self._model_path = model_path
        self._device = device
        self._max_cached_pipelines = max_cached_pipelines
        self._model: Any | None = None
        self._pipelines: OrderedDict[str, Any] = OrderedDict()
        # Pipeline creation and inference are both guarded: KPipeline is not
        # documented as thread-safe, and an LRU entry must not be evicted and
        # closed while another thread is still synthesizing with it.
        self._pipeline_lock = threading.RLock()

    @staticmethod
    def _parse_voice_spec(voice_id: str) -> Tuple[Optional[str], str]:
        """Split an optional ``{lang}:{voice_id}`` override into ``(lang_code, voice)``.

        Allows using a timbre from one language with another language's
        pronunciation pipeline (e.g. ``"p:bm_george"`` runs the Portuguese
        pipeline with the British male timbre ``bm_george``).
        """
        if ":" not in voice_id:
            return None, voice_id
        prefix, _, timbre = voice_id.partition(":")
        lang = _VOICE_PREFIX_TO_LANG.get(prefix.strip().lower())
        resolved_voice = timbre.strip()
        if not lang or not resolved_voice:
            raise ValueError(
                f"Invalid Kokoro voice specification {voice_id!r}; expected "
                f"'<lang>:<voice_id>' with lang in {sorted(_VOICE_PREFIX_TO_LANG)}"
            )
        return lang, resolved_voice

    @classmethod
    def _lang_for_voice(cls, voice_id: str) -> str:
        """Return the Kokoro ``lang_code`` for a voice ID.

        Supports explicit ``{lang}:{voice_id}`` overrides as well as Kokoro's
        ``{lang}{gender}_{name}`` prefix convention (e.g. ``z`` for Mandarin
        in ``zf_xiaoxiao``). Falls back to American English if the prefix is
        unknown.
        """
        if not voice_id:
            return _DEFAULT_LANG_CODE
        if ":" in voice_id:
            explicit_lang, _ = cls._parse_voice_spec(voice_id)
            if explicit_lang is not None:
                return explicit_lang
        return _VOICE_PREFIX_TO_LANG.get(voice_id[:1], _DEFAULT_LANG_CODE)

    def _ensure_pipeline(self, lang_code: str) -> Any:
        """Lazily create and retain a bounded LRU of language pipelines."""
        with self._pipeline_lock:
            pipeline = self._pipelines.get(lang_code)
            if pipeline is not None:
                self._pipelines.move_to_end(lang_code)
                return pipeline
            try:
                kokoro = _import_kokoro()
                KPipeline = kokoro.KPipeline
            except ImportError as exc:
                raise RuntimeError(
                    "kokoro package not installed. Install with: pip install kokoro"
                ) from exc
            if lang_code in {"a", "b"} and getattr(
                kokoro, "_openjarvis_spacy_error", None
            ):
                raise RuntimeError(
                    "English Kokoro voices require a working spaCy installation: "
                    f"{kokoro._openjarvis_spacy_error}"
                )
            try:
                # KModel is language-blind and is by far the heaviest part of
                # Kokoro. Reuse one model across every language pipeline.
                model = self._ensure_model()
                try:
                    pipeline = KPipeline(
                        lang_code=lang_code,
                        repo_id=_KOKORO_REPO_ID,
                        model=model,
                    )
                except SystemExit as exc:
                    # spaCy can call sys.exit if its language model download fails.
                    # A voice setup failure must not take down the server.
                    raise RuntimeError(
                        f"Kokoro pipeline setup exited for lang_code={lang_code!r} "
                        f"(exit code: {exc.code})"
                    ) from exc
            except ImportError as exc:
                # Kokoro loads language-specific G2P resources at init time and
                # several languages need extra dependencies that aren't pulled in
                # by the base ``kokoro`` package. The known cases:
                #   z (Mandarin) → misaki.zh (jieba / pypinyin / ordered-set)
                #   j (Japanese) → misaki.ja (fugashi / unidic-lite)
                # Translate the cryptic ``ordered_set``/``fugashi`` ImportError
                # into a one-line install hint so the user isn't left guessing.
                hints = {
                    "z": 'pip install "misaki[zh]"',
                    "j": 'pip install "misaki[ja]"',
                }
                hint = hints.get(
                    lang_code,
                    f'extra phoneme deps for lang_code="{lang_code}" (see Kokoro docs)',
                )
                raise RuntimeError(
                    f"Kokoro lang_code={lang_code!r} requires extra dependencies. "
                    f"Try: {hint}. Original error: {exc}"
                ) from exc

            self._pipelines[lang_code] = pipeline
            if len(self._pipelines) > self._max_cached_pipelines:
                _, evicted = self._pipelines.popitem(last=False)
                self._cleanup_pipeline(evicted)
            return pipeline

    def _ensure_model(self) -> Any:
        """Load the configured Kokoro model once and move it to the device."""
        if self._model is not None:
            return self._model

        try:
            KModel = _import_kokoro().KModel
        except ImportError as exc:
            raise RuntimeError(
                "kokoro package not installed. Install with: pip install kokoro"
            ) from exc

        device = self._device
        if device == "auto":
            # A real Kokoro install always brings torch. Keeping this fallback
            # makes dependency probes and lightweight mocked tests graceful.
            try:
                import torch
            except ImportError:
                device = "cpu"
            else:
                if torch.cuda.is_available():
                    device = "cuda"
                elif getattr(torch.backends, "mps", None) is not None and (
                    torch.backends.mps.is_available()
                ):
                    device = "mps"
                else:
                    device = "cpu"

        model_kwargs: Dict[str, Any] = {"repo_id": _KOKORO_REPO_ID}
        if self._model_path:
            model_kwargs["model"] = self._model_path
        try:
            self._model = KModel(**model_kwargs).to(device).eval()
        except RuntimeError as exc:
            raise RuntimeError(
                f"Failed to initialize Kokoro on device {device!r}: {exc}"
            ) from exc
        return self._model

    @staticmethod
    def _cleanup_pipeline(pipeline: Any) -> None:
        """Release resources exposed by a pipeline implementation, if any."""
        close = getattr(pipeline, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # pragma: no cover - third-party cleanup is best effort
                pass

    def close(self) -> None:
        """Release every cached pipeline and clear the cache."""
        with self._pipeline_lock:
            pipelines = list(self._pipelines.values())
            self._pipelines.clear()
            for pipeline in pipelines:
                self._cleanup_pipeline(pipeline)
            self._model = None

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str = _DEFAULT_VOICE_ID,
        speed: float = 1.0,
        output_format: str = "wav",
        lang_code: Optional[str] = None,
    ) -> TTSResult:
        import numpy as np
        import soundfile as sf

        explicit_lang, resolved_voice = self._parse_voice_spec(voice_id)
        if lang_code is not None:
            resolved_lang = _VOICE_PREFIX_TO_LANG.get(lang_code.strip().lower())
            if resolved_lang is None:
                raise ValueError(
                    f"Unsupported Kokoro lang_code {lang_code!r}; expected one of "
                    f"{sorted(_VOICE_PREFIX_TO_LANG)}"
                )
        else:
            resolved_lang = explicit_lang or self._lang_for_voice(resolved_voice)

        with self._pipeline_lock:
            pipeline = self._ensure_pipeline(resolved_lang)
            samples = []
            for _, _, audio in pipeline(text, voice=resolved_voice, speed=speed):
                samples.append(audio)

        if not samples:
            return TTSResult(
                audio=b"",
                format=output_format,
                voice_id=voice_id,
                metadata={"backend": "kokoro", "lang_code": resolved_lang},
            )

        combined = np.concatenate(samples)
        buf = io.BytesIO()
        sf.write(buf, combined, 24000, format=output_format.upper())
        buf.seek(0)

        return TTSResult(
            audio=buf.read(),
            format=output_format,
            voice_id=voice_id,
            sample_rate=24000,
            duration_seconds=len(combined) / 24000,
            metadata={"backend": "kokoro", "lang_code": resolved_lang},
        )

    def available_voices(self) -> List[str]:
        # Curated subset of Kokoro v1.x voices. The full catalog is larger;
        # the list here covers the languages OpenJarvis users most commonly
        # ask for and avoids voice IDs that have changed across Kokoro
        # releases.
        return [
            # American English
            "af_heart",
            "af_bella",
            "af_nicole",
            "af_sarah",
            "af_sky",
            "am_adam",
            "am_michael",
            # British English
            "bf_emma",
            "bf_isabella",
            "bm_george",
            "bm_lewis",
            # Mandarin Chinese
            "zf_xiaobei",
            "zf_xiaoni",
            "zf_xiaoxiao",
            "zf_xiaoyi",
            "zm_yunjian",
            "zm_yunxi",
            "zm_yunxia",
            "zm_yunyang",
            # Japanese
            "jf_alpha",
            "jf_gongitsune",
            "jm_kumo",
        ]

    def health(self) -> bool:
        # Check the shared model, not the English pipeline: language-specific
        # G2P problems surface at synthesis time for the voice actually used.
        # Use the same lock as synthesis so concurrent health probes cannot
        # allocate duplicate model weights or race with close().
        with self._pipeline_lock:
            try:
                self._ensure_model()
                return True
            except RuntimeError:
                return False
