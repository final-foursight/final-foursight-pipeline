"""Tests for the reviewed identity files."""

from pathlib import Path

import pytest

from final_foursight_data.identity import (
    COLUMNS,
    IdentityError,
    IdentityRow,
    draft_rows,
    format_rows,
    identity_path,
    load_identity,
    parse_identity,
    require_known,
    slugify,
)
from final_foursight_schemas import Sport

HEADER = ",".join(COLUMNS) + "\n"


@pytest.mark.parametrize("name", ["=SUM(A1)", "+1", "-1", "@cmd"])
def test_parse_identity_rejects_formula_looking_names(name: str) -> None:
    """A spreadsheet would run these, so the file cannot hold them."""
    for text in (
        f"{HEADER}duke,{name},DUKE,150\n",
        f"{HEADER}duke,Duke,{name},150\n",
    ):
        with pytest.raises(IdentityError, match="formula"):
            parse_identity(text)


def test_parse_identity_keys_rows_by_espn_id() -> None:
    """Each row is found by the source's own id."""
    rows = parse_identity(HEADER + "duke,Duke,DUKE,150\nunc,UNC,UNC,153\n")
    assert rows["150"] == IdentityRow("duke", "Duke", "DUKE", "150")
    assert set(rows) == {"150", "153"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("id,name\nduke,Duke\n", "columns"),
        (HEADER + "Duke,Duke,DUKE,150\n", "slug"),
        (HEADER + "duke,,DUKE,150\n", "needs a name"),
        (HEADER + "duke,Duke,DUKE,\n", "needs a name"),
        (HEADER + "duke,Duke,D,150\nduke,Duke 2,D,151\n", "duplicate"),
        (HEADER + "duke,Duke,D,150\nunc,UNC,U,150\n", "duplicate"),
    ],
)
def test_parse_identity_rejects_bad_files(text: str, message: str) -> None:
    """A malformed file fails loudly with the reason."""
    with pytest.raises(IdentityError, match=message):
        parse_identity(text)


def test_load_identity_reads_a_given_path(tmp_path: Path) -> None:
    """A path overrides the bundled file."""
    path = tmp_path / "teams.csv"
    path.write_text(HEADER + "duke,Duke,DUKE,150\n")
    assert load_identity(Sport.MBB, "teams", path)["150"].our_id == "duke"


@pytest.mark.parametrize("kind", ["teams", "conferences"])
def test_bundled_identity_files_are_valid(kind: str) -> None:
    """The files shipped in the package parse and have no duplicates."""
    assert identity_path(Sport.MBB, kind).is_file()
    rows = load_identity(Sport.MBB, kind)
    assert len(rows) == len({row.our_id for row in rows.values()})


def test_require_known_lists_every_missing_id_in_order() -> None:
    """One run reports all the gaps, sorted numerically."""
    rows = parse_identity(HEADER + "duke,Duke,DUKE,150\n")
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
    """New ids get rows, known ids are left alone, a clash carries the id."""
    known = parse_identity(HEADER + "miami,Miami,MIA,2390\n")
    drafted = draft_rows(
        [
            ("2390", "Miami", "MIA"),
            ("193", "Miami", "M-OH"),
            ("150", "Duke", "DUKE"),
            ("150", "Duke", "DUKE"),
        ],
        known,
    )
    assert [(row.our_id, row.espn_id) for row in drafted] == [
        ("duke", "150"),
        ("miami-193", "193"),
    ]


def test_format_rows_writes_header_free_csv() -> None:
    """The output can be appended to a file as it is."""
    rows = [IdentityRow("duke", "Duke", "DUKE", "150")]
    assert format_rows(rows) == "duke,Duke,DUKE,150\n"


def test_a_sport_without_identity_files_is_a_clear_error() -> None:
    """Women's identity files do not exist yet, and the error says so."""
    with pytest.raises(IdentityError, match="no teams identity file for wbb"):
        load_identity(Sport.WBB, "teams")


def test_draft_rows_keeps_going_until_the_slug_is_free() -> None:
    """Even the id-suffixed slug can be taken, and the next one is numbered."""
    known = parse_identity(
        HEADER + "miami,Miami,MIA,2390\nmiami-193,Miami Two,MI2,5000\n"
    )
    drafted = draft_rows([("193", "Miami", "M-OH")], known)
    assert [row.our_id for row in drafted] == ["miami-193-2"]
