"""Synthetic soft-time-limit stress. One dispatch decision per case. No database, models or UI."""

import json
from collections import Counter
from math import ceil
from random import Random
from statistics import median
from time import perf_counter_ns

from closure.portfolio import Objective, Step, ranks, select, simulate

from scripts.portfolio_benchmark import audit

seed = 5122906


def instance(n, count, j):
    rng = Random(seed + 10000 * n + count + j)
    goals = {}
    jobs = []
    cap = {"global": 3, "review": 1, "context": 4}
    for i in range(n):
        p = str(i)
        cap["p" + p] = 2
        weight = rng.randint(1, 10)
        need = 0
        for t in range(count):
            duration = rng.randint(100, 10000)
            check = rng.randint(100, 2200)
            key = p + "-" + str(t)
            prev = () if t == 0 else ((p + "-0",) if t % 3 == 1 else (p + "-" + str(t - 1),))
            if t == count - 1 and t > 1:
                prev = tuple(p + "-" + str(k) for k in range(t))
            resources = (
                "global",
                "p" + p,
                "context",
                "channel" + str((i + t) % 4),
                "agent" + str(rng.randrange(n)),
                "tool" + str(rng.randrange(4)),
            )
            jobs.append(
                Step(
                    key, p, prev, resources, duration, check, rng.randrange(1, 6), 0, rng.randint(50, 500)
                )
            )
            need += duration + check
        goals[p] = Objective(need * rng.randint(9, 22) // 10, weight)
    return jobs, goals, cap


def stress(n, size, quick, reps):
    reasons = Counter()
    tim = []
    options = 0
    for j in range(reps):
        jobs, g, c = instance(n, size, j)
        orders = [ranks(jobs, g, k) for k in ("density", "path", "m5")]
        choices = [i for i in orders[2] if i.endswith("-0")][:8]
        start = perf_counter_ns()
        plan = select(
            jobs,
            g,
            c,
            choices,
            count=1,
            limit=8,
            stop=lambda began=start: perf_counter_ns() - began >= 12_000_000,
            sufficient=True,
            certify=quick,
        )
        tim.append(round((perf_counter_ns() - start) / 1e6, 4))
        assert plan.first in choices
        assert not plan.estimates or plan.estimates[plan.first][0] >= plan.estimates[choices[0]][0]
        if not plan.estimates:
            assert plan.first == choices[0]
        options += len(plan.estimates)
        reasons[plan.policy] += 1
        values = []
        for o in orders:
            trace = simulate(jobs, g, c, o, {}, first=plan.first)
            row = audit(trace, jobs, c, g)
            assert row["verified"] == n and len(trace.timeline) == len(jobs) * 2
            assert trace.timeline[0].task == plan.first
            values.append(row["score"])
        if plan.estimates:
            assert max(values) == plan.estimates[plan.first][0], (plan, values)
    return {
        "n": n,
        "tasks": n * size,
        "quick": quick,
        "reps": reps,
        "stop": reasons,
        "total_comparisons": options,
        "median_ms": round(median(tim), 4),
        "p95_ms": sorted(tim)[ceil(0.95 * reps) - 1],
        "max_ms": max(tim),
    }


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O so the independent checks stay enabled")
    data = [stress(n, k, b, 150) for n, k in [(2, 2), (4, 3), (8, 6), (16, 3)] for b in [False, True]]
    print(
        json.dumps({"seed": seed, "total": sum(x["reps"] for x in data), "observations": data}, indent=2)
    )
