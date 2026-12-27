"""Browser-only fixture. No outside provider, no test mode in production code."""

import json
import os
from pathlib import Path
from urllib.parse import urlparse

import httpx
import uvicorn

from closure.api import create_app
from closure.local import lifecycle
from closure.service import open_kernel
from tests.test_m4_connections import data, frames, setup_gateway


async def respond(req):
    body = json.loads(req.content)
    assert "tools" not in body
    return httpx.Response(200, content=data(frames()))


def main():
    if os.environ.get("CLOSURE_E2E") != "1" or not os.environ["CLOSURE_SCHEMA"].startswith("e2e_"):
        raise RuntimeError("Requires the temporary browser database")
    kernel = open_kernel()
    setup_gateway(kernel, Path(os.environ["CLOSURE_HOME"]), callback=respond, scope="owner-chat")
    app = create_app(kernel)
    app.router.lifespan_context = lifecycle(kernel, False)
    uvicorn.run(app, host="127.0.0.1", port=urlparse(kernel.settings.origin).port, access_log=False)


if __name__ == "__main__":
    main()
