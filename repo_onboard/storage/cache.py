import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any


class ReportCache:
    def __init__(self, database: Path, ttl_seconds: int) -> None:
        self.database = database
        self.ttl_seconds = ttl_seconds

    def initialize(self) -> None:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS reports (
                    cache_key TEXT PRIMARY KEY,
                    created_at REAL NOT NULL,
                    payload TEXT NOT NULL
                )"""
            )
            connection.commit()

    def get(self, key: str) -> dict[str, Any] | None:
        if self.ttl_seconds == 0:
            return None
        with closing(sqlite3.connect(self.database)) as connection:
            row = connection.execute(
                "SELECT payload FROM reports WHERE cache_key = ? AND created_at >= ?",
                (key, time.time() - self.ttl_seconds),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key: str, payload: dict[str, Any]) -> None:
        if self.ttl_seconds == 0:
            return
        now = time.time()
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("DELETE FROM reports WHERE created_at < ?", (now - self.ttl_seconds,))
            connection.execute(
                """INSERT INTO reports VALUES (?, ?, ?)
                   ON CONFLICT(cache_key) DO UPDATE SET
                   created_at = excluded.created_at, payload = excluded.payload""",
                (key, now, json.dumps(payload)),
            )
