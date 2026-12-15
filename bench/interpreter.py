"""How much faster did CPython itself get? Same pure-Python workload on 3.8 through 3.14.

Four small kernels (float math, recursion and calls, dict/str work, object
attribute access), best of 5 runs each. No third-party packages.
"""

import json

from common import log, save, sh

VERSIONS = ["3.8", "3.10", "3.12", "3.13", "3.14"]

SCRIPT = r'''
import json, sys, time

def nbody(n):
    bodies = [[0.0, 0.0, 0.0, 0.01, 0.02, 0.03, 1.0], [1.0, 0.5, 0.1, 0.0, 0.01, 0.0, 0.5],
              [2.0, 1.0, 0.3, -0.01, 0.0, 0.02, 0.3], [3.0, 0.2, 0.5, 0.0, -0.02, 0.01, 0.2]]
    for _ in range(n):
        for i in range(4):
            bi = bodies[i]
            for j in range(i + 1, 4):
                bj = bodies[j]
                dx, dy, dz = bi[0] - bj[0], bi[1] - bj[1], bi[2] - bj[2]
                d2 = dx * dx + dy * dy + dz * dz + 0.01
                mag = 0.01 / (d2 * d2 ** 0.5)
                bi[3] -= dx * bj[6] * mag; bi[4] -= dy * bj[6] * mag; bi[5] -= dz * bj[6] * mag
                bj[3] += dx * bi[6] * mag; bj[4] += dy * bi[6] * mag; bj[5] += dz * bi[6] * mag
        for b in bodies:
            b[0] += 0.01 * b[3]; b[1] += 0.01 * b[4]; b[2] += 0.01 * b[5]

def fib(n):
    return n if n < 2 else fib(n - 1) + fib(n - 2)

def words(n):
    counts = {}
    for i in range(n):
        w = "w" + str(i % 997)
        counts[w] = counts.get(w, 0) + len(w)
    return sorted(counts.items(), key=lambda kv: -kv[1])[:5]

class P:
    def __init__(self, x, y):
        self.x, self.y = x, y
    def step(self):
        self.x, self.y = self.y, self.x + self.y * 0.5

def objects(n):
    ps = [P(i, i + 1) for i in range(100)]
    for _ in range(n):
        for p in ps:
            p.step()
            p.x %= 1000.0; p.y %= 1000.0

kernels = {"float math (n-body)": (nbody, 200_000), "function calls (fib)": (fib, 27),
           "dicts & strings": (words, 1_500_000), "objects & attributes": (objects, 20_000)}
out = {}
for name, (f, n) in kernels.items():
    best = float("inf")
    for _ in range(5):
        t0 = time.perf_counter(); f(n); best = min(best, time.perf_counter() - t0)
    out[name] = round(best, 4)
print(json.dumps({"version": sys.version.split()[0], "kernels": out}))
'''


def main() -> None:
    from common import WORK
    script = WORK / "kernels.py"
    script.write_text(SCRIPT)
    res = {}
    for v in VERSIONS:
        log(f"python {v}")
        sh(["uv", "python", "install", v, "-q"])
        r = json.loads(sh(["uv", "run", "--no-project", "--python", v, "python", "-I", str(script)]).stdout)
        res[v] = r
        log(f"    {r}")
    base = res["3.8"]["kernels"]
    for v in VERSIONS:
        k = res[v]["kernels"]
        res[v]["total_s"] = round(sum(k.values()), 3)
        res[v]["speedup_vs_3.8"] = round(sum(base.values()) / sum(k.values()), 2)
    save("interpreter", {"results": res})


if __name__ == "__main__":
    main()
