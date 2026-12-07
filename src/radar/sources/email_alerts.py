"""Job-alert emails from LinkedIn, Indeed and Wellfound, read over IMAP.

These sites have no public job API and forbid scraping, so the radar uses the
channel they offer: you create job alerts on each site, the alerts arrive in
your mailbox, and this source extracts the job links from them. Nothing is
sent to or requested from the sites themselves.
"""

from __future__ import annotations

import email
import imaplib
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from email.header import decode_header, make_header
from html.parser import HTMLParser
from urllib.parse import unquote

from radar.models import Job

log = logging.getLogger(__name__)

PROVIDERS = {
    "linkedin": {
        "sender": "linkedin.com",
        "pattern": re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)"),
        "url": "https://www.linkedin.com/jobs/view/{id}/",
    },
    "indeed": {
        "sender": "indeed.com",
        "pattern": re.compile(r"indeed\.[a-z.]+/[^\s\"'<>]*?[?&](?:jk|vjk)=([0-9a-f]{16})"),
        "url": "https://www.indeed.com/viewjob?jk={id}",
    },
    "wellfound": {
        "sender": "wellfound.com",
        "pattern": re.compile(r"wellfound\.com/jobs/(\d+)"),
        "url": "https://wellfound.com/jobs/{id}",
    },
}

# Anchor texts that are buttons, not job titles.
_NOT_A_TITLE = re.compile(
    r"^(view|see|apply|easy apply|save|more|jobs?|unsubscribe|see all|view job)\b", re.I
)


class _Collector(HTMLParser):
    """Flattens an email body into ("link", href, text) and ("text", text) tokens."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tokens: list[tuple] = []
        self._href: str | None = None
        self._buf: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self._skip += 1
        elif tag == "a":
            self._flush_text()
            self._href = dict(attrs).get("href") or ""

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href is not None:
            text = " ".join("".join(self._buf).split())
            self.tokens.append(("link", self._href, text))
            self._href, self._buf = None, []

    def handle_data(self, data):
        if not self._skip:
            self._buf.append(data)

    def _flush_text(self):
        text = " ".join("".join(self._buf).split())
        if text:
            self.tokens.append(("text", text))
        self._buf = []

    def close(self):
        super().close()
        self._flush_text()


def _job_id(href: str, pattern: re.Pattern) -> str | None:
    """Find the job id in a link, decoding tracking redirects if needed."""
    for _ in range(3):
        match = pattern.search(href)
        if match:
            return match.group(1)
        decoded = unquote(href)
        if decoded == href:
            return None
        href = decoded
    return None


def parse_alert_html(body: str, provider: str, received: datetime | None = None) -> list[Job]:
    spec = PROVIDERS[provider]
    collector = _Collector()
    collector.feed(body)
    collector.close()

    found: dict[str, dict] = {}
    current: str | None = None
    for token in collector.tokens:
        if token[0] == "link":
            job_id = _job_id(token[1], spec["pattern"])
            if job_id:
                current = job_id
                entry = found.setdefault(job_id, {"title": "", "context": []})
                text = token[2]
                if text and not _NOT_A_TITLE.match(text) and len(text) > len(entry["title"]):
                    entry["title"] = text
                continue
            if token[2] and current:
                found[current]["context"].append(token[2])
        elif current:
            found[current]["context"].append(token[1])

    jobs = []
    for job_id, entry in found.items():
        if not entry["title"]:
            continue
        context = " · ".join(entry["context"])[:400]
        jobs.append(
            Job(
                source=provider,
                source_id=job_id,
                title=entry["title"],
                company="",
                url=spec["url"].format(id=job_id),
                description=(
                    f"Listing found in a {provider} job-alert email. "
                    f"Text next to it in the email: {context}"
                ),
                published_at=received,
            )
        )
    return jobs


def _html_body(msg: email.message.Message) -> str:
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True) or b""
            return payload.decode(part.get_content_charset() or "utf-8", "replace")
    return ""


def fetch_email_alerts(client, cfg: dict) -> list[Job]:
    """Read recent alert emails. Needs IMAP_HOST, IMAP_USER, IMAP_PASSWORD."""
    host, user, password = (os.environ.get(k) for k in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD"))
    if not (host and user and password):
        log.info("email alerts skipped: IMAP credentials not set")
        return []
    since = (datetime.now(UTC) - timedelta(days=cfg.get("lookback_days", 3))).strftime("%d-%b-%Y")
    jobs: list[Job] = []
    with imaplib.IMAP4_SSL(host) as imap:
        imap.login(user, password)
        imap.select(cfg.get("folder", "INBOX"), readonly=True)
        for provider in cfg.get("providers", list(PROVIDERS)):
            spec = PROVIDERS[provider]
            status, data = imap.search(None, "SINCE", since, "FROM", spec["sender"])
            if status != "OK":
                continue
            for num in data[0].split():
                _, msg_data = imap.fetch(num, "(RFC822)")
                msg = email.message_from_bytes(msg_data[0][1])
                received = None
                try:
                    received = email.utils.parsedate_to_datetime(msg["Date"])
                except (TypeError, ValueError):
                    pass
                subject = str(make_header(decode_header(msg.get("Subject", ""))))
                log.debug("parsing %s alert: %s", provider, subject)
                jobs.extend(parse_alert_html(_html_body(msg), provider, received))
    return jobs
