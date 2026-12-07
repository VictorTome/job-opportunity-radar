"""Core data model shared by every source, filter and the scorer."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime

# Multipliers that convert a salary in a given period to a monthly figure.
_TO_MONTHLY = {
    "year": 1 / 12,
    "annual": 1 / 12,
    "yearly": 1 / 12,
    "month": 1.0,
    "monthly": 1.0,
    "week": 4.33,
    "weekly": 4.33,
    "day": 21.0,
    "daily": 21.0,
    "hour": 160.0,
    "hourly": 160.0,
}


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", (text or "").lower()).strip()


@dataclass
class Job:
    source: str
    source_id: str
    title: str
    company: str
    url: str
    location: str = ""
    description: str = ""
    published_at: datetime | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None  # year | month | week | day | hour
    employment_type: str = ""
    tags: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        """Stable id used for de-duplication across sources.

        The same opening is often posted on several boards, so company + title
        is the identity. Email alerts sometimes lack the company; then the
        source's own id is used instead.
        """
        if self.company.strip():
            raw = f"{_norm(self.company)}|{_norm(self.title)}"
        else:
            raw = f"{self.source}|{self.source_id}"
        return hashlib.sha1(raw.encode()).hexdigest()[:16]

    def monthly_usd_range(self) -> tuple[float, float] | None:
        """Salary range per month in USD, or None when unknown / not USD."""
        if self.salary_min is None and self.salary_max is None:
            return None
        if (self.salary_currency or "").upper() != "USD":
            return None
        period = (self.salary_period or "year").lower()
        factor = next((v for k, v in _TO_MONTHLY.items() if k in period), None)
        if factor is None:
            return None
        low = self.salary_min if self.salary_min is not None else self.salary_max
        high = self.salary_max if self.salary_max is not None else self.salary_min
        return (low * factor, high * factor)
