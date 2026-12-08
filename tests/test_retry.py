"""Tests for backend/services/retry.py (MASTER_PROMPT 5.6).

Covers: deterministic backoff schedule with fake sleep, jitter bounds,
non-retryable exceptions not retried, Retry-After honored, async variant,
and RetryExhaustedError surfacing the last exception.
"""
import asyncio

import pytest

from services.retry import RetryExhaustedError, retry, retry_async, retryable

# --------------------------------------------------------------------------- basic success

def test_retry_success_first_try_no_sleep(fake_sleep):
    calls = []

    def flaky():
        calls.append(1)
        return "ok"

    result = retry(flaky, attempts=3, sleep=fake_sleep.append)
    assert result == "ok"
    assert calls == [1]
    assert fake_sleep == []  # never slept


# --------------------------------------------------------------------------- backoff schedule (deterministic, jitter off)

def test_retry_backoff_schedule(fake_sleep):
    """With jitter off, sleeps are base_delay * 2^(attempt-1), capped at max_delay."""
    state = {"n": 0}

    def always_fail():
        state["n"] += 1
        raise ValueError("boom")

    with pytest.raises(RetryExhaustedError) as exc:
        retry(always_fail, attempts=4, base_delay=0.5, max_delay=10.0,
              jitter=False, retry_on=(ValueError,), sleep=fake_sleep.append)

    assert state["n"] == 4
    # sleeps between attempts 1->2, 2->3, 3->4 (no sleep after the last attempt)
    assert fake_sleep == [0.5, 1.0, 2.0], fake_sleep
    assert exc.value.attempts == 4
    assert isinstance(exc.value.last_exception, ValueError)


def test_retry_max_delay_cap(fake_sleep):
    def always_fail():
        raise RuntimeError("x")

    with pytest.raises(RetryExhaustedError):
        retry(always_fail, attempts=6, base_delay=8.0, max_delay=5.0,
              jitter=False, retry_on=(RuntimeError,), sleep=fake_sleep.append)

    # each sleep capped at max_delay
    assert fake_sleep == [5.0, 5.0, 5.0, 5.0, 5.0], fake_sleep


def test_retry_attempts_one_no_sleep(fake_sleep):
    def always_fail():
        raise ValueError("boom")

    with pytest.raises(RetryExhaustedError):
        retry(always_fail, attempts=1, base_delay=0.5, jitter=False,
              retry_on=(ValueError,), sleep=fake_sleep.append)
    assert fake_sleep == []


# --------------------------------------------------------------------------- jitter bounds

def test_retry_jitter_within_bounds(fake_sleep):
    def always_fail():
        raise ValueError("boom")

    with pytest.raises(RetryExhaustedError):
        retry(always_fail, attempts=3, base_delay=1.0, max_delay=60.0,
              jitter=True, retry_on=(ValueError,), sleep=fake_sleep.append)

    # two sleeps, each in [base_delay, base_delay + base_delay) for attempt 1,
    # and [2*base, 2*base + base) for attempt 2.
    assert len(fake_sleep) == 2
    assert 1.0 <= fake_sleep[0] < 2.0, fake_sleep
    assert 2.0 <= fake_sleep[1] < 3.0, fake_sleep


# --------------------------------------------------------------------------- non-retryable exceptions

def test_retry_non_retryable_not_retried(fake_sleep):
    def boom():
        raise TypeError("not in retry_on")

    with pytest.raises(TypeError):
        retry(boom, attempts=5, retry_on=(ValueError,), sleep=fake_sleep.append)
    assert fake_sleep == []


def test_retry_retryable_then_non_retryable_raises_original(fake_sleep):
    state = {"n": 0}

    def mixed():
        state["n"] += 1
        if state["n"] == 1:
            raise ValueError("retryable")
        raise TypeError("final, non-retryable")

    with pytest.raises(TypeError) as exc:
        retry(mixed, attempts=5, base_delay=0.1, jitter=False,
              retry_on=(ValueError,), sleep=fake_sleep.append)
    assert str(exc.value) == "final, non-retryable"
    assert state["n"] == 2
    assert fake_sleep == [0.1]  # one retry sleep


# --------------------------------------------------------------------------- Retry-After honored

def test_retry_retry_after_honored(fake_sleep):
    class Limited(Exception):
        def __init__(self, retry_after):
            self.retry_after = retry_after
            super().__init__(str(retry_after))

    state = {"n": 0}

    def fail_then_ok():
        state["n"] += 1
        if state["n"] == 1:
            raise Limited(retry_after=5.0)
        return "done"

    result = retry(fail_then_ok, attempts=3, base_delay=1.0, max_delay=60.0,
                   jitter=False, retry_on=(Limited,),
                   retry_after_from=lambda exc: getattr(exc, "retry_after", None),
                   sleep=fake_sleep.append)
    assert result == "done"
    assert state["n"] == 2
    assert fake_sleep == [5.0], fake_sleep


def test_retry_retry_after_none_falls_back_to_backoff(fake_sleep):
    class Limited(Exception):
        def __init__(self):
            self.retry_after = None
            super().__init__("x")

    def always_fail():
        raise Limited()

    with pytest.raises(RetryExhaustedError):
        retry(always_fail, attempts=3, base_delay=0.5, max_delay=60.0,
              jitter=False, retry_on=(Limited,),
              retry_after_from=lambda exc: getattr(exc, "retry_after", None),
              sleep=fake_sleep.append)
    assert fake_sleep == [0.5, 1.0]


# --------------------------------------------------------------------------- on_retry callback

def test_retry_on_retry_invoked(fake_sleep):
    events = []
    state = {"n": 0}

    def fail_once():
        state["n"] += 1
        if state["n"] == 1:
            raise ValueError("boom")
        return "ok"

    result = retry(fail_once, attempts=2, base_delay=0.3, jitter=False,
                   retry_on=(ValueError,),
                   on_retry=lambda attempt, exc, delay: events.append((attempt, str(exc), delay)),
                   sleep=fake_sleep.append)
    assert result == "ok"
    assert events == [(1, "boom", 0.3)]
    assert fake_sleep == [0.3]


# --------------------------------------------------------------------------- retryable decorator

def test_retryable_decorator(fake_sleep):
    state = {"n": 0}

    @retryable(attempts=3, base_delay=0.2, jitter=False, retry_on=(ValueError,))
    def flaky():
        state["n"] += 1
        if state["n"] < 3:
            raise ValueError("retry me")
        return "ok"

    assert flaky() == "ok"
    assert state["n"] == 3
    assert fake_sleep == [0.2, 0.4]


# --------------------------------------------------------------------------- async variant (run via asyncio.run; no pytest-asyncio plugin)

def _run_async(coro):
    return asyncio.run(coro)


def test_retry_async_backoff(monkeypatch):
    sleeps = []

    async def fake_sleep(secs):
        sleeps.append(float(secs))

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    state = {"n": 0}

    async def fail_then_ok():
        state["n"] += 1
        if state["n"] == 1:
            raise ValueError("boom")
        return "async-ok"

    result = _run_async(retry_async(fail_then_ok, attempts=3, base_delay=0.5,
                                    jitter=False, retry_on=(ValueError,)))
    assert result == "async-ok"
    assert state["n"] == 2
    assert sleeps == [0.5]


def test_retry_async_exhausted(monkeypatch):
    async def fake_sleep(secs):
        pass

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    async def always_fail():
        raise RuntimeError("x")

    with pytest.raises(RetryExhaustedError):
        _run_async(retry_async(always_fail, attempts=2, base_delay=0.1,
                               jitter=False, retry_on=(RuntimeError,)))
