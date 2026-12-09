"""
Job discovery from public, no-login sources.

Each fetcher returns a list of normalised job dicts:
    job_key, source, ats, company, title, location, is_remote, remote_scope,
    url, apply_url, posted_at, description, ats_board, ats_job_id
Every fetcher is defensive: a failing source logs and returns [] so one broken
portal never kills the run.
"""
import html
import re
import time
import concurrent.futures as cf
from datetime import datetime, timezone, timedelta

import requests

from config import (GREENHOUSE_BOARDS, LEVER_BOARDS, ASHBY_BOARDS, WORKDAY_SITES, WORKDAY_SEARCH_TERMS,
                    LINKEDIN_KEYWORDS, LINKEDIN_LOCATIONS, LINKEDIN_REMOTE_LOCATIONS,
                    FIRECRAWL_API_KEY, FIRECRAWL_BASE_URL)
from job_filter import evaluate, classify_location

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA, "Accept": "application/json, text/html;q=0.9, */*;q=0.8"})
TIMEOUT = 25


def log(msg):
    print(f"[Sources] {msg}", flush=True)


def _get(url, **kw):
    kw.setdefault("timeout", TIMEOUT)
    for attempt in range(3):
        try:
            r = SESSION.get(url, **kw)
            if r.status_code == 429:
                time.sleep(3 * (attempt + 1))
                continue
            return r
        except requests.RequestException as e:
            if attempt == 2:
                log(f"GET failed {url[:90]}: {e}")
            time.sleep(1.5)
    return None


def _period(text):
    t = (text or "").lower()
    return "hour" if "hour" in t else "month" if "month" in t else "year"


def _sal(lo, hi, currency, period="year", label=""):
    """One structured salary range (see salary.py); None when the source has no numbers."""
    if not lo and not hi:
        return None
    return {"min": float(lo) if lo else None, "max": float(hi) if hi else None,
            "currency": (currency or "USD").upper(), "period": period, "label": label}


def strip_html(text):
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<(br|/p|/li|/div|/h\d)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def _title_prefilter(title, location, is_remote=False):
    """Cheap filter before expensive detail fetches (uses the same rules as evaluate())."""
    j = evaluate({"title": title, "location": location, "is_remote": is_remote})
    return j["relevant"] or j["auto_apply_ok"]


# ---------------------------------------------------------------------------
# Greenhouse
# ---------------------------------------------------------------------------
def _gh_board(token):
    r = _get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
    if not r or r.status_code != 200:
        return []
    out = []
    for j in r.json().get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        if not _title_prefilter(j.get("title", ""), loc):
            continue
        company = re.sub(r"\s*(job board|careers?|jobs)$", "", (j.get("company_name") or token), flags=re.I).strip()
        out.append({
            "job_key": f"greenhouse:{token}:{j['id']}",
            "source": "greenhouse", "ats": "greenhouse", "ats_board": token, "ats_job_id": str(j["id"]),
            "company": company, "title": j.get("title", "").strip(), "location": loc,
            "is_remote": "remote" in loc.lower(),
            "url": j.get("absolute_url"),
            "apply_url": f"https://job-boards.greenhouse.io/embed/job_app?for={token}&token={j['id']}",
            "posted_at": j.get("first_published") or j.get("updated_at"),
            "description": "",
        })
    return out


def _gh_detail(job):
    r = _get(f"https://boards-api.greenhouse.io/v1/boards/{job['ats_board']}/jobs/{job['ats_job_id']}"
             "?pay_transparency=true")
    if r and r.status_code == 200:
        d = r.json()
        job["description"] = strip_html(d.get("content", ""))
        job["salary_struct"] = [s for s in (
            _sal((p.get("min_cents") or 0) / 100, (p.get("max_cents") or 0) / 100, p.get("currency_type"),
                 _period(p.get("title")), p.get("title") or "")
            for p in d.get("pay_input_ranges") or []) if s]
    return job


