"""T21 parser contracts with synthetic macOS command output only."""

from datetime import UTC, datetime

import pytest

from scripts.m3_capture import network_evidence, power_events, summarize


def network_state(*args):
    evidence = network_evidence(*args)
    return evidence["link"] if evidence else None


def _nwi(v4="", v6=""):
    return (
        "Network information\n\nIPv4 network interface information\n"
        + v4
        + "\nIPv6 network interface information\n"
        + v6
        + "\nNetwork interfaces: "
        + " ".join(dict.fromkeys(line.split()[0] for line in (v4 + v6).splitlines() if "flags" in line))
        + "\n"
    )


def _routes(v4="", v6=""):
    header = "Destination          Gateway              Flags               Netif Expire\n"
    return (
        "Routing tables\n\nInternet:\n"
        + header
        + v4
        + "127.0.0.1            127.0.0.1            UH                    lo0\n"
        + "\nInternet6:\n"
        + header
        + v6
        + "::1                  ::1                  UHL                   lo0\n"
        + "default              fe80::%utun7         UGcIg               utun7\n"
    )


_EN4 = "   en0 : flags      : 0x5 (IPv4,DNS)\n         address    : 192.0.2.10\n"
_EN6 = "   en0 : flags      : 0x6 (IPv6,DNS)\n         address    : 2001:db8::10\n"
_TUN6 = " utun7 : flags      : 0x2 (IPv6)\n         address    : fe80::1234%utun7\n"
_DEF4 = "default              192.0.2.1            UGScg                 en0\n"
_DEF6 = "default              fe80::1%en0          UGcg                  en0\n"
_LO = "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n\tinet 127.0.0.1 netmask 0xff000000\n"
_EN = "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
_TUN = (
    "utun7: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380\n"
    "\tinet6 fe80::1234%utun7 prefixlen 64 scopeid 0x15\n"
)
_DOWN = _LO + _EN + "\tstatus: inactive\n" + _TUN
_V4_ADDR = "\tinet 192.0.2.10 netmask 0xffffff00 broadcast 192.0.2.255\n"
_V6_ADDR = "\tinet6 2001:db8::10 prefixlen 64 autoconf secured\n"


def test_t21_residual_link_local_tunnel_is_not_physical_connectivity():
    assert network_state(_nwi(v6=_TUN6), _routes(), _DOWN) is False


@pytest.mark.parametrize("missing", [None, ""])
@pytest.mark.parametrize("index", [0, 1, 2], ids=["nwi", "routes", "interfaces"])
def test_t21_unobserved_network_input_is_not_proof_of_disconnect(index, missing):
    parts = [_nwi(v6=_TUN6), _routes(), _DOWN]
    parts[index] = missing
    assert network_state(*parts) is None


@pytest.mark.parametrize(
    "v4,v6,route4,route6,addresses",
    [
        (_EN4, "", _DEF4, "", _V4_ADDR),
        (_EN4, _EN6, _DEF4, _DEF6, _V4_ADDR + _V6_ADDR),
        ("", _EN6, "", _DEF6, _V6_ADDR),
    ],
    ids=["ipv4", "dual-stack", "ipv6-only"],
)
def test_t21_connected_physical_default_routes(v4, v6, route4, route6, addresses):
    interfaces = _LO + _EN + addresses + "\tstatus: active\n" + _TUN
    assert network_state(_nwi(v4, v6 + _TUN6), _routes(route4, route6), interfaces) is True


def test_t21_ppp_default_route_cannot_prove_offline():
    nwi = _nwi("  ppp0 : flags      : 0x5 (IPv4,DNS)\n         address    : 198.51.100.2\n", _TUN6)
    routes = _routes("default              198.51.100.1         UGScg                ppp0\n")
    interfaces = (
        _DOWN
        + "ppp0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1500\n"
        + "\tinet 198.51.100.2 --> 198.51.100.1 netmask 0xffffff00\n"
    )
    assert network_state(nwi, routes, interfaces) is not False


