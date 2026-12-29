"""Local service lifecycle. The only application transport is loopback."""

import os
from pathlib import Path
from urllib.parse import urlparse

from .db import connect, migrate
from .kernel import Kernel, Settings


def home():
    path = Path(os.environ.get("CLOSURE_HOME", ".local")).resolve()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.stat().st_mode & 0o077:
        raise ValueError("CLOSURE_HOME must be a private directory (0700)")
    return path


def origin():
    url = os.getenv("CLOSURE_ORIGIN", "http://127.0.0.1:8640")
    parsed = urlparse(url)
    if parsed.hostname != "127.0.0.1" or not parsed.port or url != f"http://127.0.0.1:{parsed.port}":
        raise ValueError("Use http://127.0.0.1 with an explicit port")
    return url


def open_kernel():
    path = home()
    url = os.environ["CLOSURE_URL"]
    schema = os.getenv("CLOSURE_SCHEMA", "public")
    engine = connect(url, schema)
    from .healthlog import mark, backoff
    import time
    from sqlalchemy.exc import OperationalError

    for attempt in range(6):
        try:
            with engine.connect() as c:
                c.exec_driver_sql("SELECT 1")
            mark("database_ready")
            if schema != "public":
                with engine.begin() as c:
                    c.exec_driver_sql(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            migrate(engine)
            mark("migration_complete")
            break
        except OperationalError:
            if os.getenv("CLOSURE_M3") != "1" or attempt == 5:
                raise
            delay = backoff(attempt)
            mark("database_backoff", delay)
            time.sleep(delay)
    k = Kernel(
        engine,
        Settings(
            files=path / "files",
            receiver=path / "receiver",
            origin=origin(),
            legacy_dispatch=os.getenv("CLOSURE_LEGACY_DISPATCH") == "1",
            portfolio_quick=os.getenv("CLOSURE_PORTFOLIO_QUICK") == "1",
        ),
    )
    k.settings.m4 = os.getenv("CLOSURE_M4") == "1"
    if k.settings.m4 and os.getenv("CLOSURE_M2_POLICY"):
        raise ValueError("Cannot mix M2 pilot credentials and the M4 workbench")
    if k.settings.m4 and (policy := os.getenv("CLOSURE_M4_POLICY")):
        from .chat_gateway import Gateway

        try:
            k.settings.chat = Gateway(policy, os.environ["CLOSURE_M4_DEEPSEEK_FILE"])
        except Exception:
            raise ValueError("Invalid M4 policy or credential reference") from None
    if k.settings.m4 and not k.settings.chat:
        from .model_access import Vault

        k.settings.models = Vault(path / "model-keys")
        if manifest := os.getenv("CLOSURE_ENGINEERING_CASE"):
            from .code_case import lock

            k.settings.engineering = lock(manifest)
    if policy := os.getenv("CLOSURE_M2_POLICY"):
        from . import gateway, providers

        k.settings.permits = gateway.load_policy(policy)
        keys = {name: os.getenv("CLOSURE_" + name.upper() + "_FILE") for name in gateway.MODELS}
        if any(keys.values()):
            k.settings.transport = providers.Transport(
                keys, Path(policy).parent / "m2-paid.jsonl", policy
            )
        k.atomic(gateway.activate)
    if os.getenv("CLOSURE_M3") == "1":
        from .schedule import activate

        k.atomic(activate)
    return k


def serve(auto=False):
    import uvicorn

    from .api import create_app

    k = open_kernel()
    app = create_app(k)
    from .local import lifecycle

    app.router.lifespan_context = lifecycle(k, auto)
    uvicorn.run(
        app, host="127.0.0.1", port=urlparse(origin()).port, access_log=False, timeout_graceful_shutdown=2
    )
