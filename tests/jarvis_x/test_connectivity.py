from openjarvis.jarvis_x.connectivity import Connectivity, classify_connectivity


def test_online_probe():
    assert classify_connectivity(probe_succeeded=True).status is Connectivity.ONLINE


def test_offline_probe():
    assert classify_connectivity(probe_succeeded=False).status is Connectivity.OFFLINE


def test_unknown_before_probe():
    assert classify_connectivity(probe_succeeded=None).status is Connectivity.UNKNOWN
