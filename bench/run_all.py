"""Run every benchmark in order. Results land in results/*.json.

    uv run --no-project --python 3.12 bench/run_all.py            # everything
    uv run --no-project --python 3.12 bench/run_all.py lint       # one benchmark
"""

import sys
import time
import traceback

import dataframes
import install
import interpreter
import lint
import validation
from common import log

ALL = {"install": install, "lint": lint, "dataframes": dataframes, "validation": validation, "interpreter": interpreter}

if __name__ == "__main__":
    chosen = sys.argv[1:] or list(ALL)
    for name in chosen:
        log(f"=== {name}")
        t0 = time.time()
        try:
            ALL[name].main()
        except Exception:
            traceback.print_exc()
            log(f"=== {name} FAILED")
        log(f"=== {name} took {time.time() - t0:.0f}s")
