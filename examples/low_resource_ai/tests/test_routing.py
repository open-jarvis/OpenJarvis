"""Unit tests for privacy-first low-resource routing."""

from types import SimpleNamespace

import pytest

from examples.low_resource_ai.routing import choose_route


def ctx(score=0.1, code=False, math=False, reasoning=False, length=20):
    return SimpleNamespace(
        complexity_score=score,
        has_code=code,
        has_math=math,
        has_reasoning=reasoning,
        query_length=length,
    )


def test_auto_defaults_to_local_without_cloud_consent():
    result = choose_route(ctx(score=0.9, code=True), allow_cloud=False)
    assert result.route == "local"
    assert "disabled" in result.reason


def test_simple_request_uses_local_when_cloud_is_allowed():
    result = choose_route(ctx(score=0.1), allow_cloud=True)
    assert result.route == "local"


def test_complex_reasoning_can_use_cloud_after_opt_in():
    result = choose_route(ctx(score=0.8, reasoning=True), allow_cloud=True)
    assert result.route == "cloud"


def test_code_can_use_cloud_after_opt_in():
    result = choose_route(ctx(score=0.4, code=True), allow_cloud=True)
    assert result.route == "cloud"


def test_long_context_can_use_cloud_after_opt_in():
    result = choose_route(ctx(score=0.3, length=2500), allow_cloud=True)
    assert result.route == "cloud"


def test_medium_request_stays_local():
    result = choose_route(ctx(score=0.4), allow_cloud=True)
    assert result.route == "local"


def test_explicit_local_never_routes_to_cloud():
    result = choose_route(
        ctx(score=1.0, code=True, reasoning=True),
        requested_route="local",
        allow_cloud=True,
    )
    assert result.route == "local"


def test_explicit_cloud_requires_consent():
    with pytest.raises(PermissionError, match="--allow-cloud"):
        choose_route(ctx(score=0.9), requested_route="cloud", allow_cloud=False)


def test_explicit_cloud_works_after_consent():
    result = choose_route(ctx(), requested_route="cloud", allow_cloud=True)
    assert result.route == "cloud"
