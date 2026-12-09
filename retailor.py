"""
Re-tailor the resume of every job still waiting for review (open `job-review` issue) — e.g. after
resume/master.yaml changed. Rewrites the packet's PDF + ats.json and refreshes the issue title/body.
Form answers are kept (they don't depend on the resume).

    venv/bin/python retailor.py            # all open review issues
    venv/bin/python retailor.py 12 15      # only these issue numbers
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

if not (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")):
    os.environ["GITHUB_TOKEN"] = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True).stdout.strip()

import review_flow as rf  # noqa: E402
from config import DB_PATH  # noqa: E402
from db import get_details  # noqa: E402
from job_filter import evaluate  # noqa: E402
from tailor.pipeline import tailor  # noqa: E402
from tailor.render import Renderer  # noqa: E402


def open_issues():
    out, page = [], 1
    while True:
        res = rf._gh("GET", f"/repos/{rf.REPO}/issues",
                     params={"labels": "job-review", "state": "open", "per_page": 100, "page": page}) or []
        for iss in res:
            m = re.search(r"packet:([a-z0-9-]+)", iss.get("body") or "")
            if m:
                out.append((iss["number"], m.group(1), iss))
        if len(res) < 100:
            return out
        page += 1


def full_job(meta, con):
    """Packet metadata + the stored JD from the DB (the tailoring input)."""
    row = con.execute("SELECT * FROM jobs WHERE job_key=?", (meta["job_key"],)).fetchone()
    j = dict(row) if row else {}
    j.update(get_details([meta["job_key"]]).get(meta["job_key"], {}))
    j.update({k: v for k, v in meta.items() if v not in (None, "")})
    evaluate(j)
    j["fit_score"] = meta.get("fit_score") or j.get("fit_score")
    return j


def main(only=None):
    issues = open_issues()
    if only:
        issues = [i for i in issues if i[0] in only]
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    work = tempfile.mkdtemp(prefix="retailor_")
    done = 0
    with Renderer() as R:
        for num, pid, iss in issues:
            d = os.path.join(rf.REVIEW_DIR, pid)
            if not os.path.isdir(d):
                print(f"#{num}: packet {pid} missing locally — skipped")
                continue
            meta, answers, _ = rf.load_packet(pid)
            job = full_job(meta, con)
            if len(job.get("description") or "") < 200:
                print(f"#{num}: no stored job description — skipped")
                continue
            old = json.load(open(os.path.join(d, "ats.json"), encoding="utf-8")).get("total")
            t = tailor(job, os.path.join(work, pid), renderer=R)
            shutil.copy(t["pdf"], os.path.join(d, meta["pdf"]))
            a = t["ats"]
            with open(os.path.join(d, "ats.json"), "w", encoding="utf-8") as f:
                json.dump({"total": a["total"], "parts": a["parts"], "target_met": t["target_met"],
                           "max_possible": t["max_possible"], "missing_have": a["missing_have"],
                           "missing_lack": a["missing_lack"], "missing_keywords": a["missing_keywords"],
                           "notes": a["notes"], "stage": t.get("stage"),
                           "guard_rejections": t["doc"].get("_guard_rejections", [])}, f, indent=1)
            pk = {"id": pid, "dir": d, "pdf": os.path.join(d, meta["pdf"]), "status": answers.get("status"),
                  "detail": answers.get("detail", ""), "fields": answers.get("fields", []),
                  "unanswered": answers.get("unanswered", []), "ats": a, "target_met": t["target_met"],
                  "max_possible": t["max_possible"], "job": meta}
            title = re.sub(r"ATS \d+(\.\d+)?\)", f"ATS {a['total']:.0f})", iss["title"])
            rf._gh("PATCH", f"/repos/{rf.REPO}/issues/{num}", json={"title": title, "body": rf.issue_body(pk)})
            done += 1
            print(f"#{num:<3} {meta['company'][:22]:22} {meta['title'][:42]:42} ATS {old} -> {a['total']}", flush=True)
    print(f"re-tailored {done}/{len(issues)}")


if __name__ == "__main__":
    main({int(x) for x in sys.argv[1:]} or None)
