import base64

import pytest

from openjarvis.jarvis_x.engine_bridge import EngineBridge
from openjarvis.jarvis_x.vision import LocalVisionAnalyzer, VisionUnavailable


_PNG = b"\\x89PNG\\r\\n\\x1a\\n" + b"test-image-data"


class FakeEngine:
    is_cloud = False

    def __init__(self, content="A desktop with a terminal window."):
        self.content = content
        self.calls = []

    def health(self):
        return True

    def generate(self, messages, *, model, temperature=0.7, max_tokens=1024, **kwargs):
        self.calls.append((messages, model, temperature, max_tokens))
        return {"content": self.content}


def test_analyzer_uses_local_engine_and_attaches_image():
    engine = FakeEngine()
    analyzer = LocalVisionAnalyzer(EngineBridge({"ollama": engine}), model="qwen2.5vl:3b")
    observation = analyzer.analyze(_PNG)

    assert observation.description == "A desktop with a terminal window."
    assert observation.engine_key == "ollama"
    assert observation.model == "qwen2.5vl:3b"
    message = engine.calls[0][0][0]
    assert message.images == [base64.b64encode(_PNG).decode("ascii")]


def test_analyzer_never_selects_cloud_for_screenshot():
    cloud = FakeEngine()
    cloud.is_cloud = True
    analyzer = LocalVisionAnalyzer(EngineBridge({"cloud": cloud}), model="vision-model")

    with pytest.raises(VisionUnavailable, match="local inference engine"):
        analyzer.analyze(_PNG)

    assert cloud.calls == []


def test_analyzer_accepts_base64_png():
    engine = FakeEngine()
    analyzer = LocalVisionAnalyzer(EngineBridge({"local": engine}), model="vision-model")
    result = analyzer.analyze(base64.b64encode(_PNG).decode("ascii"))
    assert result.description


@pytest.mark.parametrize("image", [b"", b"not-an-image", "not-base64", 123])
def test_analyzer_rejects_invalid_images(image):
    analyzer = LocalVisionAnalyzer(EngineBridge({"local": FakeEngine()}), model="vision-model")
    with pytest.raises((TypeError, ValueError)):
        analyzer.analyze(image)


def test_analyzer_rejects_invalid_model_and_prompt():
    with pytest.raises(ValueError, match="model"):
        LocalVisionAnalyzer(EngineBridge({}), model=" ")
    analyzer = LocalVisionAnalyzer(EngineBridge({"local": FakeEngine()}), model="vision-model")
    with pytest.raises(ValueError, match="prompt"):
        analyzer.analyze(_PNG, prompt="")
