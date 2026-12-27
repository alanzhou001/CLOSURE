"""Reviewed local rankings. Replay receives only integer positions and durations."""

from statistics import median
from math import isfinite
from time import monotonic
from .core import parse, require, stamp


def switch(tx, version):
    from .recovery import _owner

    _owner(tx)
    require(tx.system["data"]["phase"] == "M3" and version in ("v1", "v2"), "FEATURE_DISABLED")
    old = tx.system["meta"].get("routing", "v1")
    if old != version:
        tx.touch(tx.system)["meta"]["routing"] = version
        tx.add(
            "_routing_changes",
            dict(previous=old, selected=version, at=stamp(tx.now), actor=tx.actor["id"]),
        )
    return version


def rank(allowed, predictions, deadline):
    # Lower predicted run time wins. Preserve v1 ordering on ties.
    best = None
    for i in allowed:
        if monotonic() > deadline:
            raise TimeoutError
        ms = predictions.get(i)
        if ms is None:
            raise KeyError
        if type(ms) not in (float, int) or not isfinite(ms) or ms < 0:
            raise ValueError
        if best is None or ms < predictions[best]:
            best = i
    return best


def choose(frame, version, *, timeout=0.02):
    allowed = frame["allowed"]
    first = allowed[0] if allowed else None
    if min(frame["global_free"], frame["project_free"]) <= 0 or not allowed:
        return None, "NO_CAPACITY" if allowed else "NO_CANDIDATE"
    if version == "v1":
        return first, None
    deadline = monotonic() + timeout
    try:
        pick = rank(tuple(allowed), {int(i): v for i, v in frame["ms"].items()}, deadline)
        if monotonic() > deadline:
            raise TimeoutError
        if type(pick) is not int or pick not in allowed:
            return first, "ILLEGAL_CANDIDATE"
        return pick, None
    except KeyError:
        return first, "MISSING_PREDICTION"
    except TimeoutError:
        return first, "TIMEOUT"
    except (TypeError, ValueError, OverflowError):
        return first, "INVALID_SCORE"


def frame(options, ranks, global_free, project_free, ms):
    ids = sorted(
        [i for i, c in enumerate(options) if not c["exclusion_reasons"] and ranks[i] is not None],
        key=ranks.__getitem__,
    )
    return dict(allowed=ids, global_free=global_free, project_free=project_free, ms=ms)


def route(tx, options, ranks, active, pid):
    samples = {}
    for run in tx.all("runs"):
        d, m = run["data"], run["meta"]
        if d["state"] == "succeeded" and m.get("ended_at") and m.get("started_at"):
            key = (d["spec_id"], d["model_id"], d["runtime_id"])
            samples.setdefault(key, []).append(
                (parse(m["ended_at"]) - parse(m["started_at"])).total_seconds() * 1000
            )
    ms = {}
    for i, c in enumerate(options):
        if times := samples.get((c["spec_id"], c["model_id"], c["runtime_id"])):
            ms[str(i)] = median(times)
    f = frame(
        options,
        ranks,
        tx.settings.global_slots - len(active),
        tx.settings.project_slots - sum(tx.project(r) == pid for r in active),
        ms,
    )
    version = tx.system["meta"].get("routing", "v1")
    index, reason = choose(f, version)
    require(index is not None, "CAPACITY_BUSY")
    return options[index], dict(version=version, fallback=reason, chosen=index, ms=ms)


def replay(frames, version):
    require(version in ("v1", "v2"))
    results = []
    for f in frames:
        base, _ = choose(f, "v1")
        pick, reason = choose(f, version)
        results.append(dict(baseline=base, chosen=pick, reason=reason))
    return dict(version=version, rows=results, gateway="disabled")


def history(tx):
    for r in tx.all("decisions"):
        m = r["meta"]
        yield frame(
            r["data"]["candidates"],
            m["ranks"],
            m["global_free"],
            m["project_free"],
            m.get("routing", {}).get("ms", {}),
        )
