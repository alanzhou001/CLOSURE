"""T47. Same owner snapshot, exact metering and a single action list."""

from closure import decision, runner
from tests.test_api import pair
from tests.test_signals import shared, choose
from tests.test_teamwork import read


def report(owner):
    r = owner.get("portfolio")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def test_t47_single_cut_consistency_and_deduplicated_conflict(kernel, tmp_path, monkeypatch):
    k = kernel
    a, calls, secret, projects, p = shared(k, tmp_path, monkeypatch)
    with pair(k) as owner:
        view = report(owner)
        assert secret not in str(view)
        s = owner.get("snapshot?limit=2").json()
        assert view["watermark"] == s["as_of_cursor"] == s["portfolio"]["watermark"]
        assert s["portfolio"]["queue"] == view["queue"]
        assert len(view["todos"]) == 1 and view["todos"][0]["id"] == p["signal_id"]
        assert {t["project_id"] for t in view["queue"]} == {r["project_id"] for r in projects}
        assert all("等待你确认放行" in t["why"] for t in view["queue"])
        assert sum(h["calls"] for h in view["holds"]) == 4
        assert sum(h["micro"] for h in view["holds"]) == 20000
        assert len(view["usage"]) == 2 and all(r["project_id"] is None for r in view["usage"])
        choose(k, a, p)
        assert not any(t["kind"] == "signals" for t in report(owner)["todos"])
        choose(k, a, p, projects[0]["project_id"])
        assert not report(owner)["todos"]
        [one] = k.atomic(decision.schedule)
        next_view = report(owner)
        by_id = {q["task_id"]: q for q in next_view["queue"]}
        other = projects[1]["task_ids"][0]
        assert one["data"]["task_id"] in by_id[other]["blocked_by"]
        assert other in by_id[one["data"]["task_id"]]["blocks"]
        assert "专家占用" in by_id[other]["why"]
        assert sum(x["used"] for x in next_view["capacity"] if x["key"].startswith("identity/")) == 1
        from tests.test_m4_apply import loopback

        origin = k.settings.origin
        with loopback(k):
            runner.tick(k, True)
        k.settings.origin = origin
        done = report(owner)
        assert len(done["todos"]) == 2 and {t["title"] for t in done["todos"]} == {"验收成果"}
        assert len(done["usage"]) == len(calls) == 6
        for app in projects:
            d = read(k, a, app["intake_id"])["delivery"]
            items = [v for v in done["usage"] if v["project_id"] == app["project_id"]]
            assert (
                len(items) == d["calls"] == 2
                and sum(v["estimated"] for v in items) == d["estimated_micro"]
            )
            assert sum(v["reserved"] for v in items) == d["committed_micro"]
        owner.cookies.clear()
        assert owner.get("portfolio").status_code == 401


def test_t47_unknown_is_not_zero_or_repriced(kernel, tmp_path, monkeypatch):
    k = kernel
    shared(k, tmp_path, monkeypatch)

    def missing(tx):
        first = tx.all("turns")[0]
        tx.touch(first)["data"].update(input_tokens=None, output_tokens=None, actual_micro_usd=None)
        return first["id"]

    ident = k.atomic(missing)
    with pair(k) as owner:
        meter = next(t for t in report(owner)["usage"] if t["turn_id"] == ident)
        assert all(meter[k] is None for k in ("input_tokens", "output_tokens", "micro", "estimated"))
        assert meter["reserved"] == 5000


def test_t47_no_cross_version_fallback(kernel):
    with pair(kernel) as owner:
        assert owner.get("portfolio").status_code in (401, 403, 501)
        assert "portfolio" not in owner.get("snapshot").json()
