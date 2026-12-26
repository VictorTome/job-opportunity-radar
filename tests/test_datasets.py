from datetime import UTC, datetime, timedelta

import duckdb

from radar.sources import datasets


def make_parquet(path):
    today = datetime.now(UTC).date()
    old = today - timedelta(days=60)
    con = duckdb.connect()
    con.execute(
        """
        CREATE TABLE t AS SELECT * FROM (VALUES
          ('1','greenhouse','Acme','https://a/1','Senior Data Engineer','## Python', 'Remote',
           CAST(? AS DATE), true, 'global', '', 120, 150, 'USD', 'full_time', 'senior'),
          ('2','lever','Beta','https://b/2','Data Engineer','## SQL', 'New York',
           CAST(? AS DATE), true, 'us-only', 'US', -1, -1, '', 'full_time', 'mid'),
          ('3','ashby','Gamma','https://c/3','Analytics Engineer','## dbt', 'São Paulo',
           CAST(? AS DATE), false, 'unknown', 'BR', -1, -1, '', 'full_time', 'mid'),
          ('4','ashby','Delta','https://d/4','Graphic Designer','## Figma', 'Remote',
           CAST(? AS DATE), true, 'global', '', -1, -1, '', 'full_time', 'mid'),
          ('5','ashby','Eps','https://e/5','Data Analyst','## SQL', 'Remote',
           CAST(? AS DATE), true, 'global', '', -1, -1, '', 'full_time', 'mid'),
          ('6','ashby','Zeta','https://f/6','Data Analyst','', 'Remote',
           CAST(? AS DATE), true, 'global', '', -1, -1, '', 'full_time', 'mid')
        ) AS v(id, ats, company, url, title, jd_markdown, location, posted_at, remote,
               remote_scope, country_code, salary_min_k, salary_max_k, salary_currency,
               employment_type, level)
        """,
        [today, today, today, today, old, today],
    )
    con.execute(f"COPY t TO '{path}' (FORMAT parquet)")
    con.close()


def test_open_jobs_filters_in_query(tmp_path):
    path = str(tmp_path / "open-jobs.parquet")
    make_parquet(path)
    cfg = {"url": path, "max_age_days": 14, "title_pattern": "data|analytics"}
    jobs = {j.company: j for j in datasets.fetch_open_jobs(None, cfg)}
    # kept: global remote (Acme) and Brazil-based (Gamma)
    # dropped: us-only, off-title, stale, empty description
    assert set(jobs) == {"Acme", "Gamma"}
    assert jobs["Acme"].location == "global"
    assert jobs["Acme"].monthly_usd_range() == (10000, 12500)
    assert jobs["Gamma"].location.startswith("Brazil")
    assert jobs["Gamma"].salary_min is None
    assert jobs["Acme"].source == "open_jobs" and jobs["Acme"].description == "## Python"


def test_query_adapts_to_missing_columns():
    sql, params = datasets._query("x.parquet", {"title", "url", "company"}, {})
    assert "remote_scope" not in sql and "posted_at" not in sql
    assert params == ["x.parquet"]
