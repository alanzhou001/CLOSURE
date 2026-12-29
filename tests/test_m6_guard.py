"""Guards and counterexamples for real trial and clock observation, without network."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, datetime, UTC

import pytest

from closure import chat_gateway, crew_tools, model_access
from closure.core import DomainError, digest, stamp
from scripts.m5_guard import FIXED_PROBES, totals
from scripts.m6_cases import synthetic
from scripts.m6_guard import CAP, FLASH, LIMIT, NANO, Guard, journal
from scripts import m6_idle as idle
from tests.test_m5_guard import entry


def test_t46_t48_grant_is_shared_even_for_concurrent_unknown_probes(tmp_path):
    def submit(pair):
        model, i = pair
        candidate = entry(model, i) | dict(request=FIXED_PROBES[model], trial=f"run-{i % 3}")
        try:
            journal(tmp_path, candidate)
            return True
        except DomainError as error:
            assert error.code == "BUDGET_EXCEEDED"
            return False

    with ThreadPoolExecutor(max_workers=5) as pool:
        n = sum(pool.map(submit, [(model, i) for i in range(CAP + 2) for model in (FLASH, NANO)]))
    records = journal(tmp_path)
    assert n == len(records) == 80
    assert totals(records) == dict(deepseek=40, openai=40, attempts=80, reserved_micro_usd=400000)
    assert totals(records)["reserved_micro_usd"] == LIMIT
    path = tmp_path / "attempts.jsonl"
    path.write_text(path.read_text().replace("run-0", "run-x", 1))
    with pytest.raises(DomainError, match="EVIDENCE_MISMATCH"):
        journal(tmp_path)


def test_t46_t48_only_exact_packets_are_admissible(tmp_path):
    policy = Guard(tmp_path, "attempt-test", synthetic(), lambda key: [])
    for model in (FLASH, NANO):
        payload = model_access.managed_request(chat_gateway.PROBE, model)
        assert digest(payload) == FIXED_PROBES[model]
        policy.check(payload)
        policy.admit(entry(model, 1) | dict(request=digest(payload)))
        with pytest.raises(DomainError):
            policy.check(payload | dict(private="chat"))
    clock = stamp(datetime.now(UTC) + timedelta(minutes=20))
    prompt = "Recommend which option gets the shared seat first. Weigh deadlines, priority weight and remaining work. Return just one option letter. No punctuation."
    data = dict(
        resource="conflict",
        options=[
            dict(weight=6, pending=1, until=clock, stages=["patch"], intake=["agent"], option="A"),
            dict(
                weight=2,
                pending=2,
                until=clock,
                stages=["study", "synthesis"],
                intake=["space"],
                option="B",
            ),
        ],
    )

    def packet(obj, model=FLASH):
        return model_access.managed_request(
            [dict(role="system", content=prompt), dict(role="user", content=crew_tools.compact(obj))],
            model,
        )

    policy.check(packet(data))
    policy.check(packet(data, NANO))
    with pytest.raises(DomainError):
        policy.admit(entry(NANO, 2) | dict(request=digest(packet(data, NANO))))
    for bad in (data | dict(message="must never leave"), {}, dict(options=[]), None):
        with pytest.raises(DomainError):
            policy.check(packet(bad))
    policy.admit(entry(FLASH, 2) | dict(request=digest(packet(data))))
    assert [r["purpose"] for r in journal(tmp_path)] == ["probe", "probe", "coordination"]


def test_t46_idle_must_have_uninterrupted_progress_two_clocks_and_zero_traffic():
    t = datetime.now(UTC)

    def sample(seconds):
        return dict(
            counts=[2, 2, 2, 1, 1, 1, 0],
            ticks=5 + seconds,
            monotonic_us=seconds * 1000000,
            last=seconds * 1000000,
            highest_gap_us=400000,
            pid=88,
            watermark=20,
            at=stamp(t + timedelta(seconds=seconds)),
            journal="1",
            usage="2",
        )

    start = sample(0)
    good = sample(30)
    idle.check_row(start)
    idle.check_row(good, start)
    assert idle.span(start, good) == 30
    for change in [
        dict(ticks=5),
        dict(last=0),
        dict(highest_gap_us=16000000),
        dict(journal="new"),
        dict(usage="new"),
        dict(at=sample(40)["at"]),
        dict(watermark=19),
        dict(pid=99),
        dict(counts=[2, 2, 2, 1, 1, 1, 1]),
        dict(counts=[2, 2, 0, 1, 1, 1, 0]),
        sample(120),
    ]:
        with pytest.raises(RuntimeError):
            idle.check_row(good | change, start)
    assert idle.span(start, good | dict(at=sample(99999)["at"])) == 30 < idle.DAY
    assert idle.span(start, sample(99999) | dict(at=good["at"])) == 30
