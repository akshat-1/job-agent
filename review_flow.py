"""
Review-before-submit flow.

For each top-ranked job the pipeline tailors a resume and (on Greenhouse/Ashby/Lever) autofills the form
WITHOUT submitting. This module stores a "review packet" and opens a GitHub issue for it:

    review/<packet_id>/
        <Name>_Resume.pdf          tailored resume (the file that gets uploaded)
        ats.json                   ATS score breakdown
        answers.json               every field + value the agent filled, and what it could not answer
        job.json                   what assist.py needs to re-open the form
        screenshot.jpg             the filled form

Issue labels:  job-review (always) · needs-input · captcha-likely · manual-apply
               · applied (set when you press "I submitted it")
"""
import json
import os
import re
import shutil
import time
from datetime import datetime, timezone

import requests

from config import BASE_DIR, CANDIDATE_PROFILE as P

REVIEW_DIR = os.path.join(BASE_DIR, "review")
def _repo_from_git():
    import subprocess
    try:
        url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=BASE_DIR, capture_output=True, text=True,
                             timeout=5).stdout.strip()
    except Exception:
        return ""
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else ""


REPO = os.environ.get("GITHUB_REPOSITORY") or _repo_from_git()
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
API = "https://api.github.com"
JOB_KEYS = ("job_key", "source", "ats", "ats_board", "ats_job_id", "apply_url", "url", "title", "company",
            "location", "category", "level", "canonical_url", "posted_at")
LABELS = {"job-review": "1f6feb", "needs-input": "d93f0b", "captcha-likely": "fbca04", "submit": "0e8a16",
          "applied": "5319e7", "submit-failed": "b60205", "manual-apply": "c5def5"}


def log(msg):
    print(f"[Review] {msg}", flush=True)


def _slug(t, n=40):
    return re.sub(r"[^A-Za-z0-9]+", "-", t or "").strip("-")[:n]


def packet_id(job):
    import hashlib
    h = hashlib.sha1(job["job_key"].encode()).hexdigest()[:8]
    return f"{_slug(job.get('company'), 20)}-{_slug(job.get('title'), 40)}-{h}".lower()


def _mask(label, value):
    digits = re.sub(r"\D", "", str(value or ""))
    if re.search(r"phone|mobile|contact number", label or "", re.I) or (
            P.get("phone_national") and P["phone_national"] in digits):
        return "(your phone number)"
    return value


