"""Optional differential check with an independent OR-Tools CP-SAT model.

Run from a test environment containing ortools. The workbench does not import
this module or depend on any native solver. All instances are synthetic.
"""

import argparse
from collections import Counter, defaultdict
import json
from random import Random

from closure.optimizer import Job, Mode, NoSchedule, solve
from scripts.schedule_benchmark import instance


def scales(jobs):
    span = cost = 0
    for j in jobs:
        k = (len(j.modes) - 1) // 2
        span += sorted(m.ms for m in j.modes)[k]
        cost += sorted(m.expected if m.expected is not None else m.micro for m in j.modes)[k]
    return span, max(1, cost)


def oracle(jobs, cfg):
    from ortools.sat.python import cp_model as cp

    model = cp.CpModel()
    transfer = cfg["transfer"]
    horizon = sum(max(m.ms for m in j.modes) + transfer for j in jobs)
    if cfg.get("deadline") is not None:
        horizon = min(horizon, cfg["deadline"])
    starts, ends = {}, {}
    modes, people, calendars, routes = (defaultdict(list) for _ in range(4))
    expense, reserved, usage, penalty = [], [], [], []
    for j in jobs:
        starts[j.key] = model.new_int_var(0, horizon, "start_" + j.key)
        ends[j.key] = model.new_int_var(0, horizon, "end_" + j.key)
        for i, m in enumerate(j.modes):
            label = f"{j.key}_{i}"
            x = model.new_bool_var("use_" + label)
            interval = model.new_optional_interval_var(starts[j.key], m.ms, ends[j.key], x, label)
            modes[j.key].append((m, x))
            people[m.worker].append(x)
            routes[m.route].append((m, x))
            for r in ("agent/" + m.worker, *m.shared):
                calendars[r].append(interval)
            expense.append((m.micro if m.expected is None else m.expected) * x)
            reserved.append(m.micro * x)
            usage.append(m.calls * x)
            penalty.append(m.mismatch * x)
        model.add_exactly_one(x for _, x in modes[j.key])
    for name, intervals in calendars.items():
        amount = cfg.get("capacity", {}).get(name, 1)
        model.add_cumulative(intervals, [1] * len(intervals), amount)
    for j in jobs:
        for p in j.parents:
            for left, x in modes[p]:
                for right, y in modes[j.key]:
                    travel = 0 if left.worker == right.worker else transfer
                    model.add(starts[j.key] >= ends[p] + travel).only_enforce_if([x, y])
    for a, b in cfg.get("different", ()):
        for left, x in modes[a]:
            for right, y in modes[b]:
                if left.worker == right.worker:
                    model.add(x + y <= 1)
    for route, choices in routes.items():
        calls, money = cfg["limits"].get(route, (0, 0))
        model.add(sum(m.calls * x for m, x in choices) <= calls)
        model.add(sum(m.micro * x for m, x in choices) <= money)
    if cfg.get("max_workers") is not None:
        active = []
        for worker, group in people.items():
            flag = model.new_bool_var(worker)
            model.add_max_equality(flag, group)
            active.append(flag)
        model.add(sum(active) <= cfg["max_workers"])
    if cfg.get("call_limit") is not None:
        model.add(sum(usage) <= cfg["call_limit"])
    model.add(sum(reserved) <= cfg["ceiling"])
    last = model.new_int_var(0, horizon, "makespan")
    model.add_max_equality(last, list(ends.values()))
    cost = sum(expense)
    span_scale, cost_scale = scales(jobs)
    # Solve sequentially. No big-M or dependence on a floating point objective.
    goals = {
        "speed": [last, cost],
        "economy": [cost, last],
        "balanced": [last * cost_scale + cost * span_scale, last, cost],
    }
    solver = cp.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 672
    solver.parameters.max_time_in_seconds = 20
    for i, target in enumerate([sum(penalty), *goals[cfg["objective"]]]):
        model.minimize(target)
        outcome = solver.solve(model)
        if i == 0 and outcome == cp.INFEASIBLE:
            return None
        if outcome != cp.OPTIMAL:
            raise RuntimeError(solver.status_name(outcome))
        model.add(target == solver.value(target))
    return int(solver.value(sum(penalty))), int(solver.value(last)), int(solver.value(cost))


def varied(seed):
    r = Random(762954 + seed)
    ops = []
    count = r.randint(2, 6)
    for i in range(count):
        choices = []
        for w in r.sample("abc", r.randint(1, 3)):
            reserve = r.randint(6, 18)
            choices.append(
                Mode(
                    w,
                    r.choice("AB"),
                    r.randint(1, 10),
                    reserve,
                    calls=r.randint(1, 3),
                    shared=("slot", r.choice(("reader", "review"))),
                    mismatch=r.randint(0, 1),
                    expected=r.randint(0, reserve),
                )
            )
        deps = tuple(str(j) for j in range(i) if r.random() < 0.32)
        ops.append(Job(str(i), deps, tuple(choices)))
    return ops, dict(
        limits={k: (r.randint(5, 17), r.randint(32, 106)) for k in "AB"},
        capacity={"slot": r.choice((1, 2, 3)), "reader": 2},
        ceiling=r.randint(40, 126),
        objective=("speed", "economy", "balanced")[seed % 3],
        transfer=r.randint(0, 4),
        call_limit=r.randint(8, 19),
        deadline=r.choice((None, 12, 32, 48)),
        max_workers=r.choice((None, 2, 3)),
        different=(("0", str(count - 1)),) if seed % 4 == 0 else (),
        max_nodes=20000,
    )


