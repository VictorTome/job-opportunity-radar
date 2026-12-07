"""Deterministic pre-filter. It runs before the LLM so tokens are only spent
on jobs that could plausibly fit: right field, open to Brazil, recent, paid enough.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from radar.models import Job

CORE = "core"
BILINGUAL = "bilingual"

_ONSITE = re.compile(r"\b(hybrid|on-?site|in-office|in office)\b", re.I)
# Words that carry no location information once removed.
_FILLER = re.compile(r"\b(remote|fully|100%|anywhere in|work from home|wfh|only|first)\b", re.I)


@dataclass
class Verdict:
    keep: bool
    reason: str = "ok"
    track: str = ""


def _any_word(words: list[str], text: str) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(w.lower())}(?!\w)", text) for w in words)


def location_ok(location: str, search: dict) -> bool:
    loc = (location or "").lower().strip()
    if not loc:
        return True  # unknown: let the LLM read the description
    allow = [w.lower() for w in search.get("location_allow", [])]
    if _any_word(allow, loc):
        return True
    if _ONSITE.search(loc):
        return False
    leftover = re.sub(r"[^\w]+", " ", _FILLER.sub(" ", loc)).strip()
    return leftover == ""  # plain "Remote" passes; "Remote - US" does not


def evaluate(job: Job, profile: dict, now: datetime | None = None) -> Verdict:
    search = profile.get("search", {})
    now = now or datetime.now(UTC)
    title = job.title.lower()
    text = f"{title}\n{job.description.lower()}"

    if _any_word(search.get("exclude_title_keywords", []), title):
        return Verdict(False, "seniority/title")

    if job.published_at and job.published_at < now - timedelta(
        days=search.get("max_age_days", 14)
    ):
        return Verdict(False, "stale")

    if not location_ok(job.location, search):
        return Verdict(False, "location")

    for pattern in search.get("reject_description_patterns", []):
        if re.search(pattern, text, re.I):
            return Verdict(False, "work-authorization")

    salary = job.monthly_usd_range()
    if salary and salary[1] < search.get("min_monthly_usd", 0):
        return Verdict(False, "salary")

    if _any_word(search.get("core_title_keywords", []), title):
        return Verdict(True, track=CORE)
    if _any_word(search.get("bilingual_keywords", []), text):
        return Verdict(True, track=BILINGUAL)
    return Verdict(False, "off-field")
