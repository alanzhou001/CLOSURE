"""Independent small-instance oracle and adversarial admission cases."""

from itertools import permutations, product
from random import Random

import pytest
from closure.optimizer import Job, Mode, NoSchedule, dispatch_order, forecast, solve, trace


def check_oracle(jobs, cap, transfer):
    # All mode selections x topological machine sequences, append in each order.
    # Independent of calendar insertion and the branch-and-bound implementation.
    best = (10**12, 10**12)
    for modes in product(*(job.modes for job in jobs)):
        cost = sum(m.micro for m in modes)
        if cost > cap:
            continue
        for order in permutations(range(len(jobs))):
            ends = {}
            machine = {}
            for i in order:
                m = modes[i]
                job = jobs[i]
                if not all(p in ends for p in job.parents):
                    break
                start = max(
                    [machine.get(m.worker, 0)]
                    + [
                        ends[p] + (transfer if modes[int(p)].worker != m.worker else 0)
                        for p in job.parents
                    ]
                )
                ends[job.key] = machine[m.worker] = start + m.ms
            else:
                best = min(best, (max(ends.values()), cost))
    return best


def test_t43_crosscheck_exhaustive():
    r = Random(784)
    for variant in range(32):
        jobs = [
            Job(
                str(i),
                tuple(str(j) for j in range(i) if r.random() < 0.32),
                tuple(Mode(w, w, r.randrange(1, 10), r.randrange(1, 9)) for w in "ab"),
            )
            for i in range(4)
        ]
        budget = r.randrange(16, 32)
        expected = check_oracle(jobs, budget, variant % 4)
        args = {
            "limits": {k: (8, 100) for k in "ab"},
            "ceiling": budget,
            "transfer": variant % 4,
            "objective": "speed",
        }
        if expected[0] == 10**12:
            with pytest.raises(NoSchedule, match="infeasible"):
                solve(jobs, **args)
        else:
            plan = solve(jobs, **args)
            assert plan.optimal
            assert (plan.makespan, plan.cost) == expected
            assert plan == solve(jobs, **args)


def test_t43_critical_tail_respects_same_worker_and_shared_calendar():
    # The nearest finish for the first job is suboptimal when it forces a handoff.
    tasks = [
        Job("a", (), (Mode("other", "x", 1, 1), Mode("expert", "y", 4, 1))),
        Job("b", ("a",), (Mode("expert", "y", 3, 1, shared=("reader",)),)),
        Job("c", (), (Mode("other", "x", 4, 1, shared=("reader",)),)),
    ]
    args = {"ceiling": 3, "limits": {"x": (6, 3), "y": (6, 3)}, "transfer": 7, "objective": "speed"}
    p = solve(tasks, deadline=7, **args)
    assert p.optimal and p.makespan == 7
    assert p.assignments()["a"].mode.worker == "expert"
    assert p.assignments()["c"].end == p.assignments()["b"].start == 4
    with pytest.raises(NoSchedule, match="infeasible"):
        solve(tasks, deadline=6, **args)


def test_t43_greedy_trap_and_partial_search():
    expert = Mode("expert", "primary", 1, 5)
    other = Mode("general", "other", 9, 3)
    jobs = [Job("either", (), (expert, other)), Job("must", ("either",), (expert,))]
    kw = {"limits": {"primary": (2, 5), "other": (2, 3)}, "ceiling": 10, "transfer": 1}
    for strategy in ("heft", "fifo"):
        with pytest.raises(NoSchedule, match="search_limit"):
            solve(jobs, **kw, strategy=strategy)
    with pytest.raises(NoSchedule, match="search_limit"):
        solve(jobs, **kw, max_nodes=1)
    result = solve(jobs, **kw)
    assert result.optimal and result.makespan == 11 and result.cost == 8
    assert result.assignments()["either"].mode == other
    with pytest.raises(NoSchedule, match="infeasible"):
        solve(jobs, **kw, deadline=10)
    with pytest.raises(NoSchedule, match="infeasible"):
        solve(jobs, limits=kw["limits"], ceiling=7)
    assert not solve(jobs[:1], **kw, max_nodes=1).optimal
    with pytest.raises(NoSchedule, match="infeasible"):
        solve(jobs, limits={"primary": (4, 9)}, ceiling=100)