def single_roster(seed):
    """One owner-approved agent. Include primary/backup modes and multiple ready jobs."""
    r = Random(58042 + seed)
    roster = "abcd"[: r.randint(2, 4)]
    n = r.randint(2, 8)
    jobs = []
    for i in range(n):
        modes = []
        for worker in roster:
            if worker != "a" and r.random() < 0.15:
                continue
            for backup in range(1 + int(r.random() < 0.23)):
                price = r.randint(20, 70)
                account = worker + str(backup)
                modes.append(
                    Mode(
                        worker,
                        account,
                        r.randint(6, 30),
                        price,
                        2 + backup,
                        ("lane", "connection/" + account),
                        r.randint(0, 1) + backup * 10,
                        r.randint(1, price),
                    )
                )
        parents = tuple(str(j) for j in range(i) if r.random() < 0.25)
        jobs.append(Job(str(i), parents, tuple(modes)))
    return jobs, dict(
        max_workers=1,
        ceiling=r.randint(n * 40, n * 65),
        call_limit=r.randint(n * 2, n * 3),
        limits={
            w + k: (r.randint(n * 2, n * 3), r.randint(n * 45, n * 70)) for w in roster for k in "01"
        },
        capacity={"lane": 2},
        objective=("balanced", "speed", "economy")[seed % 3],
        deadline=r.choice([None, n * 14, n * 30]),
        transfer=5,
        max_nodes=2000,
    )


def certify(jobs, cfg, plan):
    assert len(plan.slots) == len(jobs)
    by = {s.key: s for s in plan.slots}
    assert set(by) == {j.key for j in jobs}
    for j in jobs:
        s = by[j.key]
        assert s.mode in j.modes and s.end == s.start + s.mode.ms and s.start >= 0
        for parent in j.parents:
            p = by[parent]
            assert s.start >= p.end + cfg["transfer"] * (p.mode.worker != s.mode.worker)
    for a, b in cfg.get("different", ()):
        assert by[a].mode.worker != by[b].mode.worker
    assert len({s.mode.worker for s in plan.slots}) <= (cfg.get("max_workers") or len(jobs))
    assert plan.makespan == max(s.end for s in plan.slots)
    assert plan.makespan <= (cfg.get("deadline") or plan.makespan)
    assert sum(s.mode.micro for s in plan.slots) == plan.cost <= cfg["ceiling"]
    assert sum(s.mode.calls for s in plan.slots) <= cfg["call_limit"]
    for route in {s.mode.route for s in plan.slots}:
        group = [s.mode for s in plan.slots if s.mode.route == route]
        calls, budget = cfg["limits"][route]
        assert sum(m.calls for m in group) <= calls and sum(m.micro for m in group) <= budget
    for tick in {s.start for s in plan.slots}:
        used = Counter(
            k
            for s in plan.slots
            if s.start <= tick < s.end
            for k in ("agent/" + s.mode.worker, *s.mode.shared)
        )
        assert all(v <= cfg["capacity"].get(k, 1) for k, v in used.items())


def check(factory, count):
    stats = Counter()
    observations = []
    for seed in range(count):
        jobs, args = factory(seed)
        truth = oracle(jobs, args)
        try:
            plan = solve(jobs, **args)
        except NoSchedule as exc:
            if str(exc) == "search_limit":
                stats["cutoff_no_schedule"] += 1
                continue
            assert truth is None and str(exc) == "infeasible", (seed, truth, exc)
            stats["both_infeasible"] += 1
            continue
        certify(jobs, args, plan)
        result = (sum(s.mode.mismatch for s in plan.slots), plan.makespan, plan.estimated_cost)
        assert truth is not None, (seed, result)
        if plan.optimal:
            assert truth == result, (seed, truth, result)
            stats["proved_and_matched"] += 1
        elif result == truth:
            stats["cutoff_matched"] += 1
        else:
            stats["cutoff_suboptimal"] += 1
            observations.append({"seed": seed, "cp": truth, "bounded": result})
    return dict(count=count, outcomes=stats, differences=observations)


if __name__ == "__main__":
    import ortools

    parser = argparse.ArgumentParser()
    parser.add_argument("--extra", type=int, default=240)
    parser.add_argument("--solo", type=int, default=0, help="Additional one-person scheduling trials")
    args = parser.parse_args()
    if not __debug__ or min(args.extra, args.solo) < 0:
        parser.error("Enable assertions and specify a nonnegative sample size.")
    print(
        json.dumps(
            dict(
                ortools=ortools.__version__,
                standard=check(instance, 48),
                varied=check(varied, args.extra),
                **({"solo": check(single_roster, args.solo)} if args.solo else {}),
            ),
            indent=2,
        )
    )
