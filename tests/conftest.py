import os
from urllib.parse import urlsplit

import pytest

from rolewatch.database import Database


@pytest.fixture
def db(tmp_path):
    dsn = os.getenv("TEST_DATABASE_URL", "")
    if dsn and urlsplit(dsn).path != "/roles_test":
        raise ValueError("Use an isolated roles_test database")
    db = Database(dsn, tmp_path)
    try:
        if dsn:
            with db.tx() as tx:
                tx.execute("DELETE FROM rw_source")
        yield db
    finally:
        db.close()
