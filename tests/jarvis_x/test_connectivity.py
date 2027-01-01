import httpx
import pytest

from openjarvis.jarvis_x import connectivity
from openjarvis.jarvis_x.connectivity import Connectivity, classify_connectivity, probe_connectivity


def test_online_probe():
    assert classify_connectivity(probe_succeeded=True).status is Connectivity.ONLINE


def test_offline_probe():
    assert classify_connectivity(probe_succeeded=False).status is Connectivity.OFFLINE


def test_unknown_before_probe():
    assert classify_connectivity(probe_succeeded=None).status is Connectivity.UNKNOWN


def test_real_probe_reports_online(monkeypatch):
    monkeypatch.setattr(connectivity.httpx, "get", lambda *args, **kwargs: httpx.Response(204))
    result = probe_connectivity()
    assert result.status is Connectivity.ONLINE
    assert result.checked_at is not None


def test_real_probe_reports_offline_on_transport_error(monkeypatch):
    def fail(*args, **kwargs):
        raise httpx.ConnectError("network unavailable")
    monkeypatch.setattr(connectivity.httpx, "get", fail)
    assert probe_connectivity().status is Connectivity.OFFLINE


@pytest.mark.parametrize("url", ["http://example.com", "not-a-url", ""])
def test_probe_rejects_non_https_or_invalid_urls(url):
    with pytest.raises(ValueError):
        probe_connectivity(url=url)


@pytest.mark.parametrize("timeout", [0, -1, 10.1])
def test_probe_rejects_unsafe_timeout(timeout):
    with pytest.raises(ValueError):
        probe_connectivity(timeout=timeout)
