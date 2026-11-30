"""Tests for the ESPN adapter, using recorded responses and no network."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from final_foursight_data.adapter import FetchRequest, NormalizedBatch, RawPayload
from final_foursight_data.espn import (
    GROUP,
    SCOREBOARD,
    SCOREBOARD_LIMIT,
    SEASON,
    EspnAdapter,
    TruncatedResponseError,
)
from final_foursight_data.identity import IdentityRow
from final_foursight_data.rate_limit import RateLimiter
from final_foursight_schemas import Sport

FIXTURES = Path(__file__).parent.parent / "fixtures"
FIXED_NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def scoreboard_request(date: str = "20250318") -> FetchRequest:
    """A scoreboard request for one date."""
    return FetchRequest(Sport.MBB, 2025, SCOREBOARD, {"date": date})


def payload_of(body: object, request: FetchRequest) -> RawPayload:
    """Wrap a JSON body as a fetched payload."""
    return RawPayload(
        source="espn",
        request=request,
        fetched_at=FIXED_NOW,
        content=json.dumps(body).encode(),
    )


def recorded(name: str) -> dict[str, Any]:
    """Load a recorded ESPN response."""
    body: dict[str, Any] = json.loads((FIXTURES / name).read_text())
    return body


def test_scoreboard_url_asks_for_every_division_one_game() -> None:
    """The URL carries the group and limit that return all games, not a subset."""
    url = EspnAdapter.url(scoreboard_request("20250104"))
    assert url.endswith(
        "/mens-college-basketball/scoreboard?dates=20250104&groups=50&limit=400"
    )


def test_season_url_names_the_season() -> None:
    """A season request goes to the core API for that year."""
    url = EspnAdapter.url(FetchRequest(Sport.MBB, 2025, SEASON))
    assert url.endswith("/mens-college-basketball/seasons/2025")


def test_url_uses_the_sport() -> None:
    """The sport picks the path, so nothing is hard-coded to men's."""
    request = FetchRequest(Sport.WBB, 2025, SEASON)
    assert "womens-college-basketball" in EspnAdapter.url(request)


@pytest.mark.parametrize("date", ["", "2025", "20250104&groups=1", "2025-01-04"])
def test_url_rejects_a_date_that_is_not_eight_digits(date: str) -> None:
    """A date cannot smuggle in query parameters."""
    with pytest.raises(ValueError, match="date"):
        EspnAdapter.url(scoreboard_request(date))


def test_group_urls() -> None:
    """The conference list and one conference are core API requests."""
    listing = EspnAdapter.url(FetchRequest(Sport.MBB, 2025, "groups"))
    assert listing.endswith("/seasons/2025/types/2/groups/50/children?limit=100")
    one = EspnAdapter.url(FetchRequest(Sport.MBB, 2025, "group", {"group_id": "21"}))
    assert one.endswith("/seasons/2025/types/2/groups/21")


@pytest.mark.parametrize("group_id", ["", "7/children", "x"])
def test_group_url_needs_a_numeric_id(group_id: str) -> None:
    """A group id cannot add path segments."""
    request = FetchRequest(Sport.MBB, 2025, "group", {"group_id": group_id})
    with pytest.raises(ValueError, match="group_id"):
        EspnAdapter.url(request)


def test_url_rejects_an_impossible_calendar_date() -> None:
    """Eight digits are not enough: the date must exist."""
    with pytest.raises(ValueError, match="real date"):
        EspnAdapter.url(scoreboard_request("20250230"))


def test_url_rejects_missing_date_and_unknown_resource() -> None:
    """A malformed request fails before any network call."""
    with pytest.raises(ValueError, match="needs a 'date'"):
        EspnAdapter.url(FetchRequest(Sport.MBB, 2025, SCOREBOARD))
    with pytest.raises(ValueError, match="unknown ESPN resource"):
        EspnAdapter.url(FetchRequest(Sport.MBB, 2025, "plays"))


def test_fetch_returns_bytes_as_received() -> None:
    """The payload holds the response untouched, with the fetch time."""
    seen: list[str] = []

    def opener(url: str, limiter: RateLimiter) -> bytes:
        seen.append(url)
        return b'{"events": []}'

    adapter = EspnAdapter(opener=opener, now=lambda: FIXED_NOW)
    payload = adapter.fetch(scoreboard_request())
    assert payload.content == b'{"events": []}'
    assert payload.fetched_at == FIXED_NOW
    assert payload.source == "espn"
    assert seen == [EspnAdapter.url(scoreboard_request())]


def test_parse_first_four_has_seed_region_and_tournament() -> None:
    """Tournament events carry the seed, round note and tournament id."""
    request = scoreboard_request()
    events = EspnAdapter().parse(
        payload_of(recorded("espn_scoreboard_first_four_2025.json"), request)
    )
    assert len(events) == 2
    competition = events[0]["competitions"][0]
    assert competition["tournamentId"] == 22
    assert competition["neutralSite"] is True
    assert "First Four" in competition["notes"][0]["headline"]
    seeds = {c["curatedRank"]["current"] for c in competition["competitors"]}
    assert seeds == {11}


