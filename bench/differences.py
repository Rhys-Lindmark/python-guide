"""Differences beyond speed, measured on the two sample apps in examples/.

    python bench/differences.py            # bugs, bad input, lockfiles, layers
    python bench/differences.py setup      # fresh clone to passing tests (downloads packages)

1. bugs:      seed the same realistic mistakes into both apps, one at a time, and see what
              catches each: the project's own checks (2019: flake8 + mypy; 2026: ruff + ty),
              only the tests, or nothing.
2. bad_input: send the same bad requests to both apps and record what gets through.
3. lockfile:  what each lockfile pins and whether it can be verified.
4. layers:    what each tool is built on, read from installed packages: declared dependencies,
              and what compiled code ships in them (Rust, C++, Cython, mypyc).
5. setup:     commands and seconds from a fresh copy to passing tests, package cache already filled.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from common import ROOT, save

EX = ROOT / "examples"
OLD, NEW = EX / "old-2019", EX / "new-2026"
OLD_PY, NEW_PY = OLD / ".venv/bin/python", NEW / ".venv/bin/python"
IGNORE = shutil.ignore_patterns(".venv", "__pycache__", ".*_cache", "*.egg-info", "build")

# (what went wrong, 2019 file, find, replace, 2026 file, find, replace)
MISTAKES = [
    ("Misspelled a variable name",
     "orders/app.py", "    ORDERS.append(order)", "    ORDRES.append(order)",
     "src/orders/app.py", "    ORDERS.append(order)", "    ORDRES.append(order)"),
    ("Misspelled a field name",
     "orders/app.py", 'order %s", order["id"])', 'order %s", order["idd"])',
     "src/orders/app.py", 'order %s", order.id)', 'order %s", order.idd)'),
    ("Forgot a field can be missing (email is optional)",
     "orders/app.py", 'log.info("created order %s", order["id"])',
     'log.info("order %s from %s", order["id"], order["email"].split("@")[1])',
     "src/orders/app.py", 'log.info("created order %s", order.id)',
     'log.info("order %s from %s", order.id, order.email.split("@")[1])'),
    ("Passed a number where a file path belongs",
     "orders/app.py", "revenue_by_category(config.DATA_PATH)", "revenue_by_category(config.MAX_AMOUNT)",
     "src/orders/app.py", "revenue_by_category(settings.data_path)",
     "revenue_by_category(settings.max_amount)"),
    ("Returned the id instead of the order",
     "orders/app.py",
     '    body = dict(order, created=order["created"].isoformat())\n    return jsonify(body), 201',
     '    return order["id"], 201',
     "src/orders/app.py", "    return order\n", "    return order.id\n"),
    ("Bad default for a setting (text where a number belongs)",
     "orders/config.py", '"ORDERS_MAX_AMOUNT", "10000"', '"ORDERS_MAX_AMOUNT", "10k"',
     "src/orders/config.py", "max_amount: float = 10_000", 'max_amount: float = "10k"'),
    ("Called a method that doesn't exist",
     "orders/stats.py", '.to_dict("records")', '.to_dikt("records")',
     "src/orders/stats.py", ".fetchall()", ".fetch_all()"),
    ("Misspelled a column in the query",
     "orders/stats.py", 'df["amount"] > 0', 'df["amonut"] > 0',
     "src/orders/stats.py", "WHERE amount > 0", "WHERE amonut > 0"),
    ("Wrong argument in code no test covers (the CLI)",
     "orders/cli.py", "revenue_by_category(args.path)", "revenue_by_category(args.top)",
     "src/orders/cli.py", "revenue_by_category(path)", "revenue_by_category(top)"),
]

# Inputs that break the order rules both apps were written to enforce.
BAD_INPUTS = [
    ("user_id with a fraction", {"user_id": 7.9, "category": "books", "amount": 5}),
    ("user_id is true", {"user_id": True, "category": "books", "amount": 5}),
    ("email with nothing after @", {"user_id": 7, "category": "books", "amount": 5,
                                    "email": "ada@"}),
    ("email with no domain dot", {"user_id": 7, "category": "books", "amount": 5,
                                  "email": "ada@example"}),
    ("amount is not a number (NaN)", {"user_id": 7, "category": "books", "amount": "NaN"}),
    ("created is not a real date", {"user_id": 7, "category": "books", "amount": 5,
                                    "created": "2026-02-30T10:00:00"}),
    ("category in the wrong case", {"user_id": 7, "category": "Books", "amount": 5}),
    ("amount over the limit", {"user_id": 7, "category": "books", "amount": 10_001}),
    ("empty object", {}),
    ("a list, not an object", [{"user_id": 7}]),
    ("not JSON at all", None),
]

POST_OLD = """
import json, sys
from orders.app import app
c = app.test_client()
out = []
for body in json.load(sys.stdin):
    r = (c.post("/orders", data="hello", content_type="text/plain") if body is None
         else c.post("/orders", json=body))
    out.append({"status": r.status_code, "json": r.get_json(silent=True)})
