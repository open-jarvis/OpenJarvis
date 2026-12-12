"""Prime the inference server's prompt cache when a client starts."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)


def warm_up_in_background(
    agent: Any,
    *,
    attempts: int = 36,
    wait_seconds: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
) -> threading.Thread | None:
    """Run ``agent.warm_up()`` on a daemon thread, retrying while the engine
    is still loading (a local llama-server can take a while after boot).

    Returns the thread, or ``None`` when the agent cannot warm up.
    """
    warm_up = getattr(agent, "warm_up", None)
    if not callable(warm_up):
        return None

    def _run() -> None:
        for attempt in range(attempts):
            if warm_up():
                logger.info("Prompt cache warmed (attempt %d)", attempt + 1)
                return
            sleep(wait_seconds)
        logger.info("Prompt cache warm-up gave up after %d attempts", attempts)

    thread = threading.Thread(target=_run, name="prompt-warm-up", daemon=True)
    thread.start()
    return thread
