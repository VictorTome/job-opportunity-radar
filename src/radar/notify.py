"""Deliver the digest. Every channel is optional and configured by env vars:

- NOTIFY_WEBHOOK_URL: POSTs the digest as JSON (e.g. an n8n webhook that
  forwards to WhatsApp or email).
- TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID: sends the text digest to Telegram.

Nothing is ever written to the CI log: this repository is public.
"""

from __future__ import annotations

import logging
import os

import httpx

from radar import digest as digest_mod

log = logging.getLogger(__name__)
TELEGRAM_LIMIT = 4000


def _chunks(text: str, size: int) -> list[str]:
    chunks, current = [], ""
    for line in text.splitlines(keepends=True):
        if len(current) + len(line) > size and current:
            chunks.append(current)
            current = ""
        current += line
    return chunks + [current] if current else chunks


def send(digest: dict, client: httpx.Client | None = None) -> list[str]:
    client = client or httpx.Client(timeout=30)
    sent: list[str] = []
    webhook = os.environ.get("NOTIFY_WEBHOOK_URL")
    if webhook:
        payload = {
            "date": digest["date"],
            "markdown": digest_mod.to_markdown(digest),
            "text": digest_mod.to_message(digest),
            "core": [_public_fields(r) for r in digest["core"]],
            "bilingual": [_public_fields(r) for r in digest["bilingual"]],
        }
        client.post(webhook, json=payload).raise_for_status()
        sent.append("webhook")

    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat:
        for chunk in _chunks(digest_mod.to_message(digest), TELEGRAM_LIMIT):
            client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat, "text": chunk, "disable_web_page_preview": True},
            ).raise_for_status()
        sent.append("telegram")
    return sent


def _public_fields(row: dict) -> dict:
    keys = (
        "key", "title", "company", "url", "source", "track", "fit_score", "priority", "assessment"
    )
    return {k: row.get(k) for k in keys}
