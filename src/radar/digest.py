"""Turn scored jobs into a digest: a Markdown file and a short chat message."""

from __future__ import annotations

import json
from datetime import UTC, datetime

SOURCE_NAMES = {
    "remotive": "Remotive",
    "remoteok": "Remote OK",
    "himalayas": "Himalayas",
    "weworkremotely": "We Work Remotely",
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "open_jobs": "open-jobs",
    "linkedin": "LinkedIn",
    "indeed": "Indeed",
    "wellfound": "Wellfound",
}


def _assessment(row: dict) -> dict:
    try:
        return json.loads(row.get("assessment") or "{}")
    except ValueError:
        return {}


def _pay(a: dict) -> str:
    value = a.get("est_monthly_usd")
    return f"~US$ {value:,.0f}/mês" if value else "não informado"


def build(rows: list[dict], top_core: int = 15, top_bilingual: int = 5) -> dict:
    core = [r for r in rows if r.get("track") == "core"][:top_core]
    bilingual = [r for r in rows if r.get("track") == "bilingual"][:top_bilingual]
    return {"date": datetime.now(UTC).date().isoformat(), "core": core, "bilingual": bilingual}


def to_markdown(digest: dict) -> str:
    lines = [f"# Radar de vagas — {digest['date']}", ""]
    for label, key in (("Vagas no seu campo", "core"), ("Vagas bilíngues (EN + PT)", "bilingual")):
        rows = digest[key]
        lines += [f"## {label} ({len(rows)})", ""]
        if not rows:
            lines += ["Nenhuma nova acima do corte.", ""]
            continue
        lines += [
            "| Prioridade | Nota | Vaga | Empresa | Pagamento | Contrato "
            "| Por que encaixa | Lacunas | Fonte |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for r in rows:
            a = _assessment(r)
            lines.append(
                (
                    "| {p:.0f} | {g} | [{t}]({u}) | {c} | {pay} | {ct} "
                    "| {why} | {gaps} | {src} |"
                ).format(
                    p=r.get("priority") or 0,
                    g=a.get("grade", "—"),
                    t=r["title"].replace("|", "/"),
                    u=r["url"],
                    c=(r.get("company") or "—").replace("|", "/"),
                    pay=_pay(a),
                    ct=a.get("contract_type", "unknown"),
                    why="; ".join(a.get("why_fit", []))[:160].replace("|", "/"),
                    gaps="; ".join(a.get("gaps", []))[:120].replace("|", "/"),
                    src=SOURCE_NAMES.get(r["source"], r["source"]),
                )
            )
        lines.append("")
    lines.append("_ID de cada vaga para `radar mark`: veja `radar list`._")
    return "\n".join(lines)


def to_message(digest: dict) -> str:
    """Compact plain-text version for Telegram / WhatsApp."""
    parts = [f"Radar de vagas — {digest['date']}"]
    for label, key in (("No seu campo", "core"), ("Bilíngues EN+PT", "bilingual")):
        rows = digest[key]
        if not rows:
            continue
        parts.append(f"\n{label}:")
        for r in rows:
            a = _assessment(r)
            company = f" @ {r['company']}" if r.get("company") else ""
            parts.append(
                f"• [{a.get('grade', '?')} {r.get('priority', 0):.0f}] "
                f"{r['title']}{company} — {_pay(a)}\n"
                f"  {a.get('summary_pt', '')}\n  {r['url']}"
            )
    if len(parts) == 1:
        parts.append("Nenhuma vaga nova acima do corte hoje.")
    return "\n".join(parts)
