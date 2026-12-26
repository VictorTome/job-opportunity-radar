"""Registry of job sources. Each fetcher takes (httpx.Client, source_config)."""

from __future__ import annotations

import logging

import httpx

from radar.models import Job
from radar.sources import ats, boards, datasets, email_alerts

log = logging.getLogger(__name__)

FETCHERS = {
    "remotive": boards.fetch_remotive,
    "remoteok": boards.fetch_remoteok,
    "himalayas": boards.fetch_himalayas,
    "weworkremotely": boards.fetch_wwr,
    "greenhouse": ats.fetch_greenhouse,
    "lever": ats.fetch_lever,
    "ashby": ats.fetch_ashby,
    "open_jobs": datasets.fetch_open_jobs,
    "email_alerts": email_alerts.fetch_email_alerts,
}

USER_AGENT = "job-opportunity-radar/0.1 (+https://github.com/VictorTome/job-opportunity-radar)"


def make_client() -> httpx.Client:
    return httpx.Client(
        timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT}
    )


def fetch_all(sources_cfg: dict, client: httpx.Client | None = None) -> tuple[list[Job], dict]:
    """Run every enabled source. A failing source is logged and skipped."""
    client = client or make_client()
    jobs: list[Job] = []
    counts: dict[str, int | str] = {}
    for name, cfg in sources_cfg.items():
        cfg = cfg or {}
        if not cfg.get("enabled", True):
            continue
        fetcher = FETCHERS.get(name)
        if fetcher is None:
            log.warning("unknown source %s", name)
            continue
        try:
            found = fetcher(client, cfg)
            counts[name] = len(found)
            jobs.extend(found)
        except Exception as exc:  # one bad source must not stop the run
            counts[name] = f"error: {type(exc).__name__}"
            # The message (status code, URL) holds no job data, so it is safe in public logs.
            log.warning("source %s failed: %s: %s", name, type(exc).__name__, str(exc)[:300])
    return jobs, counts
