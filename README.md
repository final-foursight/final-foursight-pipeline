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

Milestone 0, foundations. Two packages exist so far:

| Package | Purpose |
|---|---|
| `schemas` | Sport identifiers and the canonical `Team` and `Game` records. Depends on no other package. |
| `data` | The source adapter interface and the rate limiter. No sources are implemented yet. |

`features`, `models` and `sim` are added when real code needs them. The import rules in `pyproject.toml` are extended at the same time.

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
