"""Reviewed identity files: our permanent ids for each source's own ids.

Every team and conference has a slug id of our own, such as `duke` or
`big-ten`, that never changes. A reviewed CSV file per sport maps each source's
id to that slug, so a team that a source renames keeps its id, and two teams
with similar names are never merged by accident. Normalizing fails loudly on
any id that is missing from the file, so every new team or conference is a
reviewed addition.

The files live in `final_foursight_data/identity/` and are named
`{sport}_teams.csv` and `{sport}_conferences.csv`. Their columns are:

    id,name,abbreviation,espn_id

The `draft-identity` command in `espn_identity.py` proposes rows for new ids.
"""

import csv
import io
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from final_foursight_schemas import Sport

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
FORMULA_STARTS = ("=", "+", "-", "@")
COLUMNS = ("id", "name", "abbreviation", "espn_id")
KINDS = ("teams", "conferences")


class IdentityError(ValueError):
    """Raised when an identity file is invalid or lacks an id a source used."""


@dataclass(frozen=True)
class IdentityRow:
    """One line of an identity file.

    Attributes:
        our_id: Our permanent slug id.
        name: The display name.
        abbreviation: A short name, or empty if there is none.
        espn_id: ESPN's own id for the team or conference.
    """

    our_id: str
    name: str
    abbreviation: str
    espn_id: str


def identity_path(sport: Sport, kind: str) -> Path:
    """Locate a bundled identity file.

    Args:
        sport: Which sport.
        kind: "teams" or "conferences".

    Returns:
        The path to the CSV file inside the package.
    """
    folder = resources.files("final_foursight_data") / "identity"
    return Path(str(folder / f"{sport.value}_{kind}.csv"))


def parse_identity(text: str) -> dict[str, IdentityRow]:
    """Read identity rows from CSV text.

    Args:
        text: The file contents, with a header row.

    Returns:
        The rows keyed by ESPN id.

    Raises:
        IdentityError: If a column is missing, a slug is malformed, a name
            starts like a spreadsheet formula, or an id appears twice.
    """
    reader = csv.DictReader(io.StringIO(text))
    if tuple(reader.fieldnames or ()) != COLUMNS:
        msg = f"identity file columns must be {COLUMNS}, got {reader.fieldnames}"
        raise IdentityError(msg)
    rows: dict[str, IdentityRow] = {}
    seen_ids: set[str] = set()
    for line in reader:
        row = IdentityRow(
            line["id"], line["name"], line["abbreviation"], line["espn_id"]
        )
        if not SLUG_PATTERN.match(row.our_id):
            msg = f"id {row.our_id!r} is not a lowercase slug"
            raise IdentityError(msg)
        # A leading =, +, - or @ would be run as a formula by a spreadsheet,
        # and these files are reviewed in one.
        if any(f[:1] in FORMULA_STARTS for f in (row.name, row.abbreviation)):
            msg = f"row {row.our_id!r} has a name that starts like a formula"
            raise IdentityError(msg)
        if not row.name or not row.espn_id:
            msg = f"row {row.our_id!r} needs a name and an espn_id"
            raise IdentityError(msg)
        if row.our_id in seen_ids or row.espn_id in rows:
            msg = f"duplicate id in identity file: {row.our_id!r} / {row.espn_id!r}"
            raise IdentityError(msg)
        seen_ids.add(row.our_id)
        rows[row.espn_id] = row
    return rows


def load_identity(
    sport: Sport, kind: str, path: Path | None = None
) -> dict[str, IdentityRow]:
    """Load an identity file.

    Args:
        sport: Which sport.
        kind: "teams" or "conferences".
        path: Read this file instead of the bundled one. Used in tests.

    Returns:
        The rows keyed by ESPN id.

    Raises:
        IdentityError: If the sport has no identity file, or it is invalid.
    """
    file = path or identity_path(sport, kind)
    if not file.is_file():
        msg = f"no {kind} identity file for {sport.value}: expected {file.name}"
        raise IdentityError(msg)
    return parse_identity(file.read_text(encoding="utf-8"))


def require_known(
    rows: Mapping[str, IdentityRow], espn_ids: Iterable[str], kind: str
) -> None:
    """Fail unless every id is in the identity file.

    Args:
        rows: The loaded identity rows, keyed by ESPN id.
        espn_ids: The ids a source reported.
        kind: "teams" or "conferences", for the error message.

    Raises:
        IdentityError: Listing every unknown id, so one run finds them all.
    """
    # Digit strings sort by length first, which is numeric order.
    unknown = sorted(set(espn_ids) - set(rows), key=lambda i: (len(i), i))
    if unknown:
        msg = (
            f"{len(unknown)} {kind} missing from the identity file: {unknown}. "
            f"Run draft-identity --kind {kind}, review the rows, and add them."
        )
        raise IdentityError(msg)


def slugify(text: str) -> str:
    """Turn a display name into a lowercase slug.

    Args:
        text: A name such as "St. John's" or "Miami (OH)".

    Returns:
        A slug such as "st-johns" or "miami-oh".
    """
    # Drop accents, then drop apostrophes and periods so "John's" stays one word.
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    cleaned = re.sub(r"['.]", "", ascii_text.lower())
    return re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")


def draft_rows(
    candidates: Iterable[tuple[str, str, str]], known: Mapping[str, IdentityRow]
) -> list[IdentityRow]:
    """Propose rows for ids the identity file does not know.

    A slug that is already taken gets the ESPN id added to it, and a number
    after that if even that is taken, so a clash is visible in review and never
    silently merges two teams.

    Args:
        candidates: (ESPN id, display name, abbreviation) for every id seen.
        known: The rows already in the file, keyed by ESPN id.

    Returns:
        New rows, sorted by slug, for a person to review.
    """
    taken = {row.our_id for row in known.values()}
    drafted: dict[str, IdentityRow] = {}
    for espn_id, name, abbreviation in sorted(set(candidates)):
        if espn_id in known or espn_id in drafted:
            continue
        base = slugify(name)
        slug = base
        if slug in taken:
            slug = f"{base}-{espn_id}"
        # Keep going until the slug is free, so two ids never share one.
        counter = 2
        while slug in taken:
            slug = f"{base}-{espn_id}-{counter}"
            counter += 1
        taken.add(slug)
        drafted[espn_id] = IdentityRow(slug, name, abbreviation, espn_id)
    return sorted(drafted.values(), key=lambda row: row.our_id)


def format_rows(rows: Sequence[IdentityRow]) -> str:
    """Write rows as CSV lines without a header, ready to append.

    Args:
        rows: The rows to write.

    Returns:
        CSV text, one line per row.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow([row.our_id, row.name, row.abbreviation, row.espn_id])
    return buffer.getvalue()
