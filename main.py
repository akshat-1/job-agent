"""
Pipeline: discover jobs -> full JD + salary + form -> rank by fit -> tailor a resume for the best ones ->
autofill their application forms WITHOUT submitting -> review packet + GitHub issue -> e-mail report.

Nothing is ever submitted here. You submit each application yourself in the assisted browser
(click "Open autofilled form" in the e-mail, or run `python assist.py <packet-id>`).

Usage:
  python main.py                 # one full cycle (what CI runs)
  python main.py --dry-run       # no DB writes, no issues (packets + report still written locally)
  python main.py --no-apply      # only list/rank new openings (no tailoring / autofill)
  python main.py --no-email      # don't send mail (report still written to logs/)
  python main.py --top 5         # tailor + autofill this many jobs
  python main.py --tailor-only <job-url-or-key>   # tailor one already-seen job and print its ATS report
  python main.py --sources greenhouse ashby lever
"""
import argparse
import os
import sys
import tempfile
import time
import traceback
from datetime import datetime

import config
from db import (init_db, upsert_jobs, filter_new_jobs, record_application, should_attempt, application_stats,
                count_jobs, prune_old_jobs, normalize_url, save_details)
from job_sources import fetch_all

REVIEWABLE = ("greenhouse", "ashby", "lever")


def canonical_url(job):
    """Stable URL used as the application key (matches the format of historical DB rows)."""
    if job.get("ats") == "greenhouse" and job.get("ats_board") and job.get("ats_job_id"):
        return f"https://job-boards.greenhouse.io/{job['ats_board']}/jobs/{job['ats_job_id']}"
    return normalize_url(job.get("url"))


