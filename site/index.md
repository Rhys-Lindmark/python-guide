# Python in 2026, benchmarked

Markdown version of https://ai.rhyslindmark.com/python. Source: https://github.com/Rhys-Lindmark/python-guide

The 2019 Python stack and the 2026 stack, run on the same jobs on one laptop.
Live page: **https://ai.rhyslindmark.com/python**

| Job | 2019 stack | 2026 stack | Speedup |
|---|---|---|---|
| Lock 57 packages | pip-tools 7.1 s | uv 0.69 s | 10× |
| Fresh install, no cache | pip 30 s | uv 7.4 s | 4× |
| Reinstall from cache | pip 19 s | uv 0.32 s | 59× |
| Lint + format pandas (711k lines) | black + isort + flake8 30 s | ruff 0.65 s | 45× |
| Type-check rich (39k lines), cold | mypy 1.25 s | ty 0.13 s | 10× |
| Group-by over 10M rows | pandas + CSV 2.0 s, 1.7 GB | DuckDB + Parquet 0.23 s, 130 MB | 9×, 13× less memory |
| Validate 100k records from JSON | Pydantic v1 2.6 s | Pydantic v2 0.44 s | 6× |
| Pure-Python kernels | CPython 3.8 | CPython 3.14 | 1.5× |

Apple M1 Pro, 16 GB, 2026-12-14. Medians of repeated runs; every raw run is in
[`results/`](https://github.com/Rhys-Lindmark/python-guide/tree/main/results). Your numbers will differ; the ratios should be close.

## What's here

- `bench/` — the harness. One script per benchmark, `run_all.py` runs them all.
- `results/` — raw JSON from the last run, plus `all.json` (what the page draws).
- `examples/old-2019/` and `examples/new-2026/` — the same small orders API built
  both ways (Flask + hand validation + pandas vs FastAPI + Pydantic + DuckDB).
  Both pass the same tests.
- `examples/new-2026/trace_order.py` — sends one valid and one invalid order
  through the 2026 app and prints the data at each stage (comes in → checked at
  the edge → your code → goes out). The page's "One order, traced" section is
  drawn from its real output (`uv run python trace_order.py`).
- `site/index.html` — the page, a single file with the results embedded.

## Run it yourself

Needs [uv](https://docs.astral.sh/uv/) and, for Pyright, Node. About ten minutes.

```bash
cd bench
uv run --no-project --python 3.12 python run_all.py          # or: run_all.py lint
uv run --no-project python export.py                         # refresh results/all.json and the page
```

## How it's kept fair

- Both installers use the same Python 3.12 interpreter and the same pinned file.
- Lint rule sets are matched (flake8 defaults vs ruff E/F/W; isort vs ruff I;
  black vs ruff format). Lint targets live outside this repo because black and
  ruff skip gitignored paths; the harness checks that every file was seen.
- Each dataframe engine runs in a fresh process; all six runs must return the
  same answer or the script fails.
- Caveats are on the page under "Method and caveats".

## Deploy

Every push to `main` deploys automatically: Cloudflare Workers Builds runs
`npx wrangler deploy`, which publishes `site/` as the `python-guide` Worker. The
[rhyslindmark-website](https://github.com/Rhys-Lindmark/rhyslindmark-website)
proxy mounts it at `/python`. After a new benchmark run, `export.py` rewrites the
page; commit and push, and it goes live.

MIT licensed.