def test_parse_regular_season_events() -> None:
    """Regular games carry final scores and each team's conference id."""
    request = scoreboard_request("20250104")
    events = EspnAdapter().parse(
        payload_of(recorded("espn_scoreboard_regular_2025.json"), request)
    )
    assert len(events) == 3
    competitor = events[0]["competitions"][0]["competitors"][0]
    assert competitor["score"].isdigit()
    assert competitor["team"]["conferenceId"]


def test_parse_skips_malformed_events() -> None:
    """A placeholder event is dropped and the real ones are kept."""
    body = recorded("espn_scoreboard_first_four_2025.json")
    originals = list(body["events"])
    body["events"] += [{"uid": "placeholder"}, "not an event"]
    events = EspnAdapter().parse(payload_of(body, scoreboard_request()))
    assert events == originals


@pytest.mark.parametrize(
    "body", [[], "text", {"events": {"a": 1}}, {"events": "abc"}, {}]
)
def test_parse_rejects_unexpected_shapes(body: object) -> None:
    """A body that is not a scoreboard is an error, not an empty day."""
    with pytest.raises(ValueError, match=r"expected|events"):
        EspnAdapter().parse(payload_of(body, scoreboard_request()))


def test_parse_fails_loudly_at_the_limit() -> None:
    """A response with as many events as the limit may be cut off."""
    event = recorded("espn_scoreboard_first_four_2025.json")["events"][0]
    body = {"events": [event] * SCOREBOARD_LIMIT}
    with pytest.raises(TruncatedResponseError, match="cut off"):
        EspnAdapter().parse(payload_of(body, scoreboard_request()))


def test_parse_season_returns_one_record() -> None:
    """A season resource is a single record."""
    request = FetchRequest(Sport.MBB, 2025, SEASON)
    body = recorded("espn_season_2025.json")
    records = EspnAdapter().parse(payload_of(body, request))
    assert [r["year"] for r in records] == [2025]


def test_normalize_scoreboard_uses_the_identity_files(
    monkeypatch: pytest.MonkeyPatch,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """The adapter maps a scoreboard through the reviewed identity files."""
    rows = {"teams": team_rows, "conferences": conference_rows}
    monkeypatch.setattr(
        "final_foursight_data.espn.load_identity", lambda sport, kind: rows[kind]
    )
    payload = payload_of(
        recorded("espn_scoreboard_regular_2025.json"), scoreboard_request("20250104")
    )
    adapter = EspnAdapter()
    batch = adapter.normalize(adapter.parse(payload), payload.request)
    assert len(batch.games) == 3
    assert len(batch.memberships) == 6
    team_ids = {row.our_id for row in team_rows.values()}
    conference_ids = {row.our_id for row in conference_rows.values()}
    assert {t.team_id for t in batch.teams} <= team_ids
    assert {g.home_team_id for g in batch.games} <= team_ids
    assert {g.away_team_id for g in batch.games} <= team_ids
    assert {m.conference_id for m in batch.memberships} <= conference_ids
    assert all(g.game_id.startswith("mbb-") for g in batch.games)


def test_normalize_group_gives_a_conference(monkeypatch: pytest.MonkeyPatch) -> None:
    """A conference group becomes a conference."""
    rows = {"7": IdentityRow("big-ten", "Big Ten", "B10", "7")}
    monkeypatch.setattr(
        "final_foursight_data.espn.load_identity", lambda sport, kind: rows
    )
    request = FetchRequest(Sport.MBB, 2025, GROUP, {"group_id": "7"})
    batch = EspnAdapter().normalize([{"id": "7"}], request)
    assert [c.conference_id for c in batch.conferences] == ["big-ten"]


def test_normalize_other_resources_is_empty() -> None:
    """A season resource holds nothing canonical."""
    batch = EspnAdapter().normalize([{}], FetchRequest(Sport.MBB, 2025, SEASON))
    assert batch == NormalizedBatch()


@pytest.mark.parametrize(
    "bad",
    [
        {"competitions": [{"competitors": [{}]}]},
        {"competitions": [{"competitors": [{"team": {}}]}]},
        {"competitions": [{"competitors": "none"}]},
        {"competitions": ["not a competition"]},
    ],
)
def test_parse_skips_events_without_usable_competitors(bad: dict[str, Any]) -> None:
    """An event whose teams cannot be read is dropped like any placeholder."""
    body = recorded("espn_scoreboard_first_four_2025.json")
    originals = list(body["events"])
    body["events"].append({"id": "9", "season": {"type": 2}, **bad})
    events = EspnAdapter().parse(payload_of(body, scoreboard_request()))
    assert events == originals
