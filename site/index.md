# Python in 2026, benchmarked

Markdown version of https://ai.rhyslindmark.com/python. Source: https://github.com/Rhys-Lindmark/python-guide · Data: https://github.com/Rhys-Lindmark/python-guide/tree/main/results

The 2019 Python stack and the 2026 stack, run on the same jobs on one laptop.
Live page: **https://ai.rhyslindmark.com/python**

| Job | 2019 stack | 2026 stack | Speedup |
|---|---|---|---|
| Lock 57 packages | pip-tools 7.1 s | uv 0.69 s | 10× |
| Fresh install, no cache, over Wi-Fi | pip 30 s | uv 7.4 s | 4× |
| Install from wheels already on disk | pip 13.0 s | uv 1.5 s | 8.7× |
| Reinstall from cache | pip 19 s | uv 0.32 s | 59× |
| Lint + format pandas (711k lines) | black + isort + flake8 30 s | ruff 0.65 s | 45× |
| Type-check rich (39k lines), cold | mypy 1.25 s | ty 0.13 s | 10× |
| Group-by over 10M rows | pandas + CSV 2.0 s, 1.7 GB | DuckDB + Parquet 0.23 s, 130 MB | 9×, 13× less memory |
| Validate 100k records from JSON | Pydantic v1 2.6 s | Pydantic v2 0.44 s | 6× |
| Pure-Python kernels | CPython 3.8 | CPython 3.14 | 1.5× |

Apple M1 Pro, 16 GB, 2026-12-14. Medians of repeated runs; every raw run is in
[`results/`](https://github.com/Rhys-Lindmark/python-guide/tree/main/results). Your numbers will differ; the ratios should be close.

## Beyond speed

Measured on the two sample apps by `bench/differences.py` (raw output in
[`results/differences.json`](results/differences.json)):

| What | 2019 app | 2026 app |
|---|---|---|
| 9 seeded mistakes caught by the project's own checks before running | 1 (flake8 + mypy) | 8 (ruff + ty) |
| ...caught by nothing, not even the tests | 1 | 0 |
| 11 bad requests accepted | 4 (7.9 stored as 7, "ada@" taken as an email) | 1 (`user_id: true` stored as 1; strict mode rejects it) |
| Rejections that echo the bad value | 0 of 7 | 10 of 10 |
| sha256 hashes in the lockfile | 0 (pip-compile defaults) | 182 (uv.lock) |
| Fresh copy to passing tests, package cache filled | 4 commands, 20.6 s | `uv run pytest`, 2.3 s |

The 2019 code has no type hints, as was typical, and mypy skips functions
without hints by default; hints would close part of that gap.

The same script reads what each tool is built on from the installed packages:
pandas → NumPy (C/C++, Cython); Polars → Arrow columns → Rust (150 MB, and an
Arrow export shares its memory); Flask → Werkzeug → WSGI; FastAPI → Starlette →
ASGI, with Pydantic's checks in Rust (pydantic-core); pip and flake8 are plain
Python; black, isort and mypy are Python compiled with mypyc; uv, ruff and ty are
Rust binaries.

## Who's behind it

[`results/ownership.json`](results/ownership.json) lists each tool's owner,
license, funding and 2026 changes of hands, each with a primary source (checked
2026-12-15). Headlines: OpenAI agreed to buy Astral (uv, ruff, ty) on 2026-03-19
([OpenAI](https://openai.com/index/openai-to-acquire-astral),
[Astral](https://astral.sh/blog/openai)); Amazon agreed to buy DuckLabs, the
company behind DuckDB, on 2026-08-26, while the DuckDB project stays with its
foundation under MIT ([Amazon](https://www.aboutamazon.com/news/company-news/aws-ducklabs)).
Everything on the page is still permissively licensed. The 2019 stack was 11
volunteer-run, 3 foundation and 1 company tool; the 2026 stack is 5 big-tech
owned, 4 VC-backed, 5 volunteer and 1 foundation.

## How far it has spread

`bench/adoption.py` (raw rows in [`results/adoption.json`](results/adoption.json),
measured 2026-12-15): uv's share of all PyPI downloads went from 13.8% (Dec 2024)
to 54.2% (Nov 2026), passing pip in Sep 2026; CI inflates uv (on 2026-11-18, for
the top 10 packages, uv was 42% of all downloads but 31% of non-CI ones). Of
repos with any lint setup, 70% (top 1,000 PyPI packages, 823 repos) and 82%
(500 random active repos) use ruff; of repos with any lockfile, 79% and 84% use
uv.lock. Yet 77% of active repos have no lockfile and 64% no lint config, and
mypy is still the most configured type checker.

## Why the cold install is "only" 4×

`bench/install_deep.py` ([`results/install_deep.json`](results/install_deep.json))
splits installs into phases: a cold install is mostly downloading 172 MB of
wheels, so it measures the connection (the same pair on slower Wi-Fi a day later:
60 s vs 31 s, 1.9×). With the wheels on disk, uv is 8.7× faster (13.0 s vs
1.5 s); two thirds of pip's local time is writing .pyc files, which uv skips by
default. No uv setting sped up the cold install. Warm cache, `uv sync --frozen`
takes 0.23 s.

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
