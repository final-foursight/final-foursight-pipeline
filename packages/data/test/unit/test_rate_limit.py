"""Tests for the rate limiter and the hard stop on blocked requests."""

import pytest

from final_foursight_data.rate_limit import HardStopError, RateLimiter


class FakeClock:
    """A clock that only moves when a fake sleep is called."""

    def __init__(self) -> None:
        """Start at time zero with no recorded sleeps."""
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        """Return the fake current time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Record the pause and move the fake time forward."""
        self.sleeps.append(seconds)
        self.now += seconds


def test_first_request_does_not_wait() -> None:
    """Nothing to space from yet, so the first call returns at once."""
    clock = FakeClock()
    limiter = RateLimiter(6.0, clock=clock.time, sleep=clock.sleep)

    limiter.wait()

    assert clock.sleeps == []


def test_second_request_waits_for_the_remaining_interval() -> None:
    """Two requests 2 seconds apart must wait 4 more to reach 6."""
    clock = FakeClock()
    limiter = RateLimiter(6.0, clock=clock.time, sleep=clock.sleep)

    limiter.wait()
    clock.now += 2.0
    limiter.wait()

    assert clock.sleeps == [4.0]


def test_no_wait_when_enough_time_already_passed() -> None:
    """A request after a long gap goes straight through."""
    clock = FakeClock()
    limiter = RateLimiter(6.0, clock=clock.time, sleep=clock.sleep)

    limiter.wait()
    clock.now += 10.0
    limiter.wait()

    assert clock.sleeps == []


def test_negative_interval_is_rejected() -> None:
    """A negative interval is a configuration mistake."""
    with pytest.raises(ValueError, match="must not be negative"):
        RateLimiter(-1.0)


@pytest.mark.parametrize("status_code", [403, 429])
def test_block_statuses_stop_the_run(status_code: int) -> None:
    """A 403 or 429 raises, so nothing can retry through a block."""
    with pytest.raises(HardStopError, match=str(status_code)):
        RateLimiter.check_status(status_code, "https://example.com/page")


@pytest.mark.parametrize("status_code", [200, 404, 500])
def test_other_statuses_pass(status_code: int) -> None:
    """Other statuses are the caller's to handle and do not hard stop."""
    RateLimiter.check_status(status_code, "https://example.com/page")
