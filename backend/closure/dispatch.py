"""Rolling dispatch inside the Kernel lock, with the original pass as incumbent.

The solver may only move a validated ready task forward. It cannot acquire a
lease, touch a snapshot, free a hold or expand the approved resource set.
"""

from collections import Counter
from copy import copy
from statistics import median_low
from time import monotonic_ns

from . import decision, goals, orchestration, portfolio
from .core import parse


def resources(task):
    a = task["meta"]["assignment"]
    plan = a["plan"]
    return (
        "global",
        "project/" + task["data"]["project_id"],
        "context",
        "identity/" + a["identity_id"],
        "connection/" + plan["connection_id"],
        "tool/" + plan["tool"],
    )


def limits(settings, projects, tasks):
    capacity = orchestration.capacities(settings)
    slots = capacity.pop("project")
    capacity.update({"project/" + pid: slots for pid in projects})
    capacity.update(global_slots=settings.global_slots, review=settings.verification_slots)
    capacity["global"] = capacity.pop("global_slots")
    for task in tasks:
        for key in resources(task):
            if key.startswith("tool/"):
                capacity.setdefault(key, settings.global_slots)
            else:
                capacity.setdefault(key, 1)
    return capacity


def priority(tx, pid, task_id):
    row = tx.find("mandates", pid)
    return bool(row and task_id in row["meta"].get("preferred", []))


def review_order(tx, jobs):
    if not tx.settings.m4:
        return jobs

    def key(job):
        p = job["data"]
        return not priority(tx, p["project_id"], p["request"]["task_id"])

    return sorted(jobs, key=key)


def _checks(tx):
    samples = []
    for r in tx.all("reviews"):
        t = r["meta"].get("decided_at")
        if t and r["data"]["reviewer_kind"] == "deterministic":
            ms = int(1000 * (parse(t) - parse(r["created_at"])).total_seconds())
            if 0 < ms <= 60000:
                samples.append(ms)
    # Verification is always a separate resource even before its first
    # measurable sample. Never infer unlimited throughput from zero latency.
    return median_low(samples[-25:]) if len(samples) >= 3 else 100


def _instance(tx, ranked, active):
    waiting = {r[1]["id"]: r[2]["eligible_wait_seconds"] for r in ranked}
    running = {r["data"]["task_id"]: r for r in active}
    tasks = {}
    for t in tx.all("tasks"):
        d, m = t["data"], t["meta"]
        if d["state"] in goals.TERMINAL or not m.get("assignment"):
            continue
        pid = tx.project(t)
        mandate = tx.find("mandates", pid)
        if t["id"] not in running and (not tx.scope_active(pid) or (mandate and mandate["data"]["hold"])):
            continue
        if d["stale"] or m.get("release_child") or m.get("wait_for_delegation"):
            return "handoff"
        if d["state"] == "blocked" or m["assignment"]["plan"]["forecast"] != "observed":
            return "incomplete"
        tasks[t["id"]] = t
    if not running.keys() <= tasks.keys() or len(tasks) > 48:
        return "unsupported"
    check = _checks(tx)
    objectives, steps = {}, []
    for i, t in tasks.items():
        d = t["data"]
        pid = d["project_id"]
        a = t["meta"]["assignment"]["plan"]
        end = decision._deadline(tx, t)
        if not end:
            return "deadline"
        due = int((end - tx.now).total_seconds() * 1000)
        mandate = tx.find("mandates", pid)
        weight = mandate["data"]["weight"] if mandate else 1
        if pid in objectives:
            due = min(due, objectives[pid].due)
        objectives[pid] = portfolio.Objective(due, weight)
        duration = max(1, a["end_ms"] - a["start_ms"])
        remaining = 0
        if i in running:
            start = running[i]["meta"].get("started_at")
            elapsed = int((tx.now - parse(start)).total_seconds() * 1000) if start else 0
            remaining = max(1, duration - elapsed) if elapsed < duration else duration
        predecessors = goals.predecessors(tx, t)
        if any(p["id"] not in tasks and not goals.current_proof(tx, p) for p in predecessors):
            return "dependency"
        steps.append(
            portfolio.Step(
                key=i,
                project=pid,
                parents=tuple(p["id"] for p in predecessors if p["id"] in tasks),
                needs=resources(t),
                duration=duration,
                check=check,
                priority=d["priority"],
                wait=waiting.get(i, 0) * 1000,
                estimated=a["estimated_micro"],
                running=remaining,
                verifying=d["state"] == "verifying",
            )
        )
    cap = limits(tx.settings, objectives, tasks.values())
    if not cap or min(cap.values()) < 1:
        return "capacity"
    return steps, objectives, cap


