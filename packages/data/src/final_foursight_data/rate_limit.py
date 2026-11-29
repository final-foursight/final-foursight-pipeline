"""Rate limiting and the hard stop for blocked requests.

Every adapter spaces its requests with a `RateLimiter` and passes each response
status to `RateLimiter.check_status`. A 403 or 429 means the source is blocking
us, so the run stops at once instead of retrying through it.
"""

import time
from collections.abc import Callable

BLOCK_STATUS_CODES: frozenset[int] = frozenset({403, 429})


class HardStopError(Exception):
    """Raised when a source responds with a block status such as 429 or 403.

    Never catch this to retry. The run must stop and the block must be waited
    out.
    """


class RateLimiter:
    """Enforces a minimum time between sequential requests.

    Attributes:
        min_interval_seconds: Least time allowed between two requests.
        last_call: Clock reading at the previous request, or None before the
            first.
    """

    def __init__(
        self,
        min_interval_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Create a limiter.

        Args:
            min_interval_seconds: Least time allowed between two requests.
            clock: Returns the current time in seconds. Replaceable in tests.
            sleep: Pauses for a number of seconds. Replaceable in tests.

        Raises:
            ValueError: If `min_interval_seconds` is negative.
        """
        if min_interval_seconds < 0:
            msg = "min_interval_seconds must not be negative"
            raise ValueError(msg)
        self.min_interval_seconds = min_interval_seconds
        self.clock = clock
        self.sleep = sleep
        self.last_call: float | None = None

    def wait(self) -> None:
        """Block until a request is allowed, then record the request time."""
        if self.last_call is not None:
            remaining = self.min_interval_seconds - (self.clock() - self.last_call)
            if remaining > 0:
                self.sleep(remaining)
        self.last_call = self.clock()

    @staticmethod
    def check_status(status_code: int, url: str) -> None:
        """Stop the run if a response says the source is blocking us.

        Args:
            status_code: HTTP status of the response.
            url: The requested URL, for the error message.

        Raises:
            HardStopError: If the status is 403 or 429.
        """
        if status_code in BLOCK_STATUS_CODES:
            msg = f"HTTP {status_code} from {url}: stopping, not retrying"
            raise HardStopError(msg)
