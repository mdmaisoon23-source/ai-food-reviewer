"""Exponential-backoff retry helper with jitter and optional Retry-After honor.

Used by pipeline steps (place lookup, LLM, TTS network calls) so a transient
failure never immediately kills a batch. Deterministic when ``jitter`` is
disabled, which tests exploit by injecting a fake ``sleep``.

Public API:
- retry(callable, ...)           - sync retry, returns the callable's result
- retryable(...)                 - decorator form for sync functions
- retry_async(coro_factory, ...) - async retry (asyncio.sleep by default)
- RetryExhaustedError            - raised when all attempts are exhausted
"""
from __future__ import annotations

import asyncio
import functools
import random
import time
from typing import Callable, Optional, Tuple, Type


class RetryExhaustedError(Exception):
    """All retry attempts were exhausted."""

    def __init__(self, last_exception: BaseException, attempts: int) -> None:
        self.last_exception = last_exception
        self.attempts = attempts
        super().__init__(
            f"retries exhausted after {attempts} attempts; last error: {last_exception!r}"
        )


def _compute_delay(base_delay: float, attempt: int, jitter: bool, rng: random.Random) -> float:
    """Exponential backoff: base_delay * 2^(attempt-1), plus jitter when enabled."""
    delay = base_delay * (2.0 ** (attempt - 1))
    if jitter:
        delay = delay + rng.random() * base_delay
    return delay


def retry(
    callable: Callable[[], object],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 30.0,
    jitter: bool = True,
    retry_on: Tuple[Type[BaseException], ...] = (Exception,),
    on_retry: Optional[Callable[[int, BaseException, float], None]] = None,
    retry_after_from: Optional[Callable[[BaseException], Optional[float]]] = None,
    sleep: Optional[Callable[[float], None]] = None,
    rng: Optional[random.Random] = None,
) -> object:
    """Run ``callable`` and retry on ``retry_on`` exceptions with exponential backoff.

    ``attempts`` is the *total* number of attempts (first try plus retries), so
    ``attempts=3`` retries twice. When ``jitter`` is False the backoff is
    deterministic: attempt ``n`` sleeps ``min(base_delay * 2^(n-1), max_delay)``.

    ``retry_after_from(exc)``, when provided, may return a Retry-After value
    (seconds) that overrides the exponential delay for that failure.

    ``sleep`` and ``rng`` are injected for tests (fake sleep / fixed seed).
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    retry_on = retry_on or (Exception,)
    rng = rng or random.Random()
    do_sleep = sleep if sleep is not None else time.sleep
    last_exc: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            return callable()
        except retry_on as exc:  # type: ignore[misc]
            last_exc = exc
            if attempt == attempts:
                break
            if retry_after_from is not None:
                ra = retry_after_from(exc)
                next_delay = float(ra) if ra is not None else _compute_delay(base_delay, attempt, jitter, rng)
            else:
                next_delay = _compute_delay(base_delay, attempt, jitter, rng)
            next_delay = max(0.0, min(float(next_delay), max_delay))
            if on_retry is not None:
                try:
                    on_retry(attempt, exc, next_delay)
                except Exception:
                    # on_retry must never mask the original failure.
                    pass
            do_sleep(next_delay)
    assert last_exc is not None
    raise RetryExhaustedError(last_exc, attempts)


def retryable(
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 30.0,
    jitter: bool = True,
    retry_on: Tuple[Type[BaseException], ...] = (Exception,),
    on_retry: Optional[Callable[[int, BaseException, float], None]] = None,
    retry_after_from: Optional[Callable[[BaseException], Optional[float]]] = None,
) -> Callable[[Callable], Callable]:
    """Decorator form of :func:`retry` for synchronous functions."""

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            return retry(
                lambda: func(*args, **kwargs),
                attempts=attempts,
                base_delay=base_delay,
                max_delay=max_delay,
                jitter=jitter,
                retry_on=retry_on,
                on_retry=on_retry,
                retry_after_from=retry_after_from,
            )

        return wrapper

    return decorator


async def retry_async(
    coro_factory: Callable[[], object],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 30.0,
    jitter: bool = True,
    retry_on: Tuple[Type[BaseException], ...] = (Exception,),
    on_retry: Optional[Callable[[int, BaseException, float], None]] = None,
    retry_after_from: Optional[Callable[[BaseException], Optional[float]]] = None,
    sleep: Optional[Callable[[float], None]] = None,
    rng: Optional[random.Random] = None,
) -> object:
    """Async variant of :func:`retry` (uses :func:`asyncio.sleep` by default).

    ``coro_factory`` is called each attempt and must return an awaitable.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    retry_on = retry_on or (Exception,)
    rng = rng or random.Random()
    do_sleep = sleep if sleep is not None else asyncio.sleep
    last_exc: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            return await coro_factory()
        except retry_on as exc:  # type: ignore[misc]
            last_exc = exc
            if attempt == attempts:
                break
            if retry_after_from is not None:
                ra = retry_after_from(exc)
                next_delay = float(ra) if ra is not None else _compute_delay(base_delay, attempt, jitter, rng)
            else:
                next_delay = _compute_delay(base_delay, attempt, jitter, rng)
            next_delay = max(0.0, min(float(next_delay), max_delay))
            if on_retry is not None:
                try:
                    on_retry(attempt, exc, next_delay)
                except Exception:
                    pass
            await do_sleep(next_delay)
    assert last_exc is not None
    raise RetryExhaustedError(last_exc, attempts)
