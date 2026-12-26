"""Application packets for the best jobs: drafted by one Claude call, checked by another.

For each shortlisted job the writer produces a tailored headline and summary, résumé
highlights that mirror the job's wording, a short cover letter, answers to likely
screening questions and the keywords matched or missing. A second call reviews the
packet against the résumé and lists any claim the résumé does not support; the packet
is redrafted once with that feedback. Nothing is ever submitted: the packet is for the
candidate to review and send.
"""

from __future__ import annotations

import json

import yaml

from radar.textutil import truncate

DEFAULT_MODEL = "claude-sonnet-5-5"

PACKET_TOOL = {
    "name": "record_application_packet",
    "description": "Record a tailored application packet for one job.",
    "input_schema": {
        "type": "object",
        "properties": {
            "language": {"type": "string", "enum": ["en", "pt"],
                         "description": "Language of the job posting; write the packet in it."},
            "headline": {"type": "string", "description": "One-line résumé headline for this job."},
            "summary": {"type": "string",
                        "description": "3-4 sentence résumé summary tailored to the job."},
            "highlights": {
                "type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 6,
                "description": "Résumé achievements rephrased to mirror the job's wording.",
            },
            "keywords_matched": {"type": "array", "items": {"type": "string"}, "maxItems": 15},
            "keywords_missing": {
                "type": "array", "items": {"type": "string"}, "maxItems": 10,
                "description": "Requirements the résumé does not show. Never hide them.",
            },
            "cover_letter": {"type": "string", "description": "120-180 words, no greeting line."},
            "screening_answers": {
                "type": "array", "maxItems": 5,
                "items": {
                    "type": "object",
                    "properties": {"question": {"type": "string"}, "answer": {"type": "string"}},
                    "required": ["question", "answer"],
                },
            },
        },
        "required": ["language", "headline", "summary", "highlights", "keywords_matched",
                     "keywords_missing", "cover_letter", "screening_answers"],
    },
}

REVIEW_TOOL = {
    "name": "record_review",
    "description": "Record whether every claim in the packet is supported by the résumé.",
    "input_schema": {
        "type": "object",
        "properties": {
            "unsupported_claims": {
                "type": "array", "items": {"type": "string"},
                "description": "Each statement in the packet that the résumé or the candidate "
                "facts do not support (invented tools, numbers, titles, dates or results).",
            },
        },
        "required": ["unsupported_claims"],
    },
}

WRITER_PROMPT = """You write job applications for one candidate. Use ONLY facts from the \
résumé and candidate facts below: never invent tools, years, numbers, titles, employers or \
results, and never claim a requirement the résumé does not show (list it in \
keywords_missing instead). Mirror the job's own wording where the résumé genuinely \
supports it, because applicant-tracking systems and AI screeners match on it. Plain, \
confident, specific; no clichés ("passionate", "team player"). Answer screening questions \
only with facts given; skip a question rather than guess salary, notice period or dates.
Gaps go in keywords_missing only: the cover letter and highlights lead with strengths and \
never list tools or years the candidate lacks; at most one closing line may say the \
candidate ramps up quickly on new stacks.

Résumé:
{resume}

Candidate facts (YAML):
{facts}
"""

REVIEW_PROMPT = """You audit a job-application packet against the candidate's résumé and facts. \
List every statement in the packet that they do not support. Rewording is fine; new facts \
are not. Return an empty list when everything is supported.

Résumé:
{resume}

Candidate facts (YAML):
{facts}
"""


_TYPES = {"string": str, "array": list, "object": dict}


def _invalid_fields(result: dict, schema: dict) -> list[str]:
    """Required fields that are missing, of the wrong type, or arrays holding non-strings."""
    bad = []
    for name in schema.get("required", []):
        spec = schema["properties"].get(name, {})
        value = result.get(name)
        expected = _TYPES.get(spec.get("type"))
        if value is None or (expected and not isinstance(value, expected)):
            bad.append(name)
        elif spec.get("type") == "array" and spec.get("items", {}).get("type") == "string" \
                and not all(isinstance(v, str) and v.strip() for v in value):
            bad.append(name)
    return bad


def _tool_input(message) -> dict:
    for block in message.content:
        if getattr(block, "type", None) == "tool_use":
            return dict(block.input)
    raise ValueError("model did not return the expected tool call")


