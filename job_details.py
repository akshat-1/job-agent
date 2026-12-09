"""
Second pass over relevant jobs: full job descriptions, salary, the real apply target, and the
application-form schema.

    enrich(jobs)        full JD for Workday / LinkedIn / Naukri-type pages; resolve ATS apply links
    attach_forms(jobs)  form schema (questions + which ones we can answer) for Greenhouse / Ashby / Lever

Everything is cached in the jobs table (db.get_details / db.save_details) so a posting is fetched once.
"""
import concurrent.futures as cf
import html
import re
import time
from collections import defaultdict

import requests

from config import FIRECRAWL_API_KEY, FIRECRAWL_BASE_URL, HEADLESS
from job_sources import _get, strip_html

ATS_LINK_RE = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)/jobs/(\d+)")),
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_app\?for=([\w-]+)&(?:amp;)?token=(\d+)")),
    ("lever", re.compile(r"jobs\.lever\.co/([\w.-]+)/([0-9a-f]{8}-[0-9a-f-]{27})")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)/([0-9a-f]{8}-[0-9a-f-]{27})")),
]
LOGIN_ONLY = {"workday", "linkedin", "naukri", "instahyre", "wellfound", "cutshort"}


def log(msg):
    print(f"[Details] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Apply-target resolution
# ---------------------------------------------------------------------------
def resolve_ats(job):
    """If a board/LinkedIn job actually applies through Greenhouse/Lever/Ashby, point it there."""
    if job.get("ats") in ("greenhouse", "lever", "ashby"):
        return job
    blob = " ".join(filter(None, [job.get("apply_url"), job.get("url"), job.get("description_html", "")]))
    for ats, rx in ATS_LINK_RE:
        m = rx.search(blob)
        if not m:
            continue
        board, jid = m.group(1), m.group(2)
        job.update(ats=ats, ats_board=board, ats_job_id=jid, resolved_from=job.get("source"))
        if ats == "greenhouse":
            job["apply_url"] = f"https://job-boards.greenhouse.io/embed/job_app?for={board}&token={jid}"
        elif ats == "lever":
            job["apply_url"] = f"https://jobs.lever.co/{board}/{jid}/apply"
        else:
            job["apply_url"] = f"https://jobs.ashbyhq.com/{board}/{jid}/application"
        break
    return job


# ---------------------------------------------------------------------------
# Full descriptions
# ---------------------------------------------------------------------------
def _workday_detail(job):
    r = _get(job["wd_api"], headers={"Accept": "application/json", "Content-Type": "application/json"})
    if r is None or r.status_code != 200:
        return job
    info = r.json().get("jobPostingInfo", {})
    job["description"] = strip_html(info.get("jobDescription", ""))
    if info.get("externalUrl"):
        job["url"] = info["externalUrl"]
    job["commitment"] = info.get("timeType", "")
    return job


def _workday_all(jobs):
    """Workday rate-limits per tenant: sequential within a tenant, tenants in parallel."""
    by_tenant = defaultdict(list)
    for j in jobs:
        by_tenant[j.get("ats_board")].append(j)

    def run(group):
        for j in group:
            _workday_detail(j)
            time.sleep(0.6)
    with cf.ThreadPoolExecutor(6) as ex:
        list(ex.map(run, by_tenant.values()))


_LI_DESC = re.compile(r'show-more-less-html__markup[^>]*>(.*?)</div>', re.S)
_LI_CRIT = re.compile(r'description__job-criteria-subheader">\s*(.*?)\s*</h3>\s*<span[^>]*>\s*(.*?)\s*</span>', re.S)
_LI_SAL = re.compile(r'compensation__salary">\s*(.*?)\s*</div>', re.S)


def _linkedin_detail(job):
    m = re.search(r"(\d{6,})$", job["job_key"])
    if not m:
        return job
    r = _get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{m.group(1)}", headers={"Accept": "text/html"})
    if r is None or r.status_code != 200:
        return job
    page = r.text
    d = _LI_DESC.search(page)
    if d:
        job["description_html"] = d.group(1)
        job["description"] = strip_html(d.group(1))
    crit = {html.unescape(k).strip().lower(): html.unescape(v).strip() for k, v in _LI_CRIT.findall(page)}
    job["seniority"] = crit.get("seniority level", "")
    job["commitment"] = crit.get("employment type", "")
    s = _LI_SAL.search(page)
    if s and not job.get("salary_text"):
        job["salary_text"] = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s.group(1)))).strip()
    return job


