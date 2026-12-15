"""Shared helpers: timing subprocesses, peak memory, and writing results."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / ".work"  # venvs, caches and generated data; gitignored
RESULTS = ROOT / "results"
WORK.mkdir(exist_ok=True)
RESULTS.mkdir(exist_ok=True)

# The same interpreter builds both the "old" and "new" environments, so the
# only thing that differs between the two sides is the tool being measured.
PY = os.environ.get("BENCH_PYTHON") or shutil.which("python3.12") or sys.executable


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def sh(cmd: list[str] | str, *, env: dict | None = None, cwd: Path | None = None,
       check: bool = True, quiet: bool = True) -> subprocess.CompletedProcess:
    full_env = {**os.environ, **(env or {})}
    return subprocess.run(
        cmd, shell=isinstance(cmd, str), env=full_env, cwd=cwd, check=check,
        stdout=subprocess.PIPE if quiet else None, stderr=subprocess.STDOUT if quiet else None,
        text=True,
    )


def timed(cmd, *, setup=None, env=None, cwd=None, runs=3, ok_codes=(0,)) -> dict:
    """Run `setup` (untimed) then `cmd` (timed) `runs` times. Returns median and all runs."""
    times = []
    for i in range(runs):
        if setup:
            setup()
        t0 = time.perf_counter()
        p = sh(cmd, env=env, cwd=cwd, check=False)
        dt = time.perf_counter() - t0
        if p.returncode not in ok_codes:
            raise RuntimeError(f"{cmd!r} exited {p.returncode}:\n{(p.stdout or '')[-2000:]}")
        times.append(round(dt, 3))
        log(f"    run {i + 1}/{runs}: {dt:.2f}s")
    return {"median_s": round(statistics.median(times), 3), "runs_s": times}


def peak_rss_mb(cmd: list[str], *, env=None, cwd=None) -> tuple[float, float]:
    """Run under macOS /usr/bin/time -l; return (seconds, peak resident memory in MB)."""
    t0 = time.perf_counter()
    p = sh(["/usr/bin/time", "-l", *cmd], env=env, cwd=cwd)
    dt = time.perf_counter() - t0
    m = re.search(r"(\d+)\s+maximum resident set size", p.stdout)
    return round(dt, 3), round(int(m.group(1)) / 1e6, 1) if m else float("nan")


def rm(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def machine() -> dict:
    def sysctl(k):
        try:
            return sh(["sysctl", "-n", k]).stdout.strip()
        except Exception:
            return None
    return {
        "cpu": sysctl("machdep.cpu.brand_string") or platform.processor(),
        "cores": os.cpu_count(),
        "ram_gb": round(int(sysctl("hw.memsize") or 0) / 2**30),
        "os": f"{platform.system()} {platform.mac_ver()[0] or platform.release()}",
        "python_for_envs": sh([PY, "--version"]).stdout.strip(),
        "date": time.strftime("%Y-%m-%d"),
    }


def save(name: str, data: dict) -> None:
    out = RESULTS / f"{name}.json"
    out.write_text(json.dumps({"machine": machine(), **data}, indent=2) + "\n")
    log(f"wrote {out.relative_to(ROOT)}")


def tool_version(cmd: list[str]) -> str:
    try:
        first = sh(cmd, check=False).stdout.strip().splitlines()[0]
        return re.sub(r" from /\S+", "", first)  # pip prints its install path
    except Exception:
        return "?"
