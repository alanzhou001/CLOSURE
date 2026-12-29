"""Real-time idle evidence for T46. No scheduling, no production access, no deployment.

Default: synthetic smoke test. --observe-approved REV first performs exactly two
fixed connection probes under the shared guard, then observes the isolated M6
service for a full day. --verify PATH is read-only. No resume or clock overrides.
"""

import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse

from closure import model_access
from closure.client import Client, private_write
from closure.contract import ROOT, VERSION
from closure.core import digest, parse, stamp, uid, require
from closure.db import connect
from scripts.m4_live import check, collect, git, read, write
from scripts.m5_cases import setup
from scripts.m5_guard import FIXED_PROBES, card, totals
from scripts.m5_live import controller
from scripts.m6_guard import Guard, LEDGER, CAP, journal
from scripts.verify_m5 import reconcile
from tests.private_pg import private_pg

DAY = 86400
CADENCE = 30
MAX_GAP = 55
PULSE_GAP = 15


def micros():
    return time.monotonic_ns() // 1000


def serve_observed(folder, offline):
    import uvicorn
    from closure.api import create_app
    from closure.local import lifecycle
    from closure.service import open_kernel

    class IdleGuard(Guard):
        def __init__(self):
            self.root = folder.parent
            self.run = folder.name
            self.sent = set()

        def permitted(self, ok):
            if not ok:
                (folder / "unexpected-call").touch(exist_ok=True)
                require(False, "SCOPE_DENIED")

        def check(self, payload):
            self.permitted(
                not (folder / "armed").exists()
                and digest(payload) == FIXED_PROBES.get(payload.get("model"))
            )

        def admit(self, entry):
            model = next((m for m, h in FIXED_PROBES.items() if h == entry["request"]), None)
            self.permitted(model and model not in self.sent and not (folder / "armed").exists())
            self.sent.add(model)
            journal(self.root, dict(entry, trial=self.run, model=model, purpose="probe"))

    k = open_kernel()
    transport = None
    if offline:
        from tests.portfolio_transport import simulate

        transport = simulate([])
    v = model_access.Vault(k.settings.models.root, transport=transport, guard=IdleGuard())
    private_write(v.root / "linked.json", os.environ["CLOSURE_TRIAL_LINKS"])
    k.settings.models = v
    pulse = dict(pid=os.getpid(), ticks=0, highest_gap_us=0, last=micros())

    def observe():
        now = micros()
        pulse.update(
            ticks=pulse["ticks"] + 1,
            highest_gap_us=max(pulse["highest_gap_us"], now - pulse["last"]),
            last=now,
        )
        if pulse["ticks"] % 4 == 1:
            path = folder / "pulse.tmp"
            path.write_text(json.dumps(pulse))
            os.replace(path, folder / "pulse.json")

    app = create_app(k)
    app.router.lifespan_context = lifecycle(k, True, observed=observe)
    uvicorn.run(app, host="127.0.0.1", port=urlparse(k.settings.origin).port, access_log=False)


def sample(db, folder, home):
    # Observe without renewing 12-hour owner sessions or sending API requests.
    pulse = read(folder / "pulse.json")
    check(not (folder / "unexpected-call").exists(), "Unexpected model attempt")
    with db.connect() as c:
        sql = c.exec_driver_sql
        indicators = sql("""SELECT
            count(*) FILTER (WHERE kind='turns'),
            count(*) FILTER (WHERE kind='_m2_calls'),
            count(*) FILTER (WHERE kind='connections' AND data->>'verified'='true'
                AND data->>'enabled'='true' AND (data->>'expires')::timestamptz>now()),
            count(*) FILTER (WHERE kind='model_accounts' AND data->>'enabled'='true'
                AND (data->>'expires')::timestamptz>now()),
            count(*) FILTER (WHERE kind='identities' AND data->>'coordinator'='true'
                AND data->>'primary_id' IS NOT NULL),
            count(*) FILTER (WHERE kind='system' AND data->>'paused'='false'),
            count(*) FILTER (WHERE kind IN ('runs','tasks','signals','applications','schedules')),
            (SELECT seq FROM control)
            FROM resources""").one()
    return dict(
        at=stamp(),
        monotonic_us=micros(),
        **pulse,
        counts=list(indicators[:7]),
        watermark=indicators[-1],
        journal=digest(journal(folder.parent)),
        usage=digest((home / "model-keys" / "usage.jsonl").read_text()),
    )


def check_row(r, prev=None):
    check(
        r["counts"] == [2, 2, 2, 1, 1, 1, 0]
        and 0 <= r["monotonic_us"] - r["last"] <= PULSE_GAP * 1000000
        and r["ticks"] >= 1
        and 0 <= r["highest_gap_us"] <= PULSE_GAP * 1000000,
        "Stopped, disarmed or active",
    )
    if prev:
        gap = (r["monotonic_us"] - prev["monotonic_us"]) / 1e6
        dt = (parse(r["at"]) - parse(prev["at"])).total_seconds()
        check(
            0 < gap <= MAX_GAP
            and 0 < dt <= MAX_GAP
            and abs(gap - dt) < 3
            and r["pid"] == prev["pid"]
            and r["ticks"] > prev["ticks"]
            and r["watermark"] >= prev["watermark"]
            and r["journal"] == prev["journal"]
            and r["usage"] == prev["usage"],
            "Sampling gap, clock jump, restart or new charge",
        )


def span(head, last):
    return min(
        (parse(last["at"]) - parse(head["at"])).total_seconds(),
        (last["monotonic_us"] - head["monotonic_us"]) / 1e6,
    )


