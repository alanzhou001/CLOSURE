import os
import uuid
import pytest
from sqlalchemy import create_engine


@pytest.fixture
def database():
    from closure.db import connect, migrate

    url = os.environ["CLOSURE_TEST_URL"]
    name = "closure_test_" + uuid.uuid4().hex
    admin = create_engine(url)
    with admin.begin() as c:
        c.exec_driver_sql(f"create schema {name}")
    e = connect(url, name)
    try:
        migrate(e)
        yield e
    finally:
        e.dispose()
        with admin.begin() as c:
            c.exec_driver_sql(f"drop schema {name} cascade")
        admin.dispose()


@pytest.fixture
def kernel(database, tmp_path):
    from closure.kernel import Kernel, Settings

    return Kernel(database, Settings(files=tmp_path / "files", receiver=tmp_path / "receiver"))
