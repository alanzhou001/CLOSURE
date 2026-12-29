"""T48 local doubles. No CLI process and no route to a provider."""

import json
import httpx
from closure import chat_gateway, code_case, engineering, crew_tools
from closure.core import uid
from tests.test_teamwork import offline_observations, data, frames


def host(case, method, plan, messages, *, active, send, audit, grant):
    kind = code_case.HOSTS[method]
    assert active() and case["hosts"][kind]["executable"] == "/unused/" + kind and len(grant) == 64
    value = send()
    audit.update(
        host=kind,
        status="succeeded",
        probe="available",
        version="1.2.3",
        calls=1,
        binary=case["hosts"][kind]["sha256"],
        reply=engineering._sha(value),
        resumable=False,
        bridge=dict(completed=True, error=None),
    )
    return value


def simulate(requests):
    async def reply(req):
        p = json.loads(req.content)
        requests.append(p)
        messages = p["messages"]
        if messages == chat_gateway.PROBE:
            answer = "OK"
        else:
            item = json.loads(messages[-1]["content"])
            if "options" in item:
                answer = max(item["options"], key=lambda x: x["weight"])["option"]
            elif "allowed" in item:
                answer = crew_tools.compact(item["allowed"])
            elif messages[0]["content"] == engineering.PATCH:
                assert item["source"] == "def scale(x):\n    return x - 1\n"
                answer = crew_tools.compact(
                    dict(source="def scale(x):\n    return x * 2\n", reason="整数双倍。")
                )
            elif messages[0]["content"] == engineering.REVIEW:
                answer = crew_tools.compact(
                    dict(verdict="approve", patch=item["patch"], reason="核对负数边界。")
                )
            else:
                answer = crew_tools.compact(
                    dict(
                        value=item["value"],
                        receipt=item["receipt"],
                        finding="以每组复核记录为准。",
                        **offline_observations(item),
                    )
                )
        completion = "synthetic-" + uid()
        return httpx.Response(
            200, content=data(x | dict(id=completion) for x in frames(answer, model=p["model"]))
        )

    return httpx.MockTransport(reply)