def verify(folder, *, partial=False):
    from scripts.verify_m6 import window

    build = read(folder / "build.json")
    offline = build["offline"]
    check(
        build["scenario"] == "T46-idle" and not (folder / "unexpected-call").exists(),
        "Not a clean idle interval",
    )
    check(offline or folder.parent == LEDGER, "Wrong live journal")
    rows = window(folder.parent, folder)
    check(
        len(rows) == 2
        and {r["request"] for r in rows} == set(FIXED_PROBES.values())
        and all(r["purpose"] == "probe" for r in rows),
        "Baseline probes",
    )
    charges, calls = reconcile(folder, rows, True, projects=0)
    previous = first = None
    n = 0
    seal = digest(build)
    with (folder / "samples.jsonl").open() as samples:
        for line in samples:
            obj = json.loads(line)
            given = obj.pop("seal")
            seal = digest([seal, obj])
            check(seal == given, "Evidence chain mismatch")
            check_row(obj, previous)
            first = first or obj
            previous = obj
            n += 1
    check(
        first
        and first["journal"] == read(folder / "counts.json")["seal"]
        and all(parse(c["ended_at"]) <= parse(first["at"]) for c in calls),
        "Pre-window probes",
    )
    elapsed = span(first, previous)
    reached = elapsed >= DAY and n > DAY // MAX_GAP
    if not partial:
        end = read(folder / "end.json")
        check(
            (offline or reached) and end == dict(seal=seal, samples=n, revision=build["revision"]),
            "Missing seal or under 24 hours",
        )
        check(read(folder / "usage.json") == read(folder / "after.json"), "New model traffic")
        check("Tick failed" not in (folder / "runner.log").read_text(), "Failed poll")
    return dict(
        status="smoke_only" if offline else "observing" if partial else "passed",
        revision=build["revision"],
        start=first["at"],
        last=previous["at"],
        seconds=elapsed,
        samples=n,
        ticks=previous["ticks"] - first["ticks"],
        idle_calls=0,
        setup=charges,
        max_tick_gap_s=previous["highest_gap_us"] / 1e6,
        seal=seal,
    )


def observe(pg, home, folder, offline):
    db = connect(pg.url)
    first = previous = None
    n = 0
    build = read(folder / "build.json")
    seal = digest(build)
    (folder / "armed").touch(exist_ok=False)
    try:
        with (folder / "samples.jsonl").open("x") as stream:
            while True:
                point = sample(db, folder, home)
                check_row(point, previous)
                first = first or point
                previous = point
                seal = digest([seal, point])
                stream.write(json.dumps(dict(point, seal=seal)) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
                n += 1
                if n == 1 or n % 120 == 0:
                    print("observed", n, point["at"], "ticks", point["ticks"], flush=True)
                if span(first, point) >= (10 if offline else DAY):
                    break
                time.sleep(5 if offline else CADENCE)
    finally:
        db.dispose()
    return dict(seal=seal, samples=n, revision=build["revision"])


def run(root, rev, offline):
    from scripts.verify_m6 import cumulative

    if not offline:
        check(
            not os.getenv("CI") and git("rev-parse", "HEAD") == rev and not git("status", "--porcelain"),
            "Idle observation requires the unchanged release worktree",
        )
        check(max(cumulative(root)[p] for p in ("deepseek", "openai")) < CAP, "Probe budget")
    before = journal(root)
    check(all(n < CAP for n in Counter(x["model"] for x in before).values()), "Probe budget")
    folder = root / ("attempt-" + uid())
    folder.mkdir(mode=0o700)
    print(folder, flush=True)
    write(
        folder / "build.json",
        dict(revision=rev, version=VERSION, offline=offline, scenario="T46-idle", started=stamp()),
    )
    write(folder / "trial.json", dict(idle=True))
    with (
        private_pg() as pg,
        tempfile.TemporaryDirectory(prefix="m6-idle-", dir="/private/tmp") as tmp,
        (folder / "runner.log").open("x") as log,
    ):
        home = Path(tmp)
        with controller(pg, home, folder, offline, log, portfolio=True) as env:
            user = Client(env["CLOSURE_ORIGIN"])
            try:
                user.pair(
                    subprocess.check_output(
                        [sys.executable, "-m", "closure", "issue"], env=env, text=True
                    ).strip()
                )
                setup(user, dict(route="research"), hours=36)
                check(all(x["usable"] for x in user.get("models")["connections"]), "Not ready")
            finally:
                user.close()
                after = journal(root)
                write(folder / "usage.json", collect(pg.url))
                write(
                    folder / "counts.json",
                    dict(before=totals(before), after=totals(after), seal=digest(after)),
                )
            reconcile(folder, after[len(before) :], True, projects=0)
            seal = observe(pg, home, folder, offline)
        write(folder / "after.json", collect(pg.url))
        check(
            offline or (git("rev-parse", "HEAD") == rev and not git("status", "--porcelain")),
            "Revision drift",
        )
        check(journal(root) == after and not (folder / "unexpected-call").exists(), "Counter drift")
        write(folder / "end.json", seal)
    proof = verify(folder)
    write(folder / "result.json", proof)
    print(proof, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--verify", type=Path)
    group.add_argument("--observe-approved", metavar="REV")
    p.add_argument("--partial", action="store_true")
    args = p.parse_args()
    if args.verify:
        print(verify(args.verify.resolve(), partial=args.partial))
        return
    os.umask(0o077)
    check(not args.partial, "--partial is read-only")
    card()
    offline = not args.observe_approved
    root = ROOT / ".evidence" / "m6-idle-smoke" / uid() if offline else LEDGER
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(root.resolve() == root and not (root.stat().st_mode & 0o077), "Expected private ledger")
    with (root / "exclusive").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(root, args.observe_approved or git("rev-parse", "HEAD"), offline)


if __name__ == "__main__":
    main()
