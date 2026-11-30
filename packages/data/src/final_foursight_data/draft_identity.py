"""Propose rows for the reviewed identity files. Changes no file.

Two jobs, chosen with `--source`:

- `espn`: finds the ESPN teams or conferences in a season's stored raw data
  that the files do not know. `--file identity` prints new rows for
  `{sport}_{kind}.csv` and `--file sources` prints the matching rows for
  `{sport}_{kind}_sources.csv`.
- `ncaa-net`: reads the latest stored NET snapshot and prints source key rows
  for the school names that match one of our teams exactly. Names that do not
  match are logged with their closest candidates, to be mapped by hand.

A person reviews the rows and appends them to the files.

Sample run commands:

    uv run draft-identity --sport mbb --season 2026 --kind teams
    uv run draft-identity --sport mbb --season 2026 --kind teams --file sources
    uv run draft-identity --sport mbb --season 2026 --kind conferences
    uv run draft-identity --sport mbb --season 2026 --kind teams --source ncaa-net
"""

import argparse
from collections.abc import Sequence

from loguru import logger

from final_foursight_data.espn_identity import conference_candidates, team_candidates
from final_foursight_data.identity import (
    ESPN,
    KINDS,
    NCAA_NET,
    IdentityError,
    SourceKey,
    draft_rows,
    format_rows,
    format_source_keys,
    load_identity,
    load_identity_ids,
)
from final_foursight_data.log_config import configure_logging
from final_foursight_data.net_identity import latest_schools, match_schools
from final_foursight_schemas import Sport
from final_foursight_storage import Storage, storage_from_env

log = logger.bind(source="identity")
EXIT_OK = 0
EXIT_BAD_INPUT = 1


def draft_espn(store: Storage, sport: Sport, season: int, kind: str, file: str) -> str:
    """Draft rows for ESPN teams or conferences the files do not know.

    Args:
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.
        kind: "teams" or "conferences".
        file: "identity" for identity rows, "sources" for source key rows.

    Returns:
        CSV lines to append, without a header.
    """
    known = load_identity(sport, kind, ESPN)
    find = team_candidates if kind == "teams" else conference_candidates
    drafts = draft_rows(
        find(store, sport, season), known, load_identity_ids(sport, kind)
    )
    if file == "identity":
        return format_rows([draft.row for draft in drafts])
    return format_source_keys(
        [SourceKey(d.row.our_id, ESPN, d.source_key) for d in drafts]
    )


def draft_net(store: Storage, sport: Sport, season: int) -> str:
    """Draft NET school name rows for the teams they match exactly.

    Args:
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.

    Returns:
        CSV lines to append to the team source key file, without a header.
    """
    teams = {row.our_id: row for row in load_identity(sport, "teams", ESPN).values()}
    known = load_identity(sport, "teams", NCAA_NET)
    matches = match_schools(latest_schools(store, sport, season), teams, known)
    for school, suggestions in matches.unmatched:
        log.warning(
            "no exact match for {!r}: closest are {}", school, list(suggestions)
        )
    log.info(
        "{} matched, {} need a decision", len(matches.matched), len(matches.unmatched)
    )
    return format_source_keys(matches.matched)


def main(argv: Sequence[str] | None = None) -> int:
    """Print draft rows for the identity files.

    Args:
        argv: Arguments, defaulting to the process arguments.

    Returns:
        0 on success, or 1 if the sport has no identity files, the source
        does not apply to the kind, or no raw data is stored to draft from.
    """
    parser = argparse.ArgumentParser(description="Draft identity file rows.")
    parser.add_argument("--sport", required=True, choices=[s.value for s in Sport])
    parser.add_argument("--season", required=True, type=int)
    parser.add_argument("--kind", required=True, choices=KINDS)
    parser.add_argument("--source", choices=[ESPN, NCAA_NET], default=ESPN)
    parser.add_argument("--file", choices=["identity", "sources"], default="identity")
    args = parser.parse_args(argv)
    configure_logging()
    sport, store = Sport(args.sport), storage_from_env()
    try:
        if args.source == NCAA_NET:
            if args.kind != "teams":
                msg = "NET names are matched for teams only"
                raise IdentityError(msg)
            text = draft_net(store, sport, args.season)
        else:
            text = draft_espn(store, sport, args.season, args.kind, args.file)
    except ValueError as error:
        # IdentityError is a ValueError. A missing snapshot is one too.
        log.error("{}", error)
        return EXIT_BAD_INPUT
    print(text, end="")
    return EXIT_OK
