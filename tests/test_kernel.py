from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from closure.core import DomainError, uid


def capability(alias):
    return dict(
        capability_id=None,
        alias=alias,
        kind="runtime",
        config_ref="deterministic.csv",
        enabled=True,
        mode="simulated",
    )


def test_t02_idempotency_and_conflict(kernel):
    key = uid()
    start = Barrier(2)

    def post(_):
        start.wait(timeout=10)
        return kernel.command("capability.configure", capability("csv"), key=key)

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(post, range(2))
    assert a == b
    assert len(kernel.rows("capabilities")) == 1
    assert [e["type"] for e in kernel.events()] == ["capability.changed"]
    with pytest.raises(DomainError) as err:
        kernel.command("capability.configure", capability("csv2"), key=key)
    assert err.value.code == "IDEMPOTENCY_CONFLICT"
    assert len(kernel.events()) == 1


def test_t02_rollback_and_preview(kernel):
    p = capability("fixture")
    assert kernel.command("capability.configure", p, preview=True)["valid"]
    assert not kernel.rows("capabilities") and not kernel.events()

    def interrupt():
        raise RuntimeError("injected after outbox")

    kernel.settings.hooks["before_commit"] = interrupt
    with pytest.raises(RuntimeError, match="injected after outbox"):
        kernel.command("capability.configure", p)
    kernel.settings.hooks.clear()
    assert not kernel.rows("capabilities") and not kernel.events()
    with kernel.engine.connect() as c:
        for table in ("commands", "events", "outbox"):
            assert c.exec_driver_sql("select count(*) from " + table).scalar() == 0
