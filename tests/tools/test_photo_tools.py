"""Tests for the photo_info, photo_edit and photo_describe tools."""

from __future__ import annotations

import base64

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

from openjarvis.core.registry import ToolRegistry  # noqa: E402
from openjarvis.tools.photo_tools import (  # noqa: E402
    PhotoDescribeTool,
    PhotoEditTool,
    PhotoInfoTool,
)


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "sample.jpg"
    img = Image.new("RGB", (400, 200), (120, 80, 40))
    exif = Image.Exif()
    exif[0x010F] = "TestCam"  # Make
    exif[0x0110] = "Model X"  # Model
    img.save(path, format="JPEG", exif=exif)
    return path


def _register_photo_tools():
    # conftest clears registries between tests; re-run the decorators.
    import importlib

    import openjarvis.tools.photo_tools as mod

    importlib.reload(mod)


def test_tools_registered():
    _register_photo_tools()
    for name in ("photo_info", "photo_edit", "photo_describe"):
        assert ToolRegistry.contains(name)


class TestPhotoInfo:
    def test_reports_size_and_exif(self, photo):
        result = PhotoInfoTool(allowed_dirs=[]).execute(path=str(photo))
        assert result.success, result.content
        assert result.metadata["width"] == 400
        assert result.metadata["height"] == 200
        assert result.metadata["format"] == "JPEG"
        assert result.metadata["exif"]["Make"] == "TestCam"
        assert "400 x 200" in result.content

    def test_missing_file(self, tmp_path):
        result = PhotoInfoTool(allowed_dirs=[]).execute(path=str(tmp_path / "x.png"))
        assert not result.success
        assert "not found" in result.content

    def test_rejects_non_image(self, tmp_path):
        p = tmp_path / "notes.txt"
        p.write_text("hi")
        result = PhotoInfoTool(allowed_dirs=[]).execute(path=str(p))
        assert not result.success
        assert "Not a supported photo type" in result.content

    def test_outside_allowed_dirs(self, photo, tmp_path_factory):
        other = tmp_path_factory.mktemp("elsewhere")
        result = PhotoInfoTool(allowed_dirs=[str(other)]).execute(path=str(photo))
        assert not result.success
        assert "outside allowed" in result.content


class TestPhotoEdit:
    def test_resize_keeps_aspect_and_writes_new_file(self, photo):
        result = PhotoEditTool(allowed_dirs=[]).execute(path=str(photo), width=100)
        assert result.success, result.content
        out = photo.with_name("sample_edited.jpg")
        assert out.exists()
        with Image.open(out) as img:
            assert img.size == (100, 50)
        with Image.open(photo) as original:
            assert original.size == (400, 200)

    def test_crop_rotate_grayscale_convert(self, photo, tmp_path):
        out = tmp_path / "out.png"
        result = PhotoEditTool(allowed_dirs=[]).execute(
            path=str(photo),
            output_path=str(out),
            crop=[0, 0, 200, 100],
            rotate=90,
            grayscale=True,
        )
        assert result.success, result.content
        with Image.open(out) as img:
            assert img.format == "PNG"
            assert img.size == (100, 200)
            assert img.mode == "L"
        assert result.metadata["operations"][0] == "crop [0, 0, 200, 100]"

    def test_brightness_changes_pixels(self, photo, tmp_path):
        out = tmp_path / "bright.jpg"
        result = PhotoEditTool(allowed_dirs=[]).execute(
            path=str(photo), output_path=str(out), brightness=1.5
        )
        assert result.success, result.content
        with Image.open(out) as img:
            assert img.getpixel((10, 10))[0] > 150

    def test_refuses_to_overwrite(self, photo):
        result = PhotoEditTool(allowed_dirs=[]).execute(
            path=str(photo), output_path=str(photo), width=10
        )
        assert not result.success
        assert "already exists" in result.content

    def test_bad_crop(self, photo):
        result = PhotoEditTool(allowed_dirs=[]).execute(
            path=str(photo), crop=[0, 0, 9999, 10]
        )
        assert not result.success
        assert "outside" in result.content

    def test_output_outside_allowed_dirs(self, photo, tmp_path_factory):
        other = tmp_path_factory.mktemp("elsewhere")
        tool = PhotoEditTool(allowed_dirs=[str(photo.parent)])
        result = tool.execute(path=str(photo), output_path=str(other / "o.jpg"))
        assert not result.success
        assert "outside allowed" in result.content


class _FakeEngine:
    def __init__(self, reply="A brown rectangle."):
        self.reply = reply
        self.calls = []

    def generate(self, messages, model=None, **kwargs):
        self.calls.append((messages, model))
        return {"content": self.reply, "usage": {"total_tokens": 7}}


class TestPhotoDescribe:
    def test_sends_image_to_engine(self, photo):
        engine = _FakeEngine()
        tool = PhotoDescribeTool(engine, model="gemma3", allowed_dirs=[])
        result = tool.execute(path=str(photo), question="What colour?")
        assert result.success, result.content
        assert result.content == "A brown rectangle."
        messages, model = engine.calls[0]
        assert model == "gemma3"
        assert messages[0].content == "What colour?"
        assert messages[0].images == [
            base64.b64encode(photo.read_bytes()).decode("ascii")
        ]

    def test_large_image_is_downscaled(self, tmp_path):
        big = tmp_path / "big.png"
        Image.new("RGB", (3000, 1500), (10, 20, 30)).save(big)
        engine = _FakeEngine()
        tool = PhotoDescribeTool(engine, model="m", allowed_dirs=[])
        assert tool.execute(path=str(big)).success
        import io

        sent = base64.b64decode(engine.calls[0][0][0].images[0])
        with Image.open(io.BytesIO(sent)) as img:
            assert img.size == (1024, 512)
        assert tool.spec.timeout_seconds >= 300

    def test_model_param_overrides(self, photo):
        engine = _FakeEngine()
        tool = PhotoDescribeTool(engine, model="qwen3", allowed_dirs=[])
        tool.execute(path=str(photo), model="qwen2.5vl")
        assert engine.calls[0][1] == "qwen2.5vl"

    def test_empty_reply_is_failure(self, photo):
        tool = PhotoDescribeTool(_FakeEngine(reply=""), model="m", allowed_dirs=[])
        result = tool.execute(path=str(photo))
        assert not result.success
        assert "may not support images" in result.content


def test_photo_engineer_template():
    import importlib

    from openjarvis.templates.agent_templates import discover_templates

    _register_photo_tools()
    import openjarvis.tools.image_tool as image_mod

    importlib.reload(image_mod)
    tpl = {t.name: t for t in discover_templates()}["photo-engineer"]
    assert tpl.agent_type == "orchestrator"
    for name in ("photo_info", "photo_edit", "photo_describe", "image_generate"):
        assert name in tpl.tools
        assert ToolRegistry.contains(name)
