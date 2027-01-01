from openjarvis.jarvis_x.engine_bridge import EngineBridge
from openjarvis.jarvis_x.routing import TaskKind


class FakeEngine:
    def __init__(self, healthy=True):
        self.healthy = healthy

    def health(self):
        return self.healthy


def test_bridge_selects_local_engine_first():
    local, cloud = FakeEngine(), FakeEngine()
    result = EngineBridge({"local": local, "cloud": cloud}).select(
        TaskKind.CHAT, online=True
    )
    assert result.engine_key == "local"
    assert result.engine is local


def test_bridge_falls_back_to_cloud_when_local_is_unhealthy():
    cloud = FakeEngine()
    result = EngineBridge(
        {"local": FakeEngine(False), "cloud": cloud}
    ).select(TaskKind.CHAT, online=True)
    assert result.engine_key == "cloud"
    assert result.engine is cloud


def test_bridge_returns_unavailable_without_healthy_engines():
    result = EngineBridge({"local": FakeEngine(False)}).select(
        TaskKind.CHAT, online=False
    )
    assert result.engine is None
    assert result.engine_key is None
    assert result.decision.provider == "unavailable"


def test_bridge_does_not_route_web_research_to_cloud_offline():
    cloud = FakeEngine()
    result = EngineBridge({"cloud": cloud}).select(
        TaskKind.WEB_RESEARCH, online=False
    )
    assert result.engine is None
    assert result.decision.requires_internet is True


def test_bridge_handles_health_probe_errors():
    class BrokenEngine:
        def health(self):
            raise OSError("offline")

    result = EngineBridge({"local": BrokenEngine()}).select(
        TaskKind.CHAT, online=False
    )
    assert result.engine is None



def test_bridge_accepts_native_ollama_engine_key():
    local = FakeEngine()
    result = EngineBridge({"ollama": local}).select(TaskKind.CHAT, online=False)
    assert result.engine_key == "ollama"
    assert result.engine is local


def test_bridge_recognises_cloud_engine_by_attribute():
    class CloudEngine(FakeEngine):
        is_cloud = True

    cloud = CloudEngine()
    result = EngineBridge({"anthropic": cloud}).select(
        TaskKind.CHAT, online=True
    )
    assert result.engine_key == "anthropic"
    assert result.engine is cloud
