"""Deterministic, side-effect-free multi-mode scheduling.

A mode is eligible *before* entry. A schedule cannot create a permission. All
times are integer milliseconds and all cost ceilings are integer micro-USD.
The serial scheme enumerates ready orders/modes with earliest feasible insertion.
"""

from dataclasses import dataclass
from statistics import median_low


class NoSchedule(ValueError):
    """Distinguish a proven conflict from a search that exhausted its allowance."""


@dataclass(frozen=True)
class Mode:
    worker: str
    route: str
    ms: int
    micro: int
    calls: int = 2
    shared: tuple[str, ...] = ()
    mismatch: int = 0
    expected: int | None = None

    @property
    def estimated_cost(self):
        return self.micro if self.expected is None else self.expected

    def resources(self):
        return ("agent/" + self.worker, *self.shared)


@dataclass(frozen=True)
class Job:
    key: str
    parents: tuple[str, ...]
    modes: tuple[Mode, ...]


@dataclass(frozen=True)
class Slot:
    key: str
    mode: Mode
    start: int
    end: int
    ready: int


@dataclass(frozen=True)
class Plan:
    slots: tuple[Slot, ...]
    cost: int
    makespan: int
    optimal: bool
    explored: int
    strategy: str

    @property
    def estimated_cost(self):
        return sum(s.mode.estimated_cost for s in self.slots)

    def assignments(self):
        return {s.key: s for s in self.slots}


def _calendar(mode, plan, capacity):
    """Earliest insertion into the intersection of free half-open intervals."""
    for resource in mode.resources():
        intervals = [(s.start, s.end) for s in plan if resource in s.mode.resources()]
        if len(intervals) < capacity.get(resource, 1):
            continue
        starts = [(a, 1) for a, _ in intervals]
        ends = [(b, -1) for _, b in intervals]
        level = 0
        begin = None
        for when, delta in sorted(starts + ends):
            level += delta
            if level == capacity.get(resource, 1) and delta == 1:
                begin = when
            elif begin is not None and delta == -1:
                yield begin, when
                begin = None


def _place(job, mode, placed, capacity, transfer):
    ready = max(
        (placed[p].end + (transfer if placed[p].mode.worker != mode.worker else 0) for p in job.parents),
        default=0,
    )
    start = ready
    for a, b in sorted(_calendar(mode, placed.values(), capacity)):
        if start + mode.ms <= a:
            break
        start = max(b, start)
    return Slot(job.key, mode, start, start + mode.ms, ready)


def _ranks(jobs, transfer):
    # HEFT upward ranks with a conservative inter-worker handoff estimate.
    ranks = {}
    while len(ranks) < len(jobs):
        before = len(ranks)
        for job in reversed(jobs):
            successors = [j.key for j in jobs if job.key in j.parents]
            if all(s in ranks for s in successors):
                ranks[job.key] = sum(m.ms for m in job.modes) // len(job.modes) + max(
                    (ranks[s] + transfer for s in successors), default=0
                )
        if len(ranks) == before:
            raise NoSchedule("cycle")
    return ranks