def fetch_greenhouse():
    boards = list(dict.fromkeys(GREENHOUSE_BOARDS))
    jobs = []
    with cf.ThreadPoolExecutor(16) as ex:
        for res in ex.map(_gh_board, boards):
            jobs.extend(res)
    with cf.ThreadPoolExecutor(16) as ex:
        jobs = list(ex.map(_gh_detail, jobs))
    log(f"Greenhouse: {len(jobs)} candidate jobs from {len(boards)} boards")
    return jobs


# ---------------------------------------------------------------------------
# Lever
# ---------------------------------------------------------------------------
def _lever_board(company):
    r = _get(f"https://api.lever.co/v0/postings/{company}?mode=json")
    if not r or r.status_code != 200:
        return []
    out = []
    for j in r.json():
        cats = j.get("categories") or {}
        locs = cats.get("allLocations") or [cats.get("location") or ""]
        loc = " / ".join([l for l in locs if l])
        remote = (j.get("workplaceType") == "remote")
        if j.get("country") == "IN" and "india" not in loc.lower():
            loc = f"{loc}, India" if loc else "India"
        if not _title_prefilter(j.get("text", ""), loc, remote):
            continue
        desc = "\n".join(filter(None, [
            j.get("descriptionPlain") or "",
            "\n".join(strip_html(l.get("content", "")) for l in j.get("lists", [])),
            j.get("additionalPlain") or "",
        ]))
        out.append({
            "job_key": f"lever:{company}:{j['id']}",
            "source": "lever", "ats": "lever", "ats_board": company, "ats_job_id": j["id"],
            "company": company.title(), "title": j.get("text", "").strip(), "location": loc,
            "is_remote": remote, "remote_scope": loc if remote else "",
            "url": j.get("hostedUrl"), "apply_url": j.get("applyUrl") or (j.get("hostedUrl", "") + "/apply"),
            "posted_at": j.get("createdAt"), "description": desc,
            "commitment": cats.get("commitment", ""),
            "salary_struct": [s for s in [_sal((j.get("salaryRange") or {}).get("min"),
                                               (j.get("salaryRange") or {}).get("max"),
                                               (j.get("salaryRange") or {}).get("currency"),
                                               _period((j.get("salaryRange") or {}).get("interval")))] if s],
        })
    return out


def fetch_lever():
    jobs = []
    with cf.ThreadPoolExecutor(8) as ex:
        for res in ex.map(_lever_board, LEVER_BOARDS):
            jobs.extend(res)
    log(f"Lever: {len(jobs)} candidate jobs from {len(LEVER_BOARDS)} boards")
    return jobs


# ---------------------------------------------------------------------------
# Ashby
# ---------------------------------------------------------------------------
def _ashby_board(org):
    r = _get(f"https://api.ashbyhq.com/posting-api/job-board/{org}?includeCompensation=true")
    if not r or r.status_code != 200:
        return []
    out = []
    for j in r.json().get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in (j.get("secondaryLocations") or [])]
        addr = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry", "")
        loc = " / ".join([l for l in locs if l])
        if addr and addr.lower() not in loc.lower():
            loc = f"{loc}, {addr}"
        remote = bool(j.get("isRemote"))
        if not _title_prefilter(j.get("title", ""), loc, remote):
            continue
        out.append({
            "job_key": f"ashby:{org}:{j['id']}",
            "source": "ashby", "ats": "ashby", "ats_board": org, "ats_job_id": j["id"],
            "company": org.title(), "title": j.get("title", "").strip(), "location": loc,
            "is_remote": remote, "remote_scope": loc if remote else "",
            "url": j.get("jobUrl"), "apply_url": j.get("applyUrl") or (j.get("jobUrl", "") + "/application"),
            "posted_at": j.get("publishedAt"), "description": j.get("descriptionPlain") or "",
            "commitment": j.get("employmentType", ""),
            "salary_struct": _ashby_comp(j.get("compensation") or {}),
            "salary_text": (j.get("compensation") or {}).get("scrapeableCompensationSalarySummary") or "",
        })
    return out


def _ashby_comp(comp):
    out = []
    for tier in comp.get("compensationTiers") or []:
        for c in tier.get("components") or []:
            if c.get("compensationType") == "Salary" and (c.get("minValue") or c.get("maxValue")):
                out.append(_sal(c.get("minValue"), c.get("maxValue"), c.get("currencyCode"),
                                _period(c.get("interval")), tier.get("title") or ""))
    return [s for s in out if s]


