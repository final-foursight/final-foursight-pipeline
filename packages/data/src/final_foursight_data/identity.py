"""Reviewed identity files: our permanent ids and each source's keys for them.

Every team and conference has a slug id of our own, such as `duke` or
`big-ten`, that never changes. Two reviewed CSV files per sport and kind hold
the identity, so a team a source renames keeps its id and two teams with
similar names are never merged by accident:

- `{sport}_{kind}.csv` with columns `id,name,abbreviation` lists each team or
  conference once.
- `{sport}_{kind}_sources.csv` with columns `id,source,source_key` maps each
  source's own id or name to that slug. One slug may have several keys from the
  same source, such as two spellings, and any number of sources.

Here `kind` is "teams" or "conferences". Normalizing fails loudly on any key
that the files do not know, so every new team, conference or spelling is a
reviewed addition. The files live in `final_foursight_data/identity/`. The
`draft-identity` command in `draft_identity.py` proposes rows.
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
# A leading =, +, - or @ would be run as a formula by a spreadsheet, and these
# files are reviewed in one.
FORMULA_STARTS = ("=", "+", "-", "@")
IDENTITY_COLUMNS = ("id", "name", "abbreviation")
SOURCE_COLUMNS = ("id", "source", "source_key")
KINDS = ("teams", "conferences")
ESPN = "espn"
NCAA_NET = "ncaa-net"


class IdentityError(ValueError):
    """Raised when an identity file is invalid or lacks a key a source used."""


@dataclass(frozen=True)
class IdentityRow:
    """One team or conference.

    Attributes:
        our_id: Our permanent slug id.
        name: The display name.
        abbreviation: A short name, or empty if there is none.
    """

    our_id: str
    name: str
    abbreviation: str


@dataclass(frozen=True)
class SourceKey:
    """One source's own key for a team or conference.

    Attributes:
        our_id: Our slug id it maps to.
        source: The source name, such as "espn" or "ncaa-net".
        source_key: The source's own id or name.
    """

    our_id: str
    source: str
    source_key: str


@dataclass(frozen=True)
class Draft:
    """A proposed new identity row and the source key that prompted it.

    Attributes:
        row: The proposed identity row.
        source_key: The source's own id or name for it.
    """

    row: IdentityRow
    source_key: str


def identity_path(sport: Sport, kind: str, sources: bool = False) -> Path:
    """Locate a bundled identity file.

    Args:
        sport: Which sport.
        kind: "teams" or "conferences".
        sources: Give the source key file instead of the identity file.

    Returns:
        The path to the CSV file inside the package.
    """
    folder = resources.files("final_foursight_data") / "identity"
    suffix = "_sources" if sources else ""
    return Path(str(folder / f"{sport.value}_{kind}{suffix}.csv"))


def read_csv(text: str, columns: tuple[str, ...]) -> list[dict[str, str]]:
    """Read CSV text whose header must match the given columns exactly.

    Args:
        text: The file contents, with a header row.
        columns: The expected header.

    Returns:
        One dict per line.

    Raises:
        IdentityError: If the header differs, or a field starts like a formula.
    """
    reader = csv.DictReader(io.StringIO(text))
    if tuple(reader.fieldnames or ()) != columns:
        msg = f"identity file columns must be {columns}, got {reader.fieldnames}"
        raise IdentityError(msg)
    lines = list(reader)
    for line in lines:
        if any(str(value)[:1] in FORMULA_STARTS for value in line.values()):
            msg = f"row {line['id']!r} has a field that starts like a formula"
            raise IdentityError(msg)
    return lines


def parse_identity(text: str) -> dict[str, IdentityRow]:
    """Read identity rows from CSV text.

    Args:
        text: The file contents, with a header row.

    Returns:
        The rows keyed by our id.

    Raises:
        IdentityError: If a column is missing, a slug is malformed, a name
            starts like a spreadsheet formula, or an id appears twice.
    """
    rows: dict[str, IdentityRow] = {}
    for line in read_csv(text, IDENTITY_COLUMNS):
        row = IdentityRow(line["id"], line["name"], line["abbreviation"])
        if not SLUG_PATTERN.match(row.our_id):
            msg = f"id {row.our_id!r} is not a lowercase slug"
            raise IdentityError(msg)
        if not row.name:
            msg = f"row {row.our_id!r} needs a name"
            raise IdentityError(msg)
        if row.our_id in rows:
            msg = f"duplicate id in identity file: {row.our_id!r}"
            raise IdentityError(msg)
        rows[row.our_id] = row
    return rows


def parse_sources(text: str, known_ids: Iterable[str]) -> list[SourceKey]:
    """Read source key rows from CSV text.

    Args:
        text: The file contents, with a header row.
        known_ids: The ids in the identity file, which every row must use.

    Returns:
        The rows in file order.

    Raises:
        IdentityError: If a column is missing, a row names an unknown id or
            has no source or key, or a source's key is mapped twice.
    """
    known = set(known_ids)
    keys: list[SourceKey] = []
    seen: set[tuple[str, str]] = set()
    for line in read_csv(text, SOURCE_COLUMNS):
        key = SourceKey(line["id"], line["source"], line["source_key"])
        if key.our_id not in known:
            msg = f"source key {key.source_key!r} uses unknown id {key.our_id!r}"
            raise IdentityError(msg)
        if not key.source or not key.source_key:
            msg = f"row for {key.our_id!r} needs a source and a source_key"
            raise IdentityError(msg)
        if (key.source, key.source_key) in seen:
            msg = f"{key.source} key {key.source_key!r} is mapped more than once"
            raise IdentityError(msg)
        seen.add((key.source, key.source_key))
        keys.append(key)
    return keys


def load_identity(
    sport: Sport,
    kind: str,
    source: str = ESPN,
    identity_file: Path | None = None,
    sources_file: Path | None = None,
) -> dict[str, IdentityRow]:
    """Load one source's keys with the identity rows they map to.

    Args:
        sport: Which sport.
        kind: "teams" or "conferences".
        source: Which source's keys to load.
        identity_file: Read this identity file instead of the bundled one.
        sources_file: Read this source key file instead of the bundled one.

    Returns:
        The identity rows keyed by the source's own key.

    Raises:
        IdentityError: If the sport has no identity files, or they are invalid.
    """
    identity_at = identity_file or identity_path(sport, kind)
    sources_at = sources_file or identity_path(sport, kind, sources=True)
    for file in (identity_at, sources_at):
        if not file.is_file():
            msg = f"no {kind} identity file for {sport.value}: expected {file.name}"
            raise IdentityError(msg)
    rows = parse_identity(identity_at.read_text(encoding="utf-8"))
    keys = parse_sources(sources_at.read_text(encoding="utf-8"), rows)
    return {k.source_key: rows[k.our_id] for k in keys if k.source == source}


def load_identity_ids(sport: Sport, kind: str) -> set[str]:
    """Load every id in an identity file, whatever sources map to it.

    Args:
        sport: Which sport.
        kind: "teams" or "conferences".

    Returns:
        The slug ids.
    """
    path = identity_path(sport, kind)
    if not path.is_file():
        msg = f"no {kind} identity file for {sport.value}: expected {path.name}"
        raise IdentityError(msg)
    return set(parse_identity(path.read_text(encoding="utf-8")))


def require_known(
    rows: Mapping[str, IdentityRow], keys: Iterable[str], kind: str
) -> None:
    """Fail unless every key is in the identity files.

    Args:
        rows: The loaded identity rows, keyed by the source's key.
        keys: The keys a source reported.
        kind: "teams" or "conferences", for the error message.

    Raises:
        IdentityError: Listing every unknown key, so one run finds them all.
    """
    # Digit strings sort by length first, which is numeric order.
    unknown = sorted(set(keys) - set(rows), key=lambda i: (len(i), i))
    if unknown:
        msg = (
            f"{len(unknown)} {kind} missing from the identity files: {unknown}. "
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
    candidates: Iterable[tuple[str, str, str]],
    known: Mapping[str, IdentityRow],
    taken: Iterable[str] = (),
) -> list[Draft]:
    """Propose identity rows for source keys the files do not know.

    A slug that is already taken gets the source key added to it, and a number
    after that if even that is taken, so a clash is visible in review and never
    silently merges two teams.

    Args:
        candidates: (source key, display name, abbreviation) for every key seen.
        known: The rows already mapped for this source, keyed by source key.
        taken: Slug ids already in the identity file, whatever their source.

    Returns:
        New rows with the key that prompted each, sorted by slug, for a person
        to review.
    """
    used = {row.our_id for row in known.values()} | set(taken)
    drafted: dict[str, Draft] = {}
    for source_key, name, abbreviation in sorted(set(candidates)):
        if source_key in known or source_key in drafted:
            continue
        base = slugify(name)
        slug = base
        if slug in used:
            slug = f"{base}-{source_key}"
        # Keep going until the slug is free, so two keys never share one.
        counter = 2
        while slug in used:
            slug = f"{base}-{source_key}-{counter}"
            counter += 1
        used.add(slug)
        drafted[source_key] = Draft(IdentityRow(slug, name, abbreviation), source_key)
    return sorted(drafted.values(), key=lambda draft: draft.row.our_id)


def format_rows(rows: Sequence[IdentityRow]) -> str:
    """Write identity rows as CSV lines without a header, ready to append.

    Args:
        rows: The rows to write.

    Returns:
        CSV text, one line per row.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow([row.our_id, row.name, row.abbreviation])
    return buffer.getvalue()


def format_source_keys(keys: Sequence[SourceKey]) -> str:
    """Write source keys as CSV lines without a header, ready to append.

    Args:
        keys: The source keys to write.

    Returns:
        CSV text, one line per key.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for key in keys:
        writer.writerow([key.our_id, key.source, key.source_key])
    return buffer.getvalue()
