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
        return p.stdout if not p.returncode else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def network_evidence(nwi, routes, interfaces):
    """Observe the local route and carrier. Never contact an external host."""
    if not (nwi and routes and interfaces):
        return None
    families = re.findall(r"^Internet(6?):\s*\nDestination\s+Gateway\s+Flags\s+Netif\b", routes, re.M)
    if set(families) != {"", "6"}:
        return None
    advertised = set(re.findall(r"^\s*([a-z][a-z_]*\d+)\s*:\s*flags", nwi, re.M))
    if not advertised and "No network" not in nwi:
        return None
    # Virtual utun routes, including link-local and link# defaults, can outlive the carrier.
    # Keep unfamiliar or PPP routes as a veto on declaring an outage.
    defaults = set()
    tunnels = set()
    for line in routes.splitlines():
        fields = line.split()
        if not fields or fields[0] != "default":
            continue
        if len(fields) < 4:
            return None
        device = fields[3]
        if re.fullmatch(r"utun\d+", device):
            tunnels.add(device)
            continue
        defaults.add(device)
    states = {}
    for section in re.split(r"(?m)(?=^\w+: flags=)", interfaces):
        candidate = re.match(r"((?:en|bridge|wwan|pdp_ip)\d+): flags=", section)
        if candidate:
            status = re.search(r"(?m)^\s*status:\s*(active|inactive)\b", section)
            states[candidate[1]] = status[1] if status else None
    if not states:
        return None
    active = {name for name, state in states.items() if state == "active"}
    online = bool(advertised & defaults & active)
    offline = not defaults and all(s == "inactive" for s in states.values())
    return dict(
        link=True if online else False if offline else None,
        active=len(active),
        defaults=len(defaults),
        tunnels=len(tunnels),
        advertised=len(advertised),
    )


def boot_session():
    import uuid

    try:
        value = uuid.UUID(read("/usr/sbin/sysctl", "-n", "kern.bootsessionuuid").strip())
    except ValueError:
        return None
    return hashlib.sha256(value.bytes).hexdigest()


def sample(root):
    boot = re.search(r"sec = (\d+)", read("/usr/sbin/sysctl", "-n", "kern.boottime"))
    network = network_evidence(
        read("/usr/sbin/scutil", "--nwi"), read("/usr/sbin/netstat", "-rn"), read("/sbin/ifconfig", "-a")
    )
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
        session=boot_session(),
        login=Path("/dev/console").stat().st_uid == os.getuid(),
        link=network["link"] if network else None,
        network=network,
        filevault="on" if "is On" in encryption else "off" if "is Off" in encryption else "unknown",
        free=shutil.disk_usage(root).free,
        controller=metrics,
    )


def power_events(text, start):
    items = []
    for line in text.splitlines():
        match = re.match(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4})\s+(Sleep|Wake)\s+(.*)$", line)
        if not match:
            continue
        # pmset also logs "Wake Requests" before the computer has gone to sleep.
        expected = ("Entering Sleep",) if match[2] == "Sleep" else ("Wake from", "DarkWake to FullWake")
        if match[3].startswith(expected):
            at = datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S %z")
            if at >= start:
                items.append((at.isoformat(), match[2]))
    return items


def sleep_events(start):
    return power_events(read("/usr/bin/pmset", "-g", "log"), start)


def ready(row):
    return bool(row["login"] and row["controller"] and row["controller"].get("send_disabled") is True)


def network_cycle(rows):
    """A complete online/offline/online cycle within one observed boot."""
    offline = 0
    start = down = up = None
    previous = None
    for row in rows:
        at = datetime.fromisoformat(row["at"])
        gap = previous is not None and not 0 < (at - previous).total_seconds() <= 12
        previous = at
        if gap or not ready(row) or row["link"] is None:
            offline = 0
            start = down = up = None
        if not ready(row) or row["link"] is None:
            continue
        if row["link"] is False:
            if start is not None:
                if not offline or up:
                    offline = 0
                    up = None
                    down = row["at"]
                offline += 1
        elif offline >= 2:
            if up is not None:
                return dict(
                    before=start, offline=down, offline_samples=offline, online=up, confirmed=row["at"]
                )
            up = row["at"]
        else:
            start = row["at"]
            offline = 0
    return None


