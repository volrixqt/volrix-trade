import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing

from alembic.config import Config
from alembic.script import ScriptDirectory


def migrate(directory, revision):
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "backend/alembic.ini", "upgrade", revision],
        env={**os.environ, "DATA_DIR": str(directory)},
        check=True,
    )


def test_fresh_install(tmp_path):
    migrate(tmp_path, "head")
    config = Config("backend/alembic.ini")
    config.set_main_option("path_separator", "os")
    head = ScriptDirectory.from_config(config).get_current_head()
    with closing(sqlite3.connect(tmp_path / "volrix.db")) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (head,)
        for table in ("broker_accounts", "strategies"):
            ddl = db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
            assert "AUTOINCREMENT" in ddl.upper()


def test_calendar_upgrade_keeps_custom_hours(tmp_path):
    migrate(tmp_path, "0031")
    saved = {
        "NSE_FO": {"sessions": [{"start": "09:15", "end": "15:40"}]},
        "BSE_FO": {"sessions": [{"start": "09:15", "end": "15:20"}]},
    }
    with closing(sqlite3.connect(tmp_path / "volrix.db")) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
            ("market_hours", json.dumps(saved)),
        )
        db.commit()
    migrate(tmp_path, "0032")
    with closing(sqlite3.connect(tmp_path / "volrix.db")) as db:
        row = db.execute("SELECT value FROM settings WHERE key = 'market_hours'").fetchone()
    hours = json.loads(row[0])
    assert hours["NSE_FO"]["sessions"][0]["end"] == "15:45"
    assert hours["BSE_FO"] == saved["BSE_FO"]
