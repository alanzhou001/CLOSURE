"""Checks for several real projects on one isolated account without duplicating probes."""

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from closure.core import digest
from scripts.m4_live import check, read, write

SERIES = ("delegation", "fault", "research", "engineering")


def difference(before, after):
    """Preserve raw snapshots. Derive the new business chain without editing the store."""
    old = before["resources"] if before else {}
    bills = before["usage"]["calls"] if before else []
    resources, usage = after["resources"], after["usage"]
    prior = {k: {r["id"]: r for r in records} for k, records in old.items()}
    current = {k: {r["id"]: r for r in records} for k, records in resources.items()}
    for kind in (
        "projects",
        "missions",
        "applications",
        "graphs",
        "reviews",
        "turns",
        "connections",
        "artifacts",
        "proposals",
        "tasks",
        "runs",
    ):
        check(
            all(current.get(kind, {}).get(k) == v for k, v in prior.get(kind, {}).items()),
            "Changed previous " + kind,
        )
    calls = usage["calls"]
    check(
        calls[: len(bills)] == bills
        and len(calls) == usage["ledger_entries"]
        and len({c["work"] for c in calls}) == len(calls),
        "Changed previous billing",
    )
    new = calls[len(bills) :]
    chain = {
        k: [r for r in records if k in ("identities", "connections") or r["id"] not in prior.get(k, {})]
        for k, records in resources.items()
    }
    check(
        {digest(r["id"]) for r in chain.get("turns", [])} == {r["work"] for r in new},
        "Unattributed call in series",
    )
    check(usage["projects"] == len(resources.get("projects", [])), "Project count drift")
    return chain, dict(usage, calls=new, ledger_entries=len(new), projects=len(chain.get("projects", [])))


@dataclass
class Series:
    pg: object
    home: Path
    profile: dict = field(default_factory=dict)
    previous: dict | None = None
    trials: list = field(default_factory=list)

    def capture(self, folder, resources, usage):
        current = dict(resources=resources, usage=usage)
        write(folder / "workspace.json", current)
        write(folder / "series.json", dict(earlier=self.trials, digest=digest(current)))
        result = difference(self.previous, current)
        self.previous = current
        self.trials.append(folder.name)
        return result


def verify(path):
    """Also recheck the cumulative snapshots and account through owner-visible receipts."""
    record = read(path / "series.json")
    earlier = record["earlier"]
    check(len(earlier) < len(SERIES) and len(set(earlier)) == len(earlier), "Unexpected series size")
    origin = read(path / "build.json")
    before = None
    folders = [*earlier, path.name]
    for i, name in enumerate(folders):
        check(Path(name).name == name and name.startswith("attempt-" + SERIES[i] + "-"), "Series order")
        folder = path.parent / name
        check(
            read(folder / "build.json") == dict(origin, scenario=SERIES[i])
            and read(folder / "counts.json")["completed"],
            "Unverified prior workspace",
        )
        current = read(folder / "workspace.json")
        check(
            read(folder / "series.json") == dict(earlier=folders[:i], digest=digest(current)),
            "Series digest",
        )
        chain, usage = difference(before, current)
        check(
            usage == read(folder / "usage.json")
            and chain == read(folder / "chain.json")
            and usage["projects"] == 1
            and current["usage"]["projects"] == i + 1,
            "Different series evidence",
        )
        ledger = current["usage"]["calls"]
        per_link = Counter(c["connection"] for c in ledger)
        probes = [c for c in ledger if c["purpose"] == "probe"]
        billing = read(folder / "owner.json")["billing"]
        check(
            len(billing) == len(per_link) == len(probes) == 2
            and {r["provider"] for r in probes} == {"deepseek", "openai"}
            and set(per_link) == {r["connection"] for r in probes}
            and all(r["matched"] and r["state"] == "completed" for r in probes)
            and all(
                r["calls"] == per_link[digest(r["connection_id"])] and not r["held_calls"]
                for r in billing
            ),
            "Series connection drift",
        )
        before = current
    return dict(first=folders[0], projects=len(folders), account_calls=len(ledger), probes=len(probes))
