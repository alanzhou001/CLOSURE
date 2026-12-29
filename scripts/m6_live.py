"""Opt-in, isolated T46/T48. Default is synthetic. Never attach to an existing workbench."""

import argparse
from collections import Counter
import fcntl
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlparse

from closure import crew_tools, model_access
from closure.client import private_write
from closure.contract import ROOT, VERSION
from closure.core import digest, stamp, uid
from closure.knowledge import read_file
from scripts.m4_live import check, git, read, write
from scripts.m5_cases import prepare_case
from scripts.m5_guard import card, totals
from scripts.m5_live import controller, snapshot
from scripts.m6_cases import synthetic
from scripts.m6_guard import CAP, EXPECTED, LEDGER, Guard, journal
from tests.private_pg import private_pg


def contention(kernel, folder):
    """One controlled vacancy after two real candidates queue, only in this trial.

    Changing test capacity never edits a work item or manufactures an outcome.
    The ordinary poller, review ordering, verifier and UI remain in use.
    """
    phase = "awaiting"
    original = set()
    both = 0

    def observe():
        nonlocal phase, original, both
        if phase == "done":
            return
        waiting = {
            j["data"]["request"]["task_id"]: j["data"]["project_id"]
            for j in kernel.rows("_verification_jobs")
            if j["data"]["state"] in ("waiting", "assigned")
        }
        if phase == "awaiting" and waiting:
            check(kernel.settings.verification_slots == 1, "Expected one review seat")
            kernel.settings.verification_slots = 0
            write(folder / "review-held.json", dict(at=stamp(), waiting=waiting, slots=0))
            phase = "held"
        if phase == "held" and len(set(waiting.values())) == 2:
            both += 1
            # Give the rule scan and the actual browser a chance to see the
            # collision. Only the next cycle may serve the first candidate.
            if both >= 5:
                original = set(waiting)
                kernel.settings.verification_slots = 1
                write(folder / "review-open.json", dict(at=stamp(), waiting=waiting, slots=1))
                phase = "opened"
        elif phase == "opened":
            remaining = sorted(original.intersection(waiting))
            write(
                folder / "review-next.json",
                dict(at=stamp(), remaining=remaining, slots=kernel.settings.verification_slots),
            )
            phase = "done"

    return observe


def serve():
    from closure.api import create_app
    from closure.local import lifecycle
    from closure.service import open_kernel
    import uvicorn

    os.umask(0o077)
    folder = Path(os.environ["CLOSURE_EVIDENCE"])
    route = os.environ["CLOSURE_PUBLIC_RUN"]
    offline = route == "m6-offline"
    check(offline or (route == "m6-guarded" and folder.resolve().parent == LEDGER), "scope")
    trial = read(folder / "trial.json")
    if trial.get("idle"):
        from scripts.m6_idle import serve_observed

        return serve_observed(folder, offline)
    k = open_kernel()
    transport = None
    if offline:
        from closure import engineering
        from tests.portfolio_transport import host, simulate

        check(trial == synthetic(), "Expected the built-in arithmetic case")
        transport = simulate([])
        k.settings.engineering = trial["engineering"]["case"]
        engineering.host = host
    else:
        check(
            read(folder / "build.json")["inputs"] == digest(trial) and k.settings.engineering,
            "Mismatched public trial",
        )
        trial["engineering"]["case"] = k.settings.engineering

    def outputs(method):
        with k.engine.connect() as db:
            keys = (
                db.exec_driver_sql(
                    "SELECT a.data->>'sha256' FROM resources a JOIN resources r ON a.data->>'run_id'=r.id "
                    "WHERE a.kind='artifacts' AND r.kind='runs' AND r.data->>'state'='succeeded' AND "
                    "r.meta->>'method'=%s ORDER BY r.created_at,r.id",
                    (method,),
                )
                .scalars()
                .all()
            )
        return [
            crew_tools.projection(crew_tools.unpack(read_file(k.settings.files, key).decode()))
            for key in keys
        ]

    guard = Guard(folder.parent, folder.name, trial, outputs)
    v = model_access.Vault(k.settings.models.root, transport=transport, guard=guard)
    private_write(v.root / "linked.json", os.environ["CLOSURE_TRIAL_LINKS"])
    k.settings.models = v
    app = create_app(k)
    app.router.lifespan_context = lifecycle(k, True, observed=contention(k, folder))
    uvicorn.run(app, host="127.0.0.1", port=urlparse(k.settings.origin).port, access_log=False)