# ---------------------------------------------------------------------------
# Packets
# ---------------------------------------------------------------------------
def build_packet(job, tailored, status, detail, filled=None):
    pid = packet_id(job)
    d = os.path.join(REVIEW_DIR, pid)
    os.makedirs(d, exist_ok=True)
    pdf_name = os.path.basename(tailored["pdf"])
    shutil.copy(tailored["pdf"], os.path.join(d, pdf_name))
    ats = tailored["ats"]
    with open(os.path.join(d, "ats.json"), "w", encoding="utf-8") as f:
        json.dump({"total": ats["total"], "parts": ats["parts"], "target_met": tailored["target_met"],
                   "max_possible": tailored["max_possible"], "missing_have": ats["missing_have"],
                   "missing_lack": ats["missing_lack"], "missing_keywords": ats["missing_keywords"],
                   "notes": ats["notes"], "stage": tailored.get("stage"),
                   "guard_rejections": tailored["doc"].get("_guard_rejections", [])}, f, indent=1)
    filled = filled or {}
    fields = [{"label": x.get("label"), "value": _mask(x.get("label"), x.get("value")),
               "required": x.get("required", False)} for x in filled.get("fields", [])]
    with open(os.path.join(d, "answers.json"), "w", encoding="utf-8") as f:
        json.dump({"status": status, "detail": detail, "fields": fields,
                   "unanswered": filled.get("unanswered", []),
                   "overrides": {}}, f, indent=1, ensure_ascii=False)
    meta = {k: job.get(k) for k in JOB_KEYS}
    meta.update(fit_score=job.get("fit_score"), fit_breakdown=job.get("fit_breakdown"),
                salary=(job.get("salary") or {}).get("display"), matched_skills=job.get("matched_skills"),
                missing_skills=job.get("missing_skills"), pdf=pdf_name,
                created=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    with open(os.path.join(d, "job.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1, ensure_ascii=False)
    shot = filled.get("screenshot")
    if shot and os.path.exists(shot):
        _save_small_jpeg(shot, os.path.join(d, "screenshot.jpg"))
    return {"id": pid, "dir": d, "pdf": os.path.join(d, pdf_name), "status": status, "detail": detail,
            "fields": fields, "unanswered": filled.get("unanswered", []), "ats": ats,
            "target_met": tailored["target_met"], "max_possible": tailored["max_possible"], "job": meta}


def _save_small_jpeg(src, dst, width=900):
    try:
        from PIL import Image
        im = Image.open(src).convert("RGB")
        if im.width > width:
            im = im.resize((width, int(im.height * width / im.width)))
        im.save(dst, "JPEG", quality=60, optimize=True)
    except Exception:
        shutil.copy(src, dst)


def load_packet(pid):
    d = os.path.join(REVIEW_DIR, pid)
    with open(os.path.join(d, "job.json"), encoding="utf-8") as f:
        job = json.load(f)
    with open(os.path.join(d, "answers.json"), encoding="utf-8") as f:
        answers = json.load(f)
    return job, answers, os.path.join(d, job["pdf"])


def prune(days=30):
    if not os.path.isdir(REVIEW_DIR):
        return
    cutoff = time.time() - days * 86400
    for name in os.listdir(REVIEW_DIR):
        p = os.path.join(REVIEW_DIR, name)
        if os.path.isdir(p) and os.path.getmtime(p) < cutoff:
            shutil.rmtree(p, ignore_errors=True)


# ---------------------------------------------------------------------------
# GitHub issues
# ---------------------------------------------------------------------------
def _gh(method, path, **kw):
    if not TOKEN:
        return None
    r = requests.request(method, f"{API}{path}", timeout=30, headers={
        "Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"}, **kw)
    if r.status_code >= 400:
        log(f"GitHub API {method} {path}: {r.status_code} {r.text[:200]}")
        return None
    return r.json() if r.text else {}


def ensure_labels():
    existing = {l["name"] for l in (_gh("GET", f"/repos/{REPO}/labels", params={"per_page": 100}) or [])}
    for name, color in LABELS.items():
        if name not in existing:
            _gh("POST", f"/repos/{REPO}/labels", json={"name": name, "color": color})


def _blob(path, raw=False):
    rel = os.path.relpath(path, BASE_DIR).replace(os.sep, "/")
    return f"https://github.com/{REPO}/blob/main/{rel}" + ("?raw=true" if raw else "")


def issue_body(pk):
    j, a = pk["job"], pk["ats"]
    met = "✅ meets the 85 target" if pk["target_met"] else \
        f"⚠️ below 85 (best truthful score; max possible ≈ {pk['max_possible']:.0f})"
    rows = "\n".join(f"| {'**' if f['required'] else ''}{(f['label'] or '').replace('|', '/')[:90]}"
                     f"{'**' if f['required'] else ''} | {str(f['value'] or '—').replace('|', '/').replace(chr(10), ' ')[:160]} |"
                     for f in pk["fields"])
    un = "\n".join(f"- [ ] {u}" for u in pk["unanswered"]) or "_none_"
    fb = " · ".join(f"{k} {v:g}" for k, v in (j.get("fit_breakdown") or {}).items())
    parts = " · ".join(f"{k} {v:g}" for k, v in a["parts"].items())
    captcha = ""
    shot = os.path.join(pk["dir"], "screenshot.jpg")
    return f"""<!-- packet:{pk['id']} -->
**{j['title']}** at **{j['company']}** — {j.get('location') or ''}
[Job posting]({j.get('url')}) · [Application form]({j.get('apply_url')}) · Salary: {j.get('salary') or 'not disclosed'}

| Fit to your profile | ATS score of tailored resume |
|---|---|
| **{j.get('fit_score', 0):.0f}/100** — {fb} | **{a['total']:.0f}/100** {met}<br>{parts} |

**Tailored resume:** [{os.path.basename(pk['pdf'])}]({_blob(pk['pdf'])})
Skills the JD asks for that you don't have (not added): {', '.join(a['missing_lack'][:8]) or '—'}

### What the agent filled in
Status: `{pk['status']}` — {pk['detail']}
| Field | Value |
|---|---|
{rows}

### Still needs you
{un}
{captcha}

### To submit (on your laptop)
- Click **[Open autofilled form](http://localhost:8765/open/{pk['id']})** (or run `venv/bin/python assist.py {pk['id']}`).
  A browser opens with everything filled in and this resume attached. Log in / solve the CAPTCHA if the site asks,
  check the answers, click the site's Submit, then press **✅ I submitted it** in the agent box — this issue closes.
- On other pages of the application (or any site the agent can't prefill), press **⚡ Autofill this page**.
- **Not interested?** Just close the issue.

![filled form]({_blob(shot, raw=True)})
"""


def create_issue(pk):
    """Open (or reuse) the review issue for a packet. Returns its html_url or ''."""
    if not TOKEN:
        return ""
    j, a = pk["job"], pk["ats"]
    title = f"[Review] {j['title'][:70]} — {j['company'][:30]} (fit {j.get('fit_score', 0):.0f} · ATS {a['total']:.0f})"
    labels = ["job-review"]
    if pk["unanswered"]:
        labels.append("needs-input")
    if j.get("ats") == "ashby":
        labels.append("captcha-likely")
    if pk["status"] == "tailored":
        labels = ["job-review", "manual-apply"]
    found = _gh("GET", "/search/issues", params={"q": f'repo:{REPO} is:issue "packet:{pk["id"]}" in:body'})
    if found and found.get("items"):
        return found["items"][0]["html_url"]
    res = _gh("POST", f"/repos/{REPO}/issues", json={"title": title, "body": issue_body(pk), "labels": labels})
    return (res or {}).get("html_url", "")


def comment(issue_number, text, close=False, add_labels=(), remove_label=None):
    _gh("POST", f"/repos/{REPO}/issues/{issue_number}/comments", json={"body": text})
    if add_labels:
        _gh("POST", f"/repos/{REPO}/issues/{issue_number}/labels", json={"labels": list(add_labels)})
    if remove_label:
        _gh("DELETE", f"/repos/{REPO}/issues/{issue_number}/labels/{remove_label}")
    if close:
        _gh("PATCH", f"/repos/{REPO}/issues/{issue_number}", json={"state": "closed", "state_reason": "completed"})


def packet_from_issue(issue_number):
    iss = _gh("GET", f"/repos/{REPO}/issues/{issue_number}")
    m = re.search(r"packet:([a-z0-9-]+)", (iss or {}).get("body") or "")
    return m.group(1) if m else None


def find_issue_for_packet(pid):
    found = _gh("GET", "/search/issues", params={"q": f'repo:{REPO} is:issue "packet:{pid}" in:body'})
    return found["items"][0]["number"] if found and found.get("items") else None


def sync_applied():
    """Issues you closed with the `applied` label (e.g. after review.py) -> DB status 'applied'."""
    from db import record_application, get_application
    res = _gh("GET", f"/repos/{REPO}/issues", params={"labels": "job-review,applied", "state": "all", "per_page": 100})
    n = 0
    for iss in res or []:
        m = re.search(r"packet:([a-z0-9-]+)", iss.get("body") or "")
        if not m or not os.path.isdir(os.path.join(REVIEW_DIR, m.group(1))):
            continue
        job, _, pdf = load_packet(m.group(1))
        url = job.get("canonical_url") or job.get("url")
        row = get_application(url)
        if row and row["status"] == "applied":
            continue
        record_application(url, job["title"], job.get("company", ""), job.get("ats", ""), pdf, "",
                           status="applied", detail=f"Submitted after review (issue #{iss['number']})",
                           job_key=job.get("job_key", ""))
        n += 1
    if n:
        log(f"marked {n} reviewed application(s) as applied")