print(json.dumps(out))
"""
POST_NEW = """
import json, sys
from fastapi.testclient import TestClient
from orders.app import app
c = TestClient(app)
out = []
for body in json.load(sys.stdin):
    r = (c.post("/orders", content="hello", headers={"content-type": "text/plain"})
         if body is None else c.post("/orders", json=body))
    out.append({"status": r.status_code, "json": r.json()})
print(json.dumps(out))
"""


def run(cmd: list[str], cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    import os
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                          env={**os.environ, **(env or {})})


def ensure_envs() -> None:
    if not NEW_PY.exists():
        run(["uv", "sync", "-q"], NEW)
    if not OLD_PY.exists():
        run(["uv", "venv", "-q", "--python", "3.12", ".venv"], OLD)
        run(["uv", "pip", "install", "-q", "--python", str(OLD_PY), "-r", "requirements.txt",
             "-r", "requirements-dev.txt", "-e", "."], OLD)


def messages(text: str) -> set[str]:
    """Checker messages with file positions removed, so a seeded bug shows as a new message."""
    return {re.sub(r":\d+(:\d+)?", "", line).strip() for line in text.splitlines()
            if not line.startswith("Found ") and re.search(r"(error|warning)\b|^\S+:\d+:\d+: [A-Z]+\d+|^(error|warning)\[", line)}


def check(side: str, copy: Path) -> tuple[set[str], bool]:
    """Run the project's own checks and its tests in a copy. Returns (messages, tests passed)."""
    if side == "old":
        bin_ = OLD / ".venv/bin"
        lint = run([str(bin_ / "flake8"), "orders", "tests"], copy).stdout
        types = run([str(bin_ / "mypy"), "orders", "--no-incremental"], copy).stdout
        tests = run([str(bin_ / "pytest"), "-q", "-p", "no:cacheprovider"], copy,
                    {"PYTHONPATH": str(copy)})
    else:
        bin_ = NEW / ".venv/bin"
        lint = run([str(bin_ / "ruff"), "check", "--no-cache", "--output-format", "concise"],
                   copy).stdout
        types = run([str(bin_ / "ty"), "check", "--python", str(NEW / ".venv"),
                     "--output-format", "concise"], copy).stdout
        tests = run([str(bin_ / "pytest"), "-q", "-p", "no:cacheprovider"], copy,
                    {"PYTHONPATH": f"{copy / 'src'}:{copy}"})
    return messages(lint) | messages(types), tests.returncode == 0


def bugs() -> list[dict]:
    work = Path(tempfile.mkdtemp(prefix="python-guide-bugs-"))
    base = {}
    for side, src in (("old", OLD), ("new", NEW)):
        shutil.copytree(src, work / side, ignore=IGNORE)
        base[side], passed = check(side, work / side)
        assert passed, f"{side} tests must pass before seeding mistakes"
    rows = []
    for what, of, ofind, orep, nf, nfind, nrep in MISTAKES:
        row = {"mistake": what}
        for side, f, find, rep in (("old", of, ofind, orep), ("new", nf, nfind, nrep)):
            path = work / side / f
            text = path.read_text()
            assert text.count(find) == 1, (side, f, find)
            path.write_text(text.replace(find, rep))
            msgs, passed = check(side, work / side)
            path.write_text(text)
            new_msgs = sorted(msgs - base[side])
            row[side] = {"caught_by": "checks" if new_msgs else "tests" if not passed else "nothing",
                         "messages": new_msgs[:3], "tests_failed": not passed}
        rows.append(row)
        print(f"  {what}: 2019 {row['old']['caught_by']}, 2026 {row['new']['caught_by']}")
    shutil.rmtree(work)
    return rows


def bad_input() -> list[dict]:
    bodies = json.dumps([b for _, b in BAD_INPUTS])
    got = {}
    for side, py, code, cwd in (("old", OLD_PY, POST_OLD, OLD), ("new", NEW_PY, POST_NEW, NEW)):
        p = subprocess.run([str(py), "-c", code], cwd=cwd, input=bodies, capture_output=True,
                           text=True, check=True)
        got[side] = json.loads(p.stdout.strip().splitlines()[-1])
    rows = []
    for (what, body), old, new in zip(BAD_INPUTS, got["old"], got["new"], strict=True):
        rows.append({"input": what, "body": body, "old": old, "new": new})
        print(f"  {what}: 2019 {old['status']}, 2026 {new['status']}")
    return rows


