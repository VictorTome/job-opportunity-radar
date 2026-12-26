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

# Every status change is appended here, so the funnel can be measured even after
# a job moves on (e.g. applied -> interview -> rejected).
EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_events (
    key TEXT NOT NULL,
    status TEXT NOT NULL,
    at TEXT NOT NULL
)
"""

# Application packets drafted for the best jobs, and private candidate documents
# (the résumé lives in the database, not in this public repository).
APPLICATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS applications (
    key TEXT PRIMARY KEY,
    packet TEXT NOT NULL,
    issues TEXT NOT NULL,
    model TEXT,
    created_at TEXT NOT NULL,
    delivered_at TEXT
)
"""
DOCUMENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS candidate_documents (
    kind TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

# Funnel stages in order; reaching a later stage implies the earlier ones.
STAGES = ("shortlisted", "applied", "interview", "offer")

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
        self._exec(EVENTS_SCHEMA)
        self._exec(APPLICATIONS_SCHEMA)
        self._exec(DOCUMENTS_SCHEMA)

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

    def save_assessment(
        self, key: str, track: str, fit: int, prio: float, raw: str, keep_description: bool = False
    ) -> None:
        """Store the assessment. The description is kept only for jobs worth applying to,
        because the application writer needs it; the rest is dropped to keep the table small."""
        description = "" if keep_description else "description = NULL, "
        self._exec(
            "UPDATE jobs SET track = ?, fit_score = ?, priority = ?, assessment = ?, "
            f"{description}scored_at = ? WHERE key = ?",
            (track, fit, prio, raw, _now(), key),
        )

    def keys_missing_description(self, min_priority: float) -> set[str]:
        rows = self._rows(
            "SELECT key FROM jobs WHERE priority >= ? AND description IS NULL", (min_priority,)
        )
        return {r["key"] for r in rows}

    def set_description(self, key: str, description: str) -> None:
        self._exec("UPDATE jobs SET description = ? WHERE key = ?", (description, key))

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
        now = _now()
        cur = self._exec(
            "UPDATE jobs SET status = ?, status_updated_at = ? WHERE key = ?",
            (status, now, key),
        )
        if cur.rowcount > 0:
            self._exec(
                "INSERT INTO job_events (key, status, at) VALUES (?, ?, ?)", (key, status, now)
            )
            return True
        return False

    def get_document(self, kind: str) -> str | None:
        rows = self._rows("SELECT content FROM candidate_documents WHERE kind = ?", (kind,))
        return rows[0]["content"] if rows else None

    def put_document(self, kind: str, content: str) -> None:
        self._exec(
            "INSERT INTO candidate_documents (kind, content, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (kind) DO UPDATE SET content = excluded.content, "
            "updated_at = excluded.updated_at",
            (kind, content, _now()),
        )

    def to_prepare(self, limit: int, min_fit: int) -> list[dict]:
        """Best open jobs in the main track that have a description and no packet yet."""
        return self._rows(
            "SELECT * FROM jobs WHERE scored_at IS NOT NULL AND priority > 0 "
            "AND track = 'core' AND fit_score >= ? AND status IN ('new', 'shortlisted') "
            "AND description IS NOT NULL AND description <> '' "
            "AND key NOT IN (SELECT key FROM applications) "
            "ORDER BY priority DESC LIMIT ?",
            (min_fit, limit),
        )

    def save_packet(self, key: str, packet: str, issues: str, model: str) -> None:
        self._exec(
            "INSERT INTO applications (key, packet, issues, model, created_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (key) DO NOTHING",
            (key, packet, issues, model, _now()),
        )

    def undelivered_packets(self) -> list[dict]:
        return self._rows(
            "SELECT a.*, j.title, j.company, j.url, j.fit_score, j.priority FROM applications a "
            "JOIN jobs j ON j.key = a.key WHERE a.delivered_at IS NULL ORDER BY j.priority DESC"
        )

    def funnel(self) -> dict:
        """Counts per funnel stage plus the average fit score at each stage.

        A job counts for every stage up to the furthest one it reached, so
        conversion rates stay meaningful after rejections.
        """
        rows = self._rows(
            "SELECT j.key, j.fit_score, e.status FROM jobs j "
            "JOIN job_events e ON e.key = j.key"
        )
        reached: dict[str, int] = {}
        fit: dict[str, int | None] = {}
        for r in rows:
            fit[r["key"]] = r["fit_score"]
            if r["status"] in STAGES:
                reached[r["key"]] = max(reached.get(r["key"], -1), STAGES.index(r["status"]))
        relevant = self._rows(
            "SELECT COUNT(*) AS n, AVG(fit_score) AS avg FROM jobs WHERE priority > 0"
        )[0]
        stages = [{"stage": "scored_relevant", "count": relevant["n"], "avg_fit": relevant["avg"]}]
        for i, stage in enumerate(STAGES):
            keys = [k for k, s in reached.items() if s >= i]
            scores = [fit[k] for k in keys if fit.get(k) is not None]
            stages.append(
                {
                    "stage": stage,
                    "count": len(keys),
                    "avg_fit": sum(scores) / len(scores) if scores else None,
                }
            )
        return {"stages": stages}

    def by_status(self, status: str) -> list[dict]:
        return self._rows(
            "SELECT * FROM jobs WHERE status = ? ORDER BY priority DESC", (status,)
        )

    def stats(self) -> dict:
        rows = self._rows("SELECT prefilter, COUNT(*) AS n FROM jobs GROUP BY prefilter")
        return {r["prefilter"]: r["n"] for r in rows}
