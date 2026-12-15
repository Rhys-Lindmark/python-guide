"""How far have the 2026 Python practices actually spread?

Three independent measurements, written to results/adoption.json:

1. Installer share of PyPI downloads, by month (public ClickHouse PyPI dataset,
   the one behind clickpy.clickhouse.com), plus a one-day sample that splits
   each installer's downloads into CI and non-CI.
2. What real repositories configure: the GitHub repos behind the top 1,000
   PyPI packages, and a random sample of active Python repos on GitHub.
   One GraphQL call per batch of repos reads the root file listing and a
   handful of small config files. Nothing is cloned or installed.
3. Survey cross-check (PSF/JetBrains Python Developers Survey and the
   DSF/JetBrains Django Developers Survey), copied from the official pages.

Run:  uv run --no-project --with httpx python bench/adoption.py
Needs `gh` logged in (GitHub API). Uses no other credentials.
Intermediate API responses are cached in $ADOPTION_CACHE (default: a temp dir)
so a crashed run can resume; delete that dir to re-measure from scratch.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "adoption.json"
CACHE = Path(os.environ.get("ADOPTION_CACHE", Path(tempfile.gettempdir()) / "python-guide-adoption-cache"))
CACHE.mkdir(parents=True, exist_ok=True)

TODAY = dt.date.today()
UA = "python-guide-adoption-bench/1.0 (+https://ai.rhyslindmark.com/python)"
http = httpx.Client(headers={"User-Agent": UA}, timeout=60, follow_redirects=True)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def cached(key: str, fn):
    """Memoise an API result on disk under CACHE (JSON)."""
    path = CACHE / (hashlib.sha1(key.encode()).hexdigest()[:20] + ".json")
    if path.exists():
        return json.loads(path.read_text())
    val = fn()
    path.write_text(json.dumps(val))
    return val


def pct(n: float, d: float, nd: int = 1):
    return round(100 * n / d, nd) if d else None


# ---------------------------------------------------------------------------
# 1. Installer share on PyPI (ClickHouse public PyPI dataset)
# ---------------------------------------------------------------------------

CH_URL = "https://sql-clickhouse.clickhouse.com/"
CH_USER = "demo"  # public read-only user, no password
INSTALLER_TABLE = "pypi.pypi_downloads_per_day_by_version_by_installer_by_type"
# The demo user caps each query at 1e9 rows read and, by default, *silently*
# truncates (read_overflow_mode=break). We force 'throw' so a truncated answer
# is an error, and scan the table in project-name ranges small enough to fit.
CH_SETTINGS = {"read_overflow_mode": "throw", "max_execution_time": "150", "wait_end_of_query": "1"}
CHUNK_ROWS = 800_000_000


class CHError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(f"ClickHouse error {code}: {msg}")
        self.code = code


def ch(sql: str, **overrides: str) -> list[list[str]]:
    for attempt in range(4):
        try:
            r = http.post(CH_URL, params={"user": CH_USER, **CH_SETTINGS, **overrides}, content=sql.encode(), timeout=200)
        except httpx.HTTPError as e:
            if attempt == 3:
                raise
            log(f"  clickhouse network error {e!r}, retrying")
            time.sleep(5 * (attempt + 1))
            continue
        code = r.headers.get("X-ClickHouse-Exception-Code")
        if r.status_code != 200 or code or "DB::Exception" in r.text[-2000:]:
            c = int(code or 0)
            if c in (202, 203, 209, 210) and attempt < 3:  # too many queries / network; retry
                time.sleep(10 * (attempt + 1))
                continue
            if c == 201:  # hourly quota of the public demo user (60 queries, 1e10 rows read, ...): wait it out
                m = re.search(r"Interval will end at (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", r.text)
                tz = ZoneInfo(r.headers.get("X-ClickHouse-Timezone") or "UTC")
                wait = 600.0
                if m:
                    end = dt.datetime.fromisoformat(m.group(1)).replace(tzinfo=tz)
                    wait = max(30.0, (end - dt.datetime.now(dt.timezone.utc)).total_seconds() + 30)
                log(f"  ClickHouse demo quota reached ({r.text[:160].strip()}); sleeping {wait / 60:.0f} min")
                time.sleep(wait)
                return ch(sql, **overrides)
            raise CHError(c, r.text[:400])
        return [line.split("\t") for line in r.text.splitlines() if line]
    raise RuntimeError("unreachable")


def q(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def where_range(lo: str | None, hi: str | None) -> str:
    parts = []
    if lo is not None:
        parts.append(f"project >= {q(lo)}")
    if hi is not None:
        parts.append(f"project < {q(hi)}")
    return " AND ".join(parts) or "1"


def plan_chunks() -> list[tuple[str | None, str | None]]:
    """Split the project keyspace into ranges of ~CHUNK_ROWS rows, in one query over the table's
    primary index (one entry per 8,192-row granule, keyed by its first project name)."""
    def fetch():
        rows = ch(
            "SELECT intDiv(cum, " + str(CHUNK_ROWS) + ") AS b, min(project) FROM ("
            "SELECT project, sum(rows_in_granule) OVER (ORDER BY project, mark_number ROWS UNBOUNDED PRECEDING) AS cum "
            f"FROM mergeTreeIndex('pypi', '{INSTALLER_TABLE.split('.')[1]}', with_marks = false)) "
            "GROUP BY b ORDER BY b"
        )
        return [r[1] for r in rows]
    bounds: list[str | None] = [None] + cached(f"ch-boundaries-v2|{CHUNK_ROWS}", fetch)[1:] + [None]
    return list(zip(bounds[:-1], bounds[1:]))


def split_range(lo, hi):
    """Return a project name roughly in the middle of [lo, hi)."""
    w = where_range(lo, hi)
    n = int(ch(f"SELECT count() FROM (SELECT DISTINCT project FROM pypi.pypi_downloads WHERE {w})")[0][0])
    if n < 2:
        return None
    return ch(f"SELECT project FROM (SELECT DISTINCT project FROM pypi.pypi_downloads WHERE {w}) "
              f"ORDER BY project LIMIT 1 OFFSET {n // 2}")[0][0]


def run_chunk(lo, hi, start: str, end: str) -> list[list[str]]:
    sql = (
        f"SELECT toStartOfMonth(date) AS m, installer, sum(count) AS c, uniqExact(date) AS days "
        f"FROM {INSTALLER_TABLE} WHERE {where_range(lo, hi)} AND date >= '{start}' AND date < '{end}' "
        f"GROUP BY m, installer"
    )
    try:
        return cached(f"ch-chunk-v1|{lo}|{hi}|{start}|{end}", lambda: ch(sql))
    except CHError as e:
        if e.code not in (158, 159, 160, 241):  # too many rows / timeout / too slow / memory
            raise
        mid = split_range(lo, hi)
        if mid is None:
            raise
        log(f"  chunk [{lo}, {hi}) too big ({e.code}); splitting at {mid!r}")
        return run_chunk(lo, mid, start, end) + run_chunk(mid, hi, start, end)


MAIN_INSTALLERS = ["uv", "pip", "poetry", "pdm"]


def installer_share() -> dict:
    # Latest day loaded into the installer table (a full max() over it exceeds the read cap; boto3 is downloaded every day).
    max_date = ch(f"SELECT max(date) FROM {INSTALLER_TABLE} WHERE project = 'boto3'")[0][0]
    last_full = dt.date.fromisoformat(max_date).replace(day=1)  # first day of the last (possibly partial) month
    # Only use months that are complete in the installer table.
    end = last_full
    start = (end - dt.timedelta(days=1)).replace(day=1)
    for _ in range(23):
        start = (start - dt.timedelta(days=1)).replace(day=1)
    s, e = start.isoformat(), end.isoformat()
    log(f"installer share: months {s} .. {e} (exclusive); planning chunks")
    chunks = plan_chunks()
    log(f"  {len(chunks)} chunks of <= {CHUNK_ROWS:,} rows")
    agg: dict[str, Counter] = {}
    days: dict[str, int] = {}
    t0 = time.time()
    for k, (lo, hi) in enumerate(chunks):
        for m, inst, c, d in run_chunk(lo, hi, s, e):
            agg.setdefault(m, Counter())[inst] += int(c)
            days[m] = max(days.get(m, 0), int(d))
        log(f"  chunk {k + 1}/{len(chunks)} done ({time.time() - t0:.0f}s)")
    # Cross-check: total downloads per month from an independent rollup table.
    check = {r[0]: int(r[1]) for r in ch(
        f"SELECT month, sum(count) FROM pypi.pypi_downloads_per_month "
        f"WHERE month >= '{s}' AND month < '{e}' GROUP BY month")}
    months = []
    for m in sorted(agg):
        c = agg[m]
        total = sum(c.values())
        by = {i: c.get(i, 0) for i in MAIN_INSTALLERS}
        by["other"] = total - sum(by.values())
        tools = sum(by[i] for i in MAIN_INSTALLERS)
        other_detail = {(i or "(none)"): n for i, n in c.most_common() if i not in MAIN_INSTALLERS}
        months.append({
            "month": m[:7],
            "days_with_data": days[m],
            "total_downloads": total,
            "per_month_table_total": check.get(m),
            "downloads": by,
            "share_of_all_downloads_pct": {i: pct(n, total, 2) for i, n in by.items()},
            "share_of_uv_pip_poetry_pdm_pct": {i: pct(by[i], tools, 2) for i in MAIN_INSTALLERS},
            "other_breakdown": dict(list(other_detail.items())[:12]),
        })
    return {
        "what": "Share of all PyPI file downloads per calendar month, by the installer named in the "
                "download's user agent (linehaul). Denominator = every download PyPI logged that month, "
                "including mirrors, browsers and unidentified clients.",
        "source": "ClickHouse public PyPI dataset (mirror of BigQuery bigquery-public-data.pypi.file_downloads), "
                  f"{CH_URL} user '{CH_USER}', table {INSTALLER_TABLE}",
        "query_template": f"SELECT toStartOfMonth(date) m, installer, sum(count) FROM {INSTALLER_TABLE} "
                          f"WHERE project >= <lo> AND project < <hi> AND date >= '{s}' AND date < '{e}' "
                          "GROUP BY m, installer  -- run over project-name ranges, summed; "
                          "SETTINGS read_overflow_mode='throw'",
        "why_chunked": "The demo user caps reads at 1e9 rows and truncates silently by default "
                       "(read_overflow_mode=break); a single query over this ~11.7e9-row table returns "
                       "wrong, too-small totals. Each chunk is run with read_overflow_mode=throw.",
        "dataset_latest_date": max_date,
        "range": [s, e],
        "chunks": len(chunks),
        "validation": "per_month_table_total is the same month's total from pypi.pypi_downloads_per_month "
                      "(a separate rollup of the same raw data); the two should agree closely.",
        "months": months,
    }


def ci_sample(projects: list[str], dates: list[str]) -> dict:
    """Installer x CI-flag breakdown for a few top projects on single days (raw per-download table)."""
    out = {}
    for d in dates:
        tot: dict[str, Counter] = {}
        meta = 0
        for k in range(0, len(projects), 5):  # 5 projects per query keeps each under the 1e9-row cap
            part = projects[k:k + 5]
            rows = cached(f"ch-ci-v2|{','.join(part)}|{d}", lambda part=part: ch(
                f"SELECT installer, toString(ci), count(), countIf(endsWith(filename, '.metadata')) "
                f"FROM pypi.pypi WHERE project IN ({','.join(q(p) for p in part)}) AND date = '{d}' "
                f"GROUP BY installer, ci"))
            for inst, ci, c, md in rows:
                tot.setdefault(inst or "(none)", Counter())[ci] += int(c)
                meta += int(md)
        all_n = sum(sum(v.values()) for v in tot.values())
        non_ci = sum(v.get("false", 0) for v in tot.values())
        ci_n = sum(v.get("true", 0) for v in tot.values())
        per = {}
        for inst in MAIN_INSTALLERS:
            v = tot.get(inst, Counter())
            n = sum(v.values())
            per[inst] = {
                "downloads": n,
                "ci_true": v.get("true", 0), "ci_false": v.get("false", 0), "ci_unknown": v.get("unknown", 0),
                "pct_of_this_installers_downloads_flagged_ci": pct(v.get("true", 0), n),
                "share_of_all_downloads_pct": pct(n, all_n),
                "share_of_non_ci_downloads_pct": pct(v.get("false", 0), non_ci),
                "share_of_ci_downloads_pct": pct(v.get("true", 0), ci_n),
            }
        out[d] = {"total_downloads": all_n, "ci_true_total": ci_n, "ci_false_total": non_ci,
                  "metadata_file_downloads_logged": meta, "by_installer": per}
        log(f"  CI sample {d}: uv {per['uv']['share_of_all_downloads_pct']}% of all, "
            f"{per['uv']['share_of_non_ci_downloads_pct']}% of non-CI")
    return {
        "what": "For the top projects by downloads, on single weekdays: each installer's downloads split by "
                "the 'ci' flag the installer reports (true when CI env vars such as CI are set). "
                "Shares are of the downloads of these projects on that day.",
        "source": "ClickHouse table pypi.pypi (one row per download), "
                  "SELECT installer, ci, count(), countIf(endsWith(filename,'.metadata')) FROM pypi.pypi "
                  "WHERE project IN (<5 projects>) AND date = <d> GROUP BY installer, ci",
        "projects": projects,
        "days": out,
    }


def ci_flag_coverage(project: str = "pdm") -> dict:
    """Share of rows whose ci flag is 'unknown', by month, for one mid-sized project (cheap to scan)."""
    rows = cached(f"ch-cicov-v1|{project}", lambda: ch(
        f"SELECT toStartOfMonth(date) AS m, round(100 * countIf(ci = 'unknown') / count(), 1), count() "
        f"FROM pypi.pypi WHERE project = {q(project)} AND date >= '2025-06-01' GROUP BY m ORDER BY m"))
    return {
        "what": f"Percent of downloads of '{project}' whose ci flag is 'unknown', by month. The flag is "
                "missing (100% unknown) before January 2026, so CI splits are only possible from then on.",
        "months": {m[:7]: {"unknown_pct": float(u), "downloads": int(n)} for m, u, n in rows},
    }


# ---------------------------------------------------------------------------
# 2. What repositories configure (GitHub)
# ---------------------------------------------------------------------------

TOP_URL = "https://hugovk.github.io/top-pypi-packages/top-pypi-packages.min.json"
GH_RE = re.compile(r"github\.com[/:]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", re.I)
BAD_OWNERS = {"sponsors", "orgs", "apps", "features", "marketplace", "topics", "about", "pricing", "settings"}
URL_KEY_ORDER = ["source", "repository", "repo", "code", "github", "homepage", "home", "issues", "tracker",
                 "bug", "changelog", "changes", "release", "documentation", "docs"]


def github_from_urls(urls: list[str]) -> str | None:
    for u in urls:
        if not u:
            continue
        m = GH_RE.search(u)
        if m and m.group(1).lower() not in BAD_OWNERS:
            repo = re.sub(r"\.git$", "", m.group(2))
            if repo and repo not in (".", ".."):
                return f"{m.group(1)}/{repo}"
    return None


def pypi_repo(name: str) -> dict:
    """Latest version's project URLs from PyPI, via the small RSS + version-JSON endpoints
    (the plain /pypi/<name>/json document lists every release and can be ~1 MB)."""
    def fetch():
        try:
            r = http.get(f"https://pypi.org/rss/project/{name}/releases.xml")
            ver = None
            if r.status_code == 200:
                m = re.search(r"<item>\s*<title>([^<]+)</title>", r.text)
                ver = m.group(1).strip() if m else None
            url = f"https://pypi.org/pypi/{name}/{ver}/json" if ver else f"https://pypi.org/pypi/{name}/json"
            r = http.get(url)
            if r.status_code != 200:
                return {"error": f"http {r.status_code}"}
            info = r.json()["info"]
            pu = info.get("project_urls") or {}
            ordered = sorted(pu.items(), key=lambda kv: next(
                (i for i, k in enumerate(URL_KEY_ORDER) if k in kv[0].lower()), 99))
            urls = [v for _, v in ordered] + [info.get("home_page"), info.get("download_url")]
            return {"version": info.get("version"), "repo": github_from_urls(urls)}
        except Exception as e:  # noqa: BLE001
            return {"error": repr(e)[:200]}
    return cached(f"pypi-v1|{name}", fetch)


def gh_json(args: list[str], stdin: str | None = None):
    for attempt in range(5):
        p = subprocess.run(["gh", "api", *args], input=stdin, capture_output=True, text=True)
        out = p.stdout.strip()
        if out:
            try:
                data = json.loads(out)
            except json.JSONDecodeError:
                data = None
            if data is not None:
                msg = json.dumps(data)[:300] if isinstance(data, dict) else ""
                if "rate limit" in msg.lower() or "secondary rate" in msg.lower():
                    log("  GitHub rate limit; sleeping 60s")
                    time.sleep(60)
                    continue
                return data
        log(f"  gh api failed ({p.returncode}): {p.stderr.strip()[:200]}; retry {attempt + 1}")
        time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"gh api {args[:3]} kept failing")


FILES = {
    "pyproject": "pyproject.toml", "setupcfg": "setup.cfg", "toxini": "tox.ini",
    "precommit": ".pre-commit-config.yaml", "setuppy": "setup.py", "reqs": "requirements.txt",
}
REPO_FIELDS = (
    "nameWithOwner isArchived isFork stargazerCount pushedAt createdAt primaryLanguage { name } "
    'root: object(expression: "HEAD:") { ... on Tree { entries { name type } } } '
    + " ".join(f'{k}: object(expression: "HEAD:{v}") {{ ... on Blob {{ text byteSize }} }}' for k, v in FILES.items())
)


def fetch_repos(full_names: list[str], tag: str, batch: int = 20) -> dict[str, dict | None]:
    """GraphQL: root listing + small config files for each repo, `batch` repos per call."""
    out: dict[str, dict | None] = {}
    todo = sorted(set(full_names))
    for k in range(0, len(todo), batch):
        part = todo[k:k + batch]

        def fetch(part=part):
            body = "query { " + " ".join(
                f"r{i}: repository(owner: {json.dumps(n.split('/')[0])}, name: {json.dumps(n.split('/')[1])}) {{ {REPO_FIELDS} }}"
                for i, n in enumerate(part)) + " rateLimit { cost remaining } }"
            data = gh_json(["graphql", "--input", "-"], stdin=json.dumps({"query": body}))
            d = (data or {}).get("data") or {}
            if not d and data and data.get("errors"):
                # A query-level failure (e.g. timeout on a huge batch): retry one by one.
                if len(part) > 1:
                    return {n: v for n in part for v in [fetch_repos([n], tag, 1).get(n)]}
            return {n: d.get(f"r{i}") for i, n in enumerate(part)}
        res = cached(f"gh-{tag}-v1|" + ",".join(part), fetch)
        out.update(res)
        if (k // batch) % 10 == 0:
            log(f"  {tag}: fetched {min(k + batch, len(todo))}/{len(todo)} repos")
    return out


SEC = lambda name: re.compile(r"^\s*\[\s*" + name + r"\s*\]", re.M)  # noqa: E731
RE_SETUPCFG = {
    "flake8": SEC(r"flake8"), "isort": SEC(r"(?:tool:)?isort"), "mypy": SEC(r"mypy(?:-[^\]]*)?"),
}
PRECOMMIT = {
    "ruff": re.compile(r"ruff-pre-commit|id:\s*ruff(-check|-format)?\b"),
    "black": re.compile(r"psf/black|black-pre-commit-mirror|id:\s*black\b"),
    "isort": re.compile(r"pycqa/isort|id:\s*isort\b", re.I),
    "flake8": re.compile(r"pycqa/flake8|id:\s*flake8\b", re.I),
    "mypy": re.compile(r"mirrors-mypy|id:\s*mypy\b"),
    "pyright": re.compile(r"id:\s*(based)?pyright\b"),
    "ty": re.compile(r"id:\s*ty(-check)?\b"),
}
BACKENDS = [
    ("uv_build", "uv_build"), ("hatchling", "hatchling"), ("poetry.core", "poetry-core"),
    ("poetry.masonry", "poetry-core"), ("flit_core", "flit"), ("pdm.backend", "pdm"), ("pdm.pep517", "pdm"),
    ("setuptools", "setuptools"), ("maturin", "maturin"), ("scikit_build_core", "scikit-build-core"),
    ("mesonpy", "meson-python"),
]


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def text_of(repo: dict, key: str) -> str | None:
    blob = repo.get(key)
    return blob.get("text") if isinstance(blob, dict) else None


def collect_requirements(py: dict, reqs_txt: str | None, setup_py: str | None) -> list[tuple[str, str]]:
    """(normalized name, specifier) pairs from every dependency list we can read cheaply."""
    out: list[tuple[str, str]] = []

    def add_pep508(s):
        if not isinstance(s, str):
            return
        m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*\(?([^;@]*)", s)
        if m:
            out.append((norm(m.group(1)), m.group(3).strip().rstrip(")")))
    proj = py.get("project", {}) if isinstance(py.get("project"), dict) else {}
    for s in proj.get("dependencies", []) or []:
        add_pep508(s)
    for lst in (proj.get("optional-dependencies") or {}).values():
        for s in lst or []:
            add_pep508(s)
    for lst in (py.get("dependency-groups") or {}).values():
        for s in lst or []:
            add_pep508(s)
    tool = py.get("tool", {}) if isinstance(py.get("tool"), dict) else {}
    for s in (tool.get("uv") or {}).get("dev-dependencies", []) or []:
        add_pep508(s)
    for lst in ((tool.get("pdm") or {}).get("dev-dependencies") or {}).values():
        for s in lst or []:
            add_pep508(s)
    poetry = tool.get("poetry") or {}
    tables = [poetry.get("dependencies"), poetry.get("dev-dependencies")]
    tables += [g.get("dependencies") for g in (poetry.get("group") or {}).values() if isinstance(g, dict)]
    for t in tables:
        for k, v in (t or {}).items():
            spec = v if isinstance(v, str) else (v.get("version", "") if isinstance(v, dict) else "")
            out.append((norm(k), spec))
    for line in (reqs_txt or "").splitlines():
        line = line.split("#")[0].strip()
        if line and not line.startswith("-"):
            add_pep508(line)
    for m in re.finditer(r"""["']\s*(pydantic|pandas|polars)\b([^"']*)["']""", setup_py or ""):
        out.append((m.group(1), m.group(2).strip()))
    return out


def vtuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4]) or (0,)


def spec_allows(spec: str, version: str) -> bool:
    """Tiny PEP 440 / Poetry specifier check, good enough for 'does it allow 1.x / 2.x'."""
    v = vtuple(version)
    if "||" in spec or " or " in spec:  # Poetry alternatives: allow if any branch allows
        return any(spec_allows(b, version) for b in re.split(r"\|\||\bor\b", spec))
    clauses = [c.strip() for c in re.split(r",", spec) if c.strip()]
    for c in clauses:
        m = re.match(r"(===|==|!=|~=|>=|<=|>|<|\^|~)?\s*([0-9][0-9a-zA-Z.*+-]*)", c)
        if not m:
            continue
        op, target = m.group(1) or "==", m.group(2)
        if target.endswith(".*"):
            pre = vtuple(target[:-2])
            hit = v[:len(pre)] == pre
            if (op == "==" and not hit) or (op == "!=" and hit):
                return False
            continue
        t = vtuple(target)
        n = max(len(t), len(v))
        tt, vv = t + (0,) * (n - len(t)), v + (0,) * (n - len(v))
        if op in ("==", "==="):
            ok = vv == tt if m.group(1) else (vv[:len(t)] == t)  # bare "1.10" (Poetry): treat as 1.10.*
        elif op == "!=":
            ok = vv != tt
        elif op == ">=":
            ok = vv >= tt
        elif op == "<=":
            ok = vv <= tt
        elif op == ">":
            ok = vv > tt
        elif op == "<":
            ok = vv < tt
        elif op == "~=":
            pre = t[:-1] if len(t) > 1 else t
            ok = vv >= tt and v[:len(pre)] == pre
        elif op == "^":
            first = next((i for i, x in enumerate(t) if x), len(t) - 1)
            ok = vv >= tt and v[:first + 1] == t[:first + 1]
        elif op == "~":
            keep = t[:2] if len(t) >= 2 else t[:1]
            ok = vv >= tt and v[:len(keep)] == keep
        else:
            ok = True
        if not ok:
            return False
    return True


def pydantic_major(specs: list[str]) -> str:
    specs = [s for s in specs if s is not None]
    if not specs or all(s in ("", "*") for s in specs):
        return "unconstrained"
    v1s = [f"1.{m}.{p}" for m in range(11) for p in range(30)]
    v2s = [f"2.{m}.{p}" for m in range(20) for p in range(15)]
    v1 = any(spec_allows(s, v) for s in specs for v in v1s)
    v2 = any(spec_allows(s, v) for s in specs for v in v2s)
    return {(True, True): "v1_or_v2", (False, True): "v2_only", (True, False): "v1_only"}.get((v1, v2), "other")


def analyze(repo: dict) -> dict:
    entries = ((repo.get("root") or {}).get("entries")) or []
    names = {e["name"] for e in entries}
    lower = {n.lower() for n in names}
    dirs = {e["name"].lower() for e in entries if e.get("type") == "tree"}
    py_text = text_of(repo, "pyproject")
    py, parse_error = {}, False
    if py_text:
        try:
            py = tomllib.loads(py_text)
        except Exception:  # noqa: BLE001
            parse_error = True
    tool = py.get("tool", {}) if isinstance(py.get("tool"), dict) else {}
    has_tool = lambda k: k in tool or bool(py_text and re.search(r"^\s*\[tool\." + k + r"[\].]", py_text, re.M))  # noqa: E731
    cfg = text_of(repo, "setupcfg") or ""
    tox = text_of(repo, "toxini") or ""
    pc = text_of(repo, "precommit") or ""
    req_files = sorted(n for n in lower if re.fullmatch(r"requirements.*\.(txt|in)", n))

    f = {
        "has_pyproject": "pyproject.toml" in lower,
        "has_setup_py": "setup.py" in lower,
        "has_setup_cfg": "setup.cfg" in lower,
        # lockfiles / pinned requirement files at the repo root
        "uv_lock": "uv.lock" in lower,
        "poetry_lock": "poetry.lock" in lower,
        "pdm_lock": "pdm.lock" in lower,
        "pipfile_lock": "pipfile.lock" in lower,
        "pylock_toml": any(re.fullmatch(r"pylock(\..+)?\.toml", n) for n in lower),
        "requirements_txt": bool(req_files) or "requirements" in dirs,
        # lint / format config
        "ruff_cfg": "ruff.toml" in lower or ".ruff.toml" in lower or has_tool("ruff"),
        "black_cfg": has_tool("black"),
        "isort_cfg": has_tool("isort") or ".isort.cfg" in lower or bool(RE_SETUPCFG["isort"].search(cfg + "\n" + tox)),
        "flake8_cfg": ".flake8" in lower or bool(RE_SETUPCFG["flake8"].search(cfg + "\n" + tox)),
        # type checker config
        "ty_cfg": has_tool("ty") or "ty.toml" in lower,
        "pyright_cfg": has_tool("pyright") or has_tool("basedpyright") or "pyrightconfig.json" in lower,
        "mypy_cfg": has_tool("mypy") or "mypy.ini" in lower or ".mypy.ini" in lower or bool(RE_SETUPCFG["mypy"].search(cfg)),
        "pyrefly_cfg": has_tool("pyrefly") or "pyrefly.toml" in lower,
        "pyproject_parse_error": parse_error,
    }
    for k, rx in PRECOMMIT.items():
        f[f"precommit_{k}"] = bool(rx.search(pc))
    bb = ((py.get("build-system") or {}).get("build-backend") or "") if isinstance(py.get("build-system"), dict) else ""
    if not f["has_pyproject"]:
        backend = None
    elif not bb:
        backend = "none_declared"
    else:
        backend = next((label for key, label in BACKENDS if key in bb), "other:" + bb[:40])
    f["build_backend"] = backend
    if f["has_pyproject"]:
        f["packaging"] = "pyproject"
    elif f["has_setup_py"]:
        f["packaging"] = "setup_py_only"
    elif f["has_setup_cfg"]:
        f["packaging"] = "setup_cfg_only"
    else:
        f["packaging"] = "none_at_root"
    reqs = collect_requirements(py, text_of(repo, "reqs"), text_of(repo, "setuppy"))
    dep_names = {n for n, _ in reqs}
    f["declares_pandas"] = "pandas" in dep_names
    f["declares_polars"] = "polars" in dep_names
    f["pydantic"] = pydantic_major([s for n, s in reqs if n == "pydantic"]) if "pydantic" in dep_names else None
    return f


def summarize(rows: list[dict], n_label: str) -> dict:
    """Percentages over the given repos, each with its numerator and denominator."""
    n = len(rows)

    def share(pred, among=None):
        base = [r for r in rows if (among is None or among(r))]
        k = sum(1 for r in base if pred(r))
        return {"n": k, "of": len(base), "pct": pct(k, len(base))}
    legacy = lambda r: r["black_cfg"] or r["isort_cfg"] or r["flake8_cfg"]  # noqa: E731
    legacy_pc = lambda r: legacy(r) or r["precommit_black"] or r["precommit_isort"] or r["precommit_flake8"]  # noqa: E731
    ruff_any = lambda r: r["ruff_cfg"] or r["precommit_ruff"]  # noqa: E731
    has_pkg = lambda r: r["packaging"] in ("pyproject", "setup_py_only", "setup_cfg_only")  # noqa: E731
    out = {
        "repos": n,
        "denominator_note": f"'of' = {n_label} unless the key says otherwise",
        "packaging": {
            "pyproject_toml_present": share(lambda r: r["has_pyproject"]),
            "setup_py_only (setup.py, no pyproject.toml)": share(lambda r: r["packaging"] == "setup_py_only"),
            "setup_cfg_only": share(lambda r: r["packaging"] == "setup_cfg_only"),
            "setup.py present (with or without pyproject.toml)": share(lambda r: r["has_setup_py"]),
            "setup.py present and pyproject declares no backend or setuptools (still a setup.py build)":
                share(lambda r: r["has_setup_py"] and r["build_backend"] in (None, "none_declared", "setuptools")),
            "no_packaging_file_at_root": share(lambda r: r["packaging"] == "none_at_root"),
            "setup_py_only, among repos with any root packaging file":
                share(lambda r: r["packaging"] == "setup_py_only", has_pkg),
        },
        "build_backend_among_repos_with_pyproject": dict(sorted(
            ((k, {"n": v, "of": sum(1 for r in rows if r["has_pyproject"]),
                  "pct": pct(v, sum(1 for r in rows if r["has_pyproject"]))})
             for k, v in Counter(r["build_backend"] for r in rows if r["has_pyproject"]).items()),
            key=lambda kv: -kv[1]["n"])),
        "lockfiles_at_root": {
            "uv.lock": share(lambda r: r["uv_lock"]),
            "poetry.lock": share(lambda r: r["poetry_lock"]),
            "pdm.lock": share(lambda r: r["pdm_lock"]),
            "Pipfile.lock": share(lambda r: r["pipfile_lock"]),
            "pylock.toml (PEP 751)": share(lambda r: r["pylock_toml"]),
            "requirements*.txt/.in or requirements/ dir": share(lambda r: r["requirements_txt"]),
            "any of uv/poetry/pdm/Pipfile/pylock lock": share(lambda r: r["uv_lock"] or r["poetry_lock"] or r["pdm_lock"] or r["pipfile_lock"] or r["pylock_toml"]),
            "uv.lock, among repos with any of those lockfiles": share(lambda r: r["uv_lock"], lambda r: r["uv_lock"] or r["poetry_lock"] or r["pdm_lock"] or r["pipfile_lock"] or r["pylock_toml"]),
        },
        "lint_format_config": {
            "ruff (ruff.toml/.ruff.toml/[tool.ruff])": share(lambda r: r["ruff_cfg"]),
            "black/isort/flake8 config (any)": share(legacy),
            "black ([tool.black])": share(lambda r: r["black_cfg"]),
            "isort": share(lambda r: r["isort_cfg"]),
            "flake8": share(lambda r: r["flake8_cfg"]),
            "ruff only (no black/isort/flake8 config)": share(lambda r: r["ruff_cfg"] and not legacy(r)),
            "both ruff and black/isort/flake8 config": share(lambda r: r["ruff_cfg"] and legacy(r)),
            "black/isort/flake8 only": share(lambda r: legacy(r) and not r["ruff_cfg"]),
            "neither": share(lambda r: not r["ruff_cfg"] and not legacy(r)),
            "ruff in config OR pre-commit": share(ruff_any),
            "black/isort/flake8 in config OR pre-commit": share(legacy_pc),
            "ruff, among repos with any lint/format config or hook": share(ruff_any, lambda r: ruff_any(r) or legacy_pc(r)),
        },
        "type_checker_config": {
            "mypy": share(lambda r: r["mypy_cfg"] or r["precommit_mypy"]),
            "pyright/basedpyright": share(lambda r: r["pyright_cfg"] or r["precommit_pyright"]),
            "ty": share(lambda r: r["ty_cfg"] or r["precommit_ty"]),
            "pyrefly": share(lambda r: r["pyrefly_cfg"]),
            "any type checker": share(lambda r: r["mypy_cfg"] or r["pyright_cfg"] or r["ty_cfg"] or r["pyrefly_cfg"] or r["precommit_mypy"] or r["precommit_pyright"] or r["precommit_ty"]),
            "note": "config table/file present (or a pre-commit hook); a repo can configure a checker without running it in CI, or run one with no config",
        },
        "dependencies_declared": {
            "pandas": share(lambda r: r["declares_pandas"]),
            "polars": share(lambda r: r["declares_polars"]),
            "polars, among repos declaring pandas or polars": share(lambda r: r["declares_polars"], lambda r: r["declares_pandas"] or r["declares_polars"]),
            "pydantic (any)": share(lambda r: r["pydantic"] is not None),
            "pydantic version range, among repos declaring pydantic": {
                k: {"n": v, "of": sum(1 for r in rows if r["pydantic"]), "pct": pct(v, sum(1 for r in rows if r["pydantic"]))}
                for k, v in Counter(r["pydantic"] for r in rows if r["pydantic"]).most_common()},
            "note": "read from pyproject.toml ([project] deps, optional deps, dependency groups, Poetry/PDM/uv dev deps), "
                    "root requirements.txt, and quoted strings in setup.py. v2_only = specifier admits only 2.x versions; "
                    "v1_only = only 1.x; v1_or_v2 = admits both (often via pydantic.v1 shims). Pins in dev/test "
                    "dependency lists count too.",
        },
    }
    return out


def repo_sample_top(top_n: int = 1000) -> dict:
    log(f"top-{top_n} PyPI packages")
    top = http.get(TOP_URL).json()
    rows = top["rows"][:top_n]
    names = [r["project"] for r in rows]
    with ThreadPoolExecutor(8) as ex:
        meta = dict(zip(names, ex.map(pypi_repo, names)))
    # Fallback for packages whose PyPI metadata has no GitHub URL: ClickPy's project->repo map.
    missing = [n for n in names if not (meta[n] or {}).get("repo")]
    fallback = {}
    if missing:
        rs = ch("SELECT project, repo_name FROM pypi.project_to_repo_name FINAL WHERE project IN ("
                + ",".join(q(n) for n in missing) + ")")
        fallback = {p: r for p, r in rs if r and "/" in r}
    pkg_repo = {}
    for n in names:
        r = (meta[n] or {}).get("repo") or fallback.get(n)
        if r:
            pkg_repo[n] = r
    log(f"  {len(pkg_repo)}/{len(names)} packages mapped to a GitHub repo "
        f"({sum(1 for n in names if n in fallback and not (meta[n] or {}).get('repo'))} via ClickPy fallback)")
    fetched = fetch_repos(list(pkg_repo.values()), "top")
    # Canonicalise (GraphQL follows renames), dedupe by repo.
    canon, repos = {}, {}
    for n, r in pkg_repo.items():
        d = fetched.get(r)
        if d:
            canon[n] = d["nameWithOwner"]
            repos[d["nameWithOwner"]] = d
    analyzed = {k: analyze(v) for k, v in repos.items()}
    py_repos = {k: v for k, v in analyzed.items()}
    per_pkg = [analyzed[canon[n]] for n in names if n in canon]
    downloads = {r["project"]: r["download_count"] for r in rows}
    return {
        "sample": f"top {top_n} PyPI projects by downloads over the 30 days before {top['last_update'][:10]} "
                  f"(hugovk/top-pypi-packages, itself from the ClickHouse PyPI dataset)",
        "source_urls": {"top_packages": TOP_URL,
                        "pypi": "https://pypi.org/rss/project/<name>/releases.xml then https://pypi.org/pypi/<name>/<version>/json (info.project_urls, home_page)",
                        "fallback": "ClickHouse pypi.project_to_repo_name",
                        "github": "GitHub GraphQL via `gh api graphql`: repository{ object(expression:\"HEAD:\") root tree; "
                                  "HEAD:pyproject.toml, setup.cfg, tox.ini, .pre-commit-config.yaml, setup.py, requirements.txt blobs }"},
        "measured_on": TODAY.isoformat(),
        "packages_sampled": len(names),
        "packages_with_github_repo_url": len(pkg_repo),
        "packages_resolved_to_live_repo": len(canon),
        "unique_repos": len(repos),
        "archived_repos": sum(1 for v in repos.values() if v.get("isArchived")),
        "monorepo_note": "Several packages share one repo (e.g. the azure/google-cloud/opentelemetry families). "
                         "Only the repo root is read, so packages living in subdirectories show as "
                         "'no_packaging_file_at_root' and their sub-project config is not seen.",
        "by_unique_repo": summarize(list(py_repos.values()), "unique repos"),
        "by_package": summarize(per_pkg, "packages (a repo counts once per package it publishes)"),
        "download_weighted_pct": {
            k: pct(sum(downloads[n] for n in names if n in canon and pred(analyzed[canon[n]])),
                   sum(downloads[n] for n in names if n in canon))
            for k, pred in {
                "ruff_cfg": lambda r: r["ruff_cfg"],
                "black_isort_flake8_cfg": lambda r: r["black_cfg"] or r["isort_cfg"] or r["flake8_cfg"],
                "uv_lock": lambda r: r["uv_lock"],
                "setup_py_only": lambda r: r["packaging"] == "setup_py_only",
            }.items()},
        "repos": [[k, v.get("stargazerCount"), *[analyzed[k][c] for c in REPO_COLS]] for k, v in sorted(repos.items())],
        "repos_columns": ["repo", "stars", *REPO_COLS],
    }


REPO_COLS = ["packaging", "build_backend", "uv_lock", "poetry_lock", "pdm_lock", "pipfile_lock", "pylock_toml",
             "requirements_txt", "ruff_cfg", "black_cfg", "isort_cfg", "flake8_cfg", "precommit_ruff",
             "precommit_black", "mypy_cfg", "pyright_cfg", "ty_cfg", "pyrefly_cfg", "declares_pandas",
             "declares_polars", "pydantic"]


def repo_sample_random(target: int = 500, days_to_sample: int = 170, seed: int = 2026) -> dict:
    """Random active Python repos: stratify by creation day, then inverse-probability sample."""
    pushed_since = (TODAY - dt.timedelta(days=90)).isoformat()
    created_lo, created_hi = dt.date(2010, 1, 1), TODAY - dt.timedelta(days=90)
    rng = random.Random(seed)
    span = (created_hi - created_lo).days
    days = sorted({created_lo + dt.timedelta(days=rng.randrange(span)) for _ in range(days_to_sample)})
    log(f"random GitHub sample: {len(days)} creation days, pushed >= {pushed_since}")
    pool = []
    for i, d in enumerate(days):
        qstr = f"language:Python stars:>=10 fork:false archived:false pushed:>={pushed_since} created:{d.isoformat()}"
        key = f"ghsearch-v1|{qstr}"
        hit = (CACHE / (hashlib.sha1(key.encode()).hexdigest()[:20] + ".json")).exists()
        res = cached(key, lambda qstr=qstr: gh_json(["-X", "GET", "search/repositories", "-f", f"q={qstr}", "-f", "per_page=100"]))
        if not hit:
            time.sleep(2.2)  # search API: 30 requests/minute
        items, total = res.get("items", []), res.get("total_count", 0)
        for it in items:
            pool.append({"repo": it["full_name"], "stars": it["stargazers_count"], "day": d.isoformat(),
                         "weight": total / len(items)})
        if i % 25 == 0:
            log(f"  search {i + 1}/{len(days)}: {d} -> {total} repos (pool {len(pool)})")
    # Efraimidis-Spirakis weighted sampling without replacement: key = u^(1/w).
    keyed = sorted(pool, key=lambda p: rng.random() ** (1 / p["weight"]), reverse=True)
    chosen = keyed[:target]
    fetched = fetch_repos([c["repo"] for c in chosen], "rand")
    repos = {}
    for c in chosen:
        d = fetched.get(c["repo"])
        if d:
            repos[d["nameWithOwner"]] = d
    analyzed = {k: analyze(v) for k, v in repos.items()}
    rows = list(analyzed.values())
    stars = sorted(v.get("stargazerCount") or 0 for v in repos.values())
    return {
        "sample": f"{len(chosen)} repos drawn from GitHub search: primary language Python, >=10 stars, not a fork, "
                  f"not archived, pushed since {pushed_since}. Stratified by creation day ({len(days)} random days "
                  f"between {created_lo} and {created_hi}); within each day GitHub returns at most 100 repos, so each "
                  "repo is weighted by (day's total_count / repos returned) and drawn by weighted sampling, which "
                  "approximates a uniform random sample of all matching repos.",
        "search_query_template": f"GET /search/repositories?q=language:Python stars:>=10 fork:false archived:false pushed:>={pushed_since} created:<YYYY-MM-DD>&per_page=100",
        "measured_on": TODAY.isoformat(),
        "seed": seed,
        "pool_size": len(pool),
        "sampled": len(chosen),
        "resolved": len(repos),
        "median_stars": stars[len(stars) // 2] if stars else None,
        "summary": summarize(rows, "sampled repos that resolved"),
        "among_repos_with_pyproject": summarize([r for r in rows if r["has_pyproject"]], "sampled repos with a root pyproject.toml"),
        "repos": [[k, v.get("stargazerCount"), *[analyzed[k][c] for c in REPO_COLS]] for k, v in sorted(repos.items())],
        "repos_columns": ["repo", "stars", *REPO_COLS],
    }


# ---------------------------------------------------------------------------
# 3. Surveys (copied by hand from the official results pages; not scraped)
# ---------------------------------------------------------------------------

SURVEYS = {
    "psf_jetbrains_python_developers_survey": {
        "edition": "2024 Python Developers Survey (8th), latest with published results as of 2026-12-15",
        "fielded": "October-November 2024", "published": "August 2025",
        "respondents": "more than 30,000 (intro); methodology: 'more than 25,000 responses' after filtering",
        "url": "https://lp.jetbrains.com/python-developers-survey-2024/",
        "note": "The 2026 edition (9th) opened in late January 2026; its results page "
                "(lp.jetbrains.com/python-developers-survey-2026/) returned 404 on 2026-12-15. "
                "The 2024 survey has no question on linters/formatters or type checkers.",
        "dependency_management_pct": {"_question": "Which tools do you use to manage dependencies?",
                                      "pip": 74, "Poetry": 20, "Conda": 18, "uv": 12, "pip-tools": 9, "Pipenv": 8},
        "environment_isolation_pct": {"_question": "Which of the following tools do you use to isolate Python environments between projects?",
                                      "venv": 62, "virtualenv": 25, "Conda": 19, "Poetry": 18, "uv": 11, "Pipenv": 8},
        "package_creation_pct": {"_question": "Which tools do you use to create packages of your Python libraries?",
                                 "Twine": 44, "Poetry": 29, "Hatch": 10, "PDM": 5},
        "web_frameworks_pct": {"FastAPI": 38, "Django": 35, "Flask": 34, "_2023": {"FastAPI": 29, "Django": 33, "Flask": 33}},
        "data_exploration_tools_pct": {"_base": "the 51% of respondents doing data exploration/processing",
                                       "pandas": 80, "NumPy": 75, "Polars": 15},
        "unit_testing_pct": {"pytest": 53, "unittest": 23, "None": 36},
        "python_version_pct": {"3.14": 2, "3.13": 15, "3.12": 35, "3.11": 21, "Python 2": 4},
    },
    "dsf_jetbrains_django_developers_survey": {
        "edition": "2026 Django Developers Survey",
        "fielded": "May-July 2026", "respondents": 3468,
        "url": "https://lp.jetbrains.com/django-developer-survey-2026/",
        "note": "Django users only, so web-app developers; fresher than the PSF survey and asks about linters and type checkers.",
        "environment_management_pct": {"_question": "How do you manage Python environments for Django projects?",
                                       "venv": 63, "uv": 43, "Docker": 31, "Poetry": 11, "pyenv": 10, "Conda": 5},
        "code_quality_pct": {"_question": "Which code quality or formatting tool(s) do you use?",
                             "Ruff": 43, "IDE inspections": 27, "Black": 25, "pre-commit": 20,
                             "Pyright/Pylance": 18, "Pylint": 18, "Flake8": 17},
        "type_checkers_pct": {"_question": "Which type checkers do you use?",
                              "Built-in (IDE)": 40, "mypy": 32, "Ruff": 29, "Pyright/Pylance": 22, "ty": 12,
                              "Pytype": 5, "basedpyright": 5, "Pyrefly": 4, "None": 11},
        "type_hints_pct": {"_question": "Do you use type hints in your Django code?", "Yes": 57, "No, but I plan to": 26, "No": 17},
    },
}

CI_NOTES = [
    "uv's PyPI download count is inflated by CI more than pip's. In the one-day sample below, a larger share of uv's "
    "downloads carry ci=true than pip's (see ci_sample).",
    "Why: astral-sh/setup-uv v5-v8 (Dec 2024 - Jul 2026) enabled the GitHub Actions cache by default but also "
    "defaulted prune-cache: true, which runs `uv cache prune --ci` before saving; per uv's docs that removes all "
    "pre-built wheels from the cache (keeping only wheels built from source), because re-downloading from PyPI is "
    "usually faster than restoring them. So a typical uv job on GitHub Actions re-downloads every wheel from PyPI on "
    "every run, by design. setup-uv v9.0.0 (2026-07-21) changed the default to prune-cache: false, so newer workflows "
    "restore wheels from the Actions cache instead.",
    "actions/setup-python has no cache by default (cache: is opt-in for pip/pipenv/poetry), so un-cached pip CI jobs "
    "also re-download everything; the difference is the share of each tool's traffic that comes from CI.",
    "On a developer machine uv keeps a global cache and rarely re-downloads, so per human user uv likely generates "
    "fewer downloads than its CI share suggests. Downloads measure files fetched, not people or projects.",
    "The dataset's ci flag is empty ('unknown') for every download before January 2026, so CI vs non-CI can only "
    "be split from 2026 on. Poetry never reports ci=true (all its downloads read ci=false), so Poetry's non-CI share "
    "is overstated.",
    "PEP 658 .metadata fetches (which uv uses during resolution) do not appear as downloads in the dataset "
    "(metadata_file_downloads_logged in ci_sample).",
    "Mirrors (bandersnatch, Nexus, Artifactory, devpi) fetch a file once and serve it to many internal installs, which "
    "PyPI never sees; corporate pip/uv/poetry usage behind mirrors is undercounted. Browser and '(none)' are mostly "
    "humans and scripts. These sit in 'other'.",
]

BIAS_NOTES = [
    "Top-PyPI repos are libraries, which differ from application code: libraries usually don't commit lockfiles "
    "(their users resolve dependencies), so low uv.lock/poetry.lock rates there say little about apps.",
    "Top packages skew old and heavily maintained (boto3, numpy, setuptools): they adopt slowly and some keep setup.py "
    "for C extensions. Several share a monorepo; only the root is inspected.",
    "Config-file detection measures what a repo declares, not what runs. A [tool.mypy] table can be stale; ruff can be "
    "run with defaults and no config (counted only if it appears in pre-commit).",
    "The random GitHub sample requires >=10 stars, a recent push and Python as primary language. Private/corporate code, "
    "which is most app code, is invisible to all of these methods.",
    "PyPI installer share counts downloads, dominated by CI and automated systems, not developers.",
    "Surveys are self-selected (JetBrains/PSF/DSF channels, PyCharm users over-represented) and the latest PSF results "
    "were fielded in late 2024, before uv's 2025-2026 growth.",
]


def main() -> None:
    free = subprocess.run(["diskutil", "info", "/"], capture_output=True, text=True).stdout
    m = re.search(r"Container Free Space:\s+([\d.]+) GB", free)
    if m and float(m.group(1)) < 25:
        sys.exit(f"Only {m.group(1)} GB free; stopping (need 25 GB).")
    only = set(sys.argv[1:])  # optional: run a subset, e.g. `installers repos_top repos_random`
    prev = json.loads(OUT.read_text()) if OUT.exists() else {}
    res = dict(prev)
    res["generated"] = TODAY.isoformat()
    res["script"] = "bench/adoption.py"
    if not only or "installers" in only:
        res["installer_share"] = installer_share()
        top10 = [r["project"] for r in http.get(TOP_URL).json()["rows"][:10]]
        latest = dt.date.fromisoformat(res["installer_share"]["months"][-1]["month"] + "-01")
        # A Wednesday in the middle of the latest full month, and the same week a year earlier.
        def mid_wed(d):
            x = d.replace(day=15)
            return x + dt.timedelta(days=(2 - x.weekday()) % 7)
        # The dataset's ci flag is only populated from January 2026 (see ci_flag_coverage), so the earliest
        # comparable day is in February 2026.
        days = [mid_wed(dt.date(2026, 2, 1)).isoformat(), mid_wed(latest).isoformat()]
        res["installer_share"]["ci_sample"] = ci_sample(top10, days)
        res["installer_share"]["ci_flag_coverage"] = ci_flag_coverage()
        res["installer_share"]["ci_notes"] = CI_NOTES
    if not only or "repos_top" in only:
        res["repo_sample_top_pypi"] = repo_sample_top()
    if not only or "repos_random" in only:
        res["repo_sample_random_github"] = repo_sample_random()
    res["surveys"] = SURVEYS
    res["bias_notes"] = BIAS_NOTES
    OUT.write_text(json.dumps(res, indent=1) + "\n")
    log(f"wrote {OUT}")


if __name__ == "__main__":
    main()
