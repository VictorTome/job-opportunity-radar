"""Open job datasets read in bulk.

open-jobs (github.com/elliottdehn/open-jobs, CC0) publishes a daily Parquet
snapshot of roughly a million open roles from many applicant-tracking systems,
already enriched with structured fields. DuckDB reads only the columns and row
groups the query needs straight from the URL, so the file is never downloaded
whole and the heavy embedding columns are skipped.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from radar.models import Job
from radar.textutil import parse_dt

log = logging.getLogger(__name__)

OPEN_JOBS_URL = "https://download.jobscream.com/open-jobs.parquet"

# Remote scopes that exclude someone living in Brazil.
BLOCKED_SCOPES = ("us-only", "us", "usa", "canada", "uk", "emea", "europe", "eu", "apac", "india")

WANTED = (
    "id", "ats", "company", "url", "title", "jd_markdown", "location", "posted_at",
    "remote", "is_remote", "remote_scope", "country_code", "salary_min_k", "salary_max_k",
    "salary_currency", "employment_type", "level",
)


def _query(source: str, columns: set[str], cfg: dict) -> tuple[str, list]:
    cols = [c for c in WANTED if c in columns]
    where, params = [], []
    if "jd_markdown" in columns:
        where.append("coalesce(jd_markdown, '') <> ''")
    if "posted_at" in columns:
        since = datetime.now(UTC).date() - timedelta(days=cfg.get("max_age_days", 14))
        where.append("try_cast(posted_at AS DATE) >= ?")
        params.append(since)
    remote_flags = [f"coalesce(try_cast({c} AS BOOLEAN), false)" for c in ("remote", "is_remote")
                    if c in columns]
    eligible = []
    if "country_code" in columns:
        eligible.append("upper(coalesce(country_code, '')) = 'BR'")
    if remote_flags:
        scope_ok = "true"
        if "remote_scope" in columns:
            placeholders = ", ".join("?" * len(BLOCKED_SCOPES))
            scope_ok = f"lower(coalesce(remote_scope, '')) NOT IN ({placeholders})"
            params.extend(BLOCKED_SCOPES)
        eligible.append(f"(({' OR '.join(remote_flags)}) AND {scope_ok})")
    if eligible:
        where.append("(" + " OR ".join(eligible) + ")")
    if cfg.get("title_pattern"):
        where.append("regexp_matches(lower(title), ?)")
        params.append(cfg["title_pattern"].lower())
    order = " ORDER BY try_cast(posted_at AS DATE) DESC" if "posted_at" in columns else ""
    sql = (
        f"SELECT {', '.join(cols)} FROM read_parquet(?)"
        + (f" WHERE {' AND '.join(where)}" if where else "")
        + order
        + f" LIMIT {int(cfg.get('max_rows', 500))}"
    )
    return sql, [source, *params]


def _num(value) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return None if value < 0 else value * 1000  # stored in thousands, -1 = unknown


def parse_open_jobs(rows: list[dict]) -> list[Job]:
    jobs = []
    for r in rows:
        country = (r.get("country_code") or "").upper()
        scope = r.get("remote_scope") or ""
        if country == "BR":
            location = f"Brazil {r.get('location') or ''}".strip()
        elif scope and scope != "unknown":
            location = scope
        else:
            location = r.get("location") or ""
        smin, smax = _num(r.get("salary_min_k")), _num(r.get("salary_max_k"))
        currency = r.get("salary_currency") or None
        jobs.append(
            Job(
                source="open_jobs",
                source_id=str(r.get("id") or r.get("url") or ""),
                title=r.get("title") or "",
                company=r.get("company") or "",
                url=r.get("url") or "",
                location=location,
                description=r.get("jd_markdown") or "",
                published_at=parse_dt(str(r["posted_at"])) if r.get("posted_at") else None,
                salary_min=smin,
                salary_max=smax,
                salary_currency=currency if (smin or smax) else None,
                salary_period="year" if (smin or smax) else None,
                employment_type=r.get("employment_type") or "",
                tags=[t for t in (r.get("ats"), r.get("level")) if t and t != "unknown"],
            )
        )
    return jobs


def fetch_open_jobs(client, cfg: dict) -> list[Job]:
    import duckdb

    source = cfg.get("url", OPEN_JOBS_URL)
    # The host rejects DuckDB's default agent; identify the radar instead.
    agent = "job-opportunity-radar/0.1 (+https://github.com/VictorTome/job-opportunity-radar)"
    con = duckdb.connect(config={"custom_user_agent": agent})
    try:
        if source.startswith("http"):
            con.execute("INSTALL httpfs; LOAD httpfs;")
            con.execute("SET http_timeout = 120000")
        described = con.execute("DESCRIBE SELECT * FROM read_parquet(?)", [source]).fetchall()
        columns = {row[0] for row in described}
        sql, params = _query(source, columns, cfg)
        cur = con.execute(sql, params)
        names = [d[0] for d in cur.description]
        rows = [dict(zip(names, values, strict=True)) for values in cur.fetchall()]
    finally:
        con.close()
    return parse_open_jobs(rows)
