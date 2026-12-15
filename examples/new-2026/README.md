# Orders API, the 2026 way

FastAPI + Pydantic + DuckDB, set up with uv, ruff and ty. Same feature as `../old-2019`.

```bash
uv sync          # installs Python 3.13 if needed, creates .venv, installs from uv.lock
uv run pytest
uv run ruff check && uv run ruff format --check && uv run ty check
uv run orders stats orders.parquet
```
