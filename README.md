# final-foursight-pipeline

[![CI](https://github.com/final-foursight/final-foursight-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/final-foursight/final-foursight-pipeline/actions/workflows/ci.yml)
[![CodeQL](https://github.com/final-foursight/final-foursight-pipeline/actions/workflows/codeql.yml/badge.svg)](https://github.com/final-foursight/final-foursight-pipeline/actions/workflows/codeql.yml)
[![codecov](https://codecov.io/gh/final-foursight/final-foursight-pipeline/branch/main/graph/badge.svg)](https://codecov.io/gh/final-foursight/final-foursight-pipeline)
[![Release](https://img.shields.io/github/v/release/final-foursight/final-foursight-pipeline?include_prereleases)](https://github.com/final-foursight/final-foursight-pipeline/releases)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/release/python-3120/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

Ingestion, features, models and simulation for final-foursight, a men's college basketball bracketology site. The pipeline produces versioned static files that the web app reads.

## Status

Milestone 1, the data layer. Three packages exist:

| Package | Purpose |
|---|---|
| `schemas` | Sport identifiers, the canonical records (`Team`, `Conference`, `ConferenceMembership`, `TournamentEntry`, `Game`) and the Parquet table layouts. Depends on no other package. |
| `storage` | One `Storage` interface (`read`, `write`, `delete`, `exists`, `list_keys`) over a local folder or an S3-compatible store such as Cloudflare R2, plus DuckDB reading and writing of Parquet. Depends on no other package. |
| `data` | Source adapters, the ingestion jobs, team and conference identity files, and the canonical build. May import `schemas` and `storage`. |

`features`, `models` and `sim` are added when real code needs them. The import rules in `pyproject.toml` are extended at the same time.

Not built yet: tournament fields and seeds (Wikipedia), the cross-source validation report, quadrants and WAB, historical NET, and backfill of older seasons.

## Jobs

Every job is a command-line entry point. Run them with `uv run <command>`, and add `--env-file .env` to use your own storage settings.

| Command | What it does |
|---|---|
| `ingest-net --sport mbb` | Stores the current NET rankings as received, once per published date. Scheduled daily by `net-snapshot.yml`. |
| `ingest-espn --sport mbb --season 2026` | Stores one gzipped ESPN scoreboard per date and the season's conferences. Resumable. A 403 or 429 stops the run. Run by hand or with `espn-ingest.yml`. |
| `draft-identity --sport mbb --season 2026 --kind teams` | Prints proposed rows for ESPN teams (or `conferences`) the identity files do not know yet, and with `--file sources` the matching source key rows. With `--source ncaa-net` it matches the NET's school names to our teams. Changes no file. |
| `normalize-espn --sport mbb --season 2026` | Builds the canonical Parquet tables for a season from the stored raw data. |

Exit codes for the ingest jobs: 0 success, 1 unexpected response, 2 blocked by the source, 3 some dates failed and can be retried.

## Storage and layout

Set `FOURSIGHT_STORAGE_URL` to a path, a `file://` URL or `s3://bucket/prefix`. Unset means `./data`. For R2 also set `FOURSIGHT_S3_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. See `.env.example`, and never commit `.env`.

| Area | Key layout |
|---|---|
| Raw | `raw/{sport}/{source}/{resource}/{season}/{name}` |
| Canonical | `canonical/{sport}/{table}/season={season}/part-0.parquet` |

A season is the year it ends in, so 2026 is 2025-26. A refresh of a stored raw file needs permission to delete objects, and a first write does not.

## Team and conference identity

`data/src/final_foursight_data/identity/` holds two reviewed CSV files per kind, for teams and for conferences:

| File | Columns | Holds |
|---|---|---|
| `mbb_teams.csv`, `mbb_conferences.csv` | `id,name,abbreviation` | Each team or conference once, with our permanent slug id such as `duke` or `big-ten`. |
| `mbb_teams_sources.csv`, `mbb_conferences_sources.csv` | `id,source,source_key` | Each source's own id or name for that slug. One slug can have several keys from one source and keys from any number of sources. |

These files are the source of truth for ids. Today they map ESPN ids (`espn`) and the NCAA NET school names (`ncaa-net`, for teams). A new source is new rows, with no code change. Jobs stop and list every key that is not in the files, so a new team, conference or spelling is always a reviewed addition. Slugs never change once merged.

To add a source, run `draft-identity` for it, review the printed rows, and append them. A name only matches when exactly one team has the same normalized name. Everything else is logged with its closest candidates, to be mapped by hand.

Conference membership is stored per team per season, so realignment is history. Games against teams that are not in Division I are kept, and such a team simply has no membership for the season.

## Workflows

| Workflow | Trigger | Notes |
|---|---|---|
| `ci.yml` | pull requests and `main` | Lint, types, import rules, tests with coverage, security, lockfile. |
| `net-snapshot.yml` | daily and manual | Needs the storage secrets. |
| `espn-ingest.yml` | manual, with a season input | Runs only from `main`, queues per season, fails if the storage URL is empty. |

`actions/checkout` and `astral-sh/setup-uv` are pinned to commit SHAs, and Dependabot updates them.

## Development

Dependencies and the Python version are managed with [uv](https://github.com/astral-sh/uv).

```
uv sync
make check
```

Run `make help` for every target.

```
make lint        # ruff lint and format check
make typecheck   # strict mypy, one run per package
make arch        # package import rules
make unittest    # unit tests with coverage, no network
make live        # live smoke tests that hit real sources, manual only
make security    # bandit and a dependency audit
make check       # all of the above except security, mirrors CI
```

Install the git hooks once, after the folder is a git repository:

```
uv run pre-commit install --hook-type pre-commit --hook-type commit-msg
```

## Conventions

- Branches are named `type/short-description`, and commit messages and PR titles are one line in the form `type(scope): description`. CI enforces both.
- Every job is a command-line entry point configured through environment variables and arguments, so it runs the same locally, in GitHub Actions or on another cloud.
- Later stages read only the canonical dataset, never raw source data or the `data` package.