def _linkedin_all(jobs, cap=150):
    done = 0
    for j in jobs[:cap]:
        _linkedin_detail(j)
        done += 1
        time.sleep(1.0)
    if len(jobs) > cap:
        log(f"LinkedIn details capped at {cap}/{len(jobs)}")
    return done


def _firecrawl_scrape(job):
    if not FIRECRAWL_API_KEY:
        return job
    try:
        r = requests.post(f"{FIRECRAWL_BASE_URL}/scrape", timeout=60,
                          headers={"Authorization": f"Bearer {FIRECRAWL_API_KEY}"},
                          json={"url": job["url"], "formats": ["markdown"], "onlyMainContent": True})
        if r.status_code == 200:
            md = (r.json().get("data") or {}).get("markdown") or ""
            if len(md) > len(job.get("description") or ""):
                job["description"] = md[:12000]
    except Exception as e:
        log(f"firecrawl scrape failed: {e}")
    return job


def _browser_text(jobs):
    """Last resort for pages with no API: render with Playwright and read the main text."""
    if not jobs:
        return
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS)
        ctx = browser.new_context()
        for j in jobs:
            try:
                page = ctx.new_page()
                page.goto(j["url"], wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                txt = page.locator("main").first.inner_text(timeout=4000) if page.locator("main").count() \
                    else page.inner_text("body")
                if len(txt) > len(j.get("description") or ""):
                    j["description"] = txt[:12000]
                page.close()
            except Exception as e:
                log(f"browser scrape failed {j['url'][:70]}: {e.__class__.__name__}")
        browser.close()


def enrich(jobs, use_browser=True):
    """Fill full descriptions where the listing API didn't provide them. Mutates and returns jobs."""
    from db import get_details
    cached = get_details([j["job_key"] for j in jobs])
    todo = []
    for j in jobs:
        c = cached.get(j["job_key"])
        if c and c.get("description"):
            for k, v in c.items():
                if v and not j.get(k):
                    j[k] = v
            j["_cached"] = True
        elif len(j.get("description") or "") < 300:
            todo.append(j)

    wd = [j for j in todo if j.get("wd_api")]
    li = [j for j in todo if j.get("source") == "linkedin"]
    fc = [j for j in todo if j.get("source") in ("naukri", "instahyre", "wellfound", "cutshort")]
    rest = [j for j in todo if j not in wd and j not in li and j not in fc]
    t0 = time.time()
    with cf.ThreadPoolExecutor(3) as ex:
        futs = [ex.submit(_workday_all, wd), ex.submit(_linkedin_all, li),
                ex.submit(lambda: [_firecrawl_scrape(j) for j in fc[:25]])]
        for f in futs:
            try:
                f.result()
            except Exception as e:
                log(f"detail worker crashed: {e}")
    if use_browser:
        _browser_text([j for j in rest if j.get("url")][:30])
    for j in jobs:
        resolve_ats(j)
        j.pop("description_html", None)
    got = sum(1 for j in todo if len(j.get("description") or "") >= 300)
    log(f"descriptions: {len(cached)} cached, fetched {got}/{len(todo)} "
        f"(workday {len(wd)}, linkedin {len(li)}, firecrawl {len(fc)}, other {len(rest)}) in {time.time() - t0:.0f}s")
    return jobs


# ---------------------------------------------------------------------------
# Application forms
# ---------------------------------------------------------------------------
def _lever_form(job):
    """Lever has no public questions API: read the apply page (static HTML)."""
    r = _get(job["apply_url"], headers={"Accept": "text/html"})
    if r is None or r.status_code != 200:
        return None
    page = r.text
    fields = []
    for block in re.findall(r'<li class="application-question[^"]*"(.*?)</li>', page, re.S):
        label = re.search(r'application-label[^>]*>(.*?)</div>', block, re.S)
        label = strip_html(label.group(1)).replace("✱", "").strip() if label else ""
        required = "✱" in block or "required" in block
        if re.search(r'type="file"', block):
            kind = "file"
        elif "<textarea" in block:
            kind = "textarea"
        elif "<select" in block:
            kind = "select"
        elif 'type="radio"' in block:
            kind = "select"
        elif 'type="checkbox"' in block:
            kind = "multiselect"
        else:
            kind = "text"
        options = [strip_html(o) for o in re.findall(r'<option[^>]*>(.*?)</option>', block)] or \
            re.findall(r'type="(?:radio|checkbox)"[^>]*value="([^"]*)"', block)
        name = re.search(r'name="([^"]+)"', block)
        fields.append({"label": label, "required": required, "kind": kind,
                       "name": name.group(1) if name else "", "options": [o for o in options if o]})
    return fields


def form_schema(job):
    """List of {label, required, kind, options, value} with our proposed answer (None = can't answer)."""
    from applier import AutoApplier, Result
    from answers import answer
    from config import CANDIDATE_PROFILE as P
    ats = job.get("ats")
    if ats in LOGIN_ONLY or ats not in ("greenhouse", "ashby", "lever"):
        return {"status": "login_required" if ats in LOGIN_ONLY else "external", "fields": []}
    stub = AutoApplier.__new__(AutoApplier)
    try:
        if ats == "greenhouse":
            plan = stub._greenhouse_plan(job, strict=False)
        elif ats == "ashby":
            plan = stub._ashby_plan(job, strict=False)
        else:
            plan = _lever_form(job) or []
            basics = {"name": P["name"], "email": P["email"], "phone": P["phone"] or None,
                      "org": P["current_company"], "urls[LinkedIn]": P["linkedin"], "urls[GitHub]": P["github"],
                      "urls[Portfolio]": P["website"], "location": P["location"], "resume": "__RESUME__"}
            for f in plan:
                f["value"] = basics[f["name"]] if f["name"] in basics else \
                    None if f["kind"] == "file" else answer(f["label"], f["kind"], f["options"], job, f["required"])
    except Result as r:
        return {"status": r.status, "fields": [], "detail": r.detail}
    except Exception as e:
        return {"status": "error", "fields": [], "detail": str(e)[:200]}
    fields = [{k: f.get(k) for k in ("label", "required", "kind", "options", "value", "name")} for f in plan]
    for f in fields:
        if isinstance(f.get("options"), list):
            f["options"] = f["options"][:30]
    req = [f for f in fields if f["required"]]
    unanswered = [f["label"] for f in req if f["value"] in (None, "", [])]
    return {"status": "ok", "fields": fields, "required": len(req), "unanswered": unanswered}


def attach_forms(jobs, limit=60):
    """Form schema for the best `limit` ATS jobs (parallel, cached)."""
    from db import get_details
    targets = [j for j in jobs if j.get("ats") in ("greenhouse", "ashby", "lever")][:limit]
    cached = get_details([j["job_key"] for j in targets])
    todo = []
    for j in targets:
        c = (cached.get(j["job_key"]) or {}).get("form")
        if c and c.get("status") == "ok":
            j["form"] = c
        else:
            todo.append(j)
    with cf.ThreadPoolExecutor(8) as ex:
        for j, schema in zip(todo, ex.map(form_schema, todo)):
            j["form"] = schema
    for j in jobs:
        if "form" not in j:
            j["form"] = {"status": "login_required" if j.get("ats") in LOGIN_ONLY else "external", "fields": []}
    ok = sum(1 for j in targets if j["form"].get("status") == "ok")
    log(f"forms: {ok}/{len(targets)} ATS forms read ({len(targets) - len(todo)} cached)")
    return jobs
