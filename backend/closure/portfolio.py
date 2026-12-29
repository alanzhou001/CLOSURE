"""Pure portfolio policy. Integer time and quota units. Never mints authority.

See docs/M6-Model.md. The one-bottleneck frontier is exact on its stated
domain. The event rollout ranks feasible first actions, not entire grants.
"""

from dataclasses import dataclass, replace
from collections import Counter
from statistics import median_low
from typing import NamedTuple


@dataclass(frozen=True)
class Mode:
    key: str
    service: int
    spend: tuple[int, ...]
    success_ppm: int = 1_000_000


@dataclass(frozen=True)
class Offer:
    key: str
    due: int
    tail: int
    value: int
    modes: tuple[Mode, ...]


class Label(NamedTuple):
    finish: int
    spend: tuple[int, ...]
    reward: int
    choices: tuple[tuple[str, str], ...]


def frontier(offers, budget, *, max_labels=6000):
    """Optional new commitments only. Previously committed spend is sunk.

    Each project's tail must be private and mode-independent. Never quietly
    truncate an exact certificate when a sparse frontier grows too large.
    """
    if (
        not budget
        or any(type(v) is not int or v < 0 for v in budget)
        or len({o.key for o in offers}) != len(offers)
        or max_labels < 1
    ):
        raise ValueError("invalid portfolio")
    zero = (0,) * len(budget)
    labels = [Label(0, zero, 0, ())]
    for p in sorted(offers, key=lambda x: (x.due - x.tail, x.key)):
        if (
            not p.modes
            or len({m.key for m in p.modes}) != len(p.modes)
            or any(type(v) is not int or v < 0 for v in (p.value, p.due, p.tail))
        ):
            raise ValueError("invalid offer")
        cells = {(label.finish, label.spend): label for label in labels}
        for mode in p.modes:
            if (
                type(mode.service) is not int
                or mode.service <= 0
                or type(mode.success_ppm) is not int
                or not 0 <= mode.success_ppm <= 1_000_000
                or len(mode.spend) != len(budget)
                or any(type(v) is not int or v < 0 for v in mode.spend)
            ):
                raise ValueError("invalid mode")
            for label in labels:
                end = label.finish + mode.service
                if end > p.due - p.tail:
                    continue
                spend = tuple(a + b for a, b in zip(label.spend, mode.spend, strict=True))
                if any(q > c for q, c in zip(spend, budget, strict=True)):
                    continue
                value = label.reward + p.value * mode.success_ppm
                pair = (end, spend)
                if pair not in cells or cells[pair].reward < value:
                    cells[pair] = Label(end, spend, value, (*label.choices, (p.key, mode.key)))
        # Increasing service, then increasing spend. A later cell cannot
        # dominate an earlier one. Equal reward and spend prefer early release.
        labels = []
        for cell in sorted(cells.values()):
            if not any(
                label.reward >= cell.reward
                and all(x <= y for x, y in zip(label.spend, cell.spend, strict=True))
                for label in labels
            ):
                labels.append(cell)
                if len(labels) > max_labels:
                    raise OverflowError("exact frontier limit")
    return min(labels, key=lambda label: (-label.reward, label.spend, label.finish, label.choices))


class Sample(NamedTuple):
    duration: int
    passed: bool = True


@dataclass(frozen=True)
class Step:
    key: str
    project: str
    parents: tuple[str, ...]
    needs: tuple[str, ...]
    duration: int
    check: int
    priority: int = 1
    wait: int = 0
    estimated: int = 0
    redo: bool = False
    observations: tuple[Sample, ...] = ()
    # >0 for a non-preemptible segment already in flight. The elapsed time
    # has already been removed. Verification still competes for its seat.
    running: int = 0
    verifying: bool = False


class Objective(NamedTuple):
    due: int
    weight: int


class Interval(NamedTuple):
    task: str
    attempt: int
    ready: int
    start: int
    end: int
    check: bool


class Result(NamedTuple):
    reward: int
    completed: int
    flow: int
    ends: dict
    timeline: list


