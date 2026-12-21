from __future__ import annotations

import sqlite3
from pathlib import Path


def stored(database: Path) -> list[tuple[int, str, str, str | None, str]]:
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        rows = connection.execute(
            "SELECT id, name, code, class_name, desired_state FROM strategies ORDER BY id"
        ).fetchall()
    finally:
        connection.close()
    return [(int(row[0]), str(row[1]), str(row[2] or ""), row[3], str(row[4] or "")) for row in rows]
