"""End-to-end run with fake sources and a fake Claude client."""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import yaml

from radar import cli, scoring
from radar.models import Job
from radar.store import Store

PROFILE = yaml.safe_load(Path("profile.example.yaml").read_text(encoding="utf-8"))


class FakeMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        title = kwargs["messages"][0]["content"].splitlines()[0]
        bilingual = "Support" in title
        result = {
            "track": "bilingual" if bilingual else "core",
            "archetype": "other" if bilingual else "data_engineer",
            "scores": {"role_fit": 5, "skills_match": 5, "seniority_fit": 4,
                       "domain_fit": 4, "remote_fit": 5, "growth": 4},
            "location_eligible": "yes",
            "contract_type": "contractor",
            "seniority": "mid",
            "est_monthly_usd": 5000,
            "summary_pt": "Vaga de teste.",
            "why_fit": ["Python"],
            "gaps": [],
            "red_flags": [],
        }
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input=result)])


def fake_jobs():
    now = datetime.now(UTC)
    return [
        Job("remotive", "1", "Data Engineer", "Acme", "https://a/1", "LATAM", "Python", now),
        Job("remoteok", "2", "Data Engineer", "ACME", "https://b/2", "Worldwide", "dup", now),
        Job("remotive", "3", "Support Specialist", "Beta", "https://a/3", "Brazil",
            "English and Portuguese", now),
        Job("remotive", "4", "Graphic Designer", "Gamma", "https://a/4", "Remote", "", now),
    ]


def test_scorer_forces_tool_and_caches_system():
    fake = SimpleNamespace(messages=FakeMessages())
    result = scoring.Scorer(PROFILE, client=fake).assess(fake_jobs()[0])
    call = fake.messages.calls[0]
    assert call["tool_choice"]["name"] == "record_assessment"
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert result["fit_score"] == 91 and result["grade"] == "A"
    props = call["tools"][0]["input_schema"]["properties"]
    assert "fit_score" not in props and "scores" in props


def test_fit_from_scores_and_grades():
    assert scoring.fit_from_scores({k: 5 for k in scoring.DIMENSIONS}) == 100
    assert scoring.fit_from_scores({k: 1 for k in scoring.DIMENSIONS}) == 0
    assert scoring.fit_from_scores({k: 3 for k in scoring.DIMENSIONS}) == 50
    assert scoring.fit_from_scores({"role_fit": 5}, {"role_fit": 1.0}) == 100
    assert [scoring.grade(x) for x in (90, 72, 60, 45, 10)] == ["A", "B", "C", "D", "F"]


def test_archetype_weight_in_priority():
    base = {"track": "core", "fit_score": 80, "location_eligible": "yes", "archetype": "other"}
    assert scoring.priority(base, PROFILE) == 56  # 80 * 0.7


def test_priority_weights():
    base = {"track": "core", "fit_score": 80, "location_eligible": "yes",
            "archetype": "data_engineer"}
    assert scoring.priority(base, PROFILE) == 80
    assert scoring.priority({**base, "track": "bilingual"}, PROFILE) == 48
    assert scoring.priority({**base, "location_eligible": "no"}, PROFILE) == 0


def test_full_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CI", raising=False)
    db = f"sqlite:///{tmp_path / 'radar.db'}"
    monkeypatch.setenv("DATABASE_URL", db)
    monkeypatch.setattr(cli.sources, "fetch_all", lambda cfg: (fake_jobs(), {"fake": 4}))
    fake = SimpleNamespace(messages=FakeMessages())
    monkeypatch.setattr(scoring.Scorer, "__init__", _patched_init(fake))
    monkeypatch.setattr(cli.notify, "send", lambda d: [])

    args = SimpleNamespace(dry_run=False, no_llm=False, limit=None, verbose=False)
    assert cli.cmd_run(args, PROFILE, {}) == 0

    store = Store(db)
    assert store.stats() == {"ok": 2, "off-field": 1}  # duplicate "Data Engineer" merged
    assert len(fake.messages.calls) == 2
    digest_md = next(Path("out").glob("digest-*.md")).read_text(encoding="utf-8")
    assert "Data Engineer" in digest_md and "Support Specialist" in digest_md

    # A second run finds nothing new and spends no tokens.
    assert cli.cmd_run(args, PROFILE, {}) == 0
    assert len(fake.messages.calls) == 2

    key = store.by_status("new")[0]["key"]
    assert store.set_status(key, "applied")
    assert json.loads(store.by_status("applied")[0]["assessment"])["fit_score"] == 91


def _patched_init(fake):
    original = scoring.Scorer.__init__

    def init(self, profile, client=None):
        original(self, profile, client=fake)

    return init


def test_funnel_counts_furthest_stage(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'f.db'}")
    now = datetime.now(UTC)
    for i, fit in enumerate((90, 70, 50)):
        job = Job("t", str(i), f"Data Engineer {i}", f"Co{i}", "u", "Remote", "d", now)
        store.insert(job, "ok", "core")
        store.save_assessment(job.key, "core", fit, float(fit), "{}")
    keys = [r["key"] for r in store.by_status("new")]
    k90, k70, k50 = sorted(keys, key=lambda k: -next(
        r["fit_score"] for r in store.by_status("new") if r["key"] == k))
    for status in ("applied", "interview", "rejected"):
        store.set_status(k90, status)
    store.set_status(k70, "applied")
    store.set_status(k50, "discarded")
    stages = {s["stage"]: s for s in store.funnel()["stages"]}
    assert stages["scored_relevant"]["count"] == 3
    assert stages["applied"]["count"] == 2 and stages["applied"]["avg_fit"] == 80
    assert stages["interview"]["count"] == 1 and stages["interview"]["avg_fit"] == 90
    assert stages["offer"]["count"] == 0


def test_descriptions_kept_for_strong_jobs_and_backfilled(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'd.db'}")
    now = datetime.now(UTC)
    strong = Job("t", "1", "Data Engineer", "A", "u", "Remote", "JD text", now)
    weak = Job("t", "2", "Data Analyst", "B", "u", "Remote", "JD text", now)
    for job in (strong, weak):
        store.insert(job, "ok", "core")
    store.save_assessment(strong.key, "core", 80, 80.0, "{}", keep_description=True)
    store.save_assessment(weak.key, "core", 40, 40.0, "{}")
    rows = {r["key"]: r for r in store.by_status("new")}
    assert rows[strong.key]["description"] == "JD text"
    assert rows[weak.key]["description"] is None
    assert store.keys_missing_description(60) == set()
    store.save_assessment(strong.key, "core", 80, 80.0, "{}")  # old behaviour dropped it
    assert store.keys_missing_description(60) == {strong.key}
    store.set_description(strong.key, "again")
    assert store.keys_missing_description(60) == set()
