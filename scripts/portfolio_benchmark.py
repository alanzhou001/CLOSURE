"""M6/T43 model study. No credentials, private data, provider or network.

python scripts/portfolio_benchmark.py [--seed 341909 --trials 320 --oracle]
Each replicate includes one independent test realization. All policies see the
same inputs/quotas/measurements and are evaluated on that same realization.
"""

from collections import Counter
from dataclasses import asdict, replace
from statistics import mean, median_low
from math import ceil
from random import Random
from time import perf_counter_ns
import argparse
import hashlib
import json

from closure.portfolio import Mode, Offer, Step, Objective, Sample, adaptive, frontier, ranks, simulate


def exact(offers, limits):
    """Optional independent CP-SAT certificate. Free permutation, no EDD assumption."""
    from ortools.sat.python import cp_model as cp

    model = cp.CpModel()
    intervals = []
    selection = {}
    for p in offers:
        for m in p.modes:
            lit = selection[p, m] = model.new_bool_var(p.key + m.key)
            start = model.new_int_var(0, p.due, "start")
            finish = model.new_int_var(0, p.due, "finish")
            model.add(finish + p.tail <= p.due).only_enforce_if(lit)
            intervals.append(model.new_optional_interval_var(start, m.service, finish, lit, "unit"))
        model.add_at_most_one([selection[p, m] for m in p.modes])
    model.add_no_overlap(intervals)
    for j, cap in enumerate(limits):
        model.add(sum(m.spend[j] * x for (_, m), x in selection.items()) <= cap)
    model.maximize(sum(p.value * m.success_ppm * x for (p, m), x in selection.items()))
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    if solver.solve(model) != cp.OPTIMAL:
        raise RuntimeError("unproved")
    return int(solver.objective_value)


def proposals(seed):
    rng = Random(seed)
    batch = []
    for j in range(6):
        t = rng.randint(8, 24)
        tail = rng.randint(1, 11)
        cpu = rng.randint(3, 10)
        # A new principal may cost more, lose time on handoff or be faster.
        options = (
            Mode("self", t, (cpu, 2, 0), rng.randint(72, 97) * 10000),
            Mode("reuse", rng.randint(6, 25), (rng.randint(4, 13), 2, 0), rng.randint(67, 96) * 10000),
            Mode(
                "child",
                rng.randint(3, 19) + rng.randint(2, 6),
                (cpu + 4, 3, 1),
                rng.randint(68, 99) * 10000,
            ),
        )
        batch.append(Offer(str(j), rng.randint(14, 60) + tail, tail, rng.randint(1, 5), options))
    return batch


def budget_trial(seed, oracle):
    batch = proposals(seed)
    record = []
    for cash, calls in [(15, 6), (28, 10), (55, 18)]:
        budget = (cash, calls, 2)
        versions = [
            batch,
            [replace(p, modes=p.modes[:2]) for p in batch],
            [replace(p, modes=p.modes[:1]) for p in batch],
        ]
        new, existing, solo = [frontier(v, budget) for v in versions]
        if not new.reward >= existing.reward >= solo.reward:
            raise AssertionError("nested feasible sets")
        other = exact(batch, budget) if oracle else None
        if other is not None and new.reward != other:
            raise AssertionError("DP / CP disagreement")
        record.append(
            dict(
                budget=budget,
                selected=new.choices,
                used=new.spend,
                reward=new.reward,
                existing=existing.reward,
                solo=solo.reward,
                oracle=other,
            )
        )
    return record