def lockfile() -> dict:
    req = (OLD / "requirements.txt").read_text() + (OLD / "requirements-dev.txt").read_text()
    lock = (NEW / "uv.lock").read_text()
    return {
        "old": {"files": ["requirements.txt", "requirements-dev.txt"],
                "pins": len(set(re.findall(r"^([A-Za-z0-9_.\-]+)==", req, re.M))),
                "hashes": req.count("sha256:"),
                "records_python": "requires-python" in req},
        "new": {"files": ["uv.lock"],
                "pins": lock.count("[[package]]"),
                "hashes": lock.count("sha256:"),
                "records_python": "requires-python" in lock},
    }


# Tool, the package to inspect, and what it was written in at the top layer.
LAYER_PACKAGES = ["pandas", "numpy", "polars", "polars_runtime_32", "pyarrow", "duckdb",
                  "flask", "werkzeug", "fastapi", "starlette", "pydantic", "pydantic_core",
                  "pip", "black", "isort", "flake8", "mypy", "ruff", "ty", "uvicorn"]


def native_kind(path: Path) -> str:
    data = path.read_bytes()
    if b"/rustc/" in data or b"library/core/src" in data:
        return "Rust"
    if b"CPyStatics" in data or b"mypyc" in data:
        return "Python compiled by mypyc"
    if b"__pyx_" in data:
        return "Cython (Python-like, compiled to C)"
    if b"St9exception" in data or b"NSt3__1" in data or b"__cxa_throw" in data:
        return "C++"
    return "C"


def layers() -> dict:
    # The benchmark env has most packages; Flask and pip live in the 2019 app's env.
    envs = [ROOT / ".work/env", OLD / ".venv", ROOT / ".work/piptools-venv"]
    envs = [e for e in envs if (e / "bin/python").exists()]
    code = ("import json, importlib.metadata as m, sys\n"
            "out = {}\n"
            "for name in sys.argv[1:]:\n"
            "    try:\n"
            "        d = m.distribution(name.replace('_', '-'))\n"
            "    except m.PackageNotFoundError:\n"
            "        continue\n"
            "    reqs = [r.split(';')[0].split('[')[0].split('>')[0].split('<')[0].split('=')[0]"
            ".split('!')[0].split('~')[0].strip() for r in (d.requires or []) if 'extra ==' not in r]\n"
            "    files = [str(f.locate()) for f in (d.files or [])]\n"
            "    out[name] = {'version': d.version, 'requires': reqs, 'files': files}\n"
            "print(json.dumps(out))")
    meta: dict = {}
    for env in envs:
        found = json.loads(subprocess.run([str(env / "bin/python"), "-c", code, *LAYER_PACKAGES],
                                          capture_output=True, text=True, check=True).stdout)
        meta = {**found, **meta}
    out = {}
    for name, m in meta.items():
        files = [Path(f) for f in m["files"] if Path(f).is_file()]
        py = [f for f in files if f.suffix == ".py"]
        native = [f for f in files if f.suffix in {".so", ".dylib"} or
                  (f.parent.name == "bin" and f.name in {"ruff", "uv", "ty"})]
        kinds: dict[str, int] = {}
        for f in native:
            kinds[native_kind(f)] = kinds.get(native_kind(f), 0) + f.stat().st_size
        out[name] = {
            "version": m["version"],
            "requires": sorted(set(m["requires"])),
            "python_lines": sum(len(f.read_bytes().splitlines()) for f in py),
            "native_mb": round(sum(kinds.values()) / 1e6, 1),
            "native_by_kind_mb": {k: round(v / 1e6, 1) for k, v in sorted(kinds.items(),
                                                                          key=lambda kv: -kv[1])},
        }
        print(f"  {name} {m['version']}: {out[name]['python_lines']} py lines, "
              f"native {out[name]['native_by_kind_mb']}, requires {out[name]['requires'][:6]}")
    uv = Path(shutil.which("uv") or "").resolve()
    ver = subprocess.run([str(uv), "--version"], capture_output=True, text=True).stdout.split()[1]
    out["uv"] = {"version": ver, "requires": [], "python_lines": 0,
                 "native_mb": round(uv.stat().st_size / 1e6, 1),
                 "native_by_kind_mb": {native_kind(uv): round(uv.stat().st_size / 1e6, 1)}}
    print(f"  uv {ver}: native {out['uv']['native_by_kind_mb']} (the binary on PATH)")
    return out


