"""Remote-job boards with public feeds: Remotive, RemoteOK, Himalayas, We Work Remotely.

Each board has a pure ``parse_*`` function (tested against fixtures) and a
``fetch_*`` function that does the HTTP call. All four boards ask to be
credited and linked back to; the digest keeps the original URL and source.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

import httpx

from radar.models import Job
from radar.textutil import parse_dt, strip_html

# --- Remotive ---------------------------------------------------------------
# One unfiltered request per run: the API asks for at most 4 requests per day.
REMOTIVE_URL = "https://remotive.com/api/remote-jobs"


def parse_remotive(data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobs", []):
        jobs.append(
            Job(
                source="remotive",
                source_id=str(j.get("id", "")),
                title=j.get("title", ""),
                company=j.get("company_name", ""),
                url=j.get("url", ""),
                location=j.get("candidate_required_location") or "",
                description=strip_html(j.get("description"))
                + (f"\n\nSalary: {j['salary']}" if j.get("salary") else ""),
                published_at=parse_dt(j.get("publication_date")),
                employment_type=j.get("job_type") or "",
                tags=[j["category"]] if j.get("category") else [],
            )
        )
    return jobs


def fetch_remotive(client: httpx.Client, cfg: dict) -> list[Job]:
    resp = client.get(REMOTIVE_URL)
    resp.raise_for_status()
    return parse_remotive(resp.json())


# --- RemoteOK ---------------------------------------------------------------
REMOTEOK_URL = "https://remoteok.com/api"


def parse_remoteok(data: list) -> list[Job]:
    jobs = []
    for j in data:
        if not isinstance(j, dict) or not j.get("position"):
            continue  # the first element is a legal notice
        smin, smax = j.get("salary_min") or None, j.get("salary_max") or None
        jobs.append(
            Job(
                source="remoteok",
                source_id=str(j.get("id", "")),
                title=j.get("position", ""),
                company=j.get("company", ""),
                url=j.get("url") or j.get("apply_url", ""),
                location=j.get("location") or "",
                description=strip_html(j.get("description")),
                published_at=parse_dt(j.get("date") or j.get("epoch")),
                salary_min=smin,
                salary_max=smax,
                salary_currency="USD" if (smin or smax) else None,
                salary_period="year" if (smin or smax) else None,
                tags=list(j.get("tags") or []),
            )
        )
    return jobs


def fetch_remoteok(client: httpx.Client, cfg: dict) -> list[Job]:
    resp = client.get(REMOTEOK_URL)
    resp.raise_for_status()
    return parse_remoteok(resp.json())


# --- Himalayas --------------------------------------------------------------
# The search endpoint supports country=Brazil, which keeps only jobs open to
# candidates in Brazil. One page per query keeps us well inside the keyless limit.
HIMALAYAS_SEARCH_URL = "https://himalayas.app/jobs/api/search"


def parse_himalayas(data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobs", []):
        restrictions = j.get("locationRestrictions") or []
        jobs.append(
            Job(
                source="himalayas",
                source_id=str(j.get("guid") or j.get("applicationLink", "")),
                title=j.get("title", ""),
                company=j.get("companyName", ""),
                url=j.get("applicationLink") or j.get("guid", ""),
                location=", ".join(restrictions) if restrictions else "Worldwide",
                description=strip_html(j.get("description") or j.get("excerpt")),
                published_at=parse_dt(j.get("pubDate")),
                salary_min=j.get("minSalary"),
                salary_max=j.get("maxSalary"),
                salary_currency=j.get("currency"),
                salary_period=j.get("salaryPeriod") or "year",
                employment_type=j.get("employmentType") or "",
                tags=list(j.get("categories") or []),
            )
        )
    return jobs


def fetch_himalayas(client: httpx.Client, cfg: dict) -> list[Job]:
    jobs: list[Job] = []
    for query in cfg.get("queries", ["data engineer"]):
        params = {"q": query, "country": cfg.get("country", "Brazil"), "sort": "recent"}
        resp = client.get(HIMALAYAS_SEARCH_URL, params=params)
        if resp.status_code == 429:
            break  # shared keyless allowance exhausted; try again next run
        resp.raise_for_status()
        jobs.extend(parse_himalayas(resp.json()))
    return jobs


# --- We Work Remotely (RSS) -------------------------------------------------
WWR_URL = "https://weworkremotely.com/remote-jobs.rss"


def parse_wwr(xml_text: str) -> list[Job]:
    root = ET.fromstring(xml_text)
    jobs = []
    for item in root.iter("item"):
        raw_title = (item.findtext("title") or "").strip()
        company, _, title = raw_title.partition(":")
        if not title:
            company, title = "", raw_title
        jobs.append(
            Job(
                source="weworkremotely",
                source_id=(item.findtext("guid") or item.findtext("link") or "").strip(),
                title=title.strip(),
                company=company.strip(),
                url=(item.findtext("link") or "").strip(),
                location=(item.findtext("region") or "").strip(),
                description=strip_html(item.findtext("description")),
                published_at=parse_dt(item.findtext("pubDate")),
                employment_type=(item.findtext("type") or "").strip(),
                tags=[(item.findtext("category") or "").strip()],
            )
        )
    return jobs


def fetch_wwr(client: httpx.Client, cfg: dict) -> list[Job]:
    resp = client.get(WWR_URL)
    resp.raise_for_status()
    return parse_wwr(resp.text)
