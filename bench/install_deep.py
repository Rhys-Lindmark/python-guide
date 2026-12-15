"""Where does the time go in a fresh install, and what makes uv faster?

Follow-up to install.py. Same interpreter, same pinned file (.work/pinned.txt,
made by install.py), but each install is taken apart:

1. Phase breakdown of a cold install (resolve / download / unpack+link / bytecode).
   uv prints its own phase timings ("Resolved ... in", "Prepared ... in",
   "Installed ... in"); pip doesn't, so pip runs with -v and every output line
   is timestamped (first wheel download, "Installing collected packages",
   "Successfully installed" mark the phase edges).
2. Network removed: install from a local wheelhouse with --no-index.
3. Bytecode fairness: pip compiles .pyc by default, uv doesn't.
4. Lockfile workflow: `uv sync --frozen` vs `pip install -r pinned.txt`.
5. Settings: concurrent downloads, link mode, same-volume check.
6. A re-run of install.py's exact cold pair, with a bandwidth probe.

Everything temporary lives in .work/deep and is deleted at the end.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import statistics
import subprocess
import time
from pathlib import Path

from common import PY, ROOT, WORK, log, rm, sh, timed, tool_version
from common import save as _save


def save(name: str, data: dict) -> None:
    """Save without local paths: the repo becomes '.' and the home folder '~'."""
    text = json.dumps(data).replace(str(ROOT), ".").replace(str(Path.home()), "~")
    _save(name, json.loads(text))

PINNED = WORK / "pinned.txt"
DEEP = WORK / "deep"
VENV = DEEP / "venv"
WHEELS = DEEP / "wheels"
UV_CACHE = DEEP / "uv-cache"
PIP_CACHE = DEEP / "pip-cache"
PROJ = DEEP / "proj"
RUNS = int(os.environ.get("DEEP_RUNS", 3))
# DEEP_SKIP_COLD=1 skips the network-bound cold sections (for a quick check of the rest).
SKIP_COLD = os.environ.get("DEEP_SKIP_COLD") == "1"

# A 37 MB wheel from the pinned set, fetched with curl to see what the line
# was doing at that moment. Cold installs on home Wi-Fi swing with this.
PROBE_URL = ("https://files.pythonhosted.org/packages/61/81/dc5814d61f8c956363e81bcaba61b4712a5d227324d40c766b3858160711/"
             "pyarrow-26.0.1-cp312-cp312-macosx_12_0_arm64.whl")

# Never let uv fetch an interpreter; both sides use PY.
UV_ENV = {"UV_PYTHON_DOWNLOADS": "never", "UV_NO_PROGRESS": "1"}
PIP_FLAGS = "--disable-pip-version-check"

PIP_VENV = f'"{PY}" -m venv "{VENV}"'
UV_VENV = f'uv venv -q --python "{PY}" "{VENV}"'
UV_PIP = f'uv pip install --python "{VENV}/bin/python" -r "{PINNED}"'
PIP = f'"{VENV}/bin/pip" install {PIP_FLAGS} -r "{PINNED}"'
LOCAL = f'--no-index --find-links "{WHEELS}"'


# --------------------------------------------------------------------------
# Timing with phases

# uv prints "in 554ms", "in 37.18s", or past a minute "in 1m 05s".
UV_LINE = re.compile(r"^(Resolved|Prepared|Installed|Bytecode compiled) .*? in (?:(\d+)m )?([\d.]+)(ms|s)\s*$")


def run_lines(cmd: str, env: dict | None = None, cwd: Path | None = None) -> tuple[float, list[tuple[float, str]]]:
    """Run a shell command; return wall seconds and every output line with its timestamp."""
    t0 = time.perf_counter()
    p = subprocess.Popen(cmd, shell=True, env={**os.environ, **(env or {})}, cwd=cwd,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = [(time.perf_counter() - t0, line.rstrip("\n")) for line in p.stdout]
    p.wait()
    wall = time.perf_counter() - t0
    if p.returncode != 0:
        raise RuntimeError(f"{cmd!r} exited {p.returncode}:\n" + "\n".join(l for _, l in lines[-30:]))
    return wall, lines


def uv_phases(wall: float, lines: list[tuple[float, str]]) -> dict:
    """uv reports its own phase durations. 'startup' = everything before uv pip's first line (venv creation etc.)."""
    ph = {"startup": lines[0][0] if lines else 0.0}
    for _, text in lines:
        m = UV_LINE.match(text.strip())
        if m:
            name = {"Resolved": "resolve", "Prepared": "download+unpack", "Installed": "link",
                    "Bytecode compiled": "bytecode"}[m.group(1)]
            ph[name] = 60 * int(m.group(2) or 0) + float(m.group(3)) / (1000 if m.group(4) == "ms" else 1)
    ph["other"] = wall - sum(ph.values())
    return ph


