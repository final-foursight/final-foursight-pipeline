"""Tests for the reviewed identity files."""

from pathlib import Path

import pytest

from final_foursight_data.identity import (
    IDENTITY_COLUMNS,
    SOURCE_COLUMNS,
    IdentityError,
    IdentityRow,
    SourceKey,
    draft_rows,
    format_rows,
    format_source_keys,
    identity_path,
    load_identity,
    load_identity_ids,
    parse_identity,
    parse_sources,
    require_known,
    slugify,
)
from final_foursight_schemas import Sport

HEADER = ",".join(IDENTITY_COLUMNS) + "\n"
SOURCES_HEADER = ",".join(SOURCE_COLUMNS) + "\n"
TEAMS = HEADER + "duke,Duke,DUKE\nunc,UNC,UNC\n"


def test_parse_identity_keys_rows_by_our_id() -> None:
    """Each row is found by our own id."""
    rows = parse_identity(TEAMS)
    assert rows["duke"] == IdentityRow("duke", "Duke", "DUKE")
    assert set(rows) == {"duke", "unc"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("id,name\nduke,Duke\n", "columns"),
        (HEADER + "Duke,Duke,DUKE\n", "slug"),
        (HEADER + "duke,,DUKE\n", "needs a name"),
        (HEADER + "duke,Duke,D\nduke,Duke 2,D\n", "duplicate"),
    ],
)
def test_parse_identity_rejects_bad_files(text: str, message: str) -> None:
    """A malformed file fails loudly with the reason."""
    with pytest.raises(IdentityError, match=message):
        parse_identity(text)


@pytest.mark.parametrize("name", ["=SUM(A1)", "+1", "-1", "@cmd"])
def test_files_reject_formula_looking_fields(name: str) -> None:
    """A spreadsheet would run these, so the files cannot hold them."""
    for text in (f"{HEADER}duke,{name},DUKE\n", f"{HEADER}duke,Duke,{name}\n"):
        with pytest.raises(IdentityError, match="formula"):
            parse_identity(text)
    with pytest.raises(IdentityError, match="formula"):
        parse_sources(f"{SOURCES_HEADER}duke,espn,{name}\n", ["duke"])


def test_parse_sources_allows_several_keys_per_team() -> None:
    """One team can have many keys from one source, and many sources."""
    text = SOURCES_HEADER + "duke,espn,150\nduke,ncaa-net,Duke\nduke,ncaa-net,Duke U\n"
    keys = parse_sources(text, ["duke"])
    assert keys[2] == SourceKey("duke", "ncaa-net", "Duke U")
    assert len(keys) == 3


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("id,source\nduke,espn\n", "columns"),
        (SOURCES_HEADER + "ghost,espn,1\n", "unknown id"),
        (SOURCES_HEADER + "duke,,1\n", "needs a source"),
        (SOURCES_HEADER + "duke,espn,\n", "needs a source"),
        (SOURCES_HEADER + "duke,espn,1\nunc,espn,1\n", "mapped more than once"),
    ],
)
def test_parse_sources_rejects_bad_files(text: str, message: str) -> None:
    """A key cannot point at a missing team or belong to two."""
    with pytest.raises(IdentityError, match=message):
        parse_sources(text, ["duke", "unc"])


def write_files(tmp_path: Path) -> tuple[Path, Path]:
    """Write a small pair of identity files."""
    identity, sources = tmp_path / "teams.csv", tmp_path / "teams_sources.csv"
    identity.write_text(TEAMS)
    sources.write_text(
        SOURCES_HEADER + "duke,espn,150\nunc,espn,153\nduke,ncaa-net,Duke\n"
    )
    return identity, sources


