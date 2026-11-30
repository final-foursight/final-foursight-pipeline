"""Tests for the shared logging setup."""

import pytest
from loguru import logger

from final_foursight_data.log_config import configure_logging


def test_line_has_level_source_and_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A line carries the level, the job's source tag and the message."""
    configure_logging()
    logger.bind(source="net").info("hello {}", "world")
    line = capsys.readouterr().err
    assert "INFO" in line
    assert "net: hello world" in line


def test_unbound_logger_gets_placeholder_source(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A job that sets no source still logs."""
    configure_logging()
    logger.info("plain")
    assert "-: plain" in capsys.readouterr().err


def test_level_comes_from_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The environment variable raises the threshold."""
    monkeypatch.setenv("FOURSIGHT_LOG_LEVEL", "warning")
    configure_logging()
    logger.info("quiet")
    logger.warning("loud")
    err = capsys.readouterr().err
    assert "quiet" not in err
    assert "loud" in err


def test_argument_beats_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An explicit level wins over the environment variable."""
    monkeypatch.setenv("FOURSIGHT_LOG_LEVEL", "ERROR")
    configure_logging("DEBUG")
    logger.debug("shown")
    assert "shown" in capsys.readouterr().err


@pytest.mark.parametrize("level", ["DEBUG", "INFO", "WARNING", "ERROR"])
def test_each_record_shows_its_own_level(
    capsys: pytest.CaptureFixture[str], level: str
) -> None:
    """The rendered level matches the record's level, not a fixed label."""
    configure_logging("DEBUG")
    logger.log(level, "message")
    assert level in capsys.readouterr().err
