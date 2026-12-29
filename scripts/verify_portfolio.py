"""Reference models for the M6 forecast only. Optional OR-Tools, never loaded in the Kernel."""

import argparse
from collections import defaultdict, Counter
from dataclasses import replace
import json
from math import ceil
from time import perf_counter_ns

from closure.portfolio import deadline_bound, ranks, select, tails
from scripts.portfolio_benchmark import instance


def optimum(steps, goals, capacity):
    """Independent time variables for execution and verification. Idle time allowed."""
    from ortools.sat.python import cp_model as cp

    m = cp.CpModel()
    horizon = sum(s.duration + s.check for s in steps)

    def variable():
        return m.new_int_var(0, horizon, "time")

    work, finish, resources = {}, {}, defaultdict(list)
    ontime = {p: m.new_bool_var(p) for p in goals}
    for s in steps:
        assert not s.running and not s.verifying and not s.observations
        begin = work[s.key] = variable()
        end, check = variable(), variable()
        done = finish[s.key] = variable()
        interval = m.new_interval_var(begin, s.duration, end, s.key)
        for key in s.needs:
            resources[key].append(interval)
        m.add(check >= end)
        resources["review"].append(m.new_interval_var(check, s.check, done, "verification"))
        m.add(done <= goals[s.project].due).only_enforce_if(ontime[s.project])
    for s in steps:
        for parent in s.parents:
            m.add(work[s.key] >= finish[parent])
    for key, rows in resources.items():
        m.add_cumulative(rows, [1] * len(rows), capacity.get(key, 1))
    m.maximize(sum(v * goals[p].weight for p, v in ontime.items()))
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = 5
    if solver.solve(m) != cp.OPTIMAL:
        raise AssertionError("Missing independent optimum")
    return int(solver.objective_value)


def check(seed, n):
    rows = []
    for i in range(n):
        group = ("serial", "review", "tail", "failures")[i % 4]
        raw, goals, cap, _ = instance(seed + i, group)
        steps = [replace(s, observations=()) for s in raw]
        choices = [
            k for k in ranks(steps, goals, "m5") if not next(s.parents for s in steps if s.key == k)
        ]
        started = perf_counter_ns()
        plan = select(steps, goals, cap, choices, count=1, sufficient=True, certify=True)
        candidate = plan.estimates[plan.first][0]
        end = perf_counter_ns()
        bound = deadline_bound(steps, goals, cap, tails(steps))
        ref = perf_counter_ns()
        best = optimum(steps, goals, cap)
        finished = perf_counter_ns()
        if not candidate <= best <= bound or (
            plan.policy in ("forecast_bound", "all_on_time") and candidate != best
        ):
            raise AssertionError((seed + i, plan.policy, candidate, best, bound))
        rows.append(
            dict(
                seed=seed + i,
                group=group,
                chosen=candidate,
                bound=bound,
                optimal=best,
                reason=plan.policy,
                planning_us=(end - started) // 1000,
                reference_us=(finished - ref) // 1000,
            )
        )

    def quantile(k, q):
        return sorted(r[k] for r in rows)[ceil(q * n) - 1]

    return dict(
        seed=seed,
        n=n,
        certificates=Counter(r["reason"] for r in rows),
        matched=sum(r["chosen"] == r["optimal"] for r in rows),
        binding=sum(r["bound"] == r["optimal"] for r in rows),
        candidate=sum(r["chosen"] for r in rows),
        optimum=sum(r["optimal"] for r in rows),
        planning_p95_us=quantile("planning_us", 0.95),
        reference_p95_us=quantile("reference_us", 0.95),
        rows=rows,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed", type=int, default=8219704)
    p.add_argument("--trials", type=int, default=400)
    args = p.parse_args()
    if not 1 <= args.trials <= 10000:
        p.error("1 to 10000 trials")
    print(json.dumps(check(args.seed, args.trials), sort_keys=True))