def tails(steps):
    """Critical service path to the last mandatory verification."""
    jobs = {s.key: s for s in steps}
    if len(jobs) != len(steps):
        raise ValueError("duplicate task")
    children = {i: [] for i in jobs}
    for s in steps:
        if (
            s.duration < 1
            or s.check < 1
            or s.running < 0
            or not s.needs
            or len(set(s.needs)) != len(s.needs)
            or "review" in s.needs
        ):
            raise ValueError("invalid resource, processing time or check")
        for i in s.parents:
            if i not in jobs or jobs[i].project != s.project:
                raise ValueError("unbound handoff")
            children[i].append(s.key)
    result = {}
    while len(result) < len(jobs):
        prev = len(result)
        for i in reversed(jobs):
            if i not in result and all(j in result for j in children[i]):
                s = jobs[i]
                result[i] = (
                    (0 if s.verifying else s.running or s.duration)
                    + s.check
                    + max((result[j] for j in children[i]), default=0)
                )
        if prev == len(result):
            raise ValueError("cycle")
    return result


def ranks(steps, goals, rule, critical=None):
    if rule not in {"fifo", "edd", "m5", "path", "density"}:
        raise ValueError("unknown policy")
    if critical is None:
        critical = tails(steps)

    def key(s):
        w = goals[s.project].weight
        d = goals[s.project].due
        ranking = {
            "fifo": (-s.wait,),
            "edd": (d,),
            "m5": (d - s.duration, -s.priority, -s.wait, s.estimated),
            "path": (d - critical[s.key], -w, -s.priority),
            "density": (critical[s.key] * 1000000 // w, d),
        }[rule]
        return (*ranking, s.key)

    return tuple(s.key for s in sorted(steps, key=key))


def simulate(steps, goals, capacity, order, world, *, first=None, policy=None):
    """Non-clairvoyant dispatch. Randomness revealed only after choosing.

    `world` is keyed by (task, attempt); changing the order cannot change
    what would have happened to a given attempt. A review uses no worker.
    Failed tasks leave dependent work unfinished. Nothing can run twice
    except one explicitly protected retry after a failed check.
    """
    jobs = {s.key: s for s in steps}
    if (
        len(jobs) != len(steps)
        or set(jobs) != set(order)
        or len(order) != len(jobs)
        or {s.project for s in steps} != set(goals)
        or not goals
        or any(g.weight < 1 for g in goals.values())
        or any(v < 1 for v in capacity.values())
        or any(j not in jobs for s in steps for j in s.parents)
    ):
        raise ValueError("invalid schedule")
    load = Counter()
    pending = set(jobs)
    checks = {}
    passed = {}
    active = {}
    history = []
    starts = {s.key: -s.wait for s in steps}
    retry = set()
    now = 0

    def fits(i):
        return all(load[k] < capacity.get(k, 1) for k in jobs[i].needs)

    def enter(i, sample, resources, ready, check=False):
        if sample.duration <= 0:
            raise ValueError("nonpositive duration")
        load.update(resources)
        end = now + sample.duration
        active[i] = (end, sample.passed, resources, check)
        history.append(Interval(i, int(i in retry), ready, now, end, check))

    for s in steps:
        if s.verifying:
            pending.remove(s.key)
            checks[s.key] = (0, world.get((s.key, 0), Sample(1)).passed)
        elif s.running:
            if not fits(s.key):
                raise ValueError("overbooked initial calendar")
            pending.remove(s.key)
            enter(s.key, Sample(s.running, world.get((s.key, 0), Sample(1)).passed), s.needs, 0)
    while True:
        for i in order:
            if i in checks and load["review"] < capacity.get("review", 1):
                ready, ok = checks.pop(i)
                enter(i, Sample(jobs[i].check, ok), ("review",), ready, True)
        ready = [i for i in order if i in pending and all(x in passed for x in jobs[i].parents)]
        while True:
            choices = [i for i in ready if fits(i)]
            if first is not None and first not in choices:
                raise ValueError("first action infeasible")
            if not choices:
                break
            if first is not None:
                i, first = first, None
            elif policy:
                # Only the observed state is provided. No realized future
                # outcomes, hidden durations or charges can enter this callback.
                began = {h.task: h.start for h in history}
                i = policy(
                    now,
                    tuple(choices),
                    pending.copy(),
                    {k: (o[3], now - began[k]) for k, o in active.items()},
                    set(checks),
                    passed.copy(),
                    retry.copy(),
                    starts.copy(),
                )
                if i not in choices:
                    raise ValueError("invalid dispatch")
            else:
                i = choices[0]
            s = jobs[i]
            pending.remove(i)
            ready.remove(i)
            release = max([starts[i], *(passed[j] for j in s.parents)])
            enter(i, world.get((i, int(i in retry)), Sample(s.duration)), s.needs, release)
        if not active:
            break
        now = min(a[0] for a in active.values())
        for i, (end, ok, resources, checking) in list(active.items()):
            if end != now:
                continue
            load.subtract(resources)
            del active[i]
            if not checking:
                checks[i] = (now, ok)
            elif ok:
                passed[i] = now
            elif jobs[i].redo and i not in retry:
                pending.add(i)
                starts[i] = now
                retry.add(i)
    horizon = max(1, max(g.due for g in goals.values()))
    ends = {}
    for p in goals:
        needed = [i for i, s in jobs.items() if s.project == p]
        if all(i in passed for i in needed):
            ends[p] = max(passed[i] for i in needed)
    return Result(
        sum(goals[p].weight for p, e in ends.items() if e <= goals[p].due),
        len(ends),
        sum(g.weight * min(ends.get(p, horizon), horizon) for p, g in goals.items()),
        ends,
        history,
    )


def scenarios(steps, count):
    """Deterministic empirical quantile stress grid. Same connection, same
    percentile within a world. Duration and check outcome stay paired.
    No iid/p-value claims. Retry probes a shifted quantile, not a free pass.
    """
    if count < 1:
        raise ValueError("empty scenario set")
    worlds = [{} for _ in range(count)]
    for s in steps:
        samples = sorted(s.observations or (Sample(s.duration),))
        # Separate channels while sharing shocks among concurrent jobs on one channel.
        channel = next((k for k in s.needs if k.startswith("connection/")), s.key)
        phase = sum((n + 1) * ord(c) for n, c in enumerate(channel)) % count
        for j, world in enumerate(worlds):
            for k in range(1 + int(s.redo)):
                rank = (j + phase + k * (count // 2)) % count
                world[s.key, k] = samples[(2 * rank + 1) * len(samples) // (2 * count)]
    return worlds


def deadline_bound(steps, goals, capacity, critical, *, stop=None):
    """Relaxed upper bound for a fixed, successful point forecast only.

    If a project finishes on time, each interval has to finish before the
    longest remaining path to its final check. For each seat and cutoff, the
    mandatory work up to that point cannot exceed its cumulative capacity.
    Ignore lost projects, release times and fragmentation. This relaxation
    cannot discard an on-time set achievable in the *forecast*. It cannot
    certify future stochastic service, admission or the owner's acceptance.
    """
    full = sum(g.weight for g in goals.values())
    if len(goals) > 8 or len(steps) > 48 or any(s.observations for s in steps):
        return full
    projects = sorted(goals)
    bits = {p: 1 << j for j, p in enumerate(projects)}
    eligible = (1 << len(projects)) - 1
    work = {}
    for s in steps:
        due = goals[s.project].due
        bit = bits[s.project]
        latest_start = due - critical[s.key]
        if latest_start < 0:
            eligible &= ~bit
            continue
        duration = 0 if s.verifying else s.running or s.duration
        end = latest_start + duration
        if duration:
            for key in s.needs:
                work.setdefault(key, []).append((end, bit, duration))
        work.setdefault("review", []).append((end + s.check, bit, s.check))

    # Keep only potentially binding prefix inequalities. Identical seat
    # calendars (a worker and their single dedicated link) give one cut.
    constraints = {}
    for key, intervals in work.items():
        prefix = Counter()
        total = 0
        for finish, bit, duration in sorted(intervals):
            if not bit & eligible:
                continue
            prefix[bit] += duration
            total += duration
            limit = finish * capacity.get(key, 1)
            if total > limit:
                vector = tuple(sorted(prefix.items()))
                constraints[vector] = min(limit, constraints.get(vector, limit))

    def score(mask):
        return sum(goals[p].weight for p in projects if mask & bits[p])

    if not constraints:
        return score(eligible)
    # At most 256 subsets. If the controller needs its lock back, give up
    # the certificate, never use an incomplete bound.
    options = [(score(mask), mask) for mask in range(eligible + 1) if mask & eligible == mask]
    for value, mask in sorted(options, reverse=True):
        if stop is not None and stop():
            return full
        if all(sum(w for b, w in vector if b & mask) <= limit for vector, limit in constraints.items()):
            return value
    raise ValueError("invalid resource relaxation")


class Plan(NamedTuple):
    first: str
    estimates: dict
    policy: str
    count: int


def select(
    steps,
    goals,
    capacity,
    choices,
    *,
    count=7,
    limit=8,
    rule="mixed",
    stop=None,
    sufficient=False,
    certify=False,
):
    """Compare complete trajectories for a small set of executable actions.

    The baseline's first action is always present. Only the first move is
    authoritative. Tasks waiting five minutes are serviced before scoring.
    """
    if not choices or limit < 1:
        raise ValueError("no actions")
    jobs = {s.key: s for s in steps}
    if not set(choices) <= set(jobs):
        raise ValueError("missing candidate")
    oldest = max(choices, key=lambda k: jobs[k].wait)
    if jobs[oldest].wait >= 300000:
        return Plan(oldest, {}, "aging", 0)
    if len(choices) == 1:
        return Plan(choices[0], {}, "only", 0)
    critical = tails(steps)
    # A continuation ranks the entire remaining graph, so that choosing a
    # first move never relies on a different oracle for every hidden future.
    templates = ("density", "path", "m5") if rule == "mixed" else (rule,)
    orders = list(dict.fromkeys(ranks(steps, goals, r, critical) for r in templates))
    offered = set(choices)
    seats = [[k for k in seq if k in offered] for seq in orders]
    options = list(dict.fromkeys([choices[0], *(k for col in zip(*seats, strict=True) for k in col)]))[
        :limit
    ]
    score = {}
    worlds = scenarios(steps, count)
    full = sum(g.weight for g in goals.values()) * count
    ceiling = None
    for k in options:
        scores = []
        for order in orders:
            rewards = []
            for world in worlds:
                if stop is not None and stop():
                    # Never compare partial candidates with a full sample.
                    winner = max(score, key=score.get) if score else choices[0]
                    return Plan(winner, score, "time_limit", count)
                rewards.append(simulate(steps, goals, capacity, order, world, first=k))
            scores.append(
                (
                    sum(x.reward for x in rewards),
                    sum(x.completed for x in rewards),
                    -sum(x.flow for x in rewards),
                    -jobs[k].estimated,
                )
            )
            # A full on-time result hits a valid upper bound for the primary
            # objective on this sample. Do not spend time improving tie breaks.
            if sufficient and scores[-1][0] == full:
                score[k] = scores[-1]
                return Plan(k, score, "all_on_time", count)
            if sufficient and certify and count == 1:
                if ceiling is None:
                    ceiling = deadline_bound(steps, goals, capacity, critical, stop=stop)
                if scores[-1][0] == ceiling:
                    score[k] = scores[-1]
                    return Plan(k, score, "forecast_bound", count)
        score[k] = max(scores)
    return Plan(max(options, key=score.__getitem__), score, "rollout", count)


def residual(observations, elapsed, prior):
    """Remaining service conditional on surviving to the elapsed time.

    For right-censored service beyond support, keep a positive conservative
    prior instead of promising that capacity is available immediately.
    """
    return median_low(
        [s.duration - elapsed for s in observations if s.duration > elapsed] or [max(1, prior)]
    )


def adaptive(
    steps, goals, capacity, *, count=7, limit=8, rule="mixed", audit=None, sufficient=False, certify=False
):
    """Reconstruct the planning instance from observable events only."""
    index = {s.key: s for s in steps}

    def next_step(now, choices, pending, active, checks, passed, retry, starts):
        remaining = pending | set(active) | checks
        # Successful jobs have handed off. An unrecoverable failure
        # removes the affected delivery from the ranking calculation.
        excluded = {s.project for s in steps if s.key not in remaining and s.key not in passed}
        work = []
        for s in steps:
            if s.key not in remaining:
                continue
            reviewing, elapsed = active.get(s.key, (False, 0))
            review = reviewing or s.key in checks
            active_ms = (
                residual(s.observations, elapsed, s.duration) if s.key in active and not review else 0
            )
            parents = tuple(i for i in s.parents if i not in passed and i in remaining)
            ready = max([starts[s.key], *(passed[i] for i in s.parents if i in passed)])
            work.append(
                replace(
                    s,
                    parents=parents,
                    running=active_ms,
                    verifying=review,
                    wait=max(0, now - ready) if not parents else 0,
                    check=max(1, s.check - elapsed) if reviewing else s.check,
                    redo=s.redo and s.key not in retry,
                )
            )
        goals_now = {
            s.project: Objective(goals[s.project].due - now, goals[s.project].weight) for s in work
        }
        candidates = [i for i in choices if index[i].project not in excluded]
        if not candidates:
            return choices[0]
        # Keep the load of unsuccessful projects, but no possible on-time reward.
        for p in excluded.intersection(goals_now):
            goals_now[p] = Objective(-1, 1)
        plan = select(
            work,
            goals_now,
            capacity,
            candidates,
            count=count,
            limit=limit,
            rule=rule,
            sufficient=sufficient,
            certify=certify,
        )
        if audit is not None:
            audit.append(plan)
        return plan.first

    return next_step