def fetch_ashby():
    jobs = []
    with cf.ThreadPoolExecutor(8) as ex:
        for res in ex.map(_ashby_board, ASHBY_BOARDS):
            jobs.extend(res)
    log(f"Ashby: {len(jobs)} candidate jobs from {len(ASHBY_BOARDS)} boards")
    return jobs


# ---------------------------------------------------------------------------
# Workday (list only)
# ---------------------------------------------------------------------------
def _workday_posted(text):
    t = (text or "").lower()
    now = datetime.now(timezone.utc)
    if "today" in t:
        return now.isoformat()
    if "yesterday" in t:
        return (now - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*days?", t)
    if m:
        return (now - timedelta(days=int(m.group(1)))).isoformat()
    return None


def _workday_site(site):
    tenant, n, name = site
    base = f"https://{tenant}.wd{n}.myworkdayjobs.com"
    out = {}
    for term in WORKDAY_SEARCH_TERMS:
        try:
            r = SESSION.post(f"{base}/wday/cxs/{tenant}/{name}/jobs", timeout=TIMEOUT,
                             json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term},
                             headers={"Content-Type": "application/json", "Accept": "application/json"})
            if r.status_code != 200:
                continue
            for p in r.json().get("jobPostings", []) or []:
                path = p.get("externalPath") or ""
                if not path:
                    continue
                loc = p.get("locationsText") or ""
                if re.match(r"^\d+ locations?$", loc.strip(), re.I) and "india" in term.lower():
                    loc = f"{loc} (incl. India)"
                key = f"workday:{tenant}:{path}"
                if key in out:
                    continue
                out[key] = {
                    "job_key": key, "source": "workday", "ats": "workday", "ats_board": tenant,
                    "company": tenant.upper() if len(tenant) <= 4 else tenant.title(),
                    "title": (p.get("title") or "").strip(), "location": loc,
                    "url": f"{base}/en-US/{name}{path}", "apply_url": f"{base}/en-US/{name}{path}",
                    "wd_api": f"{base}/wday/cxs/{tenant}/{name}{path}",
                    "posted_at": _workday_posted(p.get("postedOn")), "description": "",
                }
        except Exception as e:
            log(f"Workday {tenant} error: {e}")
    return list(out.values())


def fetch_workday():
    jobs = []
    with cf.ThreadPoolExecutor(8) as ex:
        for res in ex.map(_workday_site, WORKDAY_SITES):
            jobs.extend(res)
    log(f"Workday: {len(jobs)} raw jobs from {len(WORKDAY_SITES)} companies")
    return jobs


# ---------------------------------------------------------------------------
# LinkedIn public guest search (list only — applying needs login)
# ---------------------------------------------------------------------------
_LI_CARD = re.compile(r'<div[^>]+class="[^"]*base-card[^"]*"(.*?)</li>', re.S)


def _li_parse(page_html, remote_hint):
    out = []
    for card in _LI_CARD.findall(page_html):
        href = re.search(r'href="(https://[a-z]+\.linkedin\.com/jobs/view/[^"?]+)', card)
        title = re.search(r'base-search-card__title">\s*(.*?)\s*</h3>', card, re.S)
        comp = re.search(r'base-search-card__subtitle">.*?>\s*(.*?)\s*</a>', card, re.S)
        loc = re.search(r'job-search-card__location">\s*(.*?)\s*</span>', card, re.S)
        date = re.search(r'datetime="([^"]+)"', card)
        sal = re.search(r'job-search-card__salary-info[^>]*>\s*(.*?)\s*</span>', card, re.S)
        if not (href and title):
            continue
        url = href.group(1)
        jid = re.search(r"-(\d+)$", url)
        location = html.unescape(loc.group(1).strip()) if loc else ""
        out.append({
            "job_key": f"linkedin:{jid.group(1) if jid else url}",
            "source": "linkedin", "ats": "linkedin",
            "company": html.unescape(comp.group(1).strip()) if comp else "",
            "title": html.unescape(title.group(1).strip()), "location": location,
            "is_remote": remote_hint, "remote_scope": location if remote_hint else "",
            "url": url, "apply_url": url,
            "posted_at": date.group(1) if date else None, "description": "",
            "salary_text": html.unescape(re.sub(r"<[^>]+>|\s+", " ", sal.group(1))).strip() if sal else "",
        })
    return out