def instance(seed, stratum):
    # All service times are measured in ms. Estimates use a separate
    # training sample. The test shock is drawn by another RNG.
    g = Random(seed)
    slots = 1 if stratum == "serial" else 2
    capacity = {"review": 1, "global": slots, "context": slots}
    steps = []
    goals = {}
    truth = {}
    for p in range(4):
        name = "p" + str(p)
        jobs = g.choice((2, 2, 3))
        chain = 0
        weight = g.randint(1, 4)
        for j in range(jobs):
            i = name + "-" + str(j)
            pred = (name + "-" + str(j - 1),) if j else ()
            if j == 1 and jobs == 3 and (seed // 4) % 2:
                pred = ()
            if j == 2 and (seed // 4) % 2:
                pred = (name + "-0", name + "-1")
            route = "connection/" + str(g.randrange(3))
            needs = (
                "global",
                "context",
                "expert/" + str(g.randrange(3)),
                route,
                "tool/" + str(g.randrange(4)),
            )
            base = g.randint(15, 90) * 100
            check = g.randint(25, 60) * 100 if stratum == "review" else g.randint(2, 11) * 100
            chance = 0.16 if stratum == "failures" else 0.04
            charge = g.randint(1, 10) * 100
            truth[i] = base, route, chance
            chain += base + check
            steps.append(
                Step(
                    i,
                    name,
                    pred,
                    needs,
                    base,
                    check,
                    weight,
                    g.randint(0, 300) if not j else 0,
                    charge,
                    g.random() < 0.55,
                )
            )
        goals[name] = Objective(chain * g.randint(113, 224) // 100, weight)

    def latent(world_seed):
        rng = Random(world_seed)
        common = {k: rng.random() for k in sorted(set(t[1] for t in truth.values()))}
        world = {}
        for i, (base, channel, chance) in sorted(truth.items()):
            for attempt in range(2):
                congested = common[channel] < 0.2 and stratum == "tail"
                scale = rng.lognormvariate(0, 0.25 if stratum != "tail" else 0.48)
                work = max(1, round(base * scale * (2 if congested else 1)))
                world[i, attempt] = Sample(work, rng.random() > chance + (0.1 if congested else 0))
        return world

    history = [latent(seed * 10000 + k) for k in range(17)]
    forecast = []
    for s in steps:
        obs = tuple(h[s.key, 0] for h in history)
        forecast.append(replace(s, observations=obs, duration=median_low([x.duration for x in obs])))
    return forecast, goals, capacity, latent(seed * 10000 + 1000)


def audit(result, steps, capacity, goals):
    """Independent event sweep and verification-order check."""
    idx = {s.key: s for s in steps}
    by = {}
    events = []
    cost = 0
    waits = []
    reviews = []
    for a in result.timeline:
        k = a.task, a.attempt, a.check
        assert k not in by and a.end > a.start >= a.ready
        by[k] = a
        job = idx[a.task]
        if a.check:
            assert a.start >= by[a.task, a.attempt, False].end
            reviews.append(a.start - a.ready)
        else:
            waits.append(a.start - a.ready)
            cost += job.estimated
            if a.attempt:
                assert job.redo and a.attempt == 1 and a.start >= by[a.task, 0, True].end
            for dep in job.parents:
                assert a.start >= by[dep, int((dep, 1, True) in by), True].end
        for resource in ("review",) if a.check else job.needs:
            events.extend([(a.start, 1, resource), (a.end, -1, resource)])
    load = Counter()
    for _, n, k in sorted(events):
        load[k] += n
        assert 0 <= load[k] <= capacity.get(k, 1)
    assert not any(load.values())
    cap = sum((1 + int(s.redo)) * s.estimated for s in steps)
    calls = 2 * len(waits)
    bound = sum(2 * (1 + int(s.redo)) for s in steps)
    assert cost <= cap and calls <= bound
    assert all((i, n, True) in by for i, n, _ in by)
    assert result.reward == sum(goals[p].weight for p, t in result.ends.items() if t <= goals[p].due)
    return dict(
        score=result.reward,
        verified=result.completed,
        ontime=sum(t <= goals[p].due for p, t in result.ends.items()),
        reserved=cap,
        cost=cost,
        calls=calls,
        bound=bound,
        wait=waits,
        check=reviews,
        flow=result.flow,
        retry=sum(1 for i, n, k in by if not k and n == 1),
    )


def run_case(seed, group):
    steps, goals, cap, world = instance(seed, group)
    result = {}
    for rule in (
        "fifo",
        "edd",
        "m5",
        "path",
        "density",
        "certified",
        "early",
        "point",
        "path_rollout",
        "rollout",
    ):
        start = perf_counter_ns()
        policy = None
        order = ranks(
            steps,
            goals,
            rule if rule not in {"certified", "early", "point", "path_rollout", "rollout"} else "m5",
        )
        decisions = []
        if rule in {"certified", "early", "point"}:
            projected = [replace(s, observations=()) for s in steps]
            policy = adaptive(
                projected,
                goals,
                cap,
                count=1,
                audit=decisions,
                sufficient=rule != "point",
                certify=rule == "certified",
            )
        if rule == "path_rollout":
            policy = adaptive(steps, goals, cap, rule="path")
        if rule == "rollout":
            policy = adaptive(steps, goals, cap)
        if rule == "fifo":

            def policy(now, choices, pending, active, checks, passed, retry, starts):
                return min(
                    choices, key=lambda i: (max([starts[i], *(passed[j] for j in index[i].parents)]), i)
                )

            index = {s.key: s for s in steps}
        trial = simulate(steps, goals, cap, order, world, policy=policy)
        elapsed = (perf_counter_ns() - start) // 1000
        result[rule] = audit(trial, steps, cap, goals) | dict(
            cpu_us=elapsed,
            opportunities=sum(bool(p.estimates) for p in decisions),
            early_exits=sum(p.policy == "all_on_time" for p in decisions),
            certificates=sum(p.policy == "forecast_bound" for p in decisions),
            evaluations=sum(len(p.estimates) for p in decisions),
        )
    fp = hashlib.sha256(
        json.dumps(
            [[asdict(s) for s in steps], goals, cap, sorted(world.items())], sort_keys=True
        ).encode()
    ).hexdigest()
    return dict(
        seed=seed, group=group, value=sum(g.weight for g in goals.values()), hash=fp, policies=result
    )


def quantile(xs, q):
    return sorted(xs)[ceil(len(xs) * q) - 1]


def summarize(rows):
    report = {}
    for policy in rows[0]["policies"]:
        data = [r["policies"][policy] for r in rows]
        total = {
            k: sum(d[k] for d in data)
            for k in (
                "score",
                "verified",
                "ontime",
                "cost",
                "calls",
                "retry",
                "flow",
                "reserved",
                "bound",
                "opportunities",
                "early_exits",
                "certificates",
                "evaluations",
            )
        }
        waits = [t for d in data for t in d["wait"]]
        checks = [t for d in data for t in d["check"]]
        diffs = [r["policies"][policy]["score"] - r["policies"]["m5"]["score"] for r in rows]
        rng = Random(613)
        bootstrap = [mean(rng.choices(diffs, k=len(diffs))) for _ in range(2000)]
        report[policy] = total | dict(
            wait_p95=quantile(waits, 0.95),
            worst=max(waits),
            check_p95=quantile(checks, 0.95),
            cpu_p95=quantile([d["cpu_us"] for d in data], 0.95),
            wins=sum(d > 0 for d in diffs),
            losses=sum(d < 0 for d in diffs),
            mean_delta=mean(diffs),
            paired_interval=[quantile(bootstrap, 0.025), quantile(bootstrap, 0.975)],
        )
    return report


def study(seed, trials, oracle=False):
    groups = ("serial", "review", "tail", "failures")
    rows = [run_case(seed + i, groups[i % len(groups)]) for i in range(trials)]
    offers = [budget_trial(seed + i, oracle) for i in range(trials)]
    return dict(
        seed=seed,
        trials=trials,
        value=sum(r["value"] for r in rows),
        overall=summarize(rows),
        groups={g: summarize([r for r in rows if r["group"] == g]) for g in groups},
        portfolio=offers,
        dispatch=rows,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--seed", type=int, default=341909)
    p.add_argument("--trials", type=int, default=320)
    p.add_argument("--oracle", action="store_true")
    args = p.parse_args()
    if not 4 <= args.trials <= 10000:
        p.error("4 to 10000 trials")
    print(json.dumps(study(args.seed, args.trials, args.oracle), sort_keys=True))
