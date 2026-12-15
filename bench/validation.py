"""Pydantic v1 vs v2: validate 100,000 nested records, from Python dicts and from raw JSON.

Same model, same data, same interpreter; only the Pydantic major version differs.
"""

import json
import statistics

from common import PY, WORK, log, save, sh

N = 100_000
RUNS = 5

SCRIPT = """
import json, sys, time
from datetime import datetime
from typing import List, Optional
import pydantic
from pydantic import BaseModel

class Address(BaseModel):
    street: str
    city: str
    zip: str

class User(BaseModel):
    id: int
    name: str
    email: str
    age: Optional[int] = None
    tags: List[str] = []
    address: Address
    created: datetime

N = int(sys.argv[1])
rows = [{"id": i, "name": f"user {i}", "email": f"u{i}@example.com", "age": str(20 + i % 50),
         "tags": ["a", "b", "c"], "address": {"street": f"{i} Main St", "city": "Oakland", "zip": "94612"},
         "created": "2026-01-02T03:04:05"} for i in range(N)]
raw = json.dumps(rows)
v2 = pydantic.VERSION.startswith("2")

t0 = time.perf_counter()
users = [User(**r) for r in rows]
t_dict = time.perf_counter() - t0

t0 = time.perf_counter()
if v2:
    from pydantic import TypeAdapter
    users = TypeAdapter(List[User]).validate_json(raw)
else:
    from pydantic import parse_raw_as
    users = parse_raw_as(List[User], raw)
t_json = time.perf_counter() - t0
assert len(users) == N and users[7].age == 27 and users[7].address.city == "Oakland"
print(json.dumps({"version": pydantic.VERSION, "dict_s": t_dict, "json_s": t_json}))
"""


def run_version(spec: str) -> dict:
    venv = WORK / f"pyd-{spec.split('==')[1].split('.')[0]}"
    if not (venv / "bin" / "python").exists():
        sh(f'uv venv -q --python "{PY}" "{venv}" && uv pip install -q --python "{venv}/bin/python" "{spec}"')
    script = WORK / "validate.py"
    script.write_text(SCRIPT)
    runs = []
    for i in range(RUNS):
        r = json.loads(sh([str(venv / "bin" / "python"), str(script), str(N)]).stdout)
        runs.append(r)
        log(f"    {r['version']} run {i + 1}: dict {r['dict_s']:.2f}s, json {r['json_s']:.2f}s")
    return {"version": runs[0]["version"],
            "dict_s": round(statistics.median(r["dict_s"] for r in runs), 3),
            "json_s": round(statistics.median(r["json_s"] for r in runs), 3)}


def main() -> None:
    log("pydantic v1")
    old = run_version("pydantic==1.10.*")
    log("pydantic v2")
    new = run_version("pydantic==2.*")
    save("validation", {"records": N, "old": old, "new": new})


if __name__ == "__main__":
    main()
