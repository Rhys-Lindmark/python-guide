"""Merge results/*.json and facts about the two example projects into results/all.json.

The web page at ai.rhyslindmark.com/python is drawn entirely from this file.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EX = ROOT / "examples"
SKIP = {"README.md"}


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


def main() -> None:
    out = {}
    for f in sorted((ROOT / "results").glob("*.json")):
        if f.name != "all.json":
            out[f.stem] = json.loads(f.read_text())
    out["examples"] = {
        "old": project("old-2019", ["orders", "tests"], ["orders/validation.py"]),
        "new": project("new-2026", ["src", "tests"], ["src/orders/models.py"]),
    }
    (ROOT / "results" / "all.json").write_text(json.dumps(out, indent=1) + "\n")
    print("wrote results/all.json")

    # Embed the same data in the page so it renders with no extra request.
    page = ROOT / "site" / "index.html"
    html = page.read_text()
    start, end = html.index("/*DATA*/") + len("/*DATA*/"), html.index("/*END*/")
    page.write_text(html[:start] + json.dumps(out, separators=(",", ":")).replace("</", "<\\/") + html[end:])
    print("embedded results in site/index.html")


if __name__ == "__main__":
    main()