def pip_phases(wall: float, lines: list[tuple[float, str]]) -> dict:
    """pip -v: timestamps of marker lines.

    startup  = start -> pip's first line (includes `python -m venv` when chained)
    resolve  = -> first wheel body download (metadata comes from PEP 658 .metadata files)
    download = -> "Installing collected packages" (pip downloads one wheel at a time)
    install  = -> "Successfully installed" (unzip + write files + compile .pyc unless --no-compile)
    """
    first = lines[0][0]
    dl = next((t for t, l in lines if re.match(r"^Downloading \S+\.whl \(", l)), None)
    inst = next(t for t, l in lines if l.startswith("Installing collected packages"))
    done = next(t for t, l in lines if l.startswith("Successfully installed"))
    ph = {"startup": first}
    if dl is None:  # --no-index: nothing to download
        ph.update({"resolve": inst - first, "download": 0.0})
    else:
        ph.update({"resolve": dl - first, "download": inst - dl})
    ph.update({"install": done - inst, "other": wall - done})
    return ph


def phased(cmd: str, kind: str, *, setup=None, env=None, cwd=None, runs=RUNS) -> dict:
    """Like common.timed, but also records per-phase times for each run."""
    walls, per = [], []
    for i in range(runs):
        if setup:
            setup()
        wall, lines = run_lines(cmd, env=env, cwd=cwd)
        ph = (uv_phases if kind == "uv" else pip_phases)(wall, lines)
        walls.append(round(wall, 3))
        per.append(ph)
        log(f"    run {i + 1}/{runs}: {wall:.2f}s  " + "  ".join(f"{k} {v:.2f}" for k, v in ph.items()))
    names = list(dict.fromkeys(k for ph in per for k in ph))
    phases = {}
    for k in names:
        vals = [round(ph.get(k, 0.0), 3) for ph in per]
        phases[k] = {"median_s": round(statistics.median(vals), 3), "runs_s": vals}
    return {"cmd": cmd, "median_s": round(statistics.median(walls), 3), "runs_s": walls, "phases": phases}


def plain(cmd: str, **kw) -> dict:
    return {"cmd": cmd, **timed(cmd, **kw)}


# --------------------------------------------------------------------------
# Helpers

def fresh_venv_dir() -> None:
    rm(VENV)


def fresh_venv_and(path: Path):
    def f():
        rm(VENV)
        rm(path)
        path.mkdir(parents=True, exist_ok=True)
    return f


def probe() -> dict:
    """One single-stream curl of a 37 MB wheel; MB/s at this moment."""
    p = sh(["curl", "-s", "-o", "/dev/null", "-w", "%{speed_download} %{time_total}", PROBE_URL], check=False)
    try:
        speed, total = p.stdout.split()
        r = {"at": time.strftime("%H:%M:%S"), "mb_per_s": round(float(speed) / 1e6, 1), "seconds": round(float(total), 2)}
    except ValueError:
        r = {"at": time.strftime("%H:%M:%S"), "error": (p.stdout or "")[-200:]}
    log(f"  bandwidth probe: {r}")
    return r


def free_gb() -> float:
    out = sh("diskutil info / | grep 'Container Free'").stdout
    return round(int(re.search(r"\((\d+) Bytes\)", out).group(1)) / 1e9, 1)