def test_t21_power_event_filter_distinguishes_sleep_from_requests_and_dark_wake():
    text = """2026-01-01 09:59:59 +0800 Sleep                Entering Sleep state due to 'Software Sleep'
2026-01-01 10:00:00 +0800 Wake Requests        [process=sample request=Maintenance]
2026-01-01 10:00:01 +0800 Sleep                Entering Sleep state due to 'Software Sleep'
2026-01-01 10:00:02 +0800 DarkWake             DarkWake from Deep Idle [CDN] : due to RTC
2026-01-01 10:00:03 +0800 Wake Requests        [process=sample request=UserWake]
2026-01-01 10:00:04 +0800 Wake                 Wake from Deep Idle [CDNVA] : due to UserActivity
2026-01-01 10:00:05 +0800 Assertions           PreventUserIdleSystemSleep
"""
    start = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
    events = power_events(text, start)
    assert [(datetime.fromisoformat(at), mode) for at, mode in events] == [
        (start.replace(second=1), "Sleep"),
        (start.replace(second=4), "Wake"),
    ]


def test_t21_full_wake_after_dark_wake_is_a_real_wake():
    text = """2026-01-01 10:00:01 +0800 Sleep                Entering Sleep state due to 'Clamshell Sleep'
2026-01-01 10:00:02 +0800 DarkWake             DarkWake from Normal Sleep [CDN] : due to EC.DarkPME
2026-01-01 10:00:03 +0800 Wake                 DarkWake to FullWake from Normal Sleep [CDNVA] : due to HID Activity
"""
    events = power_events(text, datetime(2026, 1, 1, tzinfo=UTC))
    assert [mode for _, mode in events] == ["Sleep", "Wake"]


def test_t21_persistent_virtual_default_and_no_carrier():
    routes = _routes("default              link#19              UCSg                 utun7\n")
    detail = network_evidence(_nwi(v6=_TUN6), routes, _DOWN)
    assert detail == dict(active=0, defaults=0, advertised=1, link=False, tunnels=1)
    assert network_state("not available", routes, _DOWN) is None
    assert network_state(_nwi(v6=_TUN6), routes, _DOWN.replace("inactive", "active")) is None
    assert network_state(_nwi(v6=_TUN6), routes, _DOWN.replace("status: inactive", "")) is None


def _window():
    from datetime import timedelta

    start = datetime(2026, 1, 1, tzinfo=UTC)

    def at(i):
        return (start + timedelta(seconds=3 * i)).isoformat()

    rows = [
        dict(
            at=at(i),
            boot=1 + (i >= 9),
            session="A" if i < 9 else "B",
            login=True,
            link=i not in (1, 2),
            controller=dict(receiver_count=0, send_disabled=True, drafts=1),
        )
        for i in (0, 1, 2, 3, 4, 5, 8, 9, 10)
    ]
    events = [(at(6), "Sleep"), (at(7), "Wake")]
    return rows, events


def _report(rows, events, **overrides):
    baseline = dict(count=1, digest="fixture")
    return summarize(rows, events, baseline, baseline | overrides)


def test_t21_report_requires_evidence_for_each_transition():
    rows, events = _window()
    s = _report(rows, events)
    assert s["window"] == "review_required"
    assert s["network_cycle"]["offline_samples"] == 2
    assert s["wake_cycle"]["wake"] == events[-1][0]
    assert s["sessions"][-1]["ready"] == 2
    assert _report(rows, events, digest="changed")["window"] == "incomplete"
    assert _report(rows[:-1], events)["observations"]["login_reboot"] is False
    assert not _report(rows, [])["observations"]["sleep_wake"]
    # First post-wake sample in the new boot cannot corroborate waking from sleep.
    assert not _report(rows[:6] + rows[7:], events)["observations"]["sleep_wake"]
    assert not _report(rows[1:], events)["observations"]["offline_online"]
    assert not _report(rows[:1] + rows[2:], events)["observations"]["offline_online"]
    assert not _report(rows[:4] + rows[7:], events)["observations"]["offline_online"]
    assert not _report(rows[:3] + rows[7:], events)["observations"]["offline_online"]
    assert not _report(rows + rows[-1:], events)["observations"]["chronological"]


@pytest.mark.parametrize("key,value", [("drafts", 0), ("send_disabled", False), ("receiver_count", 1)])
def test_t21_report_never_infers_safe_draft_without_evidence(key, value):
    rows, events = _window()
    rows[-1]["controller"][key] = value
    assert _report(rows, events)["window"] == "incomplete"


