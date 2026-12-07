"""Company career pages hosted on Greenhouse, Lever and Ashby.

These applicant-tracking systems publish every company's open roles through a
public JSON endpoint. The list of companies to watch lives in sources.yaml.
"""

from __future__ import annotations

import logging

import httpx

from radar.models import Job
from radar.textutil import parse_dt, strip_html

log = logging.getLogger(__name__)

GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
LEVER_URL = "https://api.lever.co/v0/postings/{board}"
ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/{board}"


def parse_greenhouse(data: dict, board: str) -> list[Job]:
    return [
        Job(
            source="greenhouse",
            source_id=f"{board}:{j.get('id')}",
            title=j.get("title", ""),
            company=j.get("company_name") or board,
            url=j.get("absolute_url", ""),
            location=(j.get("location") or {}).get("name", ""),
            description=strip_html(j.get("content")),
            published_at=parse_dt(j.get("first_published") or j.get("updated_at")),
        )
        for j in data.get("jobs", [])
    ]


def _lever_period(interval: str | None) -> str:
    interval = (interval or "").lower()
    for period in ("year", "month", "week", "day", "hour"):
        if period in interval:
            return period
    return "year"


def parse_lever(data: list, board: str) -> list[Job]:
    jobs = []
    for j in data:
        cats = j.get("categories") or {}
        salary = j.get("salaryRange") or {}
        workplace = j.get("workplaceType") or ""
        location = cats.get("location") or ""
        jobs.append(
            Job(
                source="lever",
                source_id=f"{board}:{j.get('id')}",
                title=j.get("text", ""),
                company=board,
                url=j.get("hostedUrl") or j.get("applyUrl", ""),
                location=f"{workplace}: {location}" if workplace else location,
                description=j.get("descriptionPlain") or strip_html(j.get("description")),
                published_at=parse_dt(j.get("createdAt")),
                salary_min=salary.get("min"),
                salary_max=salary.get("max"),
                salary_currency=salary.get("currency"),
                salary_period=_lever_period(salary.get("interval")) if salary else None,
                employment_type=cats.get("commitment") or "",
                tags=[cats["team"]] if cats.get("team") else [],
            )
        )
    return jobs


def parse_ashby(data: dict, board: str) -> list[Job]:
    jobs = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        comp = j.get("compensation") or {}
        summary = comp.get("scrapeableCompensationSalarySummary") or comp.get(
            "compensationTierSummary"
        )
        workplace = j.get("workplaceType") or ""
        location = j.get("location") or ""
        description = j.get("descriptionPlain") or strip_html(j.get("descriptionHtml"))
        if summary:
            description += f"\n\nCompensation: {summary}"
        jobs.append(
            Job(
                source="ashby",
                source_id=f"{board}:{j.get('id') or j.get('jobUrl')}",
                title=j.get("title", ""),
                company=board,
                url=j.get("jobUrl") or j.get("applyUrl", ""),
                location=f"{workplace}: {location}" if workplace else location,
                description=description,
                published_at=parse_dt(j.get("publishedAt")),
                employment_type=j.get("employmentType") or "",
            )
        )
    return jobs


def _fetch_boards(client, boards, url_tpl, parser, params=None) -> list[Job]:
    jobs: list[Job] = []
    for board in boards or []:
        try:
            resp = client.get(url_tpl.format(board=board), params=params)
            resp.raise_for_status()
            jobs.extend(parser(resp.json(), board))
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("board %s unavailable (%s)", board, type(exc).__name__)
    return jobs


def fetch_greenhouse(client: httpx.Client, cfg: dict) -> list[Job]:
    return _fetch_boards(
        client, cfg.get("boards"), GREENHOUSE_URL, parse_greenhouse, {"content": "true"}
    )


def fetch_lever(client: httpx.Client, cfg: dict) -> list[Job]:
    return _fetch_boards(client, cfg.get("boards"), LEVER_URL, parse_lever, {"mode": "json"})


def fetch_ashby(client: httpx.Client, cfg: dict) -> list[Job]:
    return _fetch_boards(
        client, cfg.get("boards"), ASHBY_URL, parse_ashby, {"includeCompensation": "true"}
    )
