"""Who checks what, and when: run ruff, ty and Python (Pydantic) on three small snippets.

Each snippet in who_checks/ uses the 2026 sample app's OrderIn model and has one kind of
problem. Writes results/who_checks.json with what each checker said about each snippet.

    python bench/who_checks.py
"""

import os
import subprocess
from pathlib import Path

from common import ROOT, save

APP = ROOT / "examples/new-2026"
BIN = APP / ".venv/bin"
HERE = Path(__file__).parent / "who_checks"
SNIPPETS = [("style_bug.py", "A style slip"), ("type_bug.py", "Code that breaks its own types"),
            ("data_bug.py", "Bad data from outside")]


def first_line(text: str) -> str | None:
    lines = [ln.strip() for ln in text.splitlines()
             if ln.strip() and not ln.startswith(("Found ", "All checks passed", "For further"))]
    return lines[0] if lines else None


def main() -> None:
    rows = []
    for name, label in SNIPPETS:
        f = HERE / name
        ruff = subprocess.run([str(BIN / "ruff"), "check", "--no-cache", "--config",
                               str(APP / "pyproject.toml"), "--output-format", "concise", name],
                              cwd=HERE, capture_output=True, text=True)
        ty = subprocess.run([str(BIN / "ty"), "check", "--python", str(APP / ".venv"),
                             "--extra-search-path", str(APP / "src"), "--output-format", "concise",
                             name], cwd=HERE, capture_output=True, text=True)
        run = subprocess.run([str(BIN / "python"), name], cwd=HERE, capture_output=True,
                             text=True, env={**os.environ, "PYTHONPATH": str(APP / "src")})
        err = [ln.strip() for ln in run.stderr.splitlines() if "type=" in ln]
        rows.append({
            "snippet": label, "file": name, "code": f.read_text().strip(),
            "ruff": [ln.split(": ", 1)[1] for ln in ruff.stdout.splitlines() if ": " in ln][:2]
            if ruff.returncode else [],
            "ty": [first_line(ty.stdout).split(": ", 1)[1]] if ty.returncode else [],
            "pydantic": [err[0]] if run.returncode and err else [],
        })
        print(name, {k: bool(rows[-1][k]) for k in ("ruff", "ty", "pydantic")})
    save("who_checks", {"rows": rows})


if __name__ == "__main__":
    main()
