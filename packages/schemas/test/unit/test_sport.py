"""Tests for the Sport enum."""

from final_foursight_schemas import Sport


def test_sport_values_are_plain_strings() -> None:
    """Members convert to their string values, for use in paths."""
    assert str(Sport.MBB) == "mbb"
    assert f"{Sport.WBB}" == "wbb"


def test_sport_lookup_by_value() -> None:
    """A stored string value converts back into the enum member."""
    assert Sport("mbb") is Sport.MBB
