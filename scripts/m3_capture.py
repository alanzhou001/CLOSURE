"""Observe a user-operated Mac window. No network probes or system changes."""

import hashlib, json, os, re, shutil, subprocess, sys, time
from datetime import datetime, UTC
from pathlib import Path


def automations(folder):
    files = sorted(folder.glob("*/automation.toml"))
    h = hashlib.sha256()
    for path in files:
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("Unexpected link")
        h.update(hashlib.sha256(str(path.relative_to(folder)).encode()).digest())
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return dict(count=len(files), digest=h.hexdigest() if files else None)


def read(*args):
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, text=True)
        return p.stdout if not p.returncode or args[0] == "/usr/sbin/scutil" else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def sample(root):
    boot = re.search(r"sec = (\d+)", read("/usr/sbin/sysctl", "-n", "kern.boottime"))
    network = read("/usr/sbin/scutil", "--nwi")
    links = re.findall(r"^\s*([a-z]+\d+)\s*:\s*flags", network, re.M)
    up = bool(links) if links or "No network" in network or "not available" in network else None
    encryption = read("/usr/bin/fdesetup", "status")
    metrics = None
    try:
        from closure.local import control

        metrics = control("m3-status", session=(root / "cli.session").read_text())["metrics"]
    except (OSError, ValueError, KeyError):
        pass
    return dict(
        at=datetime.now(UTC).isoformat(),
        boot=int(boot[1]) if boot else None,
        login=Path("/dev/console").stat().st_uid == os.getuid(),
        link=up,
        filevault="on" if "is On" in encryption else "off" if "is Off" in encryption else "unknown",
        free=shutil.disk_usage(root).free,
        controller=metrics,
    )


def sleep_events(start):
    items = []
    for line in read("/usr/bin/pmset", "-g", "log").splitlines():
        match = re.match(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4})\s+(Sleep|Wake)\s+", line)
        if match:
            at = datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S %z")
            if at >= start:
                items.append((at.isoformat(), match[2]))
    return items


def summarize(rows, events, baseline, current):
    def ready(r):
        return bool(r["controller"] and r["controller"]["send_disabled"])

    def after(t):
        return any(
            datetime.fromisoformat(r["at"]) >= datetime.fromisoformat(t) and ready(r) for r in rows
        )

    awake = any(
        mode == "Wake" and any(x[1] == "Sleep" for x in events[:i]) and after(t)
        for i, (t, mode) in enumerate(events)
    )
    relink = any(
        r["link"] is True and ready(r) and any(x["link"] is False and ready(x) for x in rows[:i])
        for i, r in enumerate(rows)
    )
    boot = rows[0]["boot"]
    readings = [r["controller"] for r in rows if r["controller"]]
    checks = dict(
        receiver_zero=bool(
            readings and all(r.get("receiver_count") == 0 and r["send_disabled"] for r in readings)
        ),
        sleep_wake=awake,
        offline_online=relink,
        login_reboot=bool(
            boot and any(r["boot"] and r["boot"] != boot and r["login"] and ready(r) for r in rows)
        ),
        unchanged=bool(baseline["count"] and baseline == current),
        before=ready(rows[0]),
        after=ready(rows[-1]),
    )
    return dict(
        observations=checks,
        window="review_required" if all(checks.values()) else "incomplete",
        automation_before=baseline,
        automation_after=current,
        samples=len(rows),
        sleep_events=events,
        last=rows[-1],
    )


def main(action):
    if sys.platform != "darwin":
        raise SystemExit("Target Mac required")
    from closure.service import home

    root = home()
    config = Path.home() / ".codex" / "automations"
    if action == "sample":
        print(json.dumps(dict(sample=sample(root), automation=automations(config))))
        return
    base = root / "windows"
    base.mkdir(mode=0o700, exist_ok=True)
    if action == "begin":
        folder = base / str(time.time_ns())
        folder.mkdir(mode=0o700)
        initial = sample(root)
        if not initial["controller"]:
            raise SystemExit("Start scripts/m3 start and scripts/m3 pair-local first")
        (folder / "before.json").write_text(
            json.dumps(
                dict(automation=automations(config), revision=read("git", "rev-parse", "HEAD").strip())
            )
        )
        (folder / "samples.jsonl").write_text(json.dumps(initial) + "\n")
    else:
        folders = sorted(p.parent for p in base.glob("*/samples.jsonl"))
        if not folders:
            raise SystemExit("Run scripts/m3 begin first")
        folder = folders[-1]
    print(folder, flush=True)
    log = folder / "samples.jsonl"
    if action == "report":
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        before = json.loads((folder / "before.json").read_text())
        result = summarize(
            rows,
            sleep_events(datetime.fromisoformat(rows[0]["at"])),
            before["automation"],
            automations(config),
        )
        result.update(
            revision=before["revision"],
            same_revision=before["revision"] == read("git", "rev-parse", "HEAD").strip(),
        )
        if not result["same_revision"]:
            result["window"] = "incomplete"
        (folder / "report.json").write_text(json.dumps(result, indent=2))
        print(json.dumps(result, indent=2))
        return
    try:
        for _ in range(14400):
            row = sample(root)
            with log.open("a") as f:
                f.write(json.dumps(row) + "\n")
                f.flush()
                os.fsync(f.fileno())
            print(row["at"], "link", row["link"], "controller", bool(row["controller"]), flush=True)
            time.sleep(3)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1])