def test_load_identity_returns_one_sources_keys(tmp_path: Path) -> None:
    """The rows come back keyed by the chosen source's own key."""
    identity, sources = write_files(tmp_path)
    espn = load_identity(Sport.MBB, "teams", "espn", identity, sources)
    assert {key: row.our_id for key, row in espn.items()} == {
        "150": "duke",
        "153": "unc",
    }
    net = load_identity(Sport.MBB, "teams", "ncaa-net", identity, sources)
    assert set(net) == {"Duke"}
    assert load_identity(Sport.MBB, "teams", "nobody", identity, sources) == {}


@pytest.mark.parametrize("kind", ["teams", "conferences"])
def test_bundled_identity_files_are_valid(kind: str) -> None:
    """The files shipped in the package parse and agree with each other."""
    assert identity_path(Sport.MBB, kind).is_file()
    assert identity_path(Sport.MBB, kind, sources=True).is_file()
    ids = load_identity_ids(Sport.MBB, kind)
    espn = load_identity(Sport.MBB, kind, "espn")
    assert {row.our_id for row in espn.values()} == ids


def test_every_bundled_ncaa_net_name_maps_to_one_team() -> None:
    """The 365 NET names and the Division I teams line up one to one."""
    net = load_identity(Sport.MBB, "teams", "ncaa-net")
    assert len(net) == 365
    assert len({row.our_id for row in net.values()}) == 365


def test_require_known_lists_every_missing_key_in_order() -> None:
    """One run reports all the gaps, sorted numerically."""
    rows = {"150": IdentityRow("duke", "Duke", "DUKE")}
    require_known(rows, ["150"], "teams")
    with pytest.raises(IdentityError, match=r"\['9', '153', '2011'\]"):
        require_known(rows, ["2011", "9", "150", "153", "9"], "teams")


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Duke", "duke"),
        ("St. John's", "st-johns"),
        ("Miami (OH)", "miami-oh"),
        ("Texas A&M", "texas-a-m"),
        ("San José State", "san-jose-state"),
        ("  Big  Ten ", "big-ten"),
    ],
)
def test_slugify(name: str, slug: str) -> None:
    """Names become lowercase hyphenated slugs."""
    assert slugify(name) == slug


def test_draft_rows_skips_known_and_marks_clashes() -> None:
    """New keys get rows, known keys are left alone, a clash carries the key."""
    known = {"2390": IdentityRow("miami", "Miami", "MIA")}
    drafted = draft_rows(
        [
            ("2390", "Miami", "MIA"),
            ("193", "Miami", "M-OH"),
            ("150", "Duke", "DUKE"),
            ("150", "Duke", "DUKE"),
        ],
        known,
    )
    assert [(d.row.our_id, d.source_key) for d in drafted] == [
        ("duke", "150"),
        ("miami-193", "193"),
    ]


def test_draft_rows_avoids_ids_taken_by_other_sources() -> None:
    """A slug used in the identity file is taken, even with no key for this source."""
    drafted = draft_rows([("1", "Duke", "D")], {}, taken=["duke"])
    assert drafted[0].row.our_id == "duke-1"


def test_draft_rows_keeps_going_until_the_slug_is_free() -> None:
    """Even the key-suffixed slug can be taken, and the next one is numbered."""
    drafted = draft_rows([("193", "Miami", "M-OH")], {}, taken=["miami", "miami-193"])
    assert [d.row.our_id for d in drafted] == ["miami-193-2"]


def test_format_rows_write_header_free_csv() -> None:
    """The output can be appended to a file as it is."""
    assert format_rows([IdentityRow("duke", "Duke", "DUKE")]) == "duke,Duke,DUKE\n"
    keys = [SourceKey("duke", "espn", "150")]
    assert format_source_keys(keys) == "duke,espn,150\n"


def test_a_sport_without_identity_files_is_a_clear_error() -> None:
    """Women's identity files do not exist yet, and the error says so."""
    with pytest.raises(IdentityError, match="no teams identity file for wbb"):
        load_identity(Sport.WBB, "teams")
    with pytest.raises(IdentityError, match="no teams identity file for wbb"):
        load_identity_ids(Sport.WBB, "teams")