def fetch_linkedin():
    base = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    jobs, seen = [], set()
    searches = [(kw, loc, False) for kw in LINKEDIN_KEYWORDS for loc in LINKEDIN_LOCATIONS]
    searches += [(kw, loc, True) for kw in LINKEDIN_KEYWORDS[:6] for loc in LINKEDIN_REMOTE_LOCATIONS]
    blocked = 0
    for kw, loc, remote in searches:
        for start in (0, 25):
            params = {"keywords": kw, "location": loc, "f_TPR": "r86400", "f_E": "1,2", "start": start}
            if remote:
                params["f_WT"] = "2"
            r = _get(base, params=params, headers={"Accept": "text/html"})
            if not r or r.status_code != 200:
                blocked += 1
                break
            batch = _li_parse(r.text, remote)
            for j in batch:
                if j["job_key"] not in seen:
                    seen.add(j["job_key"])
                    jobs.append(j)
            time.sleep(1.2)
            if len(batch) < 10:
                break
        if blocked >= 4:
            log("LinkedIn guest API is rate limiting this IP — stopping early")
            break
    log(f"LinkedIn (guest): {len(jobs)} raw jobs")
    return jobs


# ---------------------------------------------------------------------------
# Remote job boards (list only; they link out to the employer)
# ---------------------------------------------------------------------------
def fetch_remoteok():
    r = _get("https://remoteok.com/api")
    if not r or r.status_code != 200:
        return []
    out = []
    for j in r.json()[1:]:
        if not isinstance(j, dict) or not j.get("position"):
            continue
        loc = j.get("location") or "Remote"
        out.append({
            "job_key": f"remoteok:{j.get('id')}", "source": "remoteok", "ats": "remoteok",
            "company": j.get("company", ""), "title": j.get("position", ""), "location": loc,
            "is_remote": True, "remote_scope": loc,
            "url": j.get("url"), "apply_url": j.get("apply_url") or j.get("url"),
            "posted_at": j.get("date"), "description": strip_html(j.get("description", ""))[:4000],
            "salary_struct": [s for s in [_sal(j.get("salary_min"), j.get("salary_max"), "USD")] if s],
        })
    log(f"RemoteOK: {len(out)} raw jobs")
    return out


def fetch_remotive():
    out = []
    for cat in ("software-dev", "devops", "data", "ai-ml"):
        r = _get(f"https://remotive.com/api/remote-jobs?category={cat}&limit=200")
        if not r or r.status_code != 200:
            continue
        for j in r.json().get("jobs", []):
            loc = j.get("candidate_required_location") or "Remote"
            out.append({
                "job_key": f"remotive:{j.get('id')}", "source": "remotive", "ats": "remotive",
                "company": j.get("company_name", ""), "title": j.get("title", ""), "location": loc,
                "is_remote": True, "remote_scope": loc,
                "url": j.get("url"), "apply_url": j.get("url"),
                "posted_at": j.get("publication_date"),
                "description": strip_html(j.get("description", ""))[:4000],
                "salary_text": j.get("salary") or "",
            })
    log(f"Remotive: {len(out)} raw jobs")
    return out


def fetch_himalayas():
    out = []
    for offset in range(0, 400, 100):
        r = _get(f"https://himalayas.app/jobs/api?limit=100&offset={offset}")
        if not r or r.status_code != 200:
            break
        jobs = r.json().get("jobs", [])
        for j in jobs:
            restr = j.get("locationRestrictions") or []
            loc = ", ".join(restr) if restr else "Worldwide"
            out.append({
                "job_key": f"himalayas:{j.get('guid')}", "source": "himalayas", "ats": "himalayas",
                "company": j.get("companyName", ""), "title": j.get("title", ""), "location": loc,
                "is_remote": True, "remote_scope": loc,
                "url": j.get("applicationLink") or j.get("guid"), "apply_url": j.get("applicationLink"),
                "posted_at": j.get("pubDate"), "description": strip_html(j.get("description", ""))[:4000],
                "salary_struct": [s for s in [_sal(j.get("minSalary"), j.get("maxSalary"), j.get("currency"),
                                                   _period(j.get("salaryPeriod")))] if s],
            })
        if len(jobs) < 100:
            break
    log(f"Himalayas: {len(out)} raw jobs")
    return out