def test_t43_capacity_graph_and_objectives():
    jobs = [Job(i, (), (Mode(i, "account", 10, 7, shared=("review", "workspace")),)) for i in "abc"]
    limits = {"account": (6, 21)}
    assert solve(jobs, limits=limits, ceiling=21).makespan == 30
    assert solve(jobs, limits=limits, ceiling=21, capacity={"review": 2, "workspace": 2}).makespan == 20
    assert solve(jobs, limits=limits, ceiling=21, capacity={"workspace": 3}).makespan == 30
    with pytest.raises(NoSchedule, match="infeasible"):
        solve(jobs[:2], limits=limits, ceiling=10)
    j = Job("a", (), (Mode("1", "account", 1, 8), Mode("2", "account", 5, 1)))
    assert solve([j], limits=limits, ceiling=10, objective="speed").cost == 8
    assert solve([j], limits=limits, ceiling=10, objective="economy").cost == 1
    for invalid in (
        [j, j],
        [Job("b", ("b",), j.modes)],
        [Job("c", ("b",), j.modes)],
        [Job("b", (), ())],
        [Job("bad", (), (Mode("1", "account", -1, 0),))],
    ):
        with pytest.raises(NoSchedule):
            solve(invalid, limits=limits, ceiling=10)


def test_t43_queue_and_timings():
    assert forecast([1, None, 2], 100) == (100, "prior")
    assert forecast([9, 12, 5, -1, 999999], 100) == (9, "observed")
    args = {"due_ms": 5, "priority": 9, "predicted_ms": 10, "cost": 10, "fallback": (0, "a")}
    assert dispatch_order(**args, wait_ms=301000) < dispatch_order(**args, wait_ms=1500)
    sample = [
        ("secret-name", [], 0, 2, 3, False, 3, 2),
        ("b", [], 0, 2, 5, False, None, None),
        ("c", ["b"], 5, 10, 12, True, 0, 0),
    ]
    capture, metrics = trace(sample)
    assert capture == [
        1,
        [[[], 0, 2, 3, 0, 3, 2], [[], 0, 2, 5, 0, None, None], [[1], 5, 10, 12, 1, 0, 0]],
    ]
    assert metrics == {"peak": 2, "service_path_us": 5, "p95_wait_us": 5}
    for bad in (
        ("d", ["b"], 4, 5, 5, False, 0, 0),
        ("d", [], 0, 1, 2, False, None, 0),
        ("d", ["unknown"], 1, 2, 3, False, 1, 1),
        ("b", [], 1, 2, 3, False, 0, 0),
    ):
        with pytest.raises(ValueError):
            trace([*sample, bad])


def test_t43_swarm_import_uses_numeric_flags_and_remaps_parents_by_readiness():
    # The first job became eligible later but obtained its lease before the second one.
    jobs = [
        ("fast", [], 3, 4, 5, True, 0, 1),
        ("slow", [], 1, 6, 7, False, None, None),
        ("checkpoint", ["fast"], 5, 5, 5, False, 10**9, 0),
        ("child", ["checkpoint"], 5, 7, 8, False, 1, 1),
        ("join", ["slow", "child"], 8, 8, 9, False, 1, 1),
    ]
    (version, rows), stats = trace(iter(jobs))
    assert version == 1
    assert [r[1] for r in rows] == [1, 3, 5, 5, 8]
    assert [r[0] for r in rows] == [[], [], [1], [2], [0, 3]]
    assert [r[4] for r in rows] == [0, 1, 0, 0, 0]
    # In Python bool is an int subclass. The browser checks strict numeric equality.
    assert all(type(r[4]) is int for r in rows)
    assert stats == {"peak": 1, "p95_wait_us": 5, "service_path_us": 3}
    with pytest.raises(ValueError, match="empty"):
        trace([])
    with pytest.raises(ValueError, match="tokens"):
        trace([("high", [], 0, 0, 1, False, 0, 10**9 + 1)])


