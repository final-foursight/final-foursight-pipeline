"""Read school names from a stored NET snapshot and match them to our teams.

The NCAA's NET rankings name each school in its own way, such as "Michigan St."
or "St. John's (NY)". This module reads those names from the latest stored raw
snapshot and proposes which of our teams each one is. It only proposes: an
exact match on a normalized name becomes a proposed row, and every other name
is listed with its closest candidates for a person to decide. A person reviews
the rows and appends them to the source key file.
"""

import difflib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from html.parser import HTMLParser

from final_foursight_data.identity import NCAA_NET, IdentityRow, SourceKey
from final_foursight_data.net_snapshot import SOURCES, UnrecognizedResponseError
from final_foursight_schemas import Sport
from final_foursight_storage import Storage

# The column of the rankings table that holds the school name.
SCHOOL_COLUMN = "School"
SUGGESTIONS = 3
SUGGESTION_CUTOFF = 0.6


class SchoolReader(HTMLParser):
    """Collects the school name from each data row of the rankings table.

    Attributes:
        headers: The header cell texts, in order.
        schools: The school name of each data row.
    """

    def __init__(self) -> None:
        """Start with nothing read."""
        super().__init__()
        self.headers: list[str] = []
        self.schools: list[str] = []
        self.cell = ""
        self.cells: list[str] = []
        self.in_cell = False
        self.in_header = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Start collecting text at a header or data cell."""
        if tag == "tr":
            self.cells = []
        elif tag in {"td", "th"}:
            self.in_cell = True
            self.in_header = tag == "th"
            self.cell = ""

    def handle_data(self, data: str) -> None:
        """Add text inside a cell."""
        if self.in_cell:
            self.cell += data

    def handle_endtag(self, tag: str) -> None:
        """Finish a cell, and read the school when a data row ends."""
        if tag in {"td", "th"} and self.in_cell:
            text = " ".join(self.cell.split())
            (self.headers if self.in_header else self.cells).append(text)
            self.in_cell = False
        elif tag == "tr" and self.cells and SCHOOL_COLUMN in self.headers:
            index = self.headers.index(SCHOOL_COLUMN)
            if index < len(self.cells):
                self.schools.append(self.cells[index])


def schools_from_html(payload: bytes) -> list[str]:
    """Read school names from the ncaa.com rankings page.

    Args:
        payload: The page bytes.

    Returns:
        The school of each ranked row, in rank order.

    Raises:
        UnrecognizedResponseError: If the page has no school column or rows.
    """
    reader = SchoolReader()
    reader.feed(payload.decode("utf-8", errors="replace"))
    if not reader.schools:
        msg = "no school names found in the rankings page"
        raise UnrecognizedResponseError(msg)
    return reader.schools


def schools_from_json(payload: bytes) -> list[str]:
    """Read school names from the ncaa-api rankings response.

    Args:
        payload: The response bytes.

    Returns:
        The school of each ranked row, in rank order.

    Raises:
        UnrecognizedResponseError: If the response has no school names.
    """
    try:
        data = json.loads(payload)["data"]
        schools = [row[SCHOOL_COLUMN] for row in data]
    except (KeyError, TypeError, ValueError) as error:
        msg = f"no school names found in the rankings response: {error!r}"
        raise UnrecognizedResponseError(msg) from error
    if not schools:
        msg = "the rankings response has no rows"
        raise UnrecognizedResponseError(msg)
    return schools


def latest_schools(store: Storage, sport: Sport, season: int) -> list[str]:
    """Read the school names of the latest stored NET snapshot for a season.

    Args:
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.

    Returns:
        The schools in the snapshot with the latest "through" date, whichever
        NET source stored it.

    Raises:
        ValueError: If no snapshot is stored for the season.
    """
    found: list[tuple[str, str]] = []
    for source in SOURCES.values():
        folder = f"raw/{sport.value}/{source.name}/net-rankings/{season}"
        found += [
            (key.rsplit("/", 1)[1], key)
            for key in store.list_keys(folder)
            if key.endswith(f".{source.extension}")
        ]
    if not found:
        msg = f"{sport.value} {season}: no stored NET snapshot. Run ingest-net first."
        raise ValueError(msg)
    # File names are "through-YYYY-MM-DD.ext", so the latest sorts last.
    _, key = max(found)
    payload = store.read(key)
    return (
        schools_from_json(payload)
        if key.endswith(".json")
        else schools_from_html(payload)
    )


def match_key(name: str) -> str:
    """Reduce a school name to a form that survives spelling differences.

    Case, accents, periods and apostrophes are dropped, "&" becomes "and", a
    leading "St" is "saint" and any other "St" is "state".

    Args:
        name: A school name such as "Michigan St." or "Saint Mary's".

    Returns:
        A key such as "michigan state" or "saint marys".
    """
    ascii_text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    cleaned = re.sub(r"['.]", "", ascii_text.lower()).replace("&", " and ")
    words = re.sub(r"[^a-z0-9]+", " ", cleaned).split()
    return " ".join(
        ("saint" if i == 0 else "state") if word == "st" else word
        for i, word in enumerate(words)
    )


@dataclass(frozen=True)
class Matches:
    """The outcome of matching school names to our teams.

    Attributes:
        matched: Proposed source keys, one per name that matched exactly.
        unmatched: Each remaining name with its closest candidates, as
            (our id, display name) pairs.
    """

    matched: tuple[SourceKey, ...]
    unmatched: tuple[tuple[str, tuple[tuple[str, str], ...]], ...]


def match_schools(
    schools: Iterable[str],
    teams: Mapping[str, IdentityRow],
    known: Iterable[str] = (),
) -> Matches:
    """Propose our team for each school name.

    A name matches only if exactly one team has the same normalized name.
    Names that are already mapped are skipped.

    Args:
        schools: School names from a NET snapshot.
        teams: Our identity rows keyed by our id.
        known: School names already mapped for the NET source.

    Returns:
        The matched names and the unmatched ones with suggestions.
    """
    by_key: dict[str, list[IdentityRow]] = {}
    for row in teams.values():
        by_key.setdefault(match_key(row.name), []).append(row)
    already = set(known)
    matched: list[SourceKey] = []
    unmatched: list[tuple[str, tuple[tuple[str, str], ...]]] = []
    for school in dict.fromkeys(schools):
        if school in already:
            continue
        key = match_key(school)
        candidates = by_key.get(key, [])
        if len(candidates) == 1:
            matched.append(SourceKey(candidates[0].our_id, NCAA_NET, school))
            continue
        close = difflib.get_close_matches(
            key, list(by_key), n=SUGGESTIONS, cutoff=SUGGESTION_CUTOFF
        )
        suggestions = tuple(
            (row.our_id, row.name) for name in close for row in by_key[name]
        )
        unmatched.append((school, suggestions))
    return Matches(tuple(matched), tuple(unmatched))