def volume_of(path: Path) -> dict:
    path.mkdir(parents=True, exist_ok=True)
    dev = sh(["stat", "-f", "%d", str(path)]).stdout.strip()
    mount = sh(f'df "{path}" | tail -1').stdout.split()[-1]
    return {"path": str(path), "device_id": dev, "mount": mount}


def site_stats(venv: Path) -> dict:
    sp = next((venv / "lib").glob("python3.*/site-packages"))
    files = pyc = size = 0
    for root, _, names in os.walk(sp):
        for n in names:
            files += 1
            pyc += n.endswith(".pyc")
            try:
                size += os.lstat(os.path.join(root, n)).st_size
            except OSError:
                pass
    return {"files": files, "pyc_files": pyc, "mb": round(size / 1e6, 1)}


# --------------------------------------------------------------------------

def main() -> None:
    gb = free_gb()
    log(f"disk free: {gb} GB")
    if gb < 25:
        raise SystemExit(f"only {gb} GB free; stopping")
    if not PINNED.exists():
        raise SystemExit("run install.py first (it writes .work/pinned.txt)")

    rm(DEEP)
    DEEP.mkdir(parents=True)
    sh(f'{PIP_VENV} && "{VENV}/bin/pip" --version')
    res: dict = {
        "pinned_packages": sum(1 for l in PINNED.read_text().splitlines() if l and l[0] not in "# "),
        "versions": {"pip": tool_version([str(VENV / "bin" / "pip"), "--version"]),
                     "uv": tool_version(["uv", "--version"])},
        "disk_free_gb_at_start": gb,
        "network_probes": [],
    }

    def mark() -> None:
        """Bandwidth probe, then save what we have so far (a crash late in the run keeps the early numbers)."""
        res["network_probes"].append(probe())
        save("install_deep", {"partial": True, **res})

    # -- Same volume? (clone/hardlink only work within one APFS volume)
    tmp = Path(os.environ.get("TMPDIR", "/tmp"))  # where `uv --no-cache` puts its throwaway cache
    vols = {k: volume_of(p) for k, p in {
        "uv_cache_install_py": WORK / "uv-cache", "uv_cache_this_script": UV_CACHE,
        "venv": DEEP, "tmpdir_for_no_cache": tmp}.items()}
    vols["all_same_device"] = len({v["device_id"] for v in vols.values() if isinstance(v, dict)}) == 1
    res["volumes"] = vols
    log(f"same volume: {vols['all_same_device']}")

    # -- Venv creation alone (it is inside every install command below)
    log("venv creation")
    res["venv_create"] = {
        "python -m venv (bootstraps pip)": plain(PIP_VENV, setup=fresh_venv_dir, runs=RUNS),
        "uv venv": plain(UV_VENV, setup=fresh_venv_dir, runs=RUNS),
    }

    if not SKIP_COLD:
        # -- 6. install.py's exact cold pair, re-run
        mark()
        log("rerun install.py cold pair: pip")
        orig = {}
        orig["pip_cold"] = plain(f'"{PY}" -m venv "{VENV}" && "{VENV}/bin/pip" install -q --disable-pip-version-check --no-cache-dir -r "{PINNED}"',
                                 setup=fresh_venv_dir, runs=RUNS)
        mark()
        log("rerun install.py cold pair: uv")
        orig["uv_cold"] = plain(f'uv venv -q --python "{PY}" "{VENV}" && uv pip install -q --no-cache --python "{VENV}/bin/python" -r "{PINNED}"',
                                setup=fresh_venv_dir, env=UV_ENV, runs=RUNS)
        res["original_cold_rerun"] = orig
        mark()

        # -- 1. Phase breakdown, cold (network, no cache)
        log("breakdown cold: pip -v")
        cold = {}
        cold["pip_default"] = phased(f"{PIP_VENV} && {PIP} -v --no-cache-dir", "pip", setup=fresh_venv_dir)
        mark()
        log("breakdown cold: uv")
        cold["uv_default"] = phased(f"{UV_VENV} && {UV_PIP} --no-cache", "uv", setup=fresh_venv_dir, env=UV_ENV)
        # -- 3. bytecode fairness, cold
        log("bytecode cold: pip --no-compile")
        cold["pip_no_compile"] = phased(f"{PIP_VENV} && {PIP} -v --no-cache-dir --no-compile", "pip", setup=fresh_venv_dir)
        mark()
        log("bytecode cold: uv --compile-bytecode")
        cold["uv_compile_bytecode"] = phased(f"{UV_VENV} && {UV_PIP} --no-cache --compile-bytecode", "uv",
                                             setup=fresh_venv_dir, env=UV_ENV)
        res["cold_network"] = cold
        mark()

        # -- 5a. concurrent downloads (documented default is 50)
        conc = {"default (50)": {"same_as": "cold_network.uv_default"}}
        for n in (1, 8, 200):
            log(f"uv cold, UV_CONCURRENT_DOWNLOADS={n}")
            conc[str(n)] = phased(f"{UV_VENV} && {UV_PIP} --no-cache", "uv", setup=fresh_venv_dir,
                                  env={**UV_ENV, "UV_CONCURRENT_DOWNLOADS": str(n)})
        res["concurrent_downloads_cold"] = conc
        mark()

    # -- 2. Wheelhouse: download once, then install with no network
    log("wheelhouse: pip download (resolve + download only, no install)")
    t0 = time.perf_counter()
    rm(VENV)
    sh(PIP_VENV)
    sh(f'"{VENV}/bin/pip" download -q {PIP_FLAGS} --no-cache-dir --only-binary=:all: --dest "{WHEELS}" -r "{PINNED}"')
    wheels = sorted(WHEELS.glob("*.whl"))
    sizes = sorted(((w.stat().st_size, w.name) for w in wheels), reverse=True)
    total = sum(s for s, _ in sizes)
    res["download_size"] = {
        "wheels": len(wheels),
        "total_mb": round(total / 1e6, 1),
        "largest": [{"wheel": n, "mb": round(s / 1e6, 1)} for s, n in sizes[:8]],
        "top8_share": round(sum(s for s, _ in sizes[:8]) / total, 3),
        "pip_download_once_s": round(time.perf_counter() - t0, 2),
    }
    log(f"  {len(wheels)} wheels, {total / 1e6:.0f} MB")

    wh = {}
    log("wheelhouse: pip default (compiles .pyc)")
    wh["pip_default"] = phased(f"{PIP_VENV} && {PIP} -v --no-cache-dir {LOCAL}", "pip", setup=fresh_venv_dir)
    res["site_packages_pip"] = site_stats(VENV)
    log("wheelhouse: pip --no-compile")
    wh["pip_no_compile"] = phased(f"{PIP_VENV} && {PIP} -v --no-cache-dir --no-compile {LOCAL}", "pip", setup=fresh_venv_dir)
    log("wheelhouse: uv default (no .pyc)")
    wh["uv_default"] = phased(f"{UV_VENV} && {UV_PIP} --no-cache {LOCAL}", "uv", setup=fresh_venv_dir, env=UV_ENV)
    res["site_packages_uv"] = site_stats(VENV)
    log("wheelhouse: uv --compile-bytecode")
    wh["uv_compile_bytecode"] = phased(f"{UV_VENV} && {UV_PIP} --no-cache --compile-bytecode {LOCAL}", "uv",
                                       setup=fresh_venv_dir, env=UV_ENV)
    res["site_packages_uv_compiled"] = site_stats(VENV)
    res["wheelhouse_no_network"] = wh

    # -- 4. Lockfile workflow
    PROJ.mkdir(parents=True)
    direct = [l.split("#")[0].strip() for l in (Path(__file__).parent / "requirements.in").read_text().splitlines()]
    direct = [d for d in direct if d]
    pins = [l.strip() for l in PINNED.read_text().splitlines() if l and l[0] not in "# "]
    q = lambda xs: "\n".join(f'    "{x}",' for x in xs)
    (PROJ / "pyproject.toml").write_text(
        '[project]\nname = "bench-proj"\nversion = "0"\nrequires-python = ">=3.12"\n'
        f"dependencies = [\n{q(direct)}\n]\n\n"
        "[tool.uv]\n# Pin the lock to exactly the versions pip installs from pinned.txt.\n"
        f"constraint-dependencies = [\n{q(pins)}\n]\n")
    lock_env = {**UV_ENV, "UV_CACHE_DIR": str(UV_CACHE)}
    t0 = time.perf_counter()
    sh(f'uv lock -q --python "{PY}"', cwd=PROJ, env=lock_env)
    lock_s = round(time.perf_counter() - t0, 2)
    locked = re.findall(r'^name = "([^"]+)"\nversion = "([^"]+)"', (PROJ / "uv.lock").read_text(), re.M)
    locked = {f"{n}=={v}" for n, v in locked if n != "bench-proj"}
    pinned_set = {p.lower() for p in pins}
    # uv.lock is universal, so it can hold Windows-only extras (colorama) that never install on macOS;
    # what matters is the installed set, checked after the first sync below.
    lockflow = {"uv_lock_once_s": lock_s, "locked_packages": len(locked),
                "lock_has_every_pin": pinned_set <= locked, "lock_extras": sorted(locked - pinned_set)}
    rm(UV_CACHE)

    venv_p = PROJ / ".venv"
    sync = f'uv sync --frozen --python "{PY}"'
    log("lockfile: uv sync --frozen, cold (no cache)")
    lockflow["uv_sync_frozen_cold"] = phased(f"{sync} --no-cache", "uv", cwd=PROJ, env=UV_ENV,
                                             setup=lambda: rm(venv_p))
    frozen = {l.strip().lower() for l in sh(f'uv pip freeze --python "{venv_p}/bin/python"').stdout.splitlines() if "==" in l}
    lockflow["synced_set_equals_pinned"] = frozen == pinned_set
    cfg = (venv_p / "pyvenv.cfg").read_text()
    lockflow["sync_venv_python"] = next((l for l in cfg.splitlines() if l.startswith(("home", "version"))), "")
    rm(venv_p)
    sh(sync, cwd=PROJ, env={**UV_ENV, "UV_CACHE_DIR": str(UV_CACHE)})  # fill cache
    log("lockfile: uv sync --frozen, warm")
    lockflow["uv_sync_frozen_warm"] = phased(sync, "uv", cwd=PROJ, env={**UV_ENV, "UV_CACHE_DIR": str(UV_CACHE)},
                                             setup=lambda: rm(venv_p))
    lockflow["pip_cold"] = {"same_as": "original_cold_rerun.pip_cold"}
    rm(VENV)
    sh(f'{PIP_VENV} && {PIP} -q --cache-dir "{PIP_CACHE}"')  # fill pip cache
    log("lockfile: pip warm")
    lockflow["pip_warm"] = phased(f'{PIP_VENV} && {PIP} -v --cache-dir "{PIP_CACHE}"', "pip", setup=fresh_venv_dir)
    log("lockfile: pip warm --no-deps (skip resolution, closest to --frozen)")
    lockflow["pip_warm_no_deps"] = phased(f'{PIP_VENV} && {PIP} -v --no-deps --cache-dir "{PIP_CACHE}"', "pip",
                                          setup=fresh_venv_dir)
    res["lockfile_workflow"] = lockflow

    # -- 5b. link modes, warm cache (filled by the uv sync above)
    links = {}
    for mode in ("clone", "hardlink", "copy"):
        log(f"uv warm, --link-mode {mode}")
        links[mode] = phased(f"{UV_VENV} && {UV_PIP} --link-mode {mode}", "uv", setup=fresh_venv_dir,
                             env={**UV_ENV, "UV_CACHE_DIR": str(UV_CACHE)})
    log("uv warm, --link-mode clone --compile-bytecode")
    links["clone+compile-bytecode"] = phased(f"{UV_VENV} && {UV_PIP} --link-mode clone --compile-bytecode", "uv",
                                             setup=fresh_venv_dir, env={**UV_ENV, "UV_CACHE_DIR": str(UV_CACHE)})
    res["link_mode_warm"] = links
    mark()

    save("install_deep", res)
    rm(DEEP)
    log(f"removed {DEEP.relative_to(WORK.parent)}; disk free {free_gb()} GB")


if __name__ == "__main__":
    main()
