"""Every test gets its own empty runtime folder and database; tracing is off.

The environment is set before clearmatch is imported, because config reads it at import time.
"""
import os
import tempfile

os.environ["CLEARMATCH_RUNTIME_DIR"] = tempfile.mkdtemp(prefix="clearmatch-test-")
os.environ["LANGSMITH_TRACING"] = "false"

import pytest  # noqa: E402

from clearmatch import config, db  # noqa: E402


@pytest.fixture
def fresh_db():
    config.KILL_FILE.unlink(missing_ok=True)
    db.init_db(reset=True)
    yield
    config.KILL_FILE.unlink(missing_ok=True)
