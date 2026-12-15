"""Same analytics query in pandas, Polars and DuckDB, on CSV and on Parquet.

Data: 10 million synthetic order rows (order_id, user_id, category, amount, ts).
Query: drop refunds (amount <= 0), group by category, sum/mean/count/max of
amount, top 10 categories by revenue. Each engine runs in a fresh process so
start-up and file reading are part of the time; peak memory is measured too.
Every engine must return the same answer, or the run fails.
"""

import json
import statistics
import sys
from pathlib import Path

from common import WORK, log, peak_rss_mb, save, sh

ENV = WORK / "env"
PYBIN = str(ENV / "bin" / "python")
DATA = WORK / "data"
ROWS = 10_000_000
RUNS = 3

GEN = f"""
import numpy as np, polars as pl
rng = np.random.default_rng(42)
n = {ROWS}
cats = np.array([f"cat_{{i:02d}}" for i in range(50)])
df = pl.DataFrame({{
    "order_id": np.arange(n),
    "user_id": rng.integers(0, 500_000, n),
    "category": cats[rng.integers(0, 50, n)],
    "amount": np.round(rng.normal(40, 30, n), 2),
    "ts": rng.integers(1_700_000_000, 1_760_000_000, n),
}})
df.write_csv("{DATA}/orders.csv")
df.write_parquet("{DATA}/orders.parquet")
"""

QUERIES = {
    "pandas": """
import pandas as pd
df = pd.read_csv(F) if F.endswith('.csv') else pd.read_parquet(F)
df = df[df.amount > 0]
out = (df.groupby('category')['amount'].agg(['sum', 'mean', 'count', 'max'])
         .sort_values('sum', ascending=False).head(10))
print(round(out['sum'].sum(), 0))
""",
    "polars": """
import polars as pl
lf = pl.scan_csv(F) if F.endswith('.csv') else pl.scan_parquet(F)
out = (lf.filter(pl.col('amount') > 0).group_by('category')
         .agg(sum=pl.col('amount').sum(), mean=pl.col('amount').mean(),
              count=pl.len(), max=pl.col('amount').max())
         .sort('sum', descending=True).head(10).collect())
print(round(out['sum'].sum(), 0))
""",
    "duckdb": """
import duckdb
out = duckdb.sql(f'''
  SELECT category, sum(amount) AS s, avg(amount), count(*), max(amount)
  FROM '{F}' WHERE amount > 0 GROUP BY category ORDER BY s DESC LIMIT 10''').fetchall()
print(round(sum(r[1] for r in out), 0))
""",
}


def main() -> None:
    DATA.mkdir(exist_ok=True)
    if not (DATA / "orders.parquet").exists():
        log(f"generating {ROWS:,} rows")
        sh([PYBIN, "-c", GEN])
    sizes = {f.name: round(f.stat().st_size / 1e6) for f in DATA.iterdir()}
    versions = json.loads(sh([PYBIN, "-c", "import json,pandas,polars,duckdb,pyarrow;print(json.dumps({m.__name__:m.__version__ for m in [pandas,polars,duckdb,pyarrow]}))"]).stdout)

    results, answers = {}, {}
    for fmt in ["csv", "parquet"]:
        path = str(DATA / f"orders.{fmt}")
        for engine, q in QUERIES.items():
            script = WORK / f"q_{engine}.py"
            script.write_text(f"F = {path!r}\n{q}")
            log(f"{engine} / {fmt}")
            times, mems = [], []
            for i in range(RUNS):
                t, mb = peak_rss_mb([PYBIN, str(script)])
                times.append(t)
                mems.append(mb)
                log(f"    run {i + 1}: {t:.2f}s, {mb:.0f} MB")
            answers[(engine, fmt)] = sh([PYBIN, str(script)]).stdout.strip()
            results[f"{engine}/{fmt}"] = {"median_s": round(statistics.median(times), 3), "runs_s": times,
                                          "peak_mb": round(max(mems))}
    if len(set(answers.values())) != 1:
        sys.exit(f"engines disagree: {answers}")
    log(f"all engines agree: top-10 revenue = {next(iter(answers.values()))}")
    save("dataframes", {"rows": ROWS, "file_mb": sizes, "versions": versions,
                        "answer": next(iter(answers.values())), "results": results})


if __name__ == "__main__":
    main()
