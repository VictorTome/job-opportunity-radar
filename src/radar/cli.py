"""Command line: `radar run`, `radar list`, `radar mark`, `radar check-sources`.

Output is aggregate counts only, unless --verbose is passed, because GitHub
Actions logs of a public repository are public.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from radar import digest, filters, notify, sources
from radar.config import load_env_file, load_profile, load_sources
from radar.store import STATUSES, Store

log = logging.getLogger("radar")


def _store() -> Store:
    return Store(os.environ.get("DATABASE_URL", "sqlite:///radar.db"))


def cmd_run(args, profile, sources_cfg) -> int:
    store = _store()
    jobs, per_source = sources.fetch_all(sources_cfg)
    print(f"fetched: {sum(v for v in per_source.values() if isinstance(v, int))} {per_source}")

    known = store.known_keys()
    keep_min = profile.get("application", {}).get("min_priority", 60)
    # Strong jobs scored before descriptions were kept get theirs back when seen again.
    missing = store.keys_missing_description(keep_min) if not args.dry_run else set()
    fresh, seen = [], set()
    for job in jobs:
        if job.key in missing and job.description:
            store.set_description(job.key, job.description)
            missing.discard(job.key)
        if job.key in known or job.key in seen or not job.title:
            continue
        seen.add(job.key)
        fresh.append(job)

    reasons: dict[str, int] = {}
    for job in fresh:
        verdict = filters.evaluate(job, profile)
        reasons[verdict.reason] = reasons.get(verdict.reason, 0) + 1
        if not args.dry_run:
            store.insert(job, verdict.reason, verdict.track)
        if args.verbose and verdict.keep:
            print(f"  keep [{verdict.track}] {job.title} @ {job.company} ({job.source})")
    print(f"new: {len(fresh)} prefilter: {reasons}")
    if args.dry_run:
        return 0

    scoring_cfg = profile.get("scoring", {})
    if not args.no_llm:
        from radar.scoring import Scorer, dumps, priority

        scorer = Scorer(profile)
        pending = store.unscored(args.limit or scoring_cfg.get("max_jobs_per_run", 60))
        scored = failed = 0
        for row in pending:
            job = _row_to_job(row)
            try:
                assessment = scorer.assess(job)
            except Exception as exc:
                failed += 1
                log.warning("scoring failed: %s", type(exc).__name__)
                continue
            prio = priority(assessment, profile)
            store.save_assessment(
                row["key"],
                assessment.get("track", ""),
                int(assessment.get("fit_score", 0)),
                prio,
                dumps(assessment),
                keep_description=prio >= keep_min,
            )
            scored += 1
        print(f"scored: {scored} failed: {failed}")

    rows = store.to_notify(
        scoring_cfg.get("min_fit_core", 60), scoring_cfg.get("min_fit_bilingual", 70)
    )
    dcfg = profile.get("digest", {})
    result = digest.build(rows, dcfg.get("top_core", 15), dcfg.get("top_bilingual", 5))
    out = Path("out")
    out.mkdir(exist_ok=True)
    (out / f"digest-{result['date']}.md").write_text(digest.to_markdown(result), encoding="utf-8")
    channels = notify.send(result) if (result["core"] or result["bilingual"]) else []
    # In CI the digest file is thrown away, so only mark jobs as delivered when
    # a channel actually received them; locally the Markdown file is the delivery.
    if channels or not os.environ.get("CI"):
        store.mark_notified([r["key"] for r in result["core"] + result["bilingual"]])
    n_core, n_bi = len(result["core"]), len(result["bilingual"])
    print(f"shortlist: core={n_core} bilingual={n_bi} sent={channels}")
    return 0


def _row_to_job(row: dict):
    from radar.models import Job

    return Job(
        source=row["source"],
        source_id=row.get("source_id") or "",
        title=row["title"],
        company=row.get("company") or "",
        url=row.get("url") or "",
        location=row.get("location") or "",
        description=row.get("description") or "",
    )


def cmd_list(args, profile, sources_cfg) -> int:
    rows = _store().by_status(args.status)[: args.limit or 30]
    for r in rows:
        company = r.get("company") or "—"
        print(f"{r['key']}  [{r.get('priority') or 0:>5}]  {r['title']} @ {company}")
        print(f"                    {r['url']}")
    if not rows:
        print(f"no jobs with status '{args.status}'")
    return 0


def cmd_mark(args, profile, sources_cfg) -> int:
    ok = _store().set_status(args.key, args.status)
    print("updated" if ok else "job not found")
    return 0 if ok else 1


def cmd_prepare(args, profile, sources_cfg) -> int:
    import json

    from radar.apply import Writer, packet_markdown

    store = _store()
    cfg = profile.get("application", {})
    resume = store.get_document(cfg.get("resume_document", "resume_en"))
    if not resume:
        print("prepare skipped: no résumé in candidate_documents")
        return 0
    jobs = store.to_prepare(args.top or cfg.get("per_run", 5), cfg.get("min_fit", 70))
    writer = Writer(profile, resume)
    out = Path("out/applications")
    out.mkdir(parents=True, exist_ok=True)
    done = flagged = failed = 0
    for job in jobs:
        try:
            packet, issues = writer.prepare(job)
            md = packet_markdown(job, packet, issues)
        except Exception as exc:
            failed += 1
            log.warning("packet failed: %s: %s", type(exc).__name__, str(exc)[:200])
            continue
        store.save_packet(job["key"], json.dumps(packet, ensure_ascii=False),
                          json.dumps(issues, ensure_ascii=False), writer.model)
        (out / f"{job['key']}.md").write_text(md, encoding="utf-8")
        done += 1
        flagged += bool(issues)
    print(f"packets: prepared={done} flagged={flagged} failed={failed} candidates={len(jobs)}")
    return 0


def cmd_funnel(args, profile, sources_cfg) -> int:
    stages = _store().funnel()["stages"]
    previous = None
    print(f"{'stage':16} {'jobs':>5} {'conv.':>6} {'avg fit':>8}")
    for s in stages:
        conv = f"{s['count'] / previous:.0%}" if previous else "—"
        avg = f"{s['avg_fit']:.0f}" if s["avg_fit"] is not None else "—"
        print(f"{s['stage']:16} {s['count']:>5} {conv:>6} {avg:>8}")
        previous = s["count"] or None
    return 0


def cmd_check_sources(args, profile, sources_cfg) -> int:
    _, per_source = sources.fetch_all(sources_cfg)
    for name, count in per_source.items():
        print(f"{name:16} {count}")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    parser = argparse.ArgumentParser(prog="radar", description="Job opportunity radar")
    parser.add_argument("--profile", default="profile.yaml")
    parser.add_argument("--sources", default="sources.yaml")
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="print job details (local only)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="fetch, filter, score and send the digest")
    run.add_argument("--dry-run", action="store_true", help="fetch and filter only; write nothing")
    run.add_argument("--no-llm", action="store_true", help="skip Claude scoring")
    run.add_argument("--limit", type=int, help="max jobs to score this run")

    lst = sub.add_parser("list", help="list jobs by status")
    lst.add_argument("--status", default="new", choices=STATUSES)
    lst.add_argument("--limit", type=int)

    mark = sub.add_parser("mark", help="update a job's status in the tracker")
    mark.add_argument("key")
    mark.add_argument("status", choices=STATUSES)

    prep = sub.add_parser("prepare", help="draft and review application packets for top jobs")
    prep.add_argument("--top", type=int, help="max packets this run")

    sub.add_parser("funnel", help="conversion from scored jobs to offers, with avg fit")

    sub.add_parser("check-sources", help="test every source and print how many jobs it returns")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s"
    )
    for noisy in ("httpx", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    profile = load_profile(args.profile)
    sources_cfg = load_sources(args.sources)
    handler = {
        "run": cmd_run,
        "list": cmd_list,
        "mark": cmd_mark,
        "funnel": cmd_funnel,
        "prepare": cmd_prepare,
        "check-sources": cmd_check_sources,
    }[args.command]
    return handler(args, profile, sources_cfg)


if __name__ == "__main__":
    sys.exit(main())
