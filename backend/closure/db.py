import re
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from .contract import ROOT


def connect(url, schema="public"):
    if not re.fullmatch("[a-z][a-z_0-9]{0,61}", schema):
        raise ValueError("invalid namespace")
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("A PostgreSQL psycopg URL is required")
    return create_engine(url, pool_pre_ping=True, connect_args={"options": f"-c search_path={schema}"})


def migrate(engine, down=False):
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.begin() as c:
        c.exec_driver_sql("SELECT pg_advisory_xact_lock(hashtext(current_schema()::text), 30003)")
        cfg.attributes["connection"] = c
        if down:
            command.downgrade(cfg, "base")
        else:
            command.upgrade(cfg, "head")
