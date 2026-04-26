from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, TypeVar

from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import RetryConfig, get_settings

T = TypeVar("T")


class MCPRetryError(RuntimeError):
    """Raised after retry budget is exhausted."""


def _build_retrying(cfg: RetryConfig) -> AsyncRetrying:
    return AsyncRetrying(
        reraise=True,
        stop=stop_after_attempt(cfg.max_attempts),
        wait=wait_exponential(
            multiplier=cfg.initial_backoff_seconds,
            max=cfg.max_backoff_seconds,
            exp_base=cfg.backoff_multiplier,
        ),
        retry=retry_if_exception_type(Exception),
        before_sleep=lambda rs: logging.getLogger("app.mcp.retry").warning(
            "mcp.retry attempt=%s exc=%s",
            rs.attempt_number,
            rs.outcome.exception() if rs.outcome else None,
        ),
    )


def mcp_retry(
    cfg: RetryConfig | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator factory. Wraps an async coroutine with the configured retry policy.

    Usage::

        @mcp_retry()
        async def call_tool(...): ...
    """
    config = cfg or get_settings().retry

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            retrying = _build_retrying(config)
            try:
                async for attempt in retrying:
                    with attempt:
                        return await fn(*args, **kwargs)
            except RetryError as exc:  # pragma: no cover - tenacity paths
                raise MCPRetryError(str(exc)) from exc

        wrapper.__wrapped__ = fn  # type: ignore[attr-defined]
        wrapper.__name__ = fn.__name__
        wrapper.__doc__ = fn.__doc__
        return wrapper

    return decorator


def attempt_count(retrying: AsyncRetrying) -> int:
    statistics = retrying.statistics
    return int(statistics.get("attempt_number", 0)) if statistics else 0
