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
    from closure.planner_gateway import PROMPT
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
    auto = sys.argv[1:] == ["models-auto"]
    if auto or sys.argv[1:] == ["models"]:
        kernel.settings.models = Vault(
            root.resolve() / "model-keys",
            transport=httpx.MockTransport(respond),
            prompt=lambda p: "private-fixture-credential-" + p,
        )
    else:
        setup_gateway(kernel, root, callback=respond, scope="owner-chat")
    app = create_app(kernel)
    app.router.lifespan_context = lifecycle(kernel, auto)
    uvicorn.run(app, host="127.0.0.1", port=urlparse(kernel.settings.origin).port, access_log=False)


if __name__ == "__main__":
    main()