def test_t43_predicted_price_never_replaces_capacity():
    arms = (Mode("agent1", "a", 10, 5000, expected=9), Mode("agent2", "b", 15, 6000, expected=2))
    job = Job("one", (), arms)
    full = {"limits": {"a": (3, 5000), "b": (3, 6000)}, "ceiling": 6000}
    top = solve([job], **full, objective="economy")
    assert top.cost == 6000 and top.estimated_cost == 2
    assert solve([job], **full, objective="speed").estimated_cost == 9
    assert solve([job], **(full | {"ceiling": 5000}), objective="economy").estimated_cost == 9
    with pytest.raises(NoSchedule, match="infeasible"):
        solve([job], **(full | {"ceiling": 4999}), objective="economy")
    with pytest.raises(NoSchedule):
        solve([Job("one", (), (Mode("x", "a", 10, 40, expected=41),))], **full)


def test_t43_baselines_matched_and_admissible():
    from scripts.schedule_benchmark import compare

    table = compare()
    assert table["instances"] == 48
    assert len({r["input_sha256"] for r in table["rows"]}) == 48
    assert table["summary"]["search"]["status"] == {"feasible": 48}
    assert 0 < table["matched"] <= 48
    assert any(not r["search"]["optimal"] for r in table["rows"])
    for r in table["rows"]:
        for policy in ("fifo", "heft"):
            if r[policy]["status"] == "feasible":
                assert r["search"]["makespan_ms"] <= r[policy]["makespan_ms"]


def test_t36_t43_staffing_ceiling_can_change_the_best_schedule():
    items = [Job(i, (), tuple(Mode(w, w, 1 if w == i else 7, 2) for w in "ab")) for i in "ab"]
    rules = {"ceiling": 4, "limits": {w: (4, 4) for w in "ab"}}
    assert solve(items, **rules).makespan == 1
    limited = solve(items, **rules, max_workers=1)
    assert limited.makespan == 8 and len({s.mode.worker for s in limited.slots}) == 1
    with pytest.raises(NoSchedule, match="infeasible"):
        solve(items, **rules, max_workers=1, different=(("a", "b"),))


def test_t34_t43_solo_uses_search_for_assignments_not_equivalent_orders():
    from scripts.verify_schedule import certify, single_roster

    # Multiple ready orders used to consume all 2,000 states before reaching
    # the better skill match. These values were verified by independent CP-SAT.
    jobs, rules = single_roster(124)
    result = solve(jobs, **rules)
    certify(jobs, rules, result)
    assert result.optimal and result.explored < rules["max_nodes"]
    assert (sum(s.mode.mismatch for s in result.slots), result.makespan, result.estimated_cost) == (
        1,
        112,
        151,
    )
    assert len({s.mode.worker for s in result.slots}) == 1
    # A single person cannot perform both sides of an independent review.
    with pytest.raises(NoSchedule, match="infeasible"):
        solve(jobs, **rules, different=((jobs[0].key, jobs[-1].key),))


def test_t34_t43_solo_branching_is_not_pruned_for_nonserial_resources():
    jobs = [Job(str(i), (), (Mode("a", "one", ms, 1),)) for i, ms in enumerate([3, 3, 2, 2, 2])]
    rules = {"limits": {"one": (10, 5)}, "max_workers": 1, "ceiling": 5, "objective": "speed"}
    serial = solve(jobs, **rules)
    parallel = solve(jobs, **rules, capacity={"agent/a": 2})
    assert serial.optimal and parallel.optimal
    assert serial.makespan == 12 and parallel.makespan == 6
    with pytest.raises(NoSchedule, match="infeasible"):
        solve([jobs[0], Job("z", (), (Mode("b", "one", 1, 1),))], **rules)


def test_t34_t43_solo_primary_and_backup_caps_are_separate():
    jobs = [
        Job(
            str(i),
            (),
            (
                Mode("a", "one", 10, 4),
                Mode("a", "two", 8, 3, mismatch=10),
                Mode("b", "three", 2, 9),
            ),
        )
        for i in range(4)
    ]
    cfg = {"limits": {"one": (6, 12), "two": (2, 3), "three": (6, 27)}, "ceiling": 27, "max_workers": 1}
    result = solve(jobs, **cfg)
    assert result.optimal
    assert {s.mode.worker for s in result.slots} == {"a"}
    assert [s.mode.route for s in result.slots].count("two") == 1
    assert result.cost == 15 and result.makespan == 38
    with pytest.raises(NoSchedule, match="infeasible"):
        solve(jobs, **cfg, call_limit=7)
