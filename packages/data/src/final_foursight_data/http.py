"""One polite HTTP GET shared by every adapter.

Each call waits its turn on a `RateLimiter`, sends a plain client name, and
turns a 403 or 429 into a `HardStopError` that must never be retried.
"""

from collections.abc import Callable
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from final_foursight_data.rate_limit import RateLimiter

USER_AGENT = "final-foursight-research/0.1 (personal research project)"
TIMEOUT_SECONDS = 30


def fetch_bytes(
    url: str,
    limiter: RateLimiter,
    opener: Callable[..., Any] = urlopen,
) -> bytes:
    """Fetch a URL once and return the body exactly as received.

    Args:
        url: An https URL to request.
        limiter: Spaces this request from the previous one.
        opener: Opens a request. Replaceable in tests.

    Returns:
        The response body bytes.

    Raises:
        HardStopError: If the source answers 403 or 429.
        urllib.error.HTTPError: For any other HTTP error status.
    """
    limiter.wait()
    request = Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    try:
        # Callers pass fixed https URLs, so the scheme audit is moot.
        with opener(request, timeout=TIMEOUT_SECONDS) as response:
            body: bytes = response.read()
    except HTTPError as error:
        # A block stops the run with a clear error and is never retried.
        RateLimiter.check_status(error.code, url)
        raise
    return body
