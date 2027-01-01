#!/usr/bin/env python3
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

import yaml

from src import db
from src.collectors import (
    ashby,
    demo,
    email_alerts,
    greenhouse,
    lever,
    linkedin_scrapling,
    naukri_scrapling,
)
from src.models import Status
from src.pipeline import (
    dedupe,
    filter as filter_pipeline,
    rank as rank_pipeline,
    score as score_pipeline,
)


def _load_yaml(name: str) -> dict:
    path = ROOT / "config" / name
    if not path.exists():
        raise SystemExit(f"missing config file: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise SystemExit(f"config file is not a mapping: {path}")
    return data


def _truncate(value: object, width: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= width:
        return text
    return text[: max(0, width - 3)] + "..."


def _print_score_results(results: list[dict]) -> None:
    if not results:
        print("  (no jobs were waiting to be scored)")
        return
    print(f"  {'ID':>4}  {'SCORE':>5}  {'SCORER':<9}  TITLE @ COMPANY")
    for item in sorted(results, key=lambda r: (-int(r["score"]), int(r["id"]))):
        title_company = f"{item['title']} @ {item['company']}"
        print(
            f"  {item['id']:>4}  {item['score']:>5}  {item['scorer']:<9}  "
            f"{_truncate(title_company, 70)}"
        )


def _collect(conn, source: str | None = None) -> dict[str, int]:
    config = _load_yaml("companies.yaml")
    totals = {"boards": 0, "inserted": 0, "duplicates": 0, "errors": 0}
    if source in (None, "email"):
        if not email_alerts.is_configured():
            print(
                "[collect] email alerts: not configured "
                "(set ALERT_IMAP_USER and ALERT_IMAP_PASSWORD in .env)"
            )
            if source == "email":
                totals["errors"] += 1
        else:
            try:
                filters_cfg = _load_optional_yaml("filters.yaml")
                email_stats = email_alerts.collect_alert_emails(conn, filters=filters_cfg or None)
            except email_alerts.EmailCollectorError as exc:
                print(f"[collect] email alerts: ERROR {exc}")
                totals["errors"] += 1
            else:
                totals["inserted"] += email_stats["inserted"]
                totals["duplicates"] += email_stats["duplicates"]
                print(
                    f"[collect] email alerts: scanned={email_stats['emails_scanned']} "
                    f"new={email_stats['emails_new']} jobs={email_stats['jobs_found']} "
                    f"inserted={email_stats['inserted']} duplicates={email_stats['duplicates']} "
                    f"filtered_out={email_stats.get('filtered_out', 0)} "
                    f"no_jobs={email_stats['no_jobs']}"
                )
    if source == "email":
        return totals

    if source in (None, "greenhouse", "lever", "ashby"):
        filters_cfg = _load_optional_yaml("filters.yaml")
        board_fetchers = {
            "greenhouse": greenhouse.fetch_jobs,
            "lever": lever.fetch_jobs,
            "ashby": ashby.fetch_jobs,
        }
        collected_board_jobs = []
        skipped_pre_filter = 0
        for entry in config.get("companies") or []:
            if not isinstance(entry, dict):
                continue
            entry_source = str(entry.get("source") or "").strip().lower()
            if source and entry_source != source:
                continue
            name = str(entry.get("name") or entry.get("token") or "unknown")
            fetcher = board_fetchers.get(entry_source)
            if fetcher is None:
                print(f"[collect] {name}: unsupported source '{entry_source}' (skipped)")
                totals["errors"] += 1
                continue
            token = str(entry.get("token") or "")
            limit = int(entry.get("limit") or 50)
            tier = str(entry.get("tier") or "other").strip().lower()
            try:
                jobs = fetcher(token, name, tier=tier, limit=limit)
            except greenhouse.CollectorError as exc:
                print(f"[collect] {name} ({entry_source}): ERROR {exc}")
                totals["errors"] += 1
                continue
            totals["boards"] += 1
            matching = []
            for job in jobs:
                ok, _ = filter_pipeline.evaluate(job.model_dump(), filters_cfg)
                if ok:
                    matching.append(job)
                else:
                    skipped_pre_filter += 1
            collected_board_jobs.extend(matching)
            print(
                f"[collect] {name} ({entry_source}): {len(jobs)} fetched, "
                f"{len(matching)} matched filters"
            )
        if collected_board_jobs:
            result = dedupe.persist_new_jobs(conn, collected_board_jobs)
            totals["inserted"] += result["inserted"]
            totals["duplicates"] += result["duplicates"]
            print(
                f"[collect] boards batch saved: {result['inserted']} new, "
                f"{result['duplicates']} duplicate(s), {skipped_pre_filter} skipped pre-filter"
            )
        else:
            print(f"[collect] boards: 0 matched filters ({skipped_pre_filter} skipped pre-filter)")

    if source in (None, "linkedin", "naukri"):
        search_cfg = _load_optional_yaml("search.yaml")
        filters_cfg = _load_optional_yaml("filters.yaml")
        linkedin_blocked = False
        for query in search_cfg.get("queries") or []:
            if not isinstance(query, dict):
                continue
            q_sources = [str(s).strip().lower() for s in (query.get("sources") or [])]
            keywords_list = [str(k).strip() for k in (query.get("keywords") or []) if str(k).strip()]
            locations_list = [str(loc).strip() for loc in (query.get("locations") or []) if str(loc).strip()]
            max_pages = int(query.get("max_pages") or 1)
            raw_delay = query.get("delay_seconds") or [1.0, 2.0]
            delay_pair = (float(raw_delay[0]), float(raw_delay[-1]))
            fetch_details = bool(query.get("fetch_details", False))
            max_details = int(query.get("max_details_per_query") or 0)
            for kw in keywords_list:
                for loc in locations_list:
                    if not linkedin_blocked and source in (None, "linkedin") and ("linkedin" in q_sources or source == "linkedin"):
                        try:
                            li_jobs = linkedin_scrapling.fetch_jobs(
                                kw,
                                loc,
                                max_pages=max_pages,
                                delay_seconds=delay_pair,
                                fetch_details=fetch_details,
                                max_details=max_details,
                                filters=filters_cfg or None,
                            )
                        except greenhouse.CollectorError as exc:
                            print(f"[collect] linkedin ({kw} @ {loc}): ERROR {exc}")
                            totals["errors"] += 1
                            if "429" in str(exc) or "authwall" in str(exc):
                                print("[collect] linkedin: rate-limited; stopping remaining LinkedIn queries")
                                linkedin_blocked = True
                        else:
                            res = dedupe.persist_new_jobs(conn, li_jobs)
                            totals["inserted"] += res["inserted"]
                            totals["duplicates"] += res["duplicates"]
                            print(
                                f"[collect] linkedin ({kw} @ {loc}): {len(li_jobs)} fetched, "
                                f"{res['inserted']} new, {res['duplicates']} duplicate(s)"
                            )
                    if source in (None, "naukri") and ("naukri" in q_sources or source == "naukri"):
                        try:
                            nk_jobs = naukri_scrapling.fetch_jobs(
                                kw,
                                loc,
                                max_pages=max_pages,
                                delay_seconds=delay_pair,
                                filters=filters_cfg or None,
                            )
                        except greenhouse.CollectorError as exc:
                            print(f"[collect] naukri ({kw} @ {loc}): ERROR {exc}")
                            totals["errors"] += 1
                        else:
                            res = dedupe.persist_new_jobs(conn, nk_jobs)
                            totals["inserted"] += res["inserted"]
                            totals["duplicates"] += res["duplicates"]
                            print(
                                f"[collect] naukri ({kw} @ {loc}): {len(nk_jobs)} fetched, "
                                f"{res['inserted']} new, {res['duplicates']} duplicate(s)"
                            )
    return totals


def _run_filter(conn) -> dict:
    filters = _load_yaml("filters.yaml")
    return filter_pipeline.run_filter(conn, filters)


def _load_optional_yaml(name: str) -> dict:
    path = ROOT / "config" / name
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return data if isinstance(data, dict) else {}


def _run_score(conn, *, limit: int, offline: bool) -> dict:
    profile = _load_yaml("profile.yaml")
    filters = _load_yaml("filters.yaml")
    result = score_pipeline.score_jobs(conn, profile, filters, limit=limit, offline=offline)
    companies = _load_optional_yaml("companies.yaml")
    search = _load_optional_yaml("search.yaml")
    rank_stats = rank_pipeline.rank_jobs(conn, companies_config=companies, search_config=search)
    result["ranked"] = rank_stats
    return result


def cmd_seed_demo(args, conn) -> None:
    jobs = demo.demo_jobs()
    result = dedupe.persist_new_jobs(conn, jobs)
    print(
        f"[seed-demo] {len(jobs)} demo job(s): {result['inserted']} new, "
        f"{result['duplicates']} already present"
    )
    filtered = _run_filter(conn)
    print(f"[filter] passed={filtered['passed']} rejected={filtered['rejected']}")
    for reason, count in sorted(filtered["reasons"].items()):
        print(f"  - {reason}: {count}")
    scored = _run_score(conn, limit=args.limit, offline=args.offline)
    print(
        f"[score] scored={scored['scored']} remaining_new={scored['remaining_new']}"
    )
    _print_score_results(scored["results"])
    counts = db.status_counts(conn)
    summary = " ".join(f"{key}={counts[key]}" for key in sorted(counts))
    print(f"[db] {summary}")


def cmd_collect(args, conn) -> None:
    totals = _collect(conn, source=args.source)
    print(
        f"[collect] boards={totals['boards']} new={totals['inserted']} "
        f"duplicates={totals['duplicates']} errors={totals['errors']}"
    )


def cmd_filter(args, conn) -> None:
    result = _run_filter(conn)
    print(f"[filter] passed={result['passed']} rejected={result['rejected']}")
    for reason, count in sorted(result["reasons"].items()):
        print(f"  - {reason}: {count}")


def cmd_score(args, conn) -> None:
    result = _run_score(conn, limit=args.limit, offline=args.offline)
    print(f"[score] scored={result['scored']} remaining_new={result['remaining_new']}")
    _print_score_results(result["results"])


def _pending_count(conn) -> int:
    counts = db.status_counts(conn)
    return int(counts.get(Status.SCORED.value, 0) + counts.get(Status.APPROVED.value, 0))


def _prune_filtered(conn) -> None:
    removed = db.prune_filtered_jobs(conn)
    if removed:
        print(f"[cleanup] removed {removed} old filtered job(s)")


def cmd_run(args, conn) -> None:
    _prune_filtered(conn)
    if args.source is not None:
        _collect(conn, source=args.source)
        cmd_filter(args, conn)
        _prune_filtered(conn)
        cmd_score(args, conn)
        return
    target = max(1, int(getattr(args, "target", 30) or 30))
    # 1. Email alerts FIRST (LinkedIn & Naukri alerts matched to your profile).
    _collect(conn, source="email")
    # 2. Fast ATS APIs (Greenhouse / Lever / Ashby) — pre-filtered in memory & batch saved!
    for fast_source in ("greenhouse", "lever", "ashby"):
        _collect(conn, source=fast_source)
    cmd_filter(args, conn)
    _prune_filtered(conn)
    cmd_score(args, conn)

    # 3. Stop early once we have enough pending jobs!
    pending = _pending_count(conn)
    if pending >= target:
        print(f"[run] reached target ({pending} >= {target} pending jobs); skipping slow browser scrapers")
        return

    # 4. Run Naukri then LinkedIn only if we still need more jobs.
    for slow_source in ("naukri", "linkedin"):
        if _pending_count(conn) >= target:
            print(f"[run] reached target ({target} pending jobs); stopping early")
            break
        _collect(conn, source=slow_source)
        cmd_filter(args, conn)
        _prune_filtered(conn)
        cmd_score(args, conn)


def cmd_reset_db(args, conn) -> None:
    if not args.yes:
        raise SystemExit("Refusing to reset DB without --yes flag.")
    db.reset_db(conn)
    print("[reset-db] cleared all jobs, processed emails, drafts, and LLM logs.")


def cmd_list(args, conn) -> None:
    rows = db.list_jobs(
        conn,
        status=args.status,
        min_score=args.min_score,
        limit=args.limit,
    )
    if not rows:
        print("No matching jobs.")
        return
    print(f"{'ID':>4}  {'SCORE':>5}  {'STATUS':<9}  {'SOURCE':<10}  TITLE @ COMPANY / LOCATION / REASON")
    for row in rows:
        score = "-" if row["score"] is None else str(row["score"])
        main_text = f"{row['title']} @ {row['company']}"
        if row["location"]:
            main_text += f" / {row['location']}"
        if row["reject_reason"]:
            main_text += f" / {row['reject_reason']}"
        print(
            f"{row['id']:>4}  {score:>5}  {row['status']:<9}  {row['source']:<10}  "
            f"{_truncate(main_text, 80)}"
        )


def cmd_stats(args, conn) -> None:
    print(f"DB: {db.resolve_db_path(args.db)}")
    counts = db.status_counts(conn)
    if not counts:
        print("No jobs yet. Try: python src/main.py seed-demo")
    else:
        total = sum(counts.values())
        print(f"Jobs total: {total}")
        for status in Status:
            if counts.get(status.value):
                print(f"  {status.value:<10} {counts[status.value]}")
    usage = db.llm_usage_totals(conn)
    print(
        f"NVIDIA calls: {usage['calls']} "
        f"(prompt_tokens={usage['prompt_tokens']}, "
        f"completion_tokens={usage['completion_tokens']})"
    )
    email_stats = db.email_processing_stats(conn)
    if email_stats["emails"]:
        print(f"Email alerts processed: {email_stats['emails']} (jobs={email_stats['jobs']})")


def cmd_set_status(args, conn) -> None:
    if db.get_job(conn, args.job_id) is None:
        raise SystemExit(f"job #{args.job_id} not found")
    try:
        new_status = db.set_status(
            conn,
            args.job_id,
            args.status,
            reject_reason=args.reason,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"job #{args.job_id} -> {new_status.value}")


def cmd_mark_applied(args, conn) -> None:
    if db.get_job(conn, args.job_id) is None:
        raise SystemExit(f"job #{args.job_id} not found")
    try:
        applied_at = db.mark_applied(conn, args.job_id)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"job #{args.job_id} -> applied ({applied_at})")


def cmd_dashboard(args) -> None:
    app_path = ROOT / "dashboard" / "app.py"
    cmd = [sys.executable, "-m", "streamlit", "run", str(app_path)]
    raise SystemExit(subprocess.call(cmd, cwd=str(ROOT)))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="job-applier",
        description="Collect, filter and score job postings into a review queue.",
    )
    parser.add_argument("--db", default=None, help="path to SQLite DB (default: data/jobs.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("seed-demo", help="insert demo jobs, then filter and score them")
    p_demo.add_argument("--limit", type=int, default=50)
    p_demo.add_argument("--offline", action="store_true", help="force heuristic scoring")
    p_demo.set_defaults(func=cmd_seed_demo)

    p_collect = sub.add_parser("collect", help="fetch jobs from company boards and email alerts")
    p_collect.add_argument(
        "--source",
        choices=["greenhouse", "lever", "ashby", "email", "linkedin", "naukri"],
        default=None,
        help="only this source (default: all)",
    )
    p_collect.set_defaults(func=cmd_collect)

    p_filter = sub.add_parser("filter", help="apply deterministic filters to new jobs")
    p_filter.set_defaults(func=cmd_filter)

    p_score = sub.add_parser("score", help="score new jobs with NVIDIA NIM or heuristic")
    p_score.add_argument("--limit", type=int, default=50)
    p_score.add_argument("--offline", action="store_true", help="force heuristic scoring")
    p_score.set_defaults(func=cmd_score)

    p_run = sub.add_parser("run", help="collect, filter and score in one go")
    p_run.add_argument(
        "--source",
        choices=["greenhouse", "lever", "ashby", "email", "linkedin", "naukri"],
        default=None,
    )
    p_run.add_argument("--limit", type=int, default=30)
    p_run.add_argument("--target", type=int, default=30, help="stop once this many pending jobs exist (default: 30)")
    p_run.add_argument("--offline", action="store_true", help="force heuristic scoring")
    p_run.set_defaults(func=cmd_run)

    p_reset = sub.add_parser("reset-db", help="delete all rows in the database to start fresh")
    p_reset.add_argument("--yes", action="store_true", help="confirm deleting all stored data")
    p_reset.set_defaults(func=cmd_reset_db)

    p_list = sub.add_parser("list", help="list jobs in the database")
    p_list.add_argument("--status", choices=[s.value for s in Status], default=None)
    p_list.add_argument("--min-score", type=int, default=None)
    p_list.add_argument("--limit", type=int, default=30)
    p_list.set_defaults(func=cmd_list)

    p_stats = sub.add_parser("stats", help="show database and LLM usage stats")
    p_stats.set_defaults(func=cmd_stats)

    p_set = sub.add_parser("set-status", help="change a job's status")
    p_set.add_argument("job_id", type=int)
    p_set.add_argument("status", choices=[s.value for s in Status])
    p_set.add_argument("--reason", default=None)
    p_set.set_defaults(func=cmd_set_status)

    p_applied = sub.add_parser("mark-applied", help="mark a job as manually applied")
    p_applied.add_argument("job_id", type=int)
    p_applied.set_defaults(func=cmd_mark_applied)

    p_dash = sub.add_parser("dashboard", help="open the Streamlit review dashboard")
    p_dash.set_defaults(func=cmd_dashboard)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "dashboard":
        args.func(args)
        return 0
    conn = db.get_conn(args.db)
    try:
        args.func(args, conn)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