def budget(root):
    rows = journal(root)
    for old in root.glob("attempt-*"):
        record = read(old / "counts.json")
        n = record["after"]["attempts"]
        check(len(rows) >= n and record["seal"] == digest(rows[:n]), "Journal prefix changed")
    counts = Counter(r["model"] for r in rows)
    check(all(counts[m] + n <= CAP for m, n in EXPECTED.items()), "Insufficient remaining authorization")
    return rows


def run(root, offline, approved):
    rev = git("rev-parse", "HEAD")
    case = None
    if offline:
        trial = synthetic()
    else:
        check(
            root.resolve() == LEDGER and not os.getenv("CI") and not git("status", "--porcelain"),
            "Use the frozen local worktree",
        )
        case = root / "inputs" / "engineering.json"
        trial = {
            name: dict(prepare_case(name, source), route=name)
            for name, source in (("engineering", case), ("research", root / "inputs" / "study.json"))
        }
        check(approved == digest([rev, trial]), "Review the public-input digest for this revision")
    before = budget(root)
    folder = root / ("attempt-" + uid())
    folder.mkdir(mode=0o700)
    print(folder, flush=True)
    write(
        folder / "build.json",
        dict(
            revision=rev,
            version=VERSION,
            offline=offline,
            inputs=digest(trial),
            started=stamp(),
            scenario="T46/T48",
        ),
    )
    write(folder / "trial.json", trial)
    passed = False
    try:
        with (
            private_pg() as pg,
            tempfile.TemporaryDirectory(prefix="m6-", dir="/private/tmp") as tmp,
            (folder / "runner.log").open("x") as log,
        ):
            home = Path(tmp)
            try:
                with controller(pg, home, folder, offline, log, case, portfolio=True) as env:
                    proc = subprocess.run(
                        [
                            "./node_modules/.bin/playwright",
                            "test",
                            "--config",
                            "live/portfolio.config.ts",
                        ],
                        cwd=ROOT / "web",
                        env=env,
                        stdout=log,
                        stderr=log,
                        timeout=570,
                    )
                    check(
                        proc.returncode == 0 and (folder / "t48-ui.json").exists(), "Walkthrough failed"
                    )
            finally:
                snapshot(pg, home, folder, portfolio=True)
        check(
            offline or (rev == git("rev-parse", "HEAD") and not git("status", "--porcelain")),
            "Candidate changed",
        )
        passed = True
    finally:
        after = journal(root)
        check(before == after[: len(before)], "Journal changed")
        write(
            folder / "counts.json",
            dict(
                before=totals(before),
                after=totals(after),
                seal=digest(after),
                walkthrough=passed,
                ended=stamp(),
            ),
        )
        print(totals(after), flush=True)
    from scripts.verify_m6 import verify

    print(verify(folder))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--approved-public-digest", help="enables paid calls for these reviewed inputs only"
    )
    args = parser.parse_args()
    os.umask(0o077)
    card()
    offline = not args.approved_public_digest
    root = ROOT / ".evidence" / "m6-offline" / uid() if offline else LEDGER
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(
        root.resolve() == root and not (root.stat().st_mode & 0o077), "Expected a private evidence folder"
    )
    with (root / "exclusive").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(root, offline, args.approved_public_digest)


if __name__ == "__main__":
    main()
