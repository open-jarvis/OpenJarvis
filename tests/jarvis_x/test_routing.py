from openjarvis.jarvis_x.routing import ModelRouter, TaskKind


def test_offline_chat_uses_local_model():
    decision = ModelRouter(local_available=True, cloud_available=True).decide(
        TaskKind.CHAT, online=False
    )
    assert decision.provider == "local"


def test_web_research_reports_offline_limitation():
    decision = ModelRouter(local_available=True, cloud_available=True).decide(
        TaskKind.WEB_RESEARCH, online=False
    )
    assert decision.provider == "local"
    assert decision.requires_internet is True
    assert "offline" in decision.reason.lower()


def test_cloud_fallback_when_local_unavailable():
    decision = ModelRouter(
        local_available=False, cloud_available=True, prefer_local=True
    ).decide(TaskKind.CHAT, online=True)
    assert decision.provider == "cloud"


def test_unavailable_when_no_provider_exists():
    decision = ModelRouter(local_available=False, cloud_available=False).decide(
        TaskKind.CHAT, online=False
    )
    assert decision.provider == "unavailable"
