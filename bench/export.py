"""Merge results/*.json and facts about the two example projects into results/all.json.

The web page at ai.rhyslindmark.com/python is drawn entirely from this file.
"""

import ast
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EX = ROOT / "examples"
SKIP = {"README.md", "trace_order.py"}  # docs and the demo script are not config


def project(name: str, code_dirs: list[str], show: list[str]) -> dict:
    base = EX / name
    files = sorted(p for p in base.rglob("*") if p.is_file()
                   and not any(d.startswith(".") or d.endswith((".egg-info", "__pycache__"))
                               for d in p.relative_to(base).parts[:-1]))
    rel = [p.relative_to(base).as_posix() for p in files]
    is_code = lambda r: any(r.startswith(d + "/") for d in code_dirs)
    lines = lambda r: len((base / r).read_text().splitlines())
    config = [r for r in rel if not is_code(r) and r not in SKIP]
    generated = [r for r in rel if r in {"uv.lock", "requirements.txt", "requirements-dev.txt"}]
    return {
        "tree": rel,
        "config_files": [{"path": r, "lines": lines(r), "generated": r in generated} for r in config],
        "lockfiles": generated,
        "app_lines": sum(lines(r) for r in rel if is_code(r) and not r.startswith("tests/")),
        "snippets": {s: (base / s).read_text() for s in show},
    }


def chunk(path: Path, start: int, end: int) -> dict:
    lines = path.read_text().splitlines()[start - 1:end]
    return {"file": path.relative_to(EX / "new-2026").as_posix(), "start": start, "code": "\n".join(lines)}


def trace() -> dict:
    """Run the 2026 app's trace script for real, and cut out the code behind each stage."""
    app_dir = EX / "new-2026"
    data = json.loads(subprocess.run(
        ["uv", "run", "-q", "--project", str(app_dir), "python", "trace_order.py", "--json"],
        cwd=app_dir, check=True, capture_output=True, text=True).stdout)
    app_py, models_py = app_dir / "src/orders/app.py", app_dir / "src/orders/models.py"
    app_tree, models_tree = ast.parse(app_py.read_text()), ast.parse(models_py.read_text())
    fn = next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == "create_order")
    app_line = next(n for n in app_tree.body if isinstance(n, ast.Assign)
                    and getattr(n.targets[0], "id", "") == "app")
    cls = {n.name: n for n in models_tree.body if isinstance(n, ast.ClassDef)}
    cat = next(n for n in models_tree.body if isinstance(n, ast.Assign)
               and getattr(n.targets[0], "id", "") == "Category")
    data["code"] = {
        "in": [chunk(app_py, app_line.lineno, app_line.end_lineno),
               chunk(app_py, fn.decorator_list[0].lineno, fn.lineno)],
        "edge": [chunk(models_py, cat.lineno, cat.end_lineno),
                 chunk(models_py, cls["OrderIn"].lineno, cls["OrderIn"].end_lineno)],
        "code": [chunk(app_py, fn.body[0].lineno, fn.end_lineno)],
        "out": [chunk(app_py, fn.lineno, fn.lineno),
                chunk(models_py, cls["Order"].lineno, cls["Order"].end_lineno)],
    }
    return data


def slim(out: dict) -> dict:
    """The page needs summaries, not raw rows: drop per-repo rows and query chunks (kept on GitHub)."""
    page = json.loads(json.dumps(out))
    ad = page.get("adoption", {})
    for k in ("repo_sample_top_pypi", "repo_sample_random_github"):
        for drop in ("repos", "repos_columns", "by_package"):
            ad.get(k, {}).pop(drop, None)
    ad.get("installer_share", {}).pop("chunks", None)
    for t in page.get("ownership", {}).get("tools", {}).values():
        t["sources"] = t.get("sources", [])[:4]
    return page


def main() -> None:
    out = {}
    for f in sorted((ROOT / "results").glob("*.json")):
        if f.name != "all.json":
            out[f.stem] = json.loads(f.read_text())
    out["examples"] = {
        "old": project("old-2019", ["orders", "tests"], ["orders/validation.py"]),
        "new": project("new-2026", ["src", "tests"], ["src/orders/models.py"]),
    }
    out["trace"] = trace()
    (ROOT / "results" / "all.json").write_text(json.dumps(out, indent=1) + "\n")
    print("wrote results/all.json")

    # Embed the same data in the page so it renders with no extra request.
    page = ROOT / "site" / "index.html"
    html = page.read_text()
    start, end = html.index("/*DATA*/") + len("/*DATA*/"), html.index("/*END*/")
    page.write_text(html[:start] + json.dumps(slim(out), separators=(",", ":")).replace("</", "<\\/")
                    + html[end:])
    print("embedded results in site/index.html")


if __name__ == "__main__":
    main()
