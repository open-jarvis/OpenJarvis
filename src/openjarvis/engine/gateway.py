"""Generic OpenAI-compatible cloud gateway engine.

Not every cloud endpoint is one of the provider-specific engines in this
package. API aggregators, corporate proxies, self-hosted routers and
private gateways all speak the OpenAI ``/v1/chat/completions`` API while
having no dedicated engine here. This engine addresses such an endpoint
directly:

* base URL — ``[engine.gateway] host`` in ``config.toml`` or the
  ``GATEWAY_HOST`` environment variable;
* bearer token — ``GATEWAY_API_KEY`` (or ``OPENAI_API_KEY``). The token is
  never written to the config file.

The engine is always treated as a cloud backend: it is never selected as
a local fallback, and when no host is configured it simply is not
discovered, so the rest of the agent keeps working on local models.

A trailing ``/v1`` on the configured URL is stripped, because the engine
appends the API prefix itself.
"""

from __future__ import annotations

import os

from openjarvis.core.registry import EngineRegistry
from openjarvis.engine._base import EngineConnectionError
from openjarvis.engine._openai_compat import _OpenAICompatibleEngine
from openjarvis.engine.openai_compat_engines import normalize_openai_base_url


@EngineRegistry.register("gateway")
class GatewayEngine(_OpenAICompatibleEngine):
    """Cloud engine for a generic OpenAI-compatible endpoint.

    Behaves like every other OpenAI-compatible engine (tool calls,
    streaming, token accounting) but points at an operator-configured
    endpoint instead of a well-known local server.
    """

    engine_id = "gateway"
    _default_host = ""
    _api_prefix = "/v1"

    # A gateway endpoint is remote by definition. Keeping this explicit
    # stops engine fallback logic from treating it as a local backend.
    is_cloud = True

    def __init__(
        self,
        host: str | None = None,
        *,
        api_key: str | None = None,
        timeout: float = 600.0,
    ) -> None:
        resolved_host = host or os.environ.get("GATEWAY_HOST") or ""
        if not resolved_host:
            raise EngineConnectionError(
                "gateway engine has no host: set [engine.gateway] host in "
                "config.toml or the GATEWAY_HOST environment variable"
            )
        resolved_key = (
            api_key
            or os.environ.get("GATEWAY_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or None
        )
        super().__init__(
            host=normalize_openai_base_url(resolved_host),
            api_key=resolved_key,
            timeout=timeout,
        )


__all__ = ["GatewayEngine"]