def pick_for_review(jobs, top_n):
    """Best-fit jobs we haven't prepared before: login-free ATS first (they can be autofilled), then others."""
    out = []
    for j in jobs:
        if j.get("category") not in ("india", "remote_global", "remote_unspecified") or j.get("below_floor"):
            continue
        if j.get("level") == "intern" and not config.AUTO_APPLY_INTERNSHIPS:
            continue
        j["canonical_url"] = canonical_url(j)
        if not should_attempt(j["canonical_url"], phone_available=bool(config.CANDIDATE_PROFILE["phone"])):
            continue
        out.append(j)
    ats = [j for j in out if j.get("ats") in REVIEWABLE]
    other = [j for j in out if j.get("ats") not in REVIEWABLE]
    n_ats = min(len(ats), max(top_n - 2, top_n * 2 // 3))
    chosen = ats[:n_ats] + other[:top_n - n_ats]
    return sorted(chosen, key=lambda j: -j.get("fit_score", 0))


def prepare_reviews(jobs, dry_run, top_n):
    """Tailor + autofill (no submit) + packet + issue. Returns list of report entries."""
    from applier import AutoApplier
    from tailor.pipeline import tailor
    from tailor.render import Renderer
    import review_flow

    chosen = pick_for_review(jobs, top_n)
    print(f"[Pipeline] preparing {len(chosen)} job(s) for your review", flush=True)
    if not chosen:
        return []
    if dry_run:   # never commit dry-run packets
        review_flow.REVIEW_DIR = os.path.join(config.LOG_DIR, "review_dryrun")
    else:
        review_flow.ensure_labels()
    entries = []
    work = tempfile.mkdtemp(prefix="tailor_")
    with AutoApplier(dry_run=True) as applier, Renderer(browser=applier._browser) as renderer:
        for i, j in enumerate(chosen):
            print(f"[Pipeline] ({i + 1}/{len(chosen)}) {j['company']} | {j['title']} | fit {j.get('fit_score')}",
                  flush=True)
            try:
                t = tailor(j, os.path.join(work, str(i)), renderer=renderer)
                print(f"[Pipeline]   tailored resume: ATS {t['ats']['total']} "
                      f"({'target met' if t['target_met'] else 'max possible ~' + str(t['max_possible'])}, {t['stage']})",
                      flush=True)
                filled = {}
                if j.get("ats") in REVIEWABLE:
                    status, detail = applier.apply(j, t["pdf"], mode="review")
                    filled = applier.last
                else:
                    status, detail = "tailored", f"Apply on {j.get('source')} with the tailored resume (login needed)"
            except Exception as ex:
                traceback.print_exc()
                status, detail, t, filled = "failed", f"crash: {ex}", None, {}
            print(f"[Pipeline]   => {status}: {detail[:160]}", flush=True)
            entry = dict(j, status=status, detail=detail)
            if t:
                pk = review_flow.build_packet(j, t, status, detail, filled)
                entry.update(packet=pk["id"], tailored_pdf=pk["pdf"], ats=t["ats"], ats_target_met=t["target_met"],
                             ats_max=t["max_possible"], unanswered=pk["unanswered"])
                if not dry_run and status in ("ready_for_review", "needs_input", "tailored"):
                    entry["issue_url"] = review_flow.create_issue(pk)
            if not dry_run and status not in ("closed",):
                record_application(j["canonical_url"], j["title"], j.get("company", ""), j.get("ats", ""),
                                   entry.get("tailored_pdf", ""), j.get("description", "")[:500],
                                   status=status if status != "failed" else "failed", detail=detail,
                                   job_key=j["job_key"])
            entries.append(entry)
    return entries


def run_agent_pipeline(dry_run=None, do_apply=None, send_email=True, sources=None, top_n=None):
    dry_run = config.DRY_RUN if dry_run is None else dry_run
    do_apply = config.AUTO_APPLY_ENABLED if do_apply is None else do_apply
    top_n = config.TAILOR_TOP_N if top_n is None else top_n

    print("=" * 70)
    print(f"[{datetime.now().isoformat(timespec='seconds')}] JOB AGENT CYCLE  dry_run={dry_run} prepare={do_apply}")
    print("=" * 70, flush=True)
    init_db()
    if not dry_run:
        try:
            import review_flow
            review_flow.sync_applied()
        except Exception as ex:
            print(f"[Pipeline] issue sync skipped: {ex}")

    # 1) Discover + rank
    jobs, stats = fetch_all(sources)
    new_jobs = filter_new_jobs(jobs) if dry_run else upsert_jobs(jobs)
    if not dry_run:
        save_details(jobs)
    listing = [j for j in new_jobs if j.get("relevant")]
    print(f"[Pipeline] relevant={len(jobs)} new_listed={len(listing)}", flush=True)

    # 2) Tailor + autofill for review (never submits)
    reviews = prepare_reviews(jobs, dry_run, top_n) if do_apply else []
    if config.LLM_API_KEYS:
        from tailor.rewrite import POOL
        print(f"[Pipeline] LLM usage: {POOL.summary()}", flush=True)
    ready = [r for r in reviews if r["status"] in ("ready_for_review", "needs_input", "tailored")]
    problems = [r for r in reviews if r not in ready and r["status"] != "closed"]

    # 3) Report
    totals = {"jobs": count_jobs(), "apps": application_stats()}
    from email_notifier import send_report
    send_report(ready, problems, [], listing, stats, totals, dry_run=dry_run, send=send_email)
    if not dry_run:
        prune_old_jobs()
        import review_flow
        review_flow.prune()
    print(f"[Pipeline] DONE ready_for_review={len(ready)} problems={len(problems)} new_listed={len(listing)}",
          flush=True)
    return {"ready": ready, "problems": problems, "new": listing, "stats": stats}


def tailor_only(key):
    """Tailor one job already in the DB (by URL or job_key) and print the ATS report."""
    import json
    import sqlite3
    from db import get_details
    from scoring import rank
    from tailor.pipeline import tailor
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    row = con.execute("SELECT * FROM jobs WHERE job_key=? OR url=? OR apply_url=?", (key, key, key)).fetchone()
    if not row:
        print("Job not found in the DB (it must have been seen by a run).")
        return
    job = dict(row)
    job.update(get_details([job["job_key"]]).get(job["job_key"], {}))
    from job_filter import evaluate
    evaluate(job)
    rank([job])
    out = os.path.join(config.LOG_DIR, "tailored", job["job_key"].replace(":", "_").replace("/", "_")[:80])
    res = tailor(job, out)
    print(json.dumps({k: res["ats"][k] for k in ("total", "parts", "missing_have", "missing_lack",
                                                 "missing_keywords", "notes")}, indent=1))
    print("PDF:", res["pdf"], "| target met:", res["target_met"], "| max possible:", res["max_possible"])


def start_scheduler(**kw):
    import schedule
    for t in config.SCHEDULE_TIMES:
        schedule.every().day.at(t).do(run_agent_pipeline, **kw)
    print(f"[Scheduler] running at {config.SCHEDULE_TIMES}")
    run_agent_pipeline(**kw)
    while True:
        schedule.run_pending()
        time.sleep(30)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Job discovery + review-first application agent")
    ap.add_argument("--dry-run", action="store_true", help="no DB writes and no GitHub issues")
    ap.add_argument("--no-apply", action="store_true", help="only discover/rank jobs")
    ap.add_argument("--no-email", action="store_true", help="do not send the e-mail")
    ap.add_argument("--sources", nargs="*", help="subset of sources to run")
    ap.add_argument("--top", type=int, default=None, help="how many jobs to tailor + autofill")
    ap.add_argument("--tailor-only", metavar="JOB", help="tailor one known job (URL or job_key)")
    ap.add_argument("--schedule", action="store_true", help="run continuously at SCHEDULE_TIMES")
    a = ap.parse_args(argv)
    if a.tailor_only:
        return tailor_only(a.tailor_only)
    kw = dict(dry_run=True if a.dry_run else None, do_apply=False if a.no_apply else None,
              send_email=not a.no_email, sources=a.sources, top_n=a.top)
    if a.schedule:
        start_scheduler(**kw)
    else:
        run_agent_pipeline(**kw)


if __name__ == "__main__":
    sys.exit(main())
