"""Illustrative homogeneous branches only, independent of the M6 runtime.

Python 3.13 and OR-Tools 9.14.6206. No network, accounts, model requests or private inputs.
"""

import json
from itertools import product

import ortools
from ortools.sat.python import cp_model as cp


def completion(n, execution, review, overhead, tail, capacity, children):
    """Earliest possible finish of all verified branches, including a fixed tail."""
    m = min(n, 1 + children, capacity)
    batches = (n + m - 1) // m
    return (
        children * overhead
        + tail
        + max(execution + n * review, batches * execution + (n - (batches - 1) * m) * review)
    )


def dispatch(n, execution, review, overhead, tail, capacity, children):
    """Construct a schedule allowing review while the next wave executes."""
    setup = overhead * children
    free = [setup] * min(1 + children, capacity)
    checked = 0
    for _ in range(n):
        lane = free.index(min(free))
        free[lane] += execution
        checked = max(free[lane], checked) + review
    return checked + tail


def exact(n, execution, review, overhead, tail, capacity, children):
    """Independent CP-SAT. Assign any job to any available execution slot, allow deliberate idle."""
    model = cp.CpModel()
    ready = overhead * children
    upper = ready + n * (execution + review)
    work, checks, complete = [], [], []
    for j in range(n):
        start = model.new_int_var(ready, upper - execution, f"execute_{j}")
        handoff = model.new_int_var(ready, upper - review, f"check_{j}")
        work.append(model.new_fixed_size_interval_var(start, execution, f"work_{j}"))
        checks.append(model.new_fixed_size_interval_var(handoff, review, f"review_{j}"))
        model.add(handoff >= start + execution)
        complete.append(handoff + review)
    model.add_cumulative(work, [1] * n, min(capacity, 1 + children))
    model.add_no_overlap(checks)
    done = model.new_int_var(ready, upper, "done")
    model.add_max_equality(done, complete)
    model.minimize(done)
    solver = cp.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 84217
    solver.parameters.max_time_in_seconds = 8.0
    if solver.solve(model) != cp.OPTIMAL:
        raise RuntimeError("No exact certificate for this case")
    return solver.value(done) + tail


def example(name, capacity, review, target, funds, calls, permission):
    # Whole-project baseline cost 12, 6 calls. Each additional seat costs 2 and one call.
    values = [completion(6, 8, review, 1, 1, capacity, k) for k in range(3)]
    eligible = [k for k in range(3) if k <= permission and 12 + 2 * k <= funds and 6 + k <= calls]
    minimum = next((k for k in eligible if values[k] <= target), None)
    return {
        "case": name,
        "capacity": capacity,
        "review": review,
        "target": target,
        "funds": funds,
        "calls": calls,
        "permission": permission,
        "durations": values,
        "permitted_k": eligible,
        "minimum_meeting_target": minimum,
    }


def run():
    if not __debug__ or ortools.__version__ != "9.14.6206":
        raise RuntimeError("Enable assertions and load the pinned OR-Tools release")
    rows = []
    for args in product(range(1, 7), (2, 5, 8), (1, 2, 8), (0, 1), (1,), (1, 2, 3), range(3)):
        forecast = completion(*args)
        feasible = dispatch(*args)
        optimum = exact(*args)
        assert forecast == feasible == optimum, (args, forecast, feasible, optimum)
        rows.append([*args, forecast, feasible, optimum])
    assert len(rows) == 972
    cases = [
        example("room", 3, 2, 52, 16, 8, 2),
        example("one", 3, 2, 31, 16, 8, 2),
        example("two", 3, 2, 26, 16, 8, 2),
        example("shared", 1, 2, 26, 16, 8, 2),
        example("review", 3, 8, 57, 16, 8, 2),
        example("cost", 3, 2, 26, 14, 8, 2),
        example("calls", 3, 2, 26, 16, 7, 2),
        example("authority", 3, 2, 26, 16, 8, 1),
    ]
    assert [r["minimum_meeting_target"] for r in cases] == [0, 1, 2, None, 0, None, None, None]
    print(
        json.dumps(
            {
                "columns": ["n", "e", "v", "h", "r", "C", "k", "formula", "dispatch", "exact"],
                "grid": rows,
                "cases": cases,
            },
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    run()
