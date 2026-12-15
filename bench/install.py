"""Resolve and install the same dependency set with the old tools (pip, pip-tools) and uv.

Both sides use the same Python interpreter and the same pinned file, so the
only variable is the installer. "Cold" means no package cache; "warm" means the
cache was already filled by an earlier run (the everyday case on a dev machine).
"""

from common import PY, WORK, ROOT, log, rm, save, sh, timed, tool_version

REQ_IN = ROOT / "bench" / "requirements.in"
PINNED = WORK / "pinned.txt"
RUNS = 3


def main() -> None:
    uv = "uv"
    # Pin once with uv so both installers install the exact same versions.
    sh([uv, "pip", "compile", str(REQ_IN), "-o", str(PINNED), "--python", PY, "-q"])

    # pip-tools lives in its own venv, as it usually did.
    tools = WORK / "piptools-venv"
    if not (tools / "bin" / "pip-compile").exists():
        sh([PY, "-m", "venv", str(tools)])
        sh([str(tools / "bin" / "pip"), "install", "-q", "pip-tools"])

    results: dict = {"packages": [l for l in PINNED.read_text().splitlines() if l and not l.startswith("#") and not l.startswith(" ")]}
    results["versions"] = {
        "pip": tool_version([str(tools / "bin" / "pip"), "--version"]),
        "pip-tools": tool_version([str(tools / "bin" / "pip-compile"), "--version"]),
        "uv": tool_version([uv, "--version"]),
    }

    # 1. Resolve (lock) from scratch.
    log("resolve: pip-compile (cold)")
    pipc_cache = WORK / "pipc-cache"
    try:
        results["resolve_old"] = timed(
            [str(tools / "bin" / "pip-compile"), "-q", "--cache-dir", str(pipc_cache), "--rebuild",
             str(REQ_IN), "-o", str(WORK / "pipc-out.txt")],
            setup=lambda: rm(pipc_cache), env={"PIP_NO_CACHE_DIR": "1"}, runs=RUNS)
    except RuntimeError as e:
        results["resolve_old"] = {"error": str(e)[-500:]}
    log("resolve: uv pip compile (cold)")
    results["resolve_new"] = timed(
        [uv, "pip", "compile", "-q", "--no-cache", "--python", PY, str(REQ_IN), "-o", str(WORK / "uvc-out.txt")],
        runs=RUNS)

    venv = WORK / "install-venv"

    # 2. Cold install: new venv, no cache.
    log("install cold: venv + pip")
    results["install_cold_old"] = timed(
        f'"{PY}" -m venv "{venv}" && "{venv}/bin/pip" install -q --disable-pip-version-check --no-cache-dir -r "{PINNED}"',
        setup=lambda: rm(venv), runs=RUNS)
    log("install cold: uv venv + uv pip")
    results["install_cold_new"] = timed(
        f'uv venv -q --python "{PY}" "{venv}" && uv pip install -q --no-cache --python "{venv}/bin/python" -r "{PINNED}"',
        setup=lambda: rm(venv), runs=RUNS)

    # 3. Warm install: new venv, cache already filled.
    pip_cache, uv_cache = WORK / "pip-cache", WORK / "uv-cache"
    rm(venv)
    sh(f'"{PY}" -m venv "{venv}" && "{venv}/bin/pip" install -q --disable-pip-version-check --cache-dir "{pip_cache}" -r "{PINNED}"')
    log("install warm: venv + pip")
    results["install_warm_old"] = timed(
        f'"{PY}" -m venv "{venv}" && "{venv}/bin/pip" install -q --disable-pip-version-check --cache-dir "{pip_cache}" -r "{PINNED}"',
        setup=lambda: rm(venv), runs=RUNS)
    rm(venv)
    sh(f'uv venv -q --python "{PY}" "{venv}" && uv pip install -q --python "{venv}/bin/python" -r "{PINNED}"', env={"UV_CACHE_DIR": str(uv_cache)})
    log("install warm: uv")
    results["install_warm_new"] = timed(
        f'uv venv -q --python "{PY}" "{venv}" && uv pip install -q --python "{venv}/bin/python" -r "{PINNED}"',
        setup=lambda: rm(venv), env={"UV_CACHE_DIR": str(uv_cache)}, runs=RUNS)

    save("install", results)


if __name__ == "__main__":
    main()
