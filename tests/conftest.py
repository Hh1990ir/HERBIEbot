"""Shared test bootstrap.

Runs before any test module is imported, so ``app.core.config.settings`` is
initialised with offline test values even when the developer's local ``.env``
contains real cloud AI keys or points at the live ``herby.db``.
"""

import os
import tempfile
from pathlib import Path

os.environ["STARTUP_BROADCAST_ENABLED"] = "false"
os.environ["SHUTDOWN_BROADCAST_ENABLED"] = "false"
os.environ["OLLAMA_ENABLED"] = "false"
# Keep tests fully offline even when the developer's .env has real cloud keys.
os.environ["NVIDIA_ENABLED"] = "false"
os.environ["OPENCODE_ENABLED"] = "false"
os.environ["OPENAI_API_KEY"] = ""
os.environ["DASHBOARD_SECRET"] = "test-secret"

# Never write test rows into the live database: always use a fresh temp DB.
_TEST_DIR = Path(tempfile.mkdtemp(prefix="herby_test_runtime_"))
_TEST_DB = _TEST_DIR / "test.db"
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TEST_DB.as_posix()}"

# Create the schema in the temp database once, before any test runs.
from sqlalchemy import create_engine  # noqa: E402

import app.models  # noqa: E402,F401  (register all mappers)
from app.models.base import Base  # noqa: E402

_sync_engine = create_engine(f"sqlite:///{_TEST_DB.as_posix()}")
Base.metadata.create_all(_sync_engine)
_sync_engine.dispose()

# Never write test outbox/bridge state into the live data/ and logs/ folders.
os.environ["EITAA_BRIDGE_STATE_FILE"] = str(_TEST_DIR / "state.json")
os.environ["EITAA_BRIDGE_MAP_FILE"] = str(_TEST_DIR / "map.json")
os.environ["EITAA_BRIDGE_CURSORS_FILE"] = str(_TEST_DIR / "cursors.json")
os.environ["EITAA_BRIDGE_OUTBOX_DIR"] = str(_TEST_DIR / "outbox")
os.environ["EITAA_BRIDGE_OUTBOX_RESULTS_DIR"] = str(_TEST_DIR / "outbox_results")
os.environ["HERBY_SENT_LOG"] = str(_TEST_DIR / "sent.jsonl")
os.environ["EITAA_BRIDGE_LOG_FILE"] = str(_TEST_DIR / "bridge.log")