def fetch_jobicy():
    out = []
    for geo in ("anywhere", "apac", "india"):
        r = _get(f"https://jobicy.com/api/v2/remote-jobs?count=100&geo={geo}")
        if not r or r.status_code != 200:
            continue
        try:
            data = r.json()
        except ValueError:
            continue
        for j in data.get("jobs", []):
            loc = j.get("jobGeo") or "Anywhere"
            out.append({
                "job_key": f"jobicy:{j.get('id')}", "source": "jobicy", "ats": "jobicy",
                "company": j.get("companyName", ""), "title": html.unescape(j.get("jobTitle", "")),
                "location": loc, "is_remote": True, "remote_scope": loc,
                "url": j.get("url"), "apply_url": j.get("url"), "posted_at": j.get("pubDate"),
                "description": strip_html(j.get("jobDescription", ""))[:4000],
                "salary_struct": [s for s in [_sal(j.get("salaryMin") or j.get("annualSalaryMin"),
                                                   j.get("salaryMax") or j.get("annualSalaryMax"),
                                                   j.get("salaryCurrency"), _period(j.get("salaryPeriod")))] if s],
            })
    log(f"Jobicy: {len(out)} raw jobs")
    return out


def fetch_weworkremotely():
    out = []
    for feed in ("remote-programming-jobs", "remote-devops-sysadmin-jobs", "remote-back-end-programming-jobs",
                 "remote-full-stack-programming-jobs"):
        r = _get(f"https://weworkremotely.com/categories/{feed}.rss", headers={"Accept": "application/rss+xml"})
        if not r or r.status_code != 200:
            continue
        for item in re.findall(r"<item>(.*?)</item>", r.text, re.S):
            def tag(name):
                m = re.search(rf"<{name}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{name}>", item, re.S)
                return html.unescape(m.group(1).strip()) if m else ""
            raw_title = tag("title")
            company, _, title = raw_title.partition(":")
            if not title:
                title, company = raw_title, ""
            link = tag("link") or tag("guid")
            region = tag("region") or "Anywhere in the World"
            out.append({
                "job_key": f"wwr:{link}", "source": "weworkremotely", "ats": "weworkremotely",
                "company": company.strip(), "title": title.strip(), "location": region,
                "is_remote": True, "remote_scope": region, "url": link, "apply_url": link,
                "posted_at": tag("pubDate"), "description": strip_html(tag("description"))[:4000],
            })
    log(f"WeWorkRemotely: {len(out)} raw jobs")
    return out


# ---------------------------------------------------------------------------
# Optional: Firecrawl search for individual job pages on Naukri / Instahyre / Wellfound
# ---------------------------------------------------------------------------
FIRECRAWL_QUERIES = [
    'site:naukri.com/job-listings software engineer fresher 2027',
    'site:naukri.com/job-listings robotics OR "computer vision" engineer fresher',
    'site:instahyre.com/job- software engineer fresher',
    'site:wellfound.com/jobs software engineer India entry level',
    'site:cutshort.io/job software engineer fresher',
]
_JOB_PAGE_RE = re.compile(r"naukri\.com/job-listings-|instahyre\.com/job-|wellfound\.com/jobs/\d|cutshort\.io/job/")


