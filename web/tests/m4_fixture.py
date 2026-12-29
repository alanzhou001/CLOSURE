"""Browser-only fixture. No outside provider, no test mode in production code."""

import asyncio
import json
import re
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import httpx
import uvicorn

from closure.api import create_app
from closure.model_access import Vault
from closure.local import lifecycle
from closure.service import open_kernel
from tests.test_m4_connections import data, frames, setup_gateway


async def respond(req):
    body = json.loads(req.content)
    assert "tools" not in body
    messages = body["messages"]
    text = messages[-1]["content"]
    from closure.planner_gateway import PROMPT, WORK_PROMPT
    if messages[0]["content"] == WORK_PROMPT:
        from closure.crew_tools import METHODS
        goal=json.loads(text)
        assert 'CHAT_ALONE' not in text
        doc=dict(kind='proposal',project_name=goal['project_name'] or '分组变动',
                 limit=goal['maximum'],note='分别计算和解释。',criteria=[],tasks=[])
        for i,method in enumerate(('compare','synthesis')):
            criterion='C'+str(1+i)
            doc['criteria'].append(dict(key=criterion,text=METHODS[method]))
            doc['tasks'].append(dict(key='AB'[i],objective=goal['goal'],method=method,executor='assigned',
                                     depends_on=['A'] if i else [],covers=[criterion]))
        return httpx.Response(200,content=data(frames(json.dumps(doc,ensure_ascii=False),model=body["model"])))
    if text.startswith('{') and '"options":' in text:
        return httpx.Response(200, content=data(frames("A",model=body["model"])))
    if text.startswith('{') and ('"allowed":' in text or '"receipt":' in text):
        item=json.loads(text)
        if "allowed" in item:
            answer=item["allowed"]
        else:
            from tests.test_teamwork import offline_observations
            answer=dict(receipt=item['receipt'],value=item['value'],**offline_observations(item),
                        finding="首组变化为 "+item['value']+"，以已核对表格为准。"+item["feedback"])
            if item['method']=='study' or any(ref['method']=='study' for ref in item['evidence'].get('references',[])):
                answer['finding']='错标 YH 为北方长度。'
            if os.getenv('CLOSURE_TEAM_ENTRY')=='retry' and item['method']=='synthesis' and not item['feedback']:
                # A real trial confused a missing pair with a completely empty group.
                answer['signals']=['empty','up/full']
        return httpx.Response(200,content=data(frames(json.dumps(answer,ensure_ascii=False),model=body["model"])))
    if text.startswith('只回复更正后的分组列'):
        name=re.search(r'分组列改为 ([a-z0-9_]+)',str(messages))[1]
        return httpx.Response(200,content=data(frames(name,model=body["model"])))
    if messages[0]["content"] == PROMPT:
        assert "PRIVATE_OTHER" not in text
        from tests.test_m4_planning import plan_answer

        answer=json.dumps(plan_answer(json.loads(text)),ensure_ascii=False)
        return httpx.Response(200,content=data(frames(answer,model=body["model"])))
    if text == "Stream this slowly":
        return httpx.Response(200, stream=SlowStream())
    if text.startswith("Turn 3."):
        users = [m["content"] for m in messages if m["role"] == "user"]
        assert len(users) == 3 and "marker.txt" in users[0] and "MAPLE" in users[0]
        b = re.search(r"B=([0-9]+)", users[0])[1]
        a = re.search(r"replace A with ([0-9]+)", users[1])[1]
        answer = f"A={a}, B={b}, file=marker.txt, marker=MAPLE, source=Turn 2: replace A with {a}."
        return httpx.Response(200, content=data(frames(answer)))
    if text.startswith("Turn 2."):
        await asyncio.sleep(1.0)
    return httpx.Response(200, content=data(frames(model=body["model"])))


class SlowStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        chunks = list(frames("Partial"))
        yield b"data: " + json.dumps(chunks[0]).encode() + b"\n\n"
        await asyncio.sleep(15)
        yield data(chunks[1:])


def main():
    if os.environ.get("CLOSURE_E2E") != "1" or not os.environ["CLOSURE_SCHEMA"].startswith("e2e_"):
        raise RuntimeError("Requires the temporary browser database")
    kernel = open_kernel()
    root = Path(os.environ["CLOSURE_HOME"])
    portfolio = sys.argv[1:] == ["portfolio"]
    auto = portfolio or sys.argv[1:] == ["models-auto"]
    if auto or sys.argv[1:] == ["models"]:
        kernel.settings.models = Vault(
            root.resolve() / "model-keys",
            transport=httpx.MockTransport(respond),
            prompt=lambda p: "private-fixture-credential-" + p,
        )
    else:
        setup_gateway(kernel, root, callback=respond, scope="owner-chat")
    if portfolio:
        from closure import engineering
        from scripts.m6_cases import synthetic
        from tests.portfolio_transport import host, simulate

        kernel.settings.engineering = synthetic()["engineering"]["case"]
        from closure import model_access
        from closure.core import uid
        for provider in model_access.PROVIDERS:
            kernel.settings.models.add(provider, uid(), lambda:None)
        kernel.settings.models.transport = simulate([])
        engineering.host = host
    app = create_app(kernel)
    app.router.lifespan_context = lifecycle(kernel, auto)
    uvicorn.run(app, host="127.0.0.1", port=urlparse(kernel.settings.origin).port, access_log=False)


if __name__ == "__main__":
    main()
