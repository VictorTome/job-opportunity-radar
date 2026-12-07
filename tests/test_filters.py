from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from radar.filters import evaluate, location_ok
from radar.models import Job

PROFILE = yaml.safe_load(Path("profile.example.yaml").read_text(encoding="utf-8"))
SEARCH = PROFILE["search"]
NOW = datetime(2026, 12, 7, tzinfo=UTC)


def job(**kw) -> Job:
    base = dict(source="t", source_id="1", title="Data Engineer", company="Acme", url="u",
                location="Remote", description="Python and SQL", published_at=NOW)
    base.update(kw)
    return Job(**base)


@pytest.mark.parametrize(
    "location,ok",
    [
        ("", True),
        ("Remote", True),
        ("Worldwide", True),
        ("LATAM", True),
        ("Remote - Brazil", True),
        ("Americas", True),
        ("Remote - US", False),
        ("USA Only", False),
        ("Berlin, Germany", False),
        ("Hybrid", False),
        ("Europe", False),
        ("Remote: Latin America", True),
    ],
)
def test_location(location, ok):
    assert location_ok(location, SEARCH) is ok


def test_core_track():
    v = evaluate(job(), PROFILE, NOW)
    assert v.keep and v.track == "core"


def test_bilingual_track_outside_field():
    v = evaluate(
        job(title="Customer Success Manager", description="Fluent English and Portuguese required"),
        PROFILE,
        NOW,
    )
    assert v.keep and v.track == "bilingual"


def test_off_field_rejected():
    assert evaluate(job(title="Graphic Designer"), PROFILE, NOW).reason == "off-field"


def test_seniority_excluded():
    assert evaluate(job(title="Director of Data"), PROFILE, NOW).reason == "seniority/title"
    assert evaluate(job(title="Data Entry Clerk"), PROFILE, NOW).reason == "seniority/title"


def test_stale():
    old = job(published_at=NOW - timedelta(days=30))
    assert evaluate(old, PROFILE, NOW).reason == "stale"


def test_salary_below_minimum():
    low = job(salary_min=20000, salary_max=30000, salary_currency="USD", salary_period="year")
    assert evaluate(low, PROFILE, NOW).reason == "salary"


def test_non_usd_salary_is_not_judged():
    brl = job(salary_min=8000, salary_max=9000, salary_currency="BRL", salary_period="month")
    assert evaluate(brl, PROFILE, NOW).keep


def test_work_authorization():
    v = evaluate(job(description="Must be a U.S. citizen. Python."), PROFILE, NOW)
    assert v.reason == "work-authorization"