class Writer:
    def __init__(self, profile: dict, resume: str, client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self.client = client
        self.force_tool = True
        cfg = profile.get("application", {})
        self.model = cfg.get("model", DEFAULT_MODEL)
        self.max_chars = cfg.get("max_description_chars", 8000)
        facts = yaml.safe_dump(cfg.get("facts", {}), allow_unicode=True, sort_keys=False)
        self.writer_system = [{"type": "text", "cache_control": {"type": "ephemeral"},
                               "text": WRITER_PROMPT.format(resume=resume, facts=facts)}]
        self.review_system = [{"type": "text", "cache_control": {"type": "ephemeral"},
                               "text": REVIEW_PROMPT.format(resume=resume, facts=facts)}]

    def _call(self, system, tool, content: str, max_tokens: int) -> dict:
        """One tool call, retried when the answer lacks the tool call or required fields."""
        last: Exception | None = None
        for _ in range(3):
            try:
                result = self._call_once(system, tool, content, max_tokens)
            except ValueError as exc:  # no tool call in the answer
                last = exc
                continue
            bad = _invalid_fields(result, tool["input_schema"])
            if not bad:
                return result
            last = ValueError(f"{tool['name']} invalid fields: {', '.join(bad)}")
        raise last or ValueError("no answer")

    def _call_once(self, system, tool, content: str, max_tokens: int) -> dict:
        # Some models reject a forced tool choice; then ask for the tool in the prompt instead.
        kwargs = dict(model=self.model, max_tokens=max_tokens, system=system, tools=[tool],
                      messages=[{"role": "user", "content": content}])
        if self.force_tool:
            try:
                return _tool_input(self.client.messages.create(
                    **kwargs, tool_choice={"type": "tool", "name": tool["name"]}))
            except Exception as exc:
                if "tool_choice" not in str(exc):
                    raise
                self.force_tool = False
        kwargs["messages"][0]["content"] += f"\n\nRespond only by calling the {tool['name']} tool."
        return _tool_input(self.client.messages.create(**kwargs, tool_choice={"type": "auto"}))

    def draft(self, job: dict, feedback: list[str] | None = None) -> dict:
        posting = (
            f"Job title: {job['title']}\nCompany: {job.get('company') or 'unknown'}\n"
            f"Location: {job.get('location') or 'not stated'}\n\n"
            f"Description:\n{truncate(job.get('description') or '', self.max_chars)}"
        )
        if feedback:
            posting += "\n\nA reviewer found these unsupported claims in your previous draft. " \
                       "Remove or fix every one:\n- " + "\n- ".join(feedback)
        return self._call(self.writer_system, PACKET_TOOL, posting, 4000)

    def review(self, packet: dict) -> list[str]:
        result = self._call(self.review_system, REVIEW_TOOL,
                            json.dumps(packet, ensure_ascii=False), 1500)
        return [c for c in result.get("unsupported_claims", []) if c.strip()]

    def prepare(self, job: dict) -> tuple[dict, list[str]]:
        """Draft, review, and redraft once if the review finds unsupported claims."""
        packet = self.draft(job)
        issues = self.review(packet)
        if issues:
            packet = self.draft(job, feedback=issues)
            issues = self.review(packet)
        return packet, issues


def packet_markdown(job: dict, packet: dict, issues: list[str]) -> str:
    lines = [f"# {job['title']} — {job.get('company') or ''}", "", job.get("url", ""), ""]
    if issues:
        lines += ["> **Check before sending.** The reviewer still flags:", ""]
        lines += [f"> - {i}" for i in issues] + [""]
    lines += [f"**Headline:** {packet.get('headline', '')}", "", "## Summary",
              packet.get("summary", ""), "", "## Highlights"]
    lines += [f"- {h}" for h in packet.get("highlights", [])]
    lines += ["", "## Cover letter", packet.get("cover_letter", ""), "", "## Screening answers"]
    for qa in packet.get("screening_answers", []):
        lines += [f"**{qa['question']}**", qa["answer"], ""]
    lines += ["## Keywords",
              f"Matched: {', '.join(packet.get('keywords_matched', [])) or '—'}",
              f"Missing: {', '.join(packet.get('keywords_missing', [])) or '—'}"]
    return "\n".join(lines) + "\n"
