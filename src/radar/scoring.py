"""LLM assessment of each pre-filtered job with Claude.

One call per job with a forced tool call, so the answer is always valid JSON.
The system prompt (instructions + candidate profile) is marked for prompt
caching, so repeated calls in a run reuse it instead of paying for it again.
"""

from __future__ import annotations

import json

import yaml

from radar.filters import BILINGUAL, CORE
from radar.models import Job
from radar.textutil import truncate

DEFAULT_MODEL = "claude-haiku-5-5"

# Each dimension is rated 1-5 by the model; the weighted average becomes the
# 0-100 fit score in code, so weights can be tuned without re-prompting.
DIMENSIONS = {
    "role_fit": "Title and responsibilities versus the candidate's target roles.",
    "skills_match": "Required stack versus the candidate's strong and working skills.",
    "seniority_fit": "Expected level versus the candidate (mid-level, senior acceptable).",
    "domain_fit": "Relevance of the business domain to the candidate's experience.",
    "remote_fit": "Hireable from Brazil, timezone overlap and contract model.",
    "growth": "Career value: international exposure, modern data/AI work, company quality.",
}
DEFAULT_WEIGHTS = {
    "role_fit": 0.25,
    "skills_match": 0.25,
    "seniority_fit": 0.15,
    "domain_fit": 0.10,
    "remote_fit": 0.15,
    "growth": 0.10,
}
ARCHETYPES = [
    "data_engineer",
    "analytics_engineer",
    "ai_automation_engineer",
    "data_analyst_bi",
    "ops_logistics_analytics",
    "other",
]
GRADES = ((85, "A"), (70, "B"), (55, "C"), (40, "D"), (0, "F"))

ASSESSMENT_TOOL = {
    "name": "record_assessment",
    "description": "Record how well one job posting fits the candidate.",
    "input_schema": {
        "type": "object",
        "properties": {
            "track": {
                "type": "string",
                "enum": [CORE, BILINGUAL, "irrelevant"],
                "description": "core = within the candidate's field; bilingual = outside "
                "the field but requires English + Portuguese; irrelevant = neither.",
            },
            "archetype": {"type": "string", "enum": ARCHETYPES},
            "scores": {
                "type": "object",
                "description": "Rate each dimension from 1 (poor) to 5 (excellent).",
                "properties": {
                    k: {"type": "integer", "minimum": 1, "maximum": 5, "description": v}
                    for k, v in DIMENSIONS.items()
                },
                "required": list(DIMENSIONS),
            },
            "location_eligible": {
                "type": "string",
                "enum": ["yes", "no", "unclear"],
                "description": "Can someone living in Brazil be hired for this role?",
            },
            "contract_type": {
                "type": "string",
                "enum": ["contractor", "employee_eor", "employee_local", "unknown"],
            },
            "seniority": {"type": "string", "description": "junior | mid | senior | lead"},
            "est_monthly_usd": {
                "type": ["number", "null"],
                "description": "Best estimate of monthly pay in USD, null if no basis.",
            },
            "summary_pt": {
                "type": "string",
                "description": "One sentence in Brazilian Portuguese: what the role is.",
            },
            "why_fit": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
            "gaps": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
            "red_flags": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
        },
        "required": [
            "track",
            "archetype",
            "scores",
            "location_eligible",
            "contract_type",
            "seniority",
            "est_monthly_usd",
            "summary_pt",
            "why_fit",
            "gaps",
            "red_flags",
        ],
    },
}

SYSTEM_PROMPT = """You screen job postings for one candidate who wants an \
international remote role. Judge each posting strictly against the profile below.

Rate every dimension in `scores` from 1 to 5:
5 = excellent match, 4 = good with a learnable gap, 3 = possible stretch,
2 = weak, 1 = clear mismatch. Pick the closest archetype for the role.
Be skeptical: do not inflate ratings. If the posting says or clearly implies that
candidates must live in a country other than Brazil, location_eligible is "no".
A citizenship or work-authorization requirement alone does not make it "no":
record it in red_flags instead. Never lower a rating because of salary; just
report est_monthly_usd.
If the description is only a short snippet, score from the title and context and
say so in gaps.

Candidate profile (YAML):
{profile}
"""


class Scorer:
    def __init__(self, profile: dict, client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self.client = client
        scoring = profile.get("scoring", {})
        self.model = scoring.get("model", DEFAULT_MODEL)
        self.max_chars = scoring.get("max_description_chars", 6000)
        self.weights = {**DEFAULT_WEIGHTS, **scoring.get("weights", {})}
        profile_yaml = yaml.safe_dump(
            {"candidate": profile.get("candidate", {}), "search": _public_search(profile)},
            allow_unicode=True,
            sort_keys=False,
        )
        self.system = [
            {
                "type": "text",
                "text": SYSTEM_PROMPT.format(profile=profile_yaml),
                "cache_control": {"type": "ephemeral"},
            }
        ]

    def assess(self, job: Job) -> dict:
        posting = (
            f"Title: {job.title}\nCompany: {job.company or 'unknown'}\n"
            f"Location: {job.location or 'not stated'}\n"
            f"Employment type: {job.employment_type or 'not stated'}\n"
            f"Source: {job.source}\n\n"
            f"Description:\n{truncate(job.description, self.max_chars)}"
        )
        message = self.client.messages.create(
            model=self.model,
            max_tokens=700,
            system=self.system,
            tools=[ASSESSMENT_TOOL],
            tool_choice={"type": "tool", "name": ASSESSMENT_TOOL["name"]},
            messages=[{"role": "user", "content": posting}],
        )
        for block in message.content:
            if getattr(block, "type", None) == "tool_use":
                return add_fit(dict(block.input), self.weights)
        raise ValueError("model did not return an assessment")


def fit_from_scores(scores: dict, weights: dict | None = None) -> int:
    """Weighted 1-5 ratings mapped to 0-100. Missing ratings count as 1."""
    weights = weights or DEFAULT_WEIGHTS
    total = sum(weights.values()) or 1.0
    avg = sum(w * float(scores.get(k, 1)) for k, w in weights.items()) / total
    return round((min(max(avg, 1.0), 5.0) - 1) / 4 * 100)


def grade(fit: float) -> str:
    return next(letter for floor, letter in GRADES if fit >= floor)


def add_fit(assessment: dict, weights: dict | None = None) -> dict:
    """Attach the computed fit_score and letter grade to a model assessment."""
    fit = fit_from_scores(assessment.get("scores") or {}, weights)
    return {**assessment, "fit_score": fit, "grade": grade(fit)}


def _public_search(profile: dict) -> dict:
    """The parts of the search config that help the model judge a posting."""
    search = profile.get("search", {})
    keys = ("contract_types", "target_roles")
    return {k: search[k] for k in keys if k in search}


def priority(assessment: dict, profile: dict) -> float:
    """Single ranking number: fit score weighted by track, zeroed if ineligible."""
    if assessment.get("track") == "irrelevant" or assessment.get("location_eligible") == "no":
        return 0.0
    weights = profile.get("scoring", {})
    weight = (
        weights.get("bilingual_weight", 0.6)
        if assessment.get("track") == BILINGUAL
        else weights.get("core_weight", 1.0)
    )
    archetype_weights = weights.get("archetype_weights", {})
    weight *= archetype_weights.get(assessment.get("archetype", "other"), 1.0)
    score = float(assessment.get("fit_score", 0)) * weight
    if assessment.get("location_eligible") == "unclear":
        score *= weights.get("unclear_location_weight", 0.85)
    return round(score, 1)


def dumps(assessment: dict) -> str:
    return json.dumps(assessment, ensure_ascii=False)
