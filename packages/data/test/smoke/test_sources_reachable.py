"""Live checks that each source answers from the machine running them.

These make one real request per source, so they are manual or workflow-only and
never part of the default test run. Their main job is to show which sources
work from GitHub Actions, whose shared datacenter addresses some sites block.

Requests are spaced six seconds apart, which is also the pace used for Sports
Reference. A 403 or 429 stops the check at once and is never retried.

Sample run commands:

    uv run pytest packages/data/test/smoke -m live -v
"""

from dataclasses import dataclass
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from final_foursight_data.rate_limit import RateLimiter

USER_AGENT = "final-foursight-research/0.1 (personal research project)"
TIMEOUT_SECONDS = 30
MAX_BODY_BYTES = 2_000_000

# One limiter shared by every check, so requests stay spaced across sources.
LIMITER = RateLimiter(min_interval_seconds=6.0)


@dataclass(frozen=True)
class Target:
    """A source URL and text its response must contain.

    Attributes:
        name: Short label used as the test id.
        url: The page or endpoint to request once.
        expect: Text that proves the response is the real data and not a block
            page or an empty shell.
    """

    name: str
    url: str
    expect: str


TARGETS = (
    Target(
        name="ncaa_api_net",
        url="https://ncaa-api.henrygd.me/rankings/basketball-men/d1/ncaa-mens-basketball-net-rankings",
        expect="Quad 1",
    ),
    Target(
        name="ncaa_com_net",
        url="https://www.ncaa.com/rankings/basketball-men/d1/ncaa-mens-basketball-net-rankings",
        expect="Quad 1",
    ),
    Target(
        name="espn_scoreboard",
        url="https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard?dates=20250320&groups=100&limit=50",
        expect="curatedRank",
    ),
    Target(
        name="wikipedia_tournament",
        url="https://en.wikipedia.org/w/index.php?title=2025_NCAA_Division_I_men%27s_basketball_tournament&action=raw",
        expect="Overall seed",
    ),
    Target(
        name="sports_reference_tournament",
        url="https://www.sports-reference.com/cbb/postseason/men/2025-ncaa.html",
        expect="NCAA Tournament",
    ),
)


@pytest.mark.live
@pytest.mark.parametrize("target", TARGETS, ids=[t.name for t in TARGETS])
def test_source_answers_with_real_data(target: Target) -> None:
    """Make one request and expect a 200 response containing the real data."""
    LIMITER.wait()
    request = Request(target.url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    try:
        # The URLs are fixed https constants above, so the scheme audit is moot.
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            status = response.status
            body = response.read(MAX_BODY_BYTES).decode("utf-8", errors="replace")
    except HTTPError as error:
        # A block stops the run with a clear error and is never retried.
        RateLimiter.check_status(error.code, target.url)
        raise

    assert status == 200
    assert target.expect in body
