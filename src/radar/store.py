"""Persistence. SQLite for local runs and tests, Postgres (e.g. Neon) in CI.

Every job ever seen is stored, including rejected ones, so nothing is fetched
into the LLM twice. The `status` column is the application tracker.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from radar.models import Job

STATUSES = ("new", "shortlisted", "applied", "interview", "offer", "rejected", "discarded")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT,
    title TEXT NOT NULL,
    company TEXT,
    url TEXT,
    location TEXT,
    published_at TEXT,
    first_seen TEXT NOT NULL,
    salary_monthly_min REAL,
    salary_monthly_max REAL,
    prefilter TEXT NOT NULL,
    hint_track TEXT,
    description TEXT,
    track TEXT,
    fit_score INTEGER,
    priority REAL,
    assessment TEXT,
    scored_at TEXT,
    notified_at TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    status_updated_at TEXT
)
"""

COLUMNS = (
    "key, source, source_id, title, company, url, location, published_at, first_seen, "
    "salary_monthly_min, salary_monthly_max, prefilter, hint_track, description"
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, url: str = "sqlite:///radar.db"):
        if url.startswith(("postgres://", "postgresql://")):
            import psycopg
            from psycopg.rows import dict_row

            self.conn = psycopg.connect(url, autocommit=True, row_factory=dict_row)
            self.ph = "%s"
        else:
            path = url.removeprefix("sqlite:///") or ":memory:"
            self.conn = sqlite3.connect(path)
            self.conn.row_factory = sqlite3.Row
            self.ph = "?"
        self._exec(SCHEMA)

    def _exec(self, sql: str, params: tuple = ()):
        cur = self.conn.cursor()
        cur.execute(sql.replace("?", self.ph), params)
        if self.ph == "?":
            self.conn.commit()
        return cur

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in self._exec(sql, params).fetchall()]

    def known_keys(self) -> set[str]:
        return {r["key"] for r in self._rows("SELECT key FROM jobs")}

    def insert(self, job: Job, prefilter: str, hint_track: str = "") -> None:
        salary = job.monthly_usd_range() or (None, None)
        placeholders = ", ".join("?" * 14)
        self._exec(
            f"INSERT INTO jobs ({COLUMNS}) VALUES ({placeholders}) ON CONFLICT (key) DO NOTHING",
            (
                job.key,
                job.source,
                job.source_id,
                job.title,
                job.company,
                job.url,
                job.location,
                job.published_at.isoformat() if job.published_at else None,
                _now(),
                salary[0],
                salary[1],
                prefilter,
                hint_track,
                job.description if prefilter == "ok" else None,
            ),
        )

    def unscored(self, limit: int) -> list[dict]:
        return self._rows(
            "SELECT * FROM jobs WHERE prefilter = 'ok' AND scored_at IS NULL "
            "ORDER BY hint_track = 'core' DESC, published_at DESC LIMIT ?",
            (limit,),
        )

    def save_assessment(self, key: str, track: str, fit: int, prio: float, raw: str) -> None:
        self._exec(
            "UPDATE jobs SET track = ?, fit_score = ?, priority = ?, assessment = ?, "
            "scored_at = ?, description = NULL WHERE key = ?",
            (track, fit, prio, raw, _now(), key),
        )

    def to_notify(self, min_fit_core: int, min_fit_bilingual: int) -> list[dict]:
        """Unsent jobs above each track's bar, best first (priority already weights tracks)."""
        return self._rows(
            "SELECT * FROM jobs WHERE scored_at IS NOT NULL AND notified_at IS NULL "
            "AND priority > 0 AND ((track = 'core' AND fit_score >= ?) "
            "OR (track = 'bilingual' AND fit_score >= ?)) ORDER BY priority DESC",
            (min_fit_core, min_fit_bilingual),
        )

    def mark_notified(self, keys: list[str]) -> None:
        now = _now()
        for key in keys:
            self._exec("UPDATE jobs SET notified_at = ? WHERE key = ?", (now, key))

    def set_status(self, key: str, status: str) -> bool:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        cur = self._exec(
            "UPDATE jobs SET status = ?, status_updated_at = ? WHERE key = ?",
            (status, _now(), key),
        )
        return cur.rowcount > 0

    def by_status(self, status: str) -> list[dict]:
        return self._rows(
            "SELECT * FROM jobs WHERE status = ? ORDER BY priority DESC", (status,)
        )

    def stats(self) -> dict:
        rows = self._rows("SELECT prefilter, COUNT(*) AS n FROM jobs GROUP BY prefilter")
        return {r["prefilter"]: r["n"] for r in rows}