def wake_cycle(rows, events):
    qualified = [r for r in rows if ready(r)]
    if len(qualified) < 2:
        return None
    first, last = (datetime.fromisoformat(r["at"]) for r in (qualified[0], qualified[-1]))
    asleep = None
    for t, mode in events:
        at = datetime.fromisoformat(t)
        if not first <= at <= last:
            continue
        if mode == "Sleep":
            asleep = at
        elif mode == "Wake" and asleep and at > asleep:
            return dict(sleep=asleep.isoformat(), wake=t)
    return None


def summarize(rows, events, baseline, current):
    from itertools import groupby

    # Missing boot IDs cannot bridge two independent observations. Keep
    # the same rule for old windows, which need separate manual evidence.
    first_session = rows[0].get("session")
    network = power = None
    sessions = []
    for identity, group in groupby(rows, key=lambda r: r.get("session")):
        segment = list(group)
        if not identity:
            continue
        network = network or network_cycle(segment)
        power = power or wake_cycle(segment, events)
        good = [r for r in segment if ready(r)]
        sessions.append(
            dict(first=segment[0]["at"], last=segment[-1]["at"], samples=len(segment), ready=len(good))
        )
    times = [datetime.fromisoformat(r["at"]) for r in rows]
    last_session = rows[-1].get("session")
    readings = [r["controller"] for r in rows if r["controller"]]
    checks = dict(
        chronological=all(a < b for a, b in zip(times, times[1:])),
        receiver_zero=bool(
            readings
            and all(r.get("receiver_count") == 0 and r.get("send_disabled") is True for r in readings)
        ),
        draft_present=bool(readings and readings[-1].get("drafts", 0) > 0),
        sleep_wake=power is not None,
        offline_online=network is not None,
        login_reboot=bool(
            first_session
            and last_session
            and first_session != last_session
            and len(rows) > 2
            and all(ready(r) and r.get("session") == last_session for r in rows[-2:])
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
        controller_missing=len(rows) - len(readings),
        sessions=sessions,
        network_cycle=network,
        wake_cycle=power,
        sleep_events=events,
        first=rows[0],
        last=rows[-1],
    )


def revision():
    sha = read("git", "rev-parse", "HEAD").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise SystemExit("Cannot determine the source revision")
    return sha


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
        if not initial["session"] or initial["link"] is not True:
            raise SystemExit("Verify a logged-in Mac, active network and visible boot session first")
        if not ready(initial):
            raise SystemExit("Start scripts/m3 start and scripts/m3 pair-local first")
        (folder / "before.json").write_text(
            json.dumps(dict(format=2, automation=automations(config), revision=revision()))
        )
        (folder / "samples.jsonl").write_text(json.dumps(initial) + "\n")
    else:
        folders = sorted(p.parent for p in base.glob("*/samples.jsonl"))
        if not folders:
            raise SystemExit("Run scripts/m3 begin first")
        folder = folders[-1]
    print(folder, flush=True)
    log = folder / "samples.jsonl"
    before = json.loads((folder / "before.json").read_text())
    if action == "watch" and (before.get("format") != 2 or revision() != before["revision"]):
        raise SystemExit("Incompatible capture format or revision. Keep this window for manual review.")
    if action == "report":
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        result = summarize(
            rows,
            sleep_events(datetime.fromisoformat(rows[0]["at"])),
            before["automation"],
            automations(config),
        )
        result.update(
            revision=before["revision"],
            same_revision=before["revision"] == revision(),
        )
        result["same_format"] = before.get("format") == 2
        if not result["same_revision"] or not result["same_format"]:
            result["window"] = "incomplete"
        target = folder / ("report.json" if result["same_format"] else "review-v2.json")
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2))
        tmp.replace(target)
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