@pytest.mark.parametrize("session", ["A", None])
def test_t21_boot_clock_change_alone_is_insufficient(session):
    rows, events = _window()
    for row in rows[-2:]:
        row["session"] = session
    assert not _report(rows, events)["observations"]["login_reboot"]


@pytest.mark.parametrize(
    "key,value", [("controller", None), ("login", False), ("session", None), ("link", None)]
)
def test_t21_network_requires_consecutive_samples_same_session(key, value):
    rows, events = _window()
    rows[2][key] = value
    assert not _report(rows, events)["observations"]["offline_online"]


def test_t21_legacy_report_preserved(tmp_path, monkeypatch):
    from scripts import m3_capture as capture
    import json

    monkeypatch.setenv("CLOSURE_HOME", str(tmp_path))
    tmp_path.chmod(0o700)
    monkeypatch.setattr(capture.sys, "platform", "darwin")
    monkeypatch.setattr(capture, "revision", lambda: "a" * 40)
    monkeypatch.setattr(capture, "automations", lambda _: dict(count=1, digest="baseline"))
    rows, events = _window()
    monkeypatch.setattr(capture, "sleep_events", lambda _: events)
    folder = tmp_path / "windows" / "1"
    folder.mkdir(parents=True)
    (folder / "before.json").write_text(
        json.dumps(dict(automation=capture.automations(None), revision=capture.revision()))
    )
    (folder / "samples.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    (folder / "report.json").write_text("original report")
    with pytest.raises(SystemExit, match="Incompatible"):
        capture.main("watch")
    capture.main("report")
    assert (folder / "report.json").read_text() == "original report"
    assert (folder / "review-v2.json").is_file()
    review = json.loads((folder / "review-v2.json").read_text())
    assert not review["same_format"] and review["window"] == "incomplete"


def test_t21_partial_route_table_and_gaps_are_inconclusive():
    nwi = _nwi(v6=_TUN6)
    assert network_evidence(nwi, _routes().split("Internet6:")[0], _DOWN) is None
    assert network_evidence(nwi, _routes("default malformed\n"), _DOWN) is None
    rows, events = _window()
    from datetime import timedelta

    for row in rows[2:]:
        row["at"] = (datetime.fromisoformat(row["at"]) + timedelta(seconds=12)).isoformat()
    assert not _report(rows, events)["observations"]["offline_online"]


def test_t21_begin_resume_same_window_and_reject_changed_revision(tmp_path, monkeypatch):
    import json
    from scripts import m3_capture as capture

    tmp_path.chmod(0o700)
    monkeypatch.setenv("CLOSURE_HOME", str(tmp_path))
    monkeypatch.setattr(capture.sys, "platform", "darwin")
    monkeypatch.setattr(capture, "automations", lambda _: dict(count=1, digest="baseline"))
    monkeypatch.setattr(capture, "revision", lambda: "a" * 40)
    monkeypatch.setattr(capture.time, "sleep", lambda _: None)
    rows, events = _window()
    monkeypatch.setattr(capture, "sleep_events", lambda _: events)

    def feed(root):
        assert root == tmp_path
        row = next(stream, None)
        if row is None:
            raise KeyboardInterrupt
        return row

    monkeypatch.setattr(capture, "sample", feed)
    stream = iter(rows[:-2])
    capture.main("begin")
    [folder] = (tmp_path / "windows").iterdir()
    capture.main("report")
    path = folder / "report.json"
    assert json.loads(path.read_text())["window"] == "incomplete"
    stream = iter(rows[-2:])
    capture.main("watch")
    capture.main("report")
    report = json.loads(path.read_text())
    assert report["window"] == "review_required" and report["samples"] == len(rows)
    assert report["same_format"] and report["same_revision"]
    monkeypatch.setattr(capture, "revision", lambda: "b" * 40)
    with pytest.raises(SystemExit, match="Incompatible"):
        capture.main("watch")
    capture.main("report")
    report = json.loads(path.read_text())
    assert not report["same_revision"] and report["window"] == "incomplete"
    assert [json.loads(s) for s in (folder / "samples.jsonl").read_text().splitlines()] == rows
