"""Logging setup shared by every job in this package.

Modules only emit log lines with `from loguru import logger` and never touch
sinks. Each job's `main` calls `configure_logging` once, because choosing where
logs go is the job's decision and not a library's.

Each job tags its lines with a short source name through `logger.bind`, for
example `logger.bind(source="net")`, so a log can be searched by source.
"""

import os
import sys

from loguru import logger

LEVEL_ENV_VAR = "FOURSIGHT_LOG_LEVEL"
DEFAULT_LEVEL = "INFO"
# Colored on a terminal. Loguru strips the color tags when output is not a
# terminal, so logs in GitHub Actions stay plain.
LOG_FORMAT = (
    "<dim>{time:YYYY-MM-DD HH:mm:ss}</dim> "
    "<level>{level: <7}</level> "
    "<cyan>{extra[source]}</cyan>: <level>{message}</level>"
)


def configure_logging(level: str | None = None) -> None:
    """Send log lines to stderr, replacing any earlier configuration.

    Call this once at startup, from the main thread, before any worker threads
    start. It removes and re-adds the sink in separate steps, so calling it from
    several threads at once could lose or duplicate log lines.

    Args:
        level: A loguru level name such as "DEBUG". Defaults to the
            `FOURSIGHT_LOG_LEVEL` environment variable, then INFO.
    """
    chosen = (level or os.environ.get(LEVEL_ENV_VAR) or DEFAULT_LEVEL).upper()
    logger.remove()
    # Lines from a job that sets no source still format cleanly.
    logger.configure(extra={"source": "-"})
    logger.add(sys.stderr, level=chosen, format=LOG_FORMAT)
