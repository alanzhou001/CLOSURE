"""M6 mixed-state forecast check. Run from repository root, PYTHONPATH=backend:.:<ortools-dir>."""

import json
from collections import defaultdict
from random import Random

from closure.portfolio import Objective, Step, deadline_bound, ranks, select, simulate, tails
from ortools.sat.python import cp_model as cp


def make(seed):
    """One nonpreemptible segment, one submitted for verification, two eligible starts at a minimum."""
    r = Random(seed)
    cap = {"review": r.randrange(1, 3), "global_slot": r.randrange(2, 4), "context": r.randrange(2, 4)}
    tasks, goals = [], {}
    for i in range(4):
        keys = []
        project = str(i)
        count = r.randrange(1, 4)
        for j in range(count):
            k = project + "-" + str(j)
            ix = r.randrange(3)
            # 0 uses the busy identity and connection. 2 and 3 can start now and contend.
            if j == 0:
                ix = 0 if i < 2 else 1
            needs = (
                "global_slot",
                "context",
                "agent" + str(ix),
                "provider" + str(ix % 2),
                "tool" + str(ix),
            )
            if j == 0 and i == 0:
                running = r.randint(1, 7)
            else:
                running = 0
            check = r.randint(1, 7)
            parents = tuple(keys) if (not j or r.random() < 0.65) else ()
            tasks.append(
                Step(
                    k,
                    project,
                    parents,
                    needs,
                    r.randint(7, 15),
                    check,
                    running=running,
                    verifying=i == 1 and not j,
                )
            )
            keys.append(k)
        goals[project] = Objective(r.randint(-1, 55), r.randint(1, 100))
    return tasks, goals, cap


def truth(steps, goals, cap):
    m = cp.CpModel()
    horizon = sum(s.duration + s.check for s in steps)
    times, ends, calendars = {}, {}, defaultdict(list)
    timely = {k: m.new_bool_var("valid" + k) for k in goals}

    def t():
        return m.new_int_var(0, horizon, "event")

    for s in steps:
        a, b, c, d = t(), t(), t(), t()
        times[s.key], ends[s.key] = a, d
        if s.verifying:
            m.add(a == 0)
            m.add(b == 0)
        else:
            if s.running:
                m.add(a == 0)
            span = m.new_interval_var(a, s.running or s.duration, b, s.key)
            for key in s.needs:
                calendars[key].append(span)
        m.add(c >= b)
        calendars["review"].append(m.new_interval_var(c, s.check, d, "check"))
        m.add(d <= goals[s.project].due).only_enforce_if(timely[s.project])
    for s in steps:
        for parent in s.parents:
            m.add(ends[parent] <= times[s.key])
    for key, spans in calendars.items():
        m.add_cumulative(spans, [1] * len(spans), cap.get(key, 1))
    m.maximize(sum(goals[p].weight * q for p, q in timely.items()))
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = 10
    status = solver.solve(m)
    assert status == cp.OPTIMAL, status
    return int(solver.objective_value)


def check(seed):
    steps, goals, cap = make(seed)
    idx = {s.key: s for s in steps}
    (running,) = [s for s in steps if s.running]
    ready = [
        k
        for k in ranks(steps, goals, "m5")
        if not idx[k].parents
        and not idx[k].verifying
        and not idx[k].running
        and all(rc not in running.needs or cap.get(rc, 1) > 1 for rc in idx[k].needs)
    ]
    assert len(ready) >= 2
    ub = deadline_bound(steps, goals, cap, tails(steps))
    val = truth(steps, goals, cap)
    assert val <= ub, seed
    plan = select(steps, goals, cap, ready, count=1, sufficient=True, certify=True)
    score = plan.estimates[plan.first][0]
    assert score <= val and (plan.policy == "rollout" or score == val)
    rewards = []
    for order in ("density", "path", "m5"):
        path = simulate(steps, goals, cap, ranks(steps, goals, order), {}, first=plan.first)
        assert path.completed == len(goals) and path.reward <= val
        checks = {}
        work = {}
        events = []
        for entry in path.timeline:
            key = entry.task
            s = idx[key]
            if entry.check:
                assert entry.start >= (0 if s.verifying else work[key])
                assert key not in checks and entry.end - entry.start == s.check
                checks[key] = entry.end
            else:
                assert not s.verifying and key not in work
                assert all(entry.start >= checks[p] for p in s.parents)
                assert entry.end - entry.start == (s.running or s.duration)
                work[key] = entry.end
            for k in ("review",) if entry.check else s.needs:
                events += [(entry.start, 1, k), (entry.end, -1, k)]
        assert (
            len(checks) == len(steps)
            and len(work) == len(steps) - 1
            and work[running.key] == running.running
        )
        assert work[plan.first] == idx[plan.first].duration
        load = defaultdict(int)
        for _, n, k in sorted(events):
            load[k] += n
            assert 0 <= load[k] <= cap.get(k, 1)
        assert not any(load.values())
        rewards.append(
            sum(
                g.weight
                for k, g in goals.items()
                if max(checks[s.key] for s in steps if s.project == k) <= g.due
            )
        )
        assert rewards[-1] == path.reward
    assert score == max(rewards)
    return [seed, cap["review"], len(steps), len(ready), score, val, ub, plan.policy]


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions are required")
    seed = 4105913
    rows = [check(seed + i) for i in range(1000)]
    print(json.dumps({"seed": seed, "n": len(rows), "rows": rows}))