def _critical_tails(jobs, ranks, transfer, capacity):
    """Admissible finish-time bounds independent of the heuristic ranks.

    For each possible worker at a node, relax the calendars, budgets and
    conflicts and minimize each child's remaining chain with a same-worker
    or transferred handoff. Every successor is mandatory, hence the maximum.
    Resource workload supplies a second bound even for independent jobs.
    """
    children = {j.key: [] for j in jobs}
    for job in jobs:
        for parent in job.parents:
            children[parent].append(job.key)
    tails, earliest, minimum, load = {}, {}, {}, {}
    for job in sorted(jobs, key=lambda j: ranks[j.key]):
        key = job.key
        earliest[key] = {}
        fixed = set(job.modes[0].resources())
        for mode in job.modes:
            fixed.intersection_update(mode.resources())
            worker = mode.worker
            if (key, worker) not in tails:
                tails[key, worker] = max(
                    (
                        min(earliest[k].get(worker, minimum[k] + transfer), minimum[k] + transfer)
                        for k in children[key]
                    ),
                    default=0,
                )
            span = mode.ms + tails[key, worker]
            earliest[key][worker] = min(earliest[key].get(worker, span), span)
        minimum[key] = min(earliest[key].values())
        for resource in fixed:
            load[resource] = load.get(resource, 0) + min(m.ms for m in job.modes)
    bound = max(minimum.values())
    for key, amount in load.items():
        slots = capacity.get(key, 1)
        bound = max(bound, (amount + slots - 1) // slots)
    return tails, bound


def solve(
    jobs: list[Job],
    *,
    limits: dict[str, tuple[int, int]],
    ceiling: int,
    capacity: dict[str, int] | None = None,
    deadline: int | None = None,
    call_limit: int | None = None,
    max_workers: int | None = None,
    different: tuple[tuple[str, str], ...] = (),
    objective: str = "balanced",
    transfer: int = 100,
    max_nodes: int = 4000,
    strategy: str = "search",
) -> Plan:
    """Minimize mismatch and then duration, cost or their normalized sum.

    Each route limit is (calls, micro-USD). Absence means denied. A best
    incumbent after a node cutoff is feasible but has no optimality claim.
    """
    capacity = capacity or {}
    keys = {j.key for j in jobs}
    if (
        not jobs
        or len(jobs) > 32
        or len(jobs) != len(keys)
        or any(not j.key or set(j.parents) - keys or len(set(j.parents)) != len(j.parents) for j in jobs)
    ):
        raise NoSchedule("graph")
    if objective not in ("speed", "economy", "balanced") or strategy not in ("search", "fifo", "heft"):
        raise NoSchedule("strategy")
    if any(not j.modes for j in jobs):
        raise NoSchedule("no_eligible_mode")
    numbers = [ceiling, transfer, *(v for pair in limits.values() for v in pair)]
    if deadline is not None:
        numbers.append(deadline)
    if call_limit is not None:
        numbers.append(call_limit)
    positive = [max_nodes, *capacity.values()]
    if max_workers is not None:
        positive.append(max_workers)
    for j in jobs:
        for m in j.modes:
            if not m.worker or not m.route or len(set(m.resources())) != len(m.resources()):
                raise NoSchedule("resource")
            positive.extend([m.ms, m.calls])
            numbers.extend([m.micro, m.mismatch, m.estimated_cost])
            if type(m.estimated_cost) is int and type(m.micro) is int and m.estimated_cost > m.micro:
                raise NoSchedule("estimate exceeds reservation")
    if any(type(n) is not int or n < 0 for n in numbers) or any(
        type(n) is not int or n <= 0 for n in positive
    ):
        raise NoSchedule("bounds")
    if any(a == b or {a, b} - keys for a, b in different):
        raise NoSchedule("separation")
    conflicts = {k: {b if k == a else a for a, b in different if k in (a, b)} for k in keys}
    ranks = _ranks(jobs, transfer)
    # With a single serial worker, no release dates and one deadline, every
    # topological order has the same duration for a fixed set of modes.
    # Search assignments and routes once instead of exhausting the state
    # budget on permutations. Keep all candidates for shared score scales.
    solo = None
    if max_workers == 1:
        solo = set.intersection(*({m.worker for m in j.modes} for j in jobs))
        if different or not solo:
            raise NoSchedule("infeasible")
    serial = solo is not None and all(capacity.get("agent/" + worker, 1) == 1 for worker in solo)
    tails, span_bound = _critical_tails(jobs, ranks, transfer, capacity)
    average_span = sum(median_low([m.ms for m in j.modes]) for j in jobs)
    average_cost = max(1, sum(median_low([m.estimated_cost for m in j.modes]) for j in jobs))
    cheap = {j.key: min(m.micro for m in j.modes) for j in jobs}
    expected = {j.key: min(m.estimated_cost for m in j.modes) for j in jobs}
    fit = {j.key: min(m.mismatch for m in j.modes) for j in jobs}

    # Shared helpers are pure in the partial state. A candidate is never
    # published to the caller until all nodes have passed admission.
    def score(mismatch, time, cost):
        if objective == "speed":
            return mismatch, time, cost
        if objective == "economy":
            return mismatch, cost, time
        return mismatch, time * average_cost + cost * average_span, time, cost

    best = None
    incumbent = None
    visited = 0
    cutoff = False
    seen = set()
    position = {j.key: i for i, j in enumerate(jobs)}

    def explore(remaining, placed, balance, cost, estimate, time, mismatch, policy):
        nonlocal best, incumbent, visited, cutoff
        if policy == "search":
            if visited >= max_nodes:
                cutoff = True
                return
            visited += 1
        if (
            call_limit is not None
            and sum(s.mode.calls for s in placed.values())
            + sum(min(m.calls for m in j.modes) for j in remaining)
            > call_limit
        ):
            return
        lower_cost = cost + sum(cheap[j.key] for j in remaining)
        lower_estimate = estimate + sum(expected[j.key] for j in remaining)
        horizon = max(
            span_bound,
            max((s.end + tails[s.key, s.mode.worker] for s in placed.values()), default=time),
        )
        if deadline is not None and horizon > deadline:
            return
        lower = score(mismatch + sum(fit[j.key] for j in remaining), horizon, lower_estimate)
        if lower_cost > ceiling or (best is not None and lower >= best):
            return
        if not remaining:
            best = lower
            incumbent = tuple(placed.values())
            return
        if policy == "search":
            state = frozenset(placed.values())
            if state in seen:
                return
            seen.add(state)
        ready = [j for j in remaining if all(p in placed for p in j.parents)]
        if policy != "fifo":
            ready.sort(key=lambda j: (-ranks[j.key], position[j.key]))
        roster = {s.mode.worker for s in placed.values()}
        frontier = []
        for j in ready if policy == "search" and not serial else ready[:1]:
            choices = []
            for m in j.modes:
                if solo is not None and m.worker not in solo:
                    continue
                if max_workers is not None and len(roster) >= max_workers and m.worker not in roster:
                    continue
                if any(placed[k].mode.worker == m.worker for k in conflicts[j.key] if k in placed):
                    continue
                calls, amount = balance.get(m.route, (0, 0))
                if m.calls > calls or m.micro > amount or cost + m.micro > ceiling:
                    continue
                slot = _place(j, m, placed, capacity, transfer)
                if deadline is not None and slot.end > deadline:
                    continue
                metric = score(m.mismatch, slot.end + tails[j.key, m.worker], m.estimated_cost)
                if policy in ("heft", "fifo"):
                    metric = (m.mismatch, slot.end, m.estimated_cost)
                choices.append((metric, m.worker, m.route, slot))
            if not choices:
                return
            frontier.append((j, choices))
            # An additional placement cannot free an already occupied slot,
            # replenish a route or make a conflicting worker eligible.
            horizon = max(horizon, min(s.end + tails[j.key, s.mode.worker] for _, _, _, s in choices))
        if deadline is not None and horizon > deadline:
            return
        optimistic = score(mismatch + sum(fit[j.key] for j in remaining), horizon, lower_estimate)
        if best is not None and optimistic >= best:
            return
        for j, choices in frontier:
            for _, _, _, slot in sorted(choices, key=lambda item: item[:3]):
                m = slot.mode
                calls, amount = balance[m.route]
                explore(
                    [k for k in remaining if k.key != j.key],
                    {**placed, j.key: slot},
                    {**balance, m.route: (calls - m.calls, amount - m.micro)},
                    cost + m.micro,
                    estimate + m.estimated_cost,
                    max(time, slot.end),
                    mismatch + m.mismatch,
                    policy,
                )
                if cutoff or policy != "search":
                    return

    for policy in ("fifo", "heft", "search") if strategy == "search" else (strategy,):
        explore(jobs, {}, limits, 0, 0, 0, 0, policy)
    if incumbent is None:
        raise NoSchedule("search_limit" if cutoff or strategy != "search" else "infeasible")
    slots = tuple(sorted(incumbent, key=lambda s: (s.start, position[s.key])))
    return Plan(
        slots,
        sum(s.mode.micro for s in slots),
        max(s.end for s in slots),
        strategy == "search" and not cutoff,
        visited,
        strategy,
    )


def forecast(samples, default):
    """Use bounded observed service times only. No model self-reported estimates."""
    valid = [n for n in samples if type(n) is int and 0 < n <= 600_000]
    return (median_low(valid[-25:]), "observed") if len(valid) >= 3 else (default, "prior")


def dispatch_order(*, due_ms, priority, wait_ms, predicted_ms, cost, fallback):
    """Order already authorized ready jobs. Long wait promotion prevents starvation."""
    if predicted_ms is None:
        return (1, 0, 0, 0, 0, *fallback)
    return (
        0 if wait_ms >= 300_000 else 1,
        -wait_ms if wait_ms >= 300_000 else (due_ms - predicted_ms if due_ms is not None else 2**62),
        -priority,
        -wait_ms,
        cost,
        *fallback,
    )


def trace(rows):
    """SwarmLab v1-compatible rows, no identifiers, names, prompts or outputs.

    rows: (key, parents, ready_us, start_us, end_us, failed, input_tokens, output_tokens)
    in topological order, measured against a common, non-negative time origin.
    """
    indices = {}
    payload = []
    paths = []
    waits = []
    events = []
    edges = 0
    for key, parents, ready, start, end, failed, inbound, outbound in rows:
        edges += len(parents)
        if len(indices) >= 32768 or edges > 262144:
            raise ValueError("size")
        if key in indices or any(p not in indices for p in parents) or len(set(parents)) != len(parents):
            raise ValueError("topology")
        if (
            any(type(n) is not int for n in (ready, start, end))
            or not 0 <= ready <= start <= end <= 30 * 86400 * 1_000_000
            or any(payload[indices[p]][3] > ready for p in parents)
            or type(failed) is not bool
        ):
            raise ValueError("clock")
        if (inbound, outbound) != (None, None) and any(
            type(n) is not int or not 0 <= n <= 10**9 for n in (inbound, outbound)
        ):
            raise ValueError("tokens")
        links = [indices[p] for p in parents]
        indices[key] = len(indices)
        # SwarmLab checks the JSON type. A boolean is not the numeric flag 0 or 1.
        payload.append([links, ready, start, end, int(failed), inbound, outbound])
        waits.append(start - ready)
        paths.append(end - start + max((paths[i] for i in links), default=0))
        if end > start:
            events += [(start, 1), (end, -1)]
    level = peak = 0
    for _, delta in sorted(events):
        level += delta
        peak = max(peak, level)
    if not payload:
        raise ValueError("empty capture")
    # Dispatch may prioritize a later arrival. Sort by readiness, not lease order.
    # Equal times retain the validated topological order, including zero-duration parents.
    order = sorted(range(len(payload)), key=lambda i: payload[i][1])
    index = {original: new for new, original in enumerate(order)}
    for row in payload:
        row[0] = [index[parent] for parent in row[0]]
    return [1, [payload[i] for i in order]], {
        "peak": peak,
        "service_path_us": max(paths, default=0),
        "p95_wait_us": sorted(waits)[(len(waits) * 95 - 1) // 100],
    }
