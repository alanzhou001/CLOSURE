"""T43 independent exact oracle, hard quotas, dispatch and conditional observations."""

from dataclasses import replace
from itertools import permutations, product
from random import Random

import pytest

from closure.portfolio import (
    Mode,
    Offer,
    Objective,
    Sample,
    Step,
    adaptive,
    frontier,
    ranks,
    residual,
    scenarios,
    select,
    simulate,
    tails,
)


def brute(offers, limits):
    # Does not use the EDD order, effective-deadline exchange or DP dominance.
    best = 0
    for selected in product(*[(None, *p.modes) for p in offers]):
        chosen = [(i, m) for i, m in enumerate(selected) if m]
        if any(sum(m.spend[j] for _, m in chosen) > limit for j, limit in enumerate(limits)):
            continue
        for schedule in permutations(chosen):
            now = total = 0
            for i, m in schedule:
                now += m.service
                if now + offers[i].tail <= offers[i].due:
                    total += offers[i].value * m.success_ppm
            best = max(best, total)
    return best


def test_t43_mode_frontier_exact_with_deadlines_and_three_nonfungible_budgets():
    rng = Random(206042)
    for _ in range(48):
        offers = [
            Offer(
                str(i),
                rng.randrange(2, 30),
                rng.randrange(0, 5),
                rng.randrange(1, 7),
                tuple(
                    Mode(
                        kind,
                        rng.randrange(1, 10),
                        (rng.randrange(1, 10), rng.randrange(1, 4), int(kind == "child")),
                        rng.randrange(25, 101) * 10000,
                    )
                    for kind in ("self", "worker", "child")
                ),
            )
            for i in range(4)
        ]
        limits = (rng.randrange(4, 24), rng.randrange(2, 10), 1)
        got = frontier(offers, limits)
        assert got.reward == brute(offers, limits)
        assert all(a <= b for a, b in zip(got.spend, limits, strict=True))
        assert len({k for k, _ in got.choices}) == len(got.choices)
        assert frontier(list(reversed(offers)), limits) == got


def test_t43_early_release_lowest_cost_is_not_always_best():
    a = Offer("first", 11, 7, 5, (Mode("reuse", 5, (3, 2, 0)), Mode("spawn", 4, (6, 3, 1))))
    b = Offer("second", 8, 1, 2, (Mode("self", 3, (4, 2, 0)),))
    assert frontier([b, a], (10, 5, 1)).choices == (("first", "spawn"), ("second", "self"))
    assert frontier([b, a], (10, 5, 0)).choices == (("second", "self"),)
    assert frontier([b, a], (10, 2, 1)).choices == (("second", "self"),)
    assert frontier([b, a], (7, 6, 1)).choices == (("first", "spawn"),)
    with pytest.raises(OverflowError):
        frontier([a, b], (10, 5, 1), max_labels=1)
    with pytest.raises(ValueError):
        frontier([a, b], (10, 5))


def pair():
    steps = [
        Step("a", "A", (), ("expert",), 3, 1),
        Step("b", "B", (), ("expert",), 3, 1),
        Step("end", "B", ("b",), ("coder",), 7, 1),
    ]
    return steps, {"A": Objective(8, 1), "B": Objective(12, 1)}


def test_t43_score_last_verified_handoff_not_first_local_finish():
    s, g = pair()
    assert tails(s) == {"a": 4, "b": 12, "end": 8}
    assert simulate(s, g, {}, ranks(s, g, "edd"), {}).reward == 1
    assert simulate(s, g, {}, ranks(s, g, "m5"), {}).reward == 1
    assert select(s, g, {}, ["a", "b"]).first == "b"
    seen = []
    result = simulate(s, g, {}, ranks(s, g, "m5"), {}, policy=adaptive(s, g, {}, audit=seen))
    assert result.reward == 2 and result.ends == {"A": 7, "B": 12}
    assert seen[0].estimates["b"][0] == 14
    assert select([replace(s[0], wait=300000), *s[1:]], g, {}, ["a", "b"]).first == "a"
    with pytest.raises(ValueError):
        simulate(s, g, {}, ["a", "b", "end"], {}, first="end")
    with pytest.raises(ValueError):
        tails([replace(s[0], parents=("a",))])


