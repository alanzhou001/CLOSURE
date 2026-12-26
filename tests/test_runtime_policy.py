"""Runtime policy tests. Integration tests exercise the same code in PostgreSQL transactions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest


@pytest.mark.parametrize(
    ("priority", "waiting", "until", "expected"),
    [
        (50, 6600, None, 61 * 600),
        (60, 0, None, 60 * 600),
        (0, 12000, None, 20 * 600),
        (0, 100000, None, 20 * 600),
        (58, 1200, 8 * 3600, 70 * 600),
        (60, 5400, None, 69 * 600),
        (100, 12000, 86400, 130 * 600),
        (100, 12000, 86401, 120 * 600),
        (10, -1, 0, 10 * 600),
        (10, 1, -1, 10 * 600 + 1),
    ],
)
def test_t08_sorting_uses_exact_seconds(priority, waiting, until, expected):
    from closure.decision import score

    now = datetime(2026, 1, 2, tzinfo=UTC)
    deadline = None if until is None else now + timedelta(seconds=until)
    result = score(priority, waiting, now, deadline)
    assert result["score600"] == expected
    assert result["score"] == expected / 600
    assert result["wait_bonus"] == min(12000, max(waiting, 0)) / 600
    assert result["eligible_wait_seconds"] == max(waiting, 0)
    assert result["deadline_bonus"] == (10 if until is not None and 0 < until <= 86400 else 0)


def test_t08_protected_budget_cannot_be_spent_twice():
    from closure.budget import available

    account = {"limit_amount": 10, "settled": 0, "reserved": 0, "earmarked": 4, "frozen": False}
    assert available(account) == 6
    assert available(account, protected=4) == 4
    account["settled"] = 6
    assert available(account) == 0
    assert available(account, protected=4) == 4
    account.update(reserved=4, earmarked=0)
    assert available(account) == 0
    assert available(account, protected=0) == 0
    account.update(reserved=0, settled=9, earmarked=1)
    assert available(account) == 0
    assert available(account, protected=1) == 1
    account.update(earmarked=0)
    assert available(account) == 1
    account.update(settled=11, frozen=True)
    assert available(account) == 0


def test_t10_simulator_records_each_delivery_even_when_key_reused(tmp_path):
    """A downstream de-duplicator must not conceal duplicate sends in gateway tests."""
    from closure.simulator import Receiver

    directory = tmp_path / "receiver"
    intent = str(uuid4())
    attempt = str(uuid4())
    digest = sha256(b"approved").hexdigest()

    def deliver(_):
        return Receiver(directory).receive(intent, attempt, digest)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(deliver, range(10)))
    assert len({result["id"] for result in results}) == 10
    restarted = Receiver(directory)
    assert len(restarted.receipts(intent)) == 10
    assert not restarted.receipts(str(uuid4()))
    assert all(restarted.verify(receipt, intent, attempt, digest) for receipt in results)
    assert not restarted.verify(results[0], intent, str(uuid4()), digest)
    assert not restarted.verify(results[0], intent, attempt, "0" * 64)
    assert not restarted.verify(dict(results[0], sha256="0" * 64), intent, attempt, digest)
