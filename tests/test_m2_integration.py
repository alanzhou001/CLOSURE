"""Offline real Worker API and deterministic fake providers."""

from closure import gateway, stages
from tests.test_m2_gateway import enable, permit
from tests.m2_exercise import model_check
from closure.providers import SAMPLES


def test_t16_t19_fixed_inputs_review_and_usage(kernel, tmp_path):
    enable(kernel, permit(kernel), permit(kernel, provider="openai", credential_env="OPENAI_API_KEY"))

    def send(rule, op, fields):
        vals = fields["values"]
        if op == "call":
            assert vals == SAMPLES["v1"]
        return gateway.Reply(
            dict(
                available=True, answer={"n": len(vals), "sum": sum(vals), "mean": sum(vals) / len(vals)}
            ),
            30,
            16,
        )

    kernel.settings.transport = send
    result, binding = model_check(kernel)
    assert len(set(binding["agents"].values())) == 2
    assert all(o["calculation"]["status"] == "succeeded" for o in result.values()), result
    assert len(kernel.rows("_m2_calls")) == 6
    assert all(c["data"]["state"] == "confirmed" for c in kernel.rows("_m2_calls"))
    assert len(kernel.rows("_charges")) == 2
    status = kernel.atomic(stages.status)
    assert status["deepseek"] == status["openai"] == "available"
    assert status["mcp"] == "unavailable"
    from tests.test_export import owner, lines
    from closure import export

    _, actor = owner(kernel)
    for mode in ("simulated", "live"):
        dest = tmp_path / mode
        export.write(kernel, actor, binding["project"], dest, mode=mode)
        records = lines(dest / "decisions.jsonl")
        assert len(records) == (2 if mode == "live" else 0)
        assert all(r["mode"] == mode for r in records)
