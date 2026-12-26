from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import yaml

from radar import apply, cli
from radar.models import Job
from radar.store import Store

PROFILE = yaml.safe_load(Path("profile.example.yaml").read_text(encoding="utf-8"))

PACKET = {
    "language": "en", "headline": "Data Engineer", "summary": "Builds pipelines.",
    "highlights": ["Built SLA Dash", "Daily ETL", "Data quality gates"],
    "keywords_matched": ["Python"], "keywords_missing": ["Spark"],
    "cover_letter": "I build data products.", "screening_answers": [],
}


class FakeMessages:
    """Drafts always succeed; the first review flags a claim, later ones pass."""

    def __init__(self, reviews):
        self.reviews = list(reviews)
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        name = kw["tool_choice"]["name"]
        if name == "record_application_packet":
            data = dict(PACKET)
        else:
            data = {"unsupported_claims": self.reviews.pop(0)}
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input=data)])


def writer(reviews):
    fake = SimpleNamespace(messages=FakeMessages(reviews))
    return apply.Writer(PROFILE, "RESUME TEXT", client=fake), fake.messages


def test_redrafts_once_when_review_flags_claims():
    w, msgs = writer([["Claims 10 years of Spark"], []])
    packet, issues = w.prepare({"title": "Data Engineer", "description": "Spark, Python"})
    names = [c["tool_choice"]["name"] for c in msgs.calls]
    assert names == ["record_application_packet", "record_review"] * 2
    assert "Claims 10 years of Spark" in msgs.calls[2]["messages"][0]["content"]
    assert issues == [] and packet["headline"] == "Data Engineer"
    assert "RESUME TEXT" in msgs.calls[0]["system"][0]["text"]


def test_keeps_flags_when_second_review_still_fails():
    w, msgs = writer([["bad"], ["still bad"]])
    _, issues = w.prepare({"title": "X", "description": "Y"})
    assert issues == ["still bad"] and len(msgs.calls) == 4
    md = apply.packet_markdown({"title": "X", "url": "u"}, PACKET, issues)
    assert "Check before sending" in md and "still bad" in md


def test_store_selects_and_records_packets(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'a.db'}")
    now = datetime.now(UTC)
    good = Job("t", "1", "Data Engineer", "A", "u", "Remote", "JD", now)
    low = Job("t", "2", "Data Analyst", "B", "u", "Remote", "JD", now)
    for job in (good, low):
        store.insert(job, "ok", "core")
    store.save_assessment(good.key, "core", 80, 80.0, "{}", keep_description=True)
    store.save_assessment(low.key, "core", 50, 50.0, "{}", keep_description=True)
    assert [r["key"] for r in store.to_prepare(5, 70)] == [good.key]
    store.save_packet(good.key, "{}", "[]", "m")
    assert store.to_prepare(5, 70) == []
    assert [r["key"] for r in store.undelivered_packets()] == [good.key]
    store.put_document("resume_en", "v1")
    store.put_document("resume_en", "v2")
    assert store.get_document("resume_en") == "v2"


def test_prepare_command_skips_without_resume(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'p.db'}")
    assert cli.cmd_prepare(SimpleNamespace(top=None), PROFILE, {}) == 0
    assert "no résumé" in capsys.readouterr().out


def test_falls_back_when_model_rejects_forced_tool():
    class Picky(FakeMessages):
        def create(self, **kw):
            if kw["tool_choice"]["type"] == "tool":
                raise RuntimeError("400 tool_choice: type tool not supported for this model")
            return super().create(**{**kw, "tool_choice": {"name": kw["tools"][0]["name"]}})

    fake = SimpleNamespace(messages=Picky([[]]))
    w = apply.Writer(PROFILE, "RESUME", client=fake)
    packet, issues = w.prepare({"title": "X", "description": "Y"})
    assert packet["headline"] == "Data Engineer" and issues == [] and w.force_tool is False
    assert "Respond only by calling" in fake.messages.calls[-1]["messages"][0]["content"]


def test_retries_incomplete_tool_answers():
    class Flaky(FakeMessages):
        def __init__(self):
            super().__init__([[]])
            self.drafts = 0

        def create(self, **kw):
            if kw["tool_choice"]["name"] == "record_application_packet":
                self.drafts += 1
                if self.drafts == 1:  # first answer cut short
                    self.calls.append(kw)
                    data = {"headline": "only"}
                    return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input=data)])
            return super().create(**kw)

    fake = SimpleNamespace(messages=Flaky())
    packet, _ = apply.Writer(PROFILE, "R", client=fake).prepare({"title": "X", "description": "Y"})
    assert packet["cover_letter"] and fake.messages.drafts == 2


def test_rejects_wrong_field_types():
    assert apply._invalid_fields({**PACKET, "highlights": "<invoke/>"}, apply.PACKET_TOOL[
        "input_schema"]) == ["highlights"]
    assert apply._invalid_fields(PACKET, apply.PACKET_TOOL["input_schema"]) == []
