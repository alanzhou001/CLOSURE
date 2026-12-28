"""Matched, synthetic scheduler diagnostic. No provider, data store, prompts or user inputs."""

from collections import Counter
from dataclasses import asdict
import json
from random import Random
from statistics import median_low

from closure.core import digest
from closure.optimizer import Job, Mode, NoSchedule, solve, trace

POLICIES = ("fifo", "heft", "search")


def instance(seed):
    random = Random(15863 + seed)
    width = 2 + seed % 3
    size = 5 + seed % 4
    routes = [str(i) for i in range(width)]
    jobs = []
    for i in range(size):
        parents = tuple(str(j) for j in range(i) if random.random() < 0.24)
        if i == size - 1:
            parents = tuple(j.key for j in jobs if not any(j.key in k.parents for k in jobs))
        variants = []
        for ident in routes:
            if ident != str(i % width) and random.random() < 0.22:
                continue
            variants.append(
                Mode(
                    ident,
                    ident,
                    random.randrange(500, 13000),
                    10000,
                    shared=("slots", "reader") if i % 3 == 0 else ("slots",),
                    expected=random.randrange(100, 3200),
                )
            )
        jobs.append(Job(str(i), parents, tuple(variants)))
    limits = {r: (2 * ((size + width - 1) // width + int(seed % 5 != 0)), size * 10000) for r in routes}
    return jobs, dict(
        limits=limits,
        ceiling=size * 10000,
        capacity={"slots": 2, "reader": 1},
        objective="speed",
        transfer=250,
        max_nodes=2000,
        call_limit=2 * size,
    )


def independent(jobs, p, options):
    by = p.assignments()
    assert len(jobs) == len(p.slots) == len(by)
    tasks = {j.key: j for j in jobs}
    calls, costs = Counter(), Counter()
    events = []
    rows = []
    for t in p.slots:
        j = tasks[t.key]
        m = t.mode
        assert m in j.modes and t.end == t.start + m.ms
        ready = max(
            (
                by[parent].end + (by[parent].mode.worker != m.worker) * options["transfer"]
                for parent in j.parents
            ),
            default=0,
        )
        assert t.start >= t.ready == ready
        calls[m.route] += m.calls
        costs[m.route] += m.micro
        for resource in ("agent/" + m.worker, *m.shared):
            events.extend([(t.start, 1, resource), (t.end, -1, resource)])
        rows.append((j.key, j.parents, 1000 * t.ready, 1000 * t.start, 1000 * t.end, False, None, None))
    loads = Counter()
    for _, change, r in sorted(events):
        loads[r] += change
        assert 0 <= loads[r] <= options["capacity"].get(r, 1)
    assert all(calls[r] <= a and costs[r] <= b for r, (a, b) in options["limits"].items())
    assert (
        sum(costs.values()) == p.cost <= options["ceiling"]
        and sum(calls.values()) <= options["call_limit"]
    )
    assert max(t.end for t in p.slots) == p.makespan
    return trace(rows)[1]


def compare(count=48):
    rows = []
    for seed in range(count):
        jobs, options = instance(seed)
        row = dict(seed=seed, input_sha256=digest([[asdict(j) for j in jobs], options]), nodes=len(jobs))
        for name in POLICIES:
            try:
                plan = solve(jobs, strategy=name, **options)
            except NoSchedule as exc:
                row[name] = dict(status=str(exc))
                continue
            metrics = independent(jobs, plan, options)
            row[name] = dict(
                status="feasible",
                makespan_ms=plan.makespan,
                expected_micro=plan.estimated_cost,
                ceiling_micro=plan.cost,
                optimal=plan.optimal,
                explored=plan.explored,
                **metrics,
            )
        rows.append(row)
    shared = [row for row in rows if all(row[k]["status"] == "feasible" for k in POLICIES)]
    summary = {}
    for name in POLICIES:
        summary[name] = dict(
            status=dict(Counter(r[name]["status"] for r in rows)),
            proved=sum(bool(r[name].get("optimal")) for r in rows),
            median_ms=median_low([r[name]["makespan_ms"] for r in shared]) if shared else None,
            total_ms=sum(r[name]["makespan_ms"] for r in shared),
            p95_wait_sum_us=sum(r[name]["p95_wait_us"] for r in shared),
            expected_micro=sum(r[name]["expected_micro"] for r in shared),
        )
    return dict(instances=count, matched=len(shared), summary=summary, rows=rows)


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2))
