"""Sport identifiers shared by every layer of the pipeline.

Every function, table and output takes the sport as a parameter and never
hard-codes men's basketball. Only men's is built for v1.
"""

from enum import StrEnum


class Sport(StrEnum):
    """The sports the pipeline can process.

    Members are also plain strings, so a value like "mbb" can be used directly
    in file paths and storage prefixes.
    """

    MBB = "mbb"
    WBB = "wbb"