def fetch_firecrawl():
    if not FIRECRAWL_API_KEY:
        return []
    out = []
    headers = {"Authorization": f"Bearer {FIRECRAWL_API_KEY}", "Content-Type": "application/json"}
    for q in FIRECRAWL_QUERIES:
        try:
            r = requests.post(f"{FIRECRAWL_BASE_URL}/search", headers=headers,
                              json={"query": q, "limit": 20, "tbs": "qdr:w"}, timeout=40)
            if r.status_code != 200:
                log(f"Firecrawl HTTP {r.status_code}")
                continue
            for item in (r.json().get("data") or {}).get("web", []):
                url = item.get("url", "")
                if not _JOB_PAGE_RE.search(url):
                    continue  # skip search/listing pages — only real job postings
                site = re.search(r"(naukri|instahyre|wellfound|cutshort)", url).group(1)
                yrs = re.search(r"-(\d{1,2})-to-(\d{1,2})-years?", url)
                if yrs and int(yrs.group(1)) > 1:
                    continue  # Naukri encodes the experience band in the URL
                title = re.split(r"\s+[-|–]\s+", item.get("title", ""))[0]
                out.append({
                    "job_key": f"{site}:{url.split('?')[0]}", "source": site, "ats": site,
                    "company": "", "title": title, "location": "India",
                    "url": url, "apply_url": url, "posted_at": None,
                    "description": item.get("description", ""),
                })
        except Exception as e:
            log(f"Firecrawl error: {e}")
    log(f"Firecrawl: {len(out)} raw job pages")
    return out


ALL_SOURCES = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "workday": fetch_workday,
    "linkedin": fetch_linkedin,
    "remoteok": fetch_remoteok,
    "remotive": fetch_remotive,
    "himalayas": fetch_himalayas,
    "jobicy": fetch_jobicy,
    "weworkremotely": fetch_weworkremotely,
    "firecrawl": fetch_firecrawl,
}


def fetch_all(sources=None, details=True):
    """Run all sources in parallel, evaluate relevance, de-duplicate, then (details=True) fetch full JDs,
    salary and application forms and rank by resume fit. Returns (relevant_jobs, stats)."""
    names = sources or list(ALL_SOURCES)
    raw, stats = [], {}
    with cf.ThreadPoolExecutor(len(names)) as ex:
        futs = {ex.submit(ALL_SOURCES[n]): n for n in names}
        for f in cf.as_completed(futs):
            n = futs[f]
            try:
                res = f.result()
            except Exception as e:
                log(f"{n} crashed: {e}")
                res = []
            stats[n] = {"raw": len(res)}
            raw.extend(res)

    relevant, seen_keys, seen_titles = [], set(), set()
    for j in raw:
        if not j.get("title") or not j.get("url"):
            continue
        evaluate(j)
        if not (j["relevant"] or j["auto_apply_ok"]):
            continue
        # de-dup exact keys and same company+title+location across sources
        sig = (re.sub(r"\W+", "", (j.get("company") or "").lower()),
               re.sub(r"\W+", "", j["title"].lower()),
               re.sub(r"\W+", "", (j.get("location") or "").lower())[:20])
        if j["job_key"] in seen_keys or (sig[0] and sig in seen_titles):
            continue
        seen_keys.add(j["job_key"])
        seen_titles.add(sig)
        relevant.append(j)

    if details:
        from job_details import enrich, attach_forms
        from scoring import rank
        enrich(relevant)
        # The full JD can reveal "3+ years" etc.: re-check relevance with it.
        relevant = [j for j in relevant if evaluate(j)["relevant"] or j["auto_apply_ok"]]
        rank(relevant)
        attach_forms(relevant, limit=60)
        rank(relevant)
    else:
        relevant.sort(key=lambda x: (-x["score"], x.get("company") or ""))

    for j in relevant:
        st = stats.setdefault(j["source"], {})
        st["relevant"] = st.get("relevant", 0) + 1
    log(f"TOTAL raw={len(raw)} relevant={len(relevant)}")
    return relevant, stats


if __name__ == "__main__":
    import sys
    jobs, st = fetch_all(sys.argv[1:] or None)
    print(st)
    for j in jobs[:40]:
        sal = (j.get("salary") or {}).get("display", "—")
        print(f"{j.get('fit_score', 0):>5} {j['category'][:13]:<13} {j['level'][:6]:<6} {j['source'][:9]:<9} "
              f"{(j.get('form') or {}).get('status', '')[:8]:<8} {j['company'][:16]:<16} | {j['title'][:48]:<48} | "
              f"{sal[:26]:<26} | +{','.join(j.get('matched_skills', [])[:5])} -{','.join(j.get('missing_skills', [])[:4])}")
