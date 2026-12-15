"""Lint, format-check and type-check a real codebase with the old tools and the new ones.

Lint target: the pandas package source (~1,500 files). Type-check target: the
rich package source. Every run is cold: caches are disabled or wiped first.
"""

import re
import shutil
import tempfile
from pathlib import Path

from common import PY, WORK, log, rm, save, sh, timed, tool_version

ENV = WORK / "env"
PINNED = WORK / "pinned.txt"
RUNS = 3


def ensure_env() -> Path:
    if not (ENV / "bin" / "ruff").exists():
        sh(f'uv venv -q --python "{PY}" "{ENV}" && uv pip install -q --python "{ENV}/bin/python" -r "{PINNED}"')
    return ENV / "bin"


def copy_pkg(name: str) -> tuple[Path, int, int]:
    site = Path(sh([str(ENV / "bin" / "python"), "-c", f"import {name},os;print(os.path.dirname({name}.__file__))"]).stdout.strip())
    # Outside this git repo: black and ruff skip gitignored paths, which would
    # silently turn the benchmark into a no-op. The folder keeps the package name
    # so mypy accepts it.
    dst = Path(tempfile.gettempdir()) / "python-guide-targets" / name
    rm(dst)
    shutil.copytree(site, dst, ignore=shutil.ignore_patterns("*.so", "*.pyc", "__pycache__", "*.pyi"))
    files = list(dst.rglob("*.py"))
    lines = sum(len(f.read_text(errors="ignore").splitlines()) for f in files)
    return dst, len(files), lines


def main() -> None:
    b = ensure_env()
    out: dict = {"versions": {t: tool_version([str(b / t), "--version"]) for t in ["black", "flake8", "mypy", "ruff", "ty"]}}
    out["versions"]["isort"] = tool_version([str(b / "isort"), "--version-number"])

    target, nfiles, nlines = copy_pkg("pandas")
    out["lint_target"] = {"package": "pandas", "files": nfiles, "lines": nlines}
    log(f"lint target: pandas, {nfiles} files, {nlines:,} lines")
    ok = (0, 1)

    old = {}
    log("black --check")
    bc = WORK / "black-cache"
    old["black"] = timed([str(b / "black"), "--check", "-q", str(target)], setup=lambda: rm(bc),
                         env={"BLACK_CACHE_DIR": str(bc)}, ok_codes=ok, runs=RUNS)
    log("isort --check-only")
    old["isort"] = timed([str(b / "isort"), "--check-only", "-q", str(target)], ok_codes=ok, runs=RUNS)
    log("flake8")
    old["flake8"] = timed([str(b / "flake8"), "-q", "--exit-zero", str(target)], runs=RUNS)
    new = {}
    log("ruff check (E,F,W,I = flake8 + isort rules)")
    new["ruff check"] = timed([str(b / "ruff"), "check", "--no-cache", "--quiet", "--exit-zero",
                               "--select", "E,F,W,I", "--line-length", "79", str(target)], runs=RUNS)
    log("ruff format --check")
    new["ruff format"] = timed([str(b / "ruff"), "format", "--check", "--no-cache", "--quiet", str(target)],
                               ok_codes=ok, runs=RUNS)
    out["lint_old"], out["lint_new"] = old, new
    # Sanity check: each formatter must report having looked at every file.
    seen = {
        "black": sh([str(b / "black"), "--check", str(target)], check=False, env={"BLACK_CACHE_DIR": str(bc)}).stdout.strip().splitlines()[-1],
        "ruff format": sh([str(b / "ruff"), "format", "--check", "--no-cache", str(target)], check=False).stdout.strip().splitlines()[-1],
    }
    log(f"files seen: {seen}")
    for tool, line in seen.items():
        n = sum(int(x) for x in re.findall(r"(\d+) files?", line))
        if n < nfiles * 0.9:
            raise RuntimeError(f"{tool} only saw {n} of {nfiles} files: {line}")
    out["files_seen"] = seen

    # Type checking.
    target, nfiles, nlines = copy_pkg("rich")
    out["type_target"] = {"package": "rich", "files": nfiles, "lines": nlines}
    log(f"type target: rich, {nfiles} files, {nlines:,} lines")
    py = str(ENV / "bin" / "python")
    types = {}
    log("mypy (cold)")
    types["mypy"] = timed([str(b / "mypy"), "--no-incremental", "--cache-dir", "/dev/null",
                           "--python-executable", py, "--ignore-missing-imports", str(target)], ok_codes=ok, runs=RUNS)
    mc = WORK / "mypy-cache"
    rm(mc)
    sh([str(b / "mypy"), "--cache-dir", str(mc), "--python-executable", py, "--ignore-missing-imports", str(target)], check=False)
    log("mypy (warm cache, nothing changed)")
    types["mypy (warm cache)"] = timed([str(b / "mypy"), "--cache-dir", str(mc), "--python-executable", py,
                                        "--ignore-missing-imports", str(target)], ok_codes=ok, runs=RUNS)
    try:
        sh(["npx", "--yes", "pyright", "--version"])  # download once, untimed
        out["versions"]["pyright"] = tool_version(["npx", "--yes", "pyright", "--version"])
        log("pyright")
        types["pyright"] = timed(["npx", "--yes", "pyright", "--pythonpath", py, str(target)], ok_codes=ok, runs=RUNS)
    except Exception as e:  # node missing etc.
        log(f"pyright skipped: {e}")
    log("ty")
    types["ty"] = timed([str(b / "ty"), "check", "--python", str(ENV), str(target)], ok_codes=ok, runs=RUNS)
    out["types"] = types

    save("lint", out)


if __name__ == "__main__":
    main()