def setup() -> dict:
    """Fresh copy of each app to passing tests, package cache already filled."""
    work = Path(tempfile.mkdtemp(prefix="python-guide-setup-"))
    py312 = shutil.which("python3.12")
    old_steps = [[py312, "-m", "venv", ".venv"],
                 [".venv/bin/pip", "install", "-q", "-r", "requirements.txt",
                  "-r", "requirements-dev.txt"],
                 [".venv/bin/pip", "install", "-q", "-e", "."],
                 [".venv/bin/pytest", "-q", "-p", "no:cacheprovider"]]
    new_steps = [["uv", "run", "-q", "pytest", "-q", "-p", "no:cacheprovider"]]

    def once(side: str, src: Path, steps: list[list[str]], env: dict) -> float:
        # The package cache is kept between runs (filled by one untimed run first): a cold
        # cache measures the network, not the tools (see results/install_deep.json).
        d = work / side
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(src, d, ignore=IGNORE)
        t0 = time.perf_counter()
        for s in steps:
            subprocess.run(s, cwd=d, check=True, capture_output=True,
                           env={**os.environ, **env})
        return time.perf_counter() - t0

    def runs(side: str, src: Path, steps: list[list[str]], env: dict) -> dict:
        times = [round(once(side, src, steps, env), 3) for _ in range(3)]
        print(f"  {side}: {times}")
        return {"median_s": sorted(times)[1], "runs_s": times}

    pip_env = {"PIP_CACHE_DIR": str(work / "pip-cache"), "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    uv_env = {"UV_CACHE_DIR": str(work / "uv-cache"), "UV_PYTHON_DOWNLOADS": "never",
              "VIRTUAL_ENV": ""}
    once("old", OLD, old_steps, pip_env)  # untimed: fill the caches
    once("new", NEW, new_steps, uv_env)
    old = runs("old", OLD, old_steps, pip_env)
    new = runs("new", NEW, new_steps, uv_env)
    shutil.rmtree(work)
    return {"old": {"commands": [" ".join(Path(s[0]).name if i == 0 and s[0] == py312 else x
                                          for i, x in enumerate(s)) for s in old_steps],
                    "seconds": old},
            "new": {"commands": [" ".join(s[:2] + ["pytest"]) for s in new_steps], "seconds": new}}


FACTS_DATA = """
import json, numpy as np, pandas as pd, polars as pl, pyarrow as pa
s = pl.Series("x", np.arange(1_000_000))
a1, a2 = s.to_arrow(), s.to_arrow()
ptr = s.to_numpy().ctypes.data
df = pd.DataFrame({"x": np.arange(10), "s": ["a"] * 10})
print(json.dumps({
 "polars_two_arrow_exports_share_memory": a1.buffers()[1].address == a2.buffers()[1].address,
 "polars_arrow_and_numpy_views_share_memory": a1.buffers()[1].address == ptr,
 "polars_has_arrow_c_stream": hasattr(s, "__arrow_c_stream__"),
 "pandas_numeric_block_type": type(df._mgr.blocks[0].values).__module__ + "." + type(df._mgr.blocks[0].values).__name__,
 "pandas_string_dtype": str(df["s"].dtype), "pandas_string_storage": getattr(df["s"].dtype, "storage", None),
}))
"""
FACTS_WEB_NEW = """
import inspect, json, fastapi, starlette.applications as s
print(json.dumps({"fastapi_subclasses_starlette": issubclass(fastapi.FastAPI, s.Starlette),
                  "fastapi_call_is_async": inspect.iscoroutinefunction(fastapi.FastAPI.__call__),
                  "fastapi_call_params": list(inspect.signature(fastapi.FastAPI.__call__).parameters)[1:]}))
"""
FACTS_WEB_OLD = """
import inspect, json, flask
print(json.dumps({"flask_wsgi_params": list(inspect.signature(flask.Flask.wsgi_app).parameters)[1:],
                  "flask_call_is_async": inspect.iscoroutinefunction(flask.Flask.__call__),
                  "flask_request_from": flask.Flask.request_class.__mro__[1].__module__}))
"""


def layer_facts() -> dict:
    """Check, by running code, what each library stores data in and how it is called."""
    facts = {}
    for py, code in ((ROOT / ".work/env/bin/python", FACTS_DATA),
                     (ROOT / ".work/env/bin/python", FACTS_WEB_NEW), (OLD_PY, FACTS_WEB_OLD)):
        facts |= json.loads(subprocess.run([str(py), "-c", code], capture_output=True, text=True,
                                           check=True).stdout)
    print(f"  facts: {facts}")
    return facts


def main() -> None:
    sys.path.insert(0, str(Path(__file__).parent))
    ensure_envs()
    if sys.argv[1:] == ["setup"]:
        prev = json.loads((ROOT / "results/differences.json").read_text())
        prev["setup"] = setup()
        save("differences", prev)
        return
    print("bugs:")
    result = {"bugs": bugs()}
    print("bad input:")
    result["bad_input"] = bad_input()
    result["lockfile"] = lockfile()
    print("layers:")
    result["layers"] = layers()
    result["layer_facts"] = layer_facts()
    save("differences", result)


if __name__ == "__main__":
    main()
