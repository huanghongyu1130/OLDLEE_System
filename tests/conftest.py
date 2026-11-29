import os
import tempfile

os.environ["DATABASE_URL"] = "postgresql+psycopg://oldlee:oldlee@localhost:5433/oldlee_test"
os.environ["ADMIN_PASSWORD"] = "test-admin"
os.environ["UPLOAD_DIR"] = tempfile.mkdtemp()
os.environ["DEFAULT_MATERIALS"] = "0"  # 測試自己建包材

import pytest  # noqa: E402

from app import models  # noqa: E402,F401
from app.db import Base, SessionLocal, engine  # noqa: E402


@pytest.fixture()
def db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    s = SessionLocal()
    yield s
    s.close()
