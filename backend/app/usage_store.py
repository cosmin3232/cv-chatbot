"""Today's billed inference requests and uploads, kept in SQLite so a restart cannot reset the limits."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class UsageStore:
    def __init__(self, path: Path):
        self.path = path

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS inference_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    visitor TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    gpu_seconds REAL NOT NULL,
                    dollars REAL NOT NULL DEFAULT 0
                )
            """)
            # Databases created before Claude support lack the last column.
            columns = [row[1] for row in connection.execute("PRAGMA table_info(inference_usage)")]
            if "dollars" not in columns:
                connection.execute("ALTER TABLE inference_usage ADD COLUMN dollars REAL NOT NULL DEFAULT 0")
            connection.execute("CREATE INDEX IF NOT EXISTS usage_by_day ON inference_usage(day)")

    def used_today(self, visitor: str, kind: str) -> tuple[int, int, float, float]:
        """Return this visitor's and everyone's requests of one kind, and everyone's GPU seconds and dollars."""
        with closing(self._connect()) as connection:
            return connection.execute("""
                SELECT COUNT(CASE WHEN visitor = ? AND kind = ? THEN 1 END),
                       COUNT(CASE WHEN kind = ? THEN 1 END),
                       COALESCE(SUM(gpu_seconds), 0), COALESCE(SUM(dollars), 0)
                FROM inference_usage WHERE day = ?
            """, (visitor, kind, kind, today())).fetchone()

    def start(self, visitor: str, kind: str, gpu_seconds: float = 0, dollars: float = 0) -> int:
        """Charge the maximum first: a crash then leaves too much recorded, never too little."""
        day = today()
        with closing(self._connect()) as connection, connection:
            # Earlier days are no longer needed, and they contain visitor addresses.
            connection.execute("DELETE FROM inference_usage WHERE day < ?", (day,))
            return connection.execute(
                "INSERT INTO inference_usage (day, visitor, kind, gpu_seconds, dollars) VALUES (?, ?, ?, ?, ?)",
                (day, visitor, kind, gpu_seconds, dollars)).lastrowid

    def finish(self, usage_id: int, gpu_seconds: float = 0, dollars: float = 0):
        with closing(self._connect()) as connection, connection:
            connection.execute("UPDATE inference_usage SET gpu_seconds = ?, dollars = ? WHERE id = ?",
                               (gpu_seconds, dollars, usage_id))
