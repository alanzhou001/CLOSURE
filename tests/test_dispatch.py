"""T43. Real Kernel lock, synthetic observations, no paid transport."""

from datetime import timedelta

import pytest

from closure import decision, optimizer, portfolio, runner
from closure.core import stamp
from tests.test_teamwork import approve, fixture, propose, work


def contending(k, tmp_path, monkeypatch, *, observed=True, hold=False, summary=False):
    actor, calls, ids = fixture(k, tmp_path, monkeypatch)
    if observed:
        monkeypatch.setattr(
            optimizer,
            "forecast",
            lambda samples, default: (100000 if default == 8500 else 30000, "observed"),
        )
    projects = []
    start = k.atomic(lambda tx: tx.now)
    for index in range(2):
        d = work(
            k,
            retries=0,
            pool=ids,
            weight=8 if index else 1,
            hold=hold,
            summary=summary,
            until=stamp(start + timedelta(seconds=150 if index else 140)),
        )
        for t, j in zip(d["tasks"], ids, strict=True):
            t["assignee_id"] = j
        if index:
            d["tasks"] = d["tasks"][:1]
            d["criteria"] = d["criteria"][:1]
        q = propose(k, actor, d)
        result = approve(k, actor, q)
        projects.append(k.row("applications", result["resource"]["id"])["data"])
    runner.bind_commission_workers(k)
    return actor, calls, ids, projects


@pytest.mark.parametrize(
    "case", ["weighted", "quick", "missing", "legacy", "timeout", "aging", "revoked", "invalid"]
)
def test_t43_receding_horizon_and_safe_degradation(kernel, tmp_path, monkeypatch, case):
    k = kernel
    a, calls, _, (left, right) = contending(k, tmp_path, monkeypatch, observed=case != "missing")
    k.settings.portfolio_ms = 50
    if case == "quick":
        k.settings.portfolio_quick = True
    if case == "legacy":
        k.settings.legacy_dispatch = True
    if case == "timeout":
        k.settings.portfolio_ms = 0
    if case == "invalid":
        monkeypatch.setattr(
            portfolio, "select", lambda *args, **kw: portfolio.Plan("forged", {}, "rollout", 1)
        )
    if case == "aging":

        def wait(tx):
            t = tx.get("tasks", left["task_ids"][0])
            tx.private(t)["meta"]["eligible_wait_seconds"] = 305

        k.atomic(wait)
    if case == "revoked":
        seat = next(p for p in k.rows("participations") if p["data"]["project_id"] == right["project_id"])
        k.command("participation.revoke", dict(participation_id=seat["id"]), seat["version"], a)
    [run] = k.atomic(decision.schedule)
    row = next(r for r in k.rows("decisions") if r["data"]["chosen"])
    diagnostic = row["meta"]["portfolio"]
    expected = {
        "weighted": "rollout",
        "quick": "forecast_bound",
        "invalid": "invalid_choice",
        "revoked": "single",
        "timeout": "time_limit",
    }
    assert diagnostic["reason"] == expected.get(case, case)
    if case in ("weighted", "quick"):
        assert diagnostic["baseline"] == 1 and diagnostic["predicted"] == 8
        assert 0 < diagnostic["first_us"] <= diagnostic["duration_us"]
        assert run["data"]["task_id"] == right["task_ids"][0]
    else:
        assert run["data"]["task_id"] == left["task_ids"][0]
    assert len(k.rows("snapshots")) == 1 and not k.atomic(decision.schedule)
    assert len(k.rows("snapshots")) == 1 and len(k.rows("runs")) == 1 and len(calls) == 2
    if case == "aging":
        assert row["meta"]["long_wait"]


def test_t43_stop_keeps_a_complete_feasible_incumbent():
    steps = [portfolio.Step(x, x, (), ("expert",), 3, 1) for x in "ab"]
    goals = {x: portfolio.Objective(8, 1) for x in "ab"}
    plan = portfolio.select(steps, goals, {}, ["a", "b"], sufficient=True, count=1)
    assert plan.policy == "all_on_time" and plan.first == "a" and plan.estimates["a"][0] == 2
    ticks = iter([False, True])
    plan = portfolio.select(steps, goals, {}, ["a", "b"], stop=lambda: next(ticks))
    assert plan.first == "a" and plan.estimates == {} and plan.policy == "time_limit"


def test_t43_first_feasible_under_real_admission_lock(kernel, tmp_path, monkeypatch, record_property):
    """Time cold transactions over one fixed synthetic two-project contest.

    Cancel every transaction after an admission decision, before any lease or
    model. This is a measurement, not a wall-clock assertion on CI hardware.
    """
    from time import perf_counter_ns
    from collections import Counter

    k = kernel
    _, calls, _, projects = contending(k, tmp_path, monkeypatch)
    before = k.events()
    candidates = {p["task_ids"][0] for p in projects}
    samples = []
    for _ in range(64):
        started = perf_counter_ns()
        with k.engine.connect() as c:
            tx = k.transaction(c, k.internal)
            [result] = decision.schedule(tx)
            assert result["data"]["task_id"] in candidates
            [d] = [d["meta"]["portfolio"] for d in tx.all("decisions") if d["data"]["chosen"]]
            samples.append((d, (perf_counter_ns() - started) // 1000))
        assert d["reason"] in ("rollout", "time_limit", "all_on_time")
        assert 0 <= d["first_us"] <= d["duration_us"]
    assert not k.rows("runs") and not k.rows("snapshots") and k.events() == before and len(calls) == 2

    def summary(v):
        x = sorted(v)
        return (
            dict(n=len(x), median=x[len(x) // 2], p95=x[(95 * len(x) - 1) // 100], maximum=x[-1])
            if x
            else None
        )

    record_property(
        "latency_us",
        dict(
            first=summary(d["first_us"] for d, _ in samples if d["first_us"]),
            ranking=summary(d["duration_us"] for d, _ in samples),
            transaction=summary(n for _, n in samples),
            reason=dict(Counter(d["reason"] for d, _ in samples)),
        ),
    )