def test_t43_first_action_can_depend_only_on_observations():
    s, g = pair()

    def dispatch(world):
        logs = []
        result = simulate(s, g, {}, ranks(s, g, "m5"), world, policy=adaptive(s, g, {}, audit=logs))
        return logs[0], result

    ok, fast = dispatch({})
    bad, slow = dispatch({("b", 0): Sample(400, False)})
    assert ok == bad and ok.first == "b"
    assert fast.reward == 2 and slow.reward == 0
    assert all(seg.task != "end" for seg in slow.timeline)
    assert residual([Sample(5), Sample(100), Sample(120)], 50, 10) == 50
    assert residual([Sample(1)], 15, 10) == 10


def test_t43_verifier_queue_is_not_a_free_parallel_resource():
    s = [Step(k, k, (), (k,), 1, 9) for k in "ab"]
    g = {k: Objective(12, 1) for k in "ab"}
    assert simulate(s, g, {}, "ab", {}).reward == 1
    assert simulate(s, g, {"review": 2}, "ab", {}).reward == 2
    result = simulate([replace(s[0], redo=True), s[1]], g, {}, "ab", {("a", 0): Sample(1, False)})
    assert result.ends == {"a": 28, "b": 19}
    assert [t.attempt for t in result.timeline if t.task == "a"] == [0, 0, 1, 1]
    assert result.reward == 0
    world = {("a", 0): Sample(1, False), ("a", 1): Sample(2, False)}
    result = simulate([replace(s[0], redo=True), s[1]], g, {}, "ab", world)
    assert "a" not in result.ends and len(result.timeline) == 6


def test_t43_coupled_outcomes_and_running_task_do_not_leak_or_oversell():
    s, g = pair()
    steps = [replace(t, needs=("connection/1",), observations=(Sample(2), Sample(11, False))) for t in s]
    for w in scenarios(steps, 8):
        assert w["a", 0] == w["b", 0] and w["a", 0].passed == (w["a", 0].duration == 2)
    steps[0] = replace(steps[0], running=12)
    r = simulate(steps, g, {}, ["a", "b", "end"], {})
    assert r.timeline[1].start >= 12 and r.reward == 0
    with pytest.raises(ValueError):
        simulate(steps, g, {}, ["a", "b", "end"], {}, first="b")
    steps[1] = replace(steps[1], running=1)
    with pytest.raises(ValueError):
        simulate(steps, g, {}, ["a", "b", "end"], {})


def test_t43_early_certificate_counts_verifier_and_downstream_tail():
    from closure.portfolio import deadline_bound

    # Different workers, simultaneous service, one verification queue. Only
    # one review fits before the common due time. Giving each a free review
    # overestimates the achievable reward.
    jobs = [Step(x, x, (), (x,), 1, 4) for x in "ab"]
    goals = {"a": Objective(6, 1), "b": Objective(6, 4)}
    assert deadline_bound(jobs, goals, {}, tails(jobs)) == 4
    assert deadline_bound(jobs, goals, {"review": 2}, tails(jobs)) == 5
    assert deadline_bound(jobs, goals, {}, tails(jobs), stop=lambda: True) == 5
    plan = select(jobs, goals, {}, ["b", "a"], count=1, sufficient=True, certify=True)
    assert plan.policy == "forecast_bound" and plan.estimates[plan.first][0] == 4
    # Downstream work with private seats pulls the shared deadline forward.
    jobs = [Step(x, x, (), ("solo",), 3, 1) for x in "ab"] + [
        Step("end" + x, x, (x,), (x,), 7, 1) for x in "ab"
    ]
    goals = {p: g._replace(due=12) for p, g in goals.items()}
    assert deadline_bound(jobs, goals, {"review": 2}, tails(jobs)) == 4
    for order in permutations([s.key for s in jobs]):
        assert simulate(jobs, goals, {"review": 2}, order, {}).reward <= 4
    # The same cap is invalid for unsupported random durations.
    noisy = [replace(s, observations=(Sample(1),)) for s in jobs]
    assert deadline_bound(noisy, goals, {}, tails(noisy)) == 5
    in_flight = [replace(jobs[0], running=1), replace(jobs[1], verifying=True)]
    assert deadline_bound(in_flight, goals, {}, tails(in_flight)) == 5
