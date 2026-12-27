"""Bounded on-device records. No requests or credentials."""

import json, os, logging
from contextlib import closing
from logging.handlers import RotatingFileHandler
from .core import stamp


def mark(stage, delay=0):
    if os.getenv("CLOSURE_M3") != "1":
        return
    from .service import home

    try:
        path = home() / "health.jsonl"
        if path.is_symlink():
            return
        with closing(RotatingFileHandler(path, maxBytes=256 * 1024, backupCount=3)) as out:
            msg = json.dumps(dict(at=stamp(), pid=os.getpid(), stage=stage, delay=delay))
            out.emit(logging.makeLogRecord(dict(msg=msg)))
    except OSError:
        logging.warning("Health log unavailable")


def backoff(failures):
    return min(30, 2 ** min(failures, 5))
