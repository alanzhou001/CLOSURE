"""M6 supplement. Fixed commitments, bounded search width, exhaustive interruption checks.

From an M6 checkout with PYTHONPATH=backend:. run this file with Python 3.13.
Only standard library and M6 source. No model calls, external tools or I/O beyond stdout.
"""

import hashlib
import json
import statistics
from dataclasses import replace
from random import Random
from time import perf_counter_ns

from closure.portfolio import adaptive, ranks, select, simulate, tails

from scripts.portfolio_benchmark import audit, instance, quantile

GROUPS = ("serial", "review", "tail", "failures")
WIDTHS = (0, 2, 3, 4, 8)


def study(seed, n):
    rows = []
    for i in range(n):
        group = GROUPS[i % len(GROUPS)]
        raw, goals, capacity, world = instance(seed + i, group)
        steps = [replace(s, observations=()) for s in raw]
        order = ranks(steps, goals, "m5")
        methods = list(WIDTHS)
        Random(seed + 73 * i).shuffle(methods)
        results = {}
        for width in methods:
            decisions = []
            start = perf_counter_ns()
            policy = (
                adaptive(steps, goals, capacity, limit=width, sufficient=True, count=1, audit=decisions)
                if width
                else None
            )
            plan = simulate(steps, goals, capacity, order, world, policy=policy)
            elapsed = (perf_counter_ns() - start) // 1000
            m = audit(plan, steps, capacity, goals)
            assert all(len(p.estimates) <= width for p in decisions)
            results[width] = {k: m[k] for k in ("score", "ontime", "verified", "cost", "calls", "retry")}
            results[width].update(
                us=elapsed,
                evaluated=sum(len(d.estimates) for d in decisions),
                worst=max(m["wait"]),
                wait=m["wait"],
                check=m["check"],
            )
        assert (
            len({tuple(r[k] for k in ("verified", "cost", "calls", "retry")) for r in results.values()})
            == 1
        )
        rows.append((group, seed + i, results))

    summary = {}
    for width in WIDTHS:
        values = [r[width] for _, _, r in rows]
        deltas = [r[width]["score"] - r[0]["score"] for _, _, r in rows]
        vs8 = [r[width]["score"] - r[8]["score"] for _, _, r in rows]
        rng = Random(16)
        stats = [sum(rng.choices(vs8, k=n)) / n for _ in range(2000)]
        summary[width] = dict(
            **{
                k: sum(v[k] for v in values)
                for k in ("score", "ontime", "verified", "cost", "calls", "retry", "evaluated")
            },
            us95=quantile([v["us"] for v in values], 0.95),
            wait95=quantile([w for v in values for w in v["wait"]], 0.95),
            check95=quantile([w for v in values for w in v["check"]], 0.95),
            slowest=max(v["worst"] for v in values),
            wins=sum(v > 0 for v in deltas),
            losses=sum(v < 0 for v in deltas),
            vs8=[sum(v > 0 for v in vs8), sum(v == 0 for v in vs8), sum(v < 0 for v in vs8)],
            delta8=statistics.mean(vs8),
            ci8=[quantile(stats, 0.025), quantile(stats, 0.975)],
            strata={g: sum(r[width]["score"] for group, _, r in rows if group == g) for g in GROUPS},
        )
    detail = [
        [
            group,
            number,
            *[
                [r[w][k] for k in ("score", "ontime", "verified", "cost", "calls", "retry", "evaluated")]
                for w in WIDTHS
            ],
        ]
        for group, number, r in rows
    ]
    return {
        "seed": seed,
        "n": n,
        "widths": WIDTHS,
        "summary": summary,
        "digest": hashlib.sha256(json.dumps(detail, separators=(",", ":")).encode()).hexdigest(),
        "detail": detail,
    }


class Stop:
    def __init__(self, limit):
        self.limit = limit
        self.probes = 0

    def __call__(self):
        self.probes += 1
        return self.probes > self.limit


def cuts(seed, n):
    """Visit every cutoff in every otherwise completed first decision, with and without bound."""
    records = []
    for i in range(n):
        group = GROUPS[i % len(GROUPS)]
        raw, goals, cap, _ = instance(seed + i, group)
        steps = [replace(s, observations=()) for s in raw]
        idx = {s.key: s for s in steps}
        critical = tails(steps)
        orders = list(dict.fromkeys(ranks(steps, goals, k, critical) for k in ("density", "path", "m5")))
        choices = [k for k in ranks(steps, goals, "m5") if not idx[k].parents]
        scores = {}
        for k in choices:
            scores[k] = []
            for order in orders:
                path = simulate(steps, goals, cap, order, {}, first=k)
                proof = audit(path, steps, cap, goals)
                assert path.timeline[0].task == k and proof["verified"] == len(goals)
                scores[k].append((path.reward, path.completed, -path.flow, -idx[k].estimated))
        for bound in (False, True):
            stop = Stop(10000)
            final = select(steps, goals, cap, choices, count=1, stop=stop, sufficient=True, certify=bound)
            count = stop.probes
            assert 0 < count < stop.limit and final.policy != "time_limit"
            previous = -1
            fallback = 0
            for limit in range(count + 1):
                stop = Stop(limit)
                p = select(steps, goals, cap, choices, count=1, stop=stop, sufficient=True, certify=bound)
                assert p.first in choices
                if p.estimates:
                    assert p.estimates[p.first] == max(p.estimates.values())
                    for k, q in p.estimates.items():
                        assert q in scores[k]
                        if p.policy not in ("forecast_bound", "all_on_time") or k != p.first:
                            assert q == max(scores[k])
                    current = p.estimates[p.first][0]
                    assert current >= previous
                    previous = current
                else:
                    fallback += 1
                    assert p.first == choices[0] and p.policy == "time_limit"
                if limit == count:
                    assert p == final
            records.append([seed + i, bound, count + 1, fallback, final.policy, previous])
    return {
        "seed": seed,
        "n": n,
        "comparisons": len(records),
        "points": sum(t[2] for t in records),
        "fallback": sum(t[3] for t in records),
        "rows": records,
    }


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions are required")
    print(
        json.dumps(
            {
                "fixed": study(8853073, 1200),
                "fresh": study(9107333, 1200),
                "cut": cuts(8219704, 400),
            },
            sort_keys=True,
        )
    )
