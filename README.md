# Job Opportunity Radar

A small data pipeline that finds remote job openings across job boards, company career pages and job-alert emails, filters them with deterministic rules, ranks the survivors with Claude, and delivers a short daily digest.

It is built like a production ETL: idempotent runs, a persistent store, one LLM call per *new* job only, and logs that expose nothing private.

```mermaid
flowchart LR
    subgraph Extract
        B[Job boards<br/>Remotive · Remote OK<br/>Himalayas · We Work Remotely]
        A[Career pages<br/>Greenhouse · Lever · Ashby]
        O[open-jobs dataset<br/>~1M roles, Parquet via DuckDB]
        E[Alert emails via IMAP<br/>LinkedIn · Indeed · Wellfound]
    end
    B --> N[Normalize + de-duplicate]
    A --> N
    O --> N
    E --> N
    N --> F{Rule pre-filter<br/>field · level<br/>location · age}
    F -- rejected --> S[(Postgres / SQLite)]
    F -- candidate --> C[Claude assessment<br/>forced JSON tool call]
    C --> S
    S --> D[Digest<br/>Markdown · Telegram · webhook]
    S --> W[Application packets<br/>writer + reviewer agents]
```

## How it works

1. **Extract.** Each source returns a common `Job` record. A failing source is logged and skipped; the run continues.
2. **De-duplicate.** The same opening often appears on several boards, so jobs are keyed by company + title. Anything already in the database is ignored. That makes runs idempotent and means no job is ever sent to the LLM twice.
3. **Pre-filter (no tokens).** Rules in `profile.yaml` reject postings that are stale, out of field, too senior or junior, or closed to candidates in Brazil. Salary and work-authorization requirements are not filtered out; Claude reports them in the assessment. Every rejection is stored with its reason, so the filters can be audited and tuned.
4. **Assess (Claude).** Each candidate gets one call with a forced tool call, so the answer is always valid JSON. Claude rates six dimensions from 1 to 5 (role fit, skills match, seniority, domain, remote eligibility, growth) and picks a role archetype; the 0-100 fit score and an A-F grade are computed **in code** from weights in the profile, so the rubric can be tuned without re-prompting. It also returns location eligibility, contract type, estimated pay, why it fits, gaps and red flags. The instructions and the profile sit in a cached system prompt.
5. **Rank and deliver.** Fit score is weighted by track. *Core* is the candidate's field. *Bilingual* covers roles outside the field that ask for English + Portuguese; these get a lower weight and a higher bar. The best new jobs go to a Markdown file and, optionally, to Telegram or a webhook (for example n8n → WhatsApp).
6. **Track and learn.** The same table is the application tracker: `new → shortlisted → applied → interview → offer / rejected / discarded`. Every status change is logged, and `radar funnel` reports conversion between stages and the average fit score at each one, which shows whether the score actually predicts interviews.
7. **Prepare applications.** For the best open jobs, `radar prepare` drafts a packet: tailored headline and summary, résumé highlights that mirror the job's wording, a short cover letter, screening answers and the keywords matched or missing. A second Claude call audits the packet against the résumé and lists any claim the résumé does not support; the packet is redrafted once with that feedback, and anything still flagged is marked "check before sending". The résumé lives in the private database, not in this repository, and nothing is ever submitted automatically.
8. **Operate.** A failed scheduled run opens a `radar-failure` issue (GitHub emails it) and the next successful run closes it. A daily keep-alive stops the free database tier from pausing.

## Sources

| Source | Access | Notes |
|---|---|---|
| [Remotive](https://remotive.com) | Public API | One request per run (the API asks for at most 4 a day) |
| [Remote OK](https://remoteok.com) | Public API | |
| [Himalayas](https://himalayas.app) | Public API | Searched with `country=Brazil` |
| [We Work Remotely](https://weworkremotely.com) | RSS | |
| Greenhouse, Lever, Ashby | Public job-board APIs | Companies listed in `sources.yaml` |
| [open-jobs](https://github.com/elliottdehn/open-jobs) | Daily CC0 Parquet snapshot | Read in place with DuckDB: only matching rows and needed columns |
| LinkedIn, Indeed, Wellfound | Your own job-alert emails (IMAP) | These sites have no public API and forbid scraping; alerts are the sanctioned channel |

Every listing keeps its original URL and source, and applications always go through the original page.

## Design choices

- **Privacy in a public repository.** The real profile lives in a GitHub secret (`PROFILE_YAML`), the database is external, and CI logs print counts only. Job details are printed only with `--verbose`, which is meant for local runs.
- **Token economy.** Rules before the model, each job scored once, a small fast model by default, a cached system prompt, a per-run cap (`max_jobs_per_run`), and descriptions truncated to a fixed length.
- **Human in the loop.** The radar finds, ranks and explains. Applying stays a human action.

## Quick start

```bash
git clone https://github.com/VictorTome/job-opportunity-radar
cd job-opportunity-radar
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

cp profile.example.yaml profile.yaml   # edit it
cp .env.example .env                   # add ANTHROPIC_API_KEY

radar check-sources          # how many jobs each source returns
radar run --dry-run -v       # fetch + filter only, no tokens, nothing saved
radar run                    # full run; writes out/digest-YYYY-MM-DD.md
radar list                   # new jobs with their ids
radar mark <id> applied      # update the tracker
radar funnel                 # conversion by stage and avg fit score
radar prepare --top 3        # draft + review application packets (out/applications/)
pytest -q
```

## Running on a schedule (GitHub Actions)

`.github/workflows/radar.yml` runs on weekday mornings and afternoons (Brasília time). Add these repository secrets:

| Secret | Required | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | yes | Claude API |
| `DATABASE_URL` | yes | Postgres connection string (e.g. a free Neon database) |
| `PROFILE_YAML` | yes | Full contents of your `profile.yaml` |
| `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD` | for alert emails | e.g. `imap.gmail.com` + a Gmail app password |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | optional | Digest on Telegram |
| `NOTIFY_WEBHOOK_URL` | optional | Digest as JSON to any webhook (n8n, Make, Zapier) |

GitHub pauses scheduled workflows after 60 days without repository activity. Re-enable the workflow in the Actions tab if that happens.

## Project layout

```
src/radar/
  sources/      boards.py · ats.py · datasets.py · email_alerts.py
  filters.py    rule pre-filter
  scoring.py    Claude assessment + ranking
  store.py      SQLite / Postgres persistence and tracker
  digest.py     Markdown and chat formats
  notify.py     Telegram / webhook delivery
  apply.py      application packets: writer + reviewer
  cli.py        radar run | list | mark | funnel | prepare | check-sources
tests/          parsers, filters, end-to-end run with a fake LLM
```

## Roadmap

- [x] Phase 1: discovery, filtering, ranking, digest, tracker
- [x] Phase 1.5: failure alerts, keep-alive, multi-criteria rubric with archetypes, outcome funnel, open-jobs source
- [x] Phase 2: application packets (tailored summary, highlights, cover letter, screening answers) with a reviewer agent
- [ ] Phase 3: inbox triage of recruiter replies and interview scheduling (Gmail + Google Calendar, human approval before anything is sent)
- [ ] Phase 4: dashboard with funnel metrics (found → applied → interview → offer)

## License

MIT
