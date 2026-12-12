"""Photo tools — inspect, edit and describe existing image files.

* ``photo_info``     — size, format, colour mode and key EXIF fields (Pillow).
* ``photo_edit``     — resize, crop, rotate, flip, grayscale, brightness,
                       contrast, sharpness, saturation and format conversion,
                       written to a *new* file (Pillow). Originals are never
                       overwritten.
* ``photo_describe`` — send the image to a vision-capable model (for example
                       ``gemma3`` or ``qwen2.5vl`` on Ollama) and return its
                       answer.

All three honour ``[security] allowed_dirs`` and the sensitive-file policy,
the same way ``file_read`` and ``file_write`` do. Pillow is an optional
dependency: ``uv sync --extra media-photo``.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, List, Optional, Tuple

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import Message, Role, ToolResult
from openjarvis.tools._paths import resolve_allowed_dirs
from openjarvis.tools._stubs import BaseTool, ToolSpec

PHOTO_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
}

# Output formats Pillow writes, keyed by the extension the caller asks for.
_SAVE_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
    ".gif": "GIF",
    ".bmp": "BMP",
    ".tif": "TIFF",
    ".tiff": "TIFF",
}

_EXIF_FIELDS = (
    "Make",
    "Model",
    "LensModel",
    "DateTimeOriginal",
    "DateTime",
    "ExposureTime",
    "FNumber",
    "ISOSpeedRatings",
    "FocalLength",
    "Orientation",
    "Software",
)

_MAX_EDGE = 20_000  # refuse absurd output sizes
_PILLOW_MISSING = (
    "Pillow is not installed. Install it with: uv sync --extra media-photo"
)


def _load_pillow():
    try:
        from PIL import Image, ImageEnhance, ImageOps  # noqa: F401
    except ImportError:
        return None
    return Image


class _PhotoPathMixin:
    """Shared path resolution and policy checks."""

    _tool_name = ""

    def _init_paths(self, allowed_dirs: Optional[List[str]]) -> None:
        self._allowed_dirs = [
            Path(d).expanduser().resolve() for d in resolve_allowed_dirs(allowed_dirs)
        ]

    def _fail(self, message: str) -> ToolResult:
        return ToolResult(tool_name=self._tool_name, content=message, success=False)

    def _is_allowed(self, path: Path) -> bool:
        if not self._allowed_dirs:
            return True
        resolved = path.resolve()
        return any(
            resolved == d or resolved.is_relative_to(d) for d in self._allowed_dirs
        )

    def _resolve(self, raw: str) -> Path:
        path = Path(raw).expanduser()
        if not path.is_absolute() and self._allowed_dirs:
            path = self._allowed_dirs[0] / path
        return path

    def _check_input(self, raw: str) -> Tuple[Optional[Path], Optional[ToolResult]]:
        if not raw:
            return None, self._fail("No path provided.")
        path = self._resolve(raw)
        from openjarvis.security.file_policy import is_sensitive_file

        if is_sensitive_file(path):
            return None, self._fail(f"Access denied: {raw} is a sensitive file.")
        if path.suffix.lower() not in PHOTO_EXTENSIONS:
            return None, self._fail(
                f"Not a supported photo type: {raw}. "
                f"Supported: {', '.join(sorted(PHOTO_EXTENSIONS))}"
            )
        if not path.exists():
            return None, self._fail(f"File not found: {raw}")
        if not path.is_file():
            return None, self._fail(f"Not a file: {raw}")
        if not self._is_allowed(path):
            return None, self._fail(
                f"Access denied: {raw} is outside allowed directories."
            )
        return path, None


# ---------------------------------------------------------------------------
# photo_info
# ---------------------------------------------------------------------------


@ToolRegistry.register("photo_info")
class PhotoInfoTool(_PhotoPathMixin, BaseTool):
    """Report dimensions, format and camera metadata for a photo."""

    tool_id = "photo_info"
    _tool_name = "photo_info"

    def __init__(self, allowed_dirs: Optional[List[str]] = None) -> None:
        self._init_paths(allowed_dirs)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="photo_info",
            description=(
                "Inspect a photo file: width, height, format, colour mode, "
                "file size and camera EXIF data (camera, lens, exposure, date)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path to the image file.",
                    },
                },
                "required": ["path"],
            },
            category="media",
            required_capabilities=["file:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        path, error = self._check_input(params.get("path", ""))
        if error:
            return error
        Image = _load_pillow()
        if Image is None:
            return self._fail(_PILLOW_MISSING)
        try:
            with Image.open(path) as img:
                info = {
                    "path": str(path.resolve()),
                    "format": img.format,
                    "mode": img.mode,
                    "width": img.width,
                    "height": img.height,
                    "frames": getattr(img, "n_frames", 1),
                    "file_size_bytes": path.stat().st_size,
                }
                exif = _read_exif(img)
        except Exception as exc:
            return self._fail(f"Could not read image: {exc}")

        lines = [
            f"File: {info['path']}",
            f"Format: {info['format']}  Mode: {info['mode']}",
            f"Size: {info['width']} x {info['height']} px "
            f"({info['file_size_bytes']:,} bytes)",
        ]
        if info["frames"] > 1:
            lines.append(f"Frames: {info['frames']}")
        if exif:
            lines.append("EXIF:")
            lines.extend(f"  {k}: {v}" for k, v in exif.items())
        else:
            lines.append("EXIF: none")
        info["exif"] = exif
        return ToolResult(
            tool_name="photo_info",
            content="\n".join(lines),
            success=True,
            metadata=info,
        )


def _read_exif(img: Any) -> dict:
    try:
        from PIL import ExifTags

        raw = img.getexif()
    except Exception:
        return {}
    if not raw:
        return {}
    merged = dict(raw)
    try:  # camera settings live in the Exif sub-IFD
        merged.update(raw.get_ifd(ExifTags.IFD.Exif))
    except Exception:
        pass
    out: dict = {}
    for tag_id, value in merged.items():
        name = ExifTags.TAGS.get(tag_id, str(tag_id))
        if name in _EXIF_FIELDS:
            out[name] = str(value)
    return out


# ---------------------------------------------------------------------------
# photo_edit
# ---------------------------------------------------------------------------

_ENHANCERS = {
    "brightness": "Brightness",
    "contrast": "Contrast",
    "sharpness": "Sharpness",
    "saturation": "Color",
}


@ToolRegistry.register("photo_edit")
class PhotoEditTool(_PhotoPathMixin, BaseTool):
    """Apply basic edits to a photo and save the result as a new file."""

    tool_id = "photo_edit"
    _tool_name = "photo_edit"

    def __init__(self, allowed_dirs: Optional[List[str]] = None) -> None:
        self._init_paths(allowed_dirs)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="photo_edit",
            description=(
                "Edit a photo and save it as a NEW file (the original is never "
                "changed). Operations are applied in this order: auto_orient, "
                "crop, rotate, flip, resize, grayscale, brightness, contrast, "
                "saturation, sharpness. The output format follows the "
                "output_path extension (jpg, png, webp, ...)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Source image."},
                    "output_path": {
                        "type": "string",
                        "description": (
                            "Where to save the result. Must not already exist. "
                            "Default: '<name>_edited<ext>' next to the source."
                        ),
                    },
                    "auto_orient": {
                        "type": "boolean",
                        "description": "Rotate upright using EXIF orientation.",
                    },
                    "crop": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "[left, top, right, bottom] in pixels.",
                    },
                    "rotate": {
                        "type": "number",
                        "description": "Degrees counter-clockwise.",
                    },
                    "flip": {
                        "type": "string",
                        "enum": ["horizontal", "vertical"],
                    },
                    "width": {
                        "type": "integer",
                        "description": "Target width; keeps aspect if height omitted.",
                    },
                    "height": {
                        "type": "integer",
                        "description": "Target height; keeps aspect if width omitted.",
                    },
                    "grayscale": {"type": "boolean"},
                    "brightness": {
                        "type": "number",
                        "description": "1.0 = unchanged, 0.5 darker, 1.5 brighter.",
                    },
                    "contrast": {"type": "number", "description": "1.0 = unchanged."},
                    "saturation": {
                        "type": "number",
                        "description": "1.0 = unchanged, 0 = black and white.",
                    },
                    "sharpness": {"type": "number", "description": "1.0 = unchanged."},
                    "quality": {
                        "type": "integer",
                        "description": "JPEG/WebP quality 1-100. Default 90.",
                    },
                },
                "required": ["path"],
            },
            category="media",
            required_capabilities=["file:read", "file:write"],
        )

    def execute(self, **params: Any) -> ToolResult:
        src, error = self._check_input(params.get("path", ""))
        if error:
            return error
        Image = _load_pillow()
        if Image is None:
            return self._fail(_PILLOW_MISSING)
        from PIL import ImageEnhance, ImageOps

        out_raw = params.get("output_path") or str(
            src.with_name(f"{src.stem}_edited{src.suffix}")
        )
        out = self._resolve(out_raw)
        ext = out.suffix.lower()
        if ext not in _SAVE_FORMATS:
            return self._fail(f"Unsupported output type: {out_raw}")
        from openjarvis.security.file_policy import is_sensitive_file

        if is_sensitive_file(out):
            return self._fail(f"Access denied: {out_raw} is a sensitive file.")
        if not self._is_allowed(out) or not self._is_allowed(out.parent):
            return self._fail(
                f"Access denied: {out_raw} is outside allowed directories."
            )
        if out.exists():
            return self._fail(
                f"Output already exists: {out_raw}. Choose a new output_path."
            )
        if not out.parent.is_dir():
            return self._fail(f"Output folder does not exist: {out.parent}")

        applied: List[str] = []
        try:
            with Image.open(src) as opened:
                img = opened.copy()

            if params.get("auto_orient"):
                img = ImageOps.exif_transpose(img)
                applied.append("auto_orient")

            crop = params.get("crop")
            if crop:
                if len(crop) != 4:
                    return self._fail("crop needs [left, top, right, bottom].")
                left, top, right, bottom = (int(v) for v in crop)
                if not (
                    0 <= left < right <= img.width and 0 <= top < bottom <= img.height
                ):
                    return self._fail(
                        f"crop box {crop} is outside the image "
                        f"({img.width}x{img.height})."
                    )
                img = img.crop((left, top, right, bottom))
                applied.append(f"crop {crop}")

            rotate = params.get("rotate")
            if rotate:
                img = img.rotate(float(rotate), expand=True)
                applied.append(f"rotate {rotate}")

            flip = params.get("flip")
            if flip == "horizontal":
                img = ImageOps.mirror(img)
                applied.append("flip horizontal")
            elif flip == "vertical":
                img = ImageOps.flip(img)
                applied.append("flip vertical")
            elif flip:
                return self._fail("flip must be 'horizontal' or 'vertical'.")

            width, height = params.get("width"), params.get("height")
            if width or height:
                w = int(width) if width else round(img.width * int(height) / img.height)
                h = (
                    int(height)
                    if height
                    else round(img.height * int(width) / img.width)
                )
                if not (0 < w <= _MAX_EDGE and 0 < h <= _MAX_EDGE):
                    return self._fail(f"Invalid size {w}x{h}.")
                img = img.resize((w, h), Image.LANCZOS)
                applied.append(f"resize {w}x{h}")

            if params.get("grayscale"):
                img = ImageOps.grayscale(img)
                applied.append("grayscale")

            for key in ("brightness", "contrast", "saturation", "sharpness"):
                factor = params.get(key)
                if factor is None or float(factor) == 1.0:
                    continue
                factor = float(factor)
                if not 0 <= factor <= 5:
                    return self._fail(f"{key} must be between 0 and 5.")
                if key == "saturation" and img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGB")
                img = getattr(ImageEnhance, _ENHANCERS[key])(img).enhance(factor)
                applied.append(f"{key} {factor}")

            fmt = _SAVE_FORMATS[ext]
            save_kwargs: dict = {}
            if fmt == "JPEG":
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                save_kwargs["quality"] = int(params.get("quality") or 90)
            elif fmt == "WEBP":
                save_kwargs["quality"] = int(params.get("quality") or 90)
            img.save(out, format=fmt, **save_kwargs)
        except Exception as exc:
            return self._fail(f"Edit failed: {exc}")

        summary = ", ".join(applied) if applied else "no changes (format copy)"
        return ToolResult(
            tool_name="photo_edit",
            content=(
                f"Saved {out.resolve()} ({img.width}x{img.height}, {fmt}). "
                f"Applied: {summary}."
            ),
            success=True,
            metadata={
                "source": str(src.resolve()),
                "output_path": str(out.resolve()),
                "width": img.width,
                "height": img.height,
                "operations": applied,
            },
        )


# ---------------------------------------------------------------------------
# photo_describe
# ---------------------------------------------------------------------------

_VISION_MAX_EDGE = 1024


def _image_bytes_for_vision(path: Path) -> bytes:
    """Return the image as JPEG no larger than ``_VISION_MAX_EDGE`` px.

    Vision models spend time in proportion to image size, so a 12-megapixel
    photo is shrunk first. Without Pillow, or for a small image, the original
    bytes are sent unchanged.
    """
    raw = path.read_bytes()
    Image = _load_pillow()
    if Image is None:
        return raw
    import io

    try:
        with Image.open(io.BytesIO(raw)) as img:
            if max(img.size) <= _VISION_MAX_EDGE:
                return raw
            from PIL import ImageOps

            small = ImageOps.exif_transpose(img).convert("RGB")
            small.thumbnail((_VISION_MAX_EDGE, _VISION_MAX_EDGE), Image.LANCZOS)
            buf = io.BytesIO()
            small.save(buf, format="JPEG", quality=90)
            return buf.getvalue()
    except Exception:
        return raw


_DEFAULT_QUESTION = (
    "Describe this photo in detail: subject, composition, lighting, colours, "
    "mood, and any technical problems (blur, noise, exposure, tilt)."
)


@ToolRegistry.register("photo_describe")
class PhotoDescribeTool(_PhotoPathMixin, BaseTool):
    """Ask a vision-capable model about a photo."""

    tool_id = "photo_describe"
    _tool_name = "photo_describe"

    def __init__(
        self,
        engine: Any = None,
        *,
        model: str = "",
        allowed_dirs: Optional[List[str]] = None,
    ) -> None:
        self._engine = engine
        self._model = model
        self._init_paths(allowed_dirs)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="photo_describe",
            description=(
                "Look at a photo with a vision model and answer a question "
                "about it (default: a full description plus technical issues). "
                "Needs a vision-capable model such as gemma3 or qwen2.5vl."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Image to look at."},
                    "question": {
                        "type": "string",
                        "description": "What to ask about the image.",
                    },
                    "model": {
                        "type": "string",
                        "description": (
                            "Vision model to use, e.g. 'gemma3'. "
                            "Default: the configured default model."
                        ),
                    },
                },
                "required": ["path"],
            },
            category="media",
            required_capabilities=["file:read"],
            # Vision models on CPU can take minutes per image.
            timeout_seconds=300.0,
        )

    def _resolve_engine(self, model: str) -> Tuple[Any, str]:
        if self._engine is not None:
            return self._engine, model or self._model
        from openjarvis.core.config import load_config
        from openjarvis.engine._discovery import get_engine

        config = load_config()
        model = model or self._model or config.intelligence.default_model
        found = get_engine(config, model=model or None)
        if found is None:
            return None, model
        self._engine = found[1]
        return self._engine, model

    def execute(self, **params: Any) -> ToolResult:
        path, error = self._check_input(params.get("path", ""))
        if error:
            return error
        engine, model = self._resolve_engine(params.get("model") or "")
        if engine is None:
            return self._fail(
                "No inference engine is running. Start one (for example "
                "Ollama) and pull a vision model such as gemma3."
            )
        if not model:
            return self._fail(
                "No vision model configured. Pass model, or set "
                "[intelligence] default_model to a vision model such as gemma3."
            )
        try:
            encoded = base64.b64encode(_image_bytes_for_vision(path)).decode("ascii")
        except OSError as exc:
            return self._fail(f"Could not read image: {exc}")

        question = params.get("question") or _DEFAULT_QUESTION
        message = Message(role=Role.USER, content=question)
        message.images = [encoded]
        try:
            result = engine.generate([message], model=model)
        except Exception as exc:
            return self._fail(f"Vision model error: {exc}")
        content = (result or {}).get("content", "")
        if not content:
            return self._fail(
                f"Model '{model}' returned nothing. It may not support images."
            )
        return ToolResult(
            tool_name="photo_describe",
            content=content,
            success=True,
            usage=(result or {}).get("usage", {}),
            metadata={"path": str(path.resolve()), "model": model},
        )


__all__ = ["PhotoDescribeTool", "PhotoEditTool", "PhotoInfoTool", "PHOTO_EXTENSIONS"]
