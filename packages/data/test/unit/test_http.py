"""Tests for the shared HTTP fetch, using a fake opener and no network."""

from collections.abc import Callable
from email.message import Message
from io import BytesIO
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from final_foursight_data.http import USER_AGENT, fetch_bytes
from final_foursight_data.rate_limit import HardStopError, RateLimiter

URL = "https://example.test/data"


class FakeResponse:
    """A context-manager response holding fixed bytes."""

    def __init__(self, body: bytes) -> None:
        """Hold the body to return."""
        self.body = body

    def __enter__(self) -> "FakeResponse":
        """Enter the context."""
        return self

    def __exit__(self, *args: object) -> None:
        """Leave the context."""

    def read(self) -> bytes:
        """Return the body."""
        return self.body


def limiter() -> RateLimiter:
    """A limiter that never really sleeps."""
    return RateLimiter(0.0)


def test_returns_body_and_sends_client_name() -> None:
    """The body comes back unchanged and the request names us plainly."""
    seen: list[Request] = []

    def opener(request: Request, timeout: float) -> FakeResponse:
        seen.append(request)
        return FakeResponse(b"payload")

    assert fetch_bytes(URL, limiter(), opener) == b"payload"
    assert seen[0].get_header("User-agent") == USER_AGENT


def raiser(code: int) -> Callable[..., Any]:
    """Build an opener that fails with an HTTP status."""

    def opener(request: Request, timeout: float) -> FakeResponse:
        raise HTTPError(URL, code, "err", Message(), BytesIO())

    return opener


@pytest.mark.parametrize("code", [403, 429])
def test_block_status_is_a_hard_stop(code: int) -> None:
    """A 403 or 429 raises the hard stop rather than the raw HTTP error."""
    with pytest.raises(HardStopError):
        fetch_bytes(URL, limiter(), raiser(code))


def test_other_http_errors_pass_through() -> None:
    """A 500 is a plain HTTP error, not a block."""
    with pytest.raises(HTTPError):
        fetch_bytes(URL, limiter(), raiser(500))