def _eligible(tx, task, metrics, deadline, load):
    if deadline and deadline <= tx.now:
        return False
    agent = tx.get("agents", task["data"]["assigned_agent_id"])
    step = task["meta"]
    point = tx.get("_points", step["recovery_point_id"]) if step.get("recovery_point_id") else None
    # Read-only, discard all commit-time guards. Admission redoes every check
    # against the up-to-date load and binds exactly one real snapshot.
    probe = copy(tx)
    probe._guards = []
    _, details = decision._evaluation(
        probe, task, agent, step["assignment"]["model"], point, metrics, load, inspect_only=True
    )
    return bool(details)


def prioritize(tx, ranked, active, counts, observed):
    """Prioritize an approved order or score a bounded set of feasible actions.

    Missing observations, timeouts and unsupported calendars leave the known
    rule available. A bad score can never cause the Kernel to start a task.
    """
    start = monotonic_ns()

    def elapsed():
        return max(0, (monotonic_ns() - start) // 1000)

    budget = min(50000, max(0, tx.settings.portfolio_ms * 1000))

    def expired():
        return elapsed() >= budget

    status = dict(
        reason="rules",
        choices=0,
        evaluations=0,
        duration_us=0,
        first_us=0,
        strategy="rules",
        predicted=0,
        baseline=0,
    )

    def finish(reason, key=None):
        status.update(reason=reason, duration_us=elapsed())
        if key is None:
            return ranked, status
        return sorted(ranked, key=lambda v: v[1]["id"] != key), status

    # Explicitly approved order refers to a fixed set of task ids. It cannot
    # elevate a later batch in the same project.
    old = ranked[0][2]["eligible_wait_seconds"] >= 300
    if old and not tx.settings.legacy_dispatch:
        return finish("aging")
    for _, task, _, _ in ranked:
        if priority(tx, tx.project(task), task["id"]):
            status["strategy"] = "owner"
            return finish("approved", task["id"])
    if tx.settings.legacy_dispatch or not observed:
        return finish("legacy" if tx.settings.legacy_dispatch else "missing")
    if len({tx.project(r[1]) for r in ranked}) < 2:
        return finish("single")
    if len(active) >= tx.settings.global_slots or not budget:
        return finish("time_limit" if not budget else "capacity")
    load = Counter(r["data"]["agent_id"] for r in active)
    choices = []
    limit = min(12, max(1, tx.settings.portfolio_lookahead))
    for _, task, metrics, due in ranked:
        if len(choices) >= limit or expired():
            break
        if counts[tx.project(task)] >= tx.settings.project_slots:
            continue
        if _eligible(tx, task, metrics, due, load):
            if not choices:
                status["first_us"] = elapsed()
            choices.append(task["id"])
    status["choices"] = len(choices)
    if expired() or len(choices) < 2:
        return finish("time_limit" if expired() else "single")
    instance = _instance(tx, ranked, active)
    if isinstance(instance, str):
        return finish(instance)
    try:
        plan = portfolio.select(
            *instance,
            choices,
            count=1,
            limit=limit,
            stop=expired,
            sufficient=True,
            certify=tx.settings.portfolio_quick,
        )
    except (ValueError, KeyError, ArithmeticError):
        return finish("invalid_calendar")
    if plan.first not in choices:
        return finish("invalid_choice")
    if plan.estimates:
        status.update(
            evaluations=len(plan.estimates),
            strategy="rollout",
            baseline=plan.estimates[choices[0]][0],
            predicted=plan.estimates[plan.first][0],
        )
    return finish(plan.policy, plan.first)
