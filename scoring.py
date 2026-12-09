"""
Resume-fit score (0-100) for a job, from the candidate's master resume + profile.

    Hard-skill match     35   JD skills (taxonomy) the candidate has; "requirements" ×2, "nice to have" ×0.5
    Domain / title fit   15   title domain + how much of the JD sits in domains the candidate is strong in
    Seniority fit        15   entry / 0-1 yrs best; unspecified partial; mid/senior 0
    Salary               12   vs SALARY_MIN_LPA / SALARY_TARGET_LPA (salary.py)
    Eligibility          10   India > remote-global > remote (region n/a)
    Text similarity       7   TF-IDF cosine(JD, resume)
    Freshness             3   days since posting
    Applyability          3   form readable + share of required questions we can answer

Every component is stored in job["fit_breakdown"] so the e-mail can show why a job ranks where it does.
"""
import math
import re
from collections import Counter
from datetime import datetime, timezone

from job_filter import parse_date
from resume.model import find_skills, inventory, load_taxonomy, resume_text
import salary

W = {"skills": 35, "domain": 15, "seniority": 15, "salary": 12, "eligibility": 10, "similarity": 7,
     "freshness": 3, "applyability": 3}

_REQ_HDR = re.compile(r"(requirement|qualification|must[- ]have|what you(?:'ll)? need|you have|you bring|"
                      r"skills (?:and|&) experience|who you are|what we(?:'re)? looking for|basic qual|minimum qual)", re.I)
_NICE_HDR = re.compile(r"(nice[- ]to[- ]have|preferred|bonus|plus\b|good to have|desired|would be great|"
                       r"extra credit|not required)", re.I)
_OTHER_HDR = re.compile(r"(about (?:us|the company|the team)|benefits|perks|what we offer|equal opportunity|"
                        r"compensation|why join|our values|eeo|privacy)", re.I)

_TITLE_DOMAINS = [
    (re.compile(r"robot|ros\b|autonom|perception|motion planning|controls? engineer|slam|manipulat", re.I), 15, "robotics"),
    (re.compile(r"computer vision|\bcv\b|vision engineer|deep learning|machine learning|\bml\b|\bai\b|"
                r"applied scientist|research engineer|genai|generative", re.I), 15, "ml/cv"),
    (re.compile(r"devsecops|security|appsec|vulnerab|cyber|red team|pentest", re.I), 15, "security"),
    (re.compile(r"devops|\bsre\b|site reliability|platform|infrastructure|cloud|build|release|ci/?cd", re.I), 14, "devops"),
    (re.compile(r"software|backend|back-end|sde|swe|developer|python|c\+\+|systems engineer|engineer", re.I), 11, "software"),
]
_WEAK_DOMAINS = re.compile(r"\bui\b|\bux\b|front[- ]?end|ios|android|mobile|react|ui engineer|salesforce|sap\b|data analyst|"
                           r"qa\b|test engineer|support engineer|solutions engineer|sales", re.I)


# ---------------------------------------------------------------------------
# Skill extraction with section weights
# ---------------------------------------------------------------------------
def jd_skill_weights(job):
    """{canonical skill: weight} for hard skills a JD asks for."""
    tax = load_taxonomy()
    weights = Counter()
    mult = 1.0
    for line in (job.get("description") or "").splitlines():
        short = len(line) < 90
        if short and _REQ_HDR.search(line):
            mult = 2.0
        elif short and _NICE_HDR.search(line):
            mult = 0.5
        elif short and _OTHER_HDR.search(line):
            mult = 0.0
        line_mult = 0.5 if (mult >= 1 and _NICE_HDR.search(line)) else mult
        if line_mult == 0:
            continue
        for skill in find_skills(line):
            if tax[skill]["category"] == "soft":
                continue
            weights[skill] = max(weights[skill], line_mult)
    for skill in find_skills(job.get("title", "")):
        if tax[skill]["category"] != "soft":
            weights[skill] = max(weights[skill], 2.0)
    return dict(weights)


def _skills_component(job, weights, inv):
    if not weights:
        return 0.5, [], []
    have = {s: w for s, w in weights.items() if s in inv}
    total = sum(weights.values())
    k = 2.0  # smoothing: a JD naming 1-2 skills shouldn't swing the score to 0 or 100
    ratio = (sum(have.values()) + 0.5 * k) / (total + k)
    matched = sorted(have, key=lambda s: -weights[s])
    missing = sorted((s for s in weights if s not in inv), key=lambda s: -weights[s])
    return ratio, matched, missing


def _domain_component(job, weights, inv):
    title = job.get("title", "")
    pts, dom = 8, "other"
    for rx, p, name in _TITLE_DOMAINS:
        if rx.search(title):
            pts, dom = p, name
            break
    if _WEAK_DOMAINS.search(title):
        pts, dom = min(pts, 5), "weak-fit"
    # JD side: share of skill weight in categories where the candidate covers >= 40% of what's asked
    tax = load_taxonomy()
    by_cat = Counter()
    have_cat = Counter()
    for s, w in weights.items():
        cat = tax[s]["category"]
        by_cat[cat] += w
        if s in inv:
            have_cat[cat] += w
    if by_cat:
        strong = sum(w for c, w in by_cat.items() if have_cat[c] / w >= 0.4)
        jd_part = strong / sum(by_cat.values())
    else:
        jd_part = 0.5
    return (pts / 15) * 0.65 + jd_part * 0.35, dom


def _seniority_component(job):
    level, years = job.get("level"), job.get("min_years")
    sen = (job.get("seniority") or "").lower()
    if level in ("senior", "experienced", "mid"):
        return 0.0
    if level == "entry" or "entry" in sen:
        return 1.0
    if level == "intern" or "intern" in sen:
        return 0.8
    if years is not None:
        return 0.85 if years <= 1 else 0.3 if years <= 2 else 0.0
    return 0.6


def _eligibility_component(job):
    return {"india": 1.0, "remote_global": 0.8, "remote_unspecified": 0.5}.get(job.get("category"), 0.0)


def _freshness_component(job):
    d = parse_date(job.get("posted_at"))
    if not d:
        return 0.5
    age = (datetime.now(timezone.utc) - d).days
    return 1.0 if age <= 3 else 0.7 if age <= 7 else 0.4 if age <= 14 else 0.1


def _applyability_component(job):
    form = job.get("form") or {}
    st = form.get("status")
    if st == "ok":
        req = form.get("required") or 0
        un = len(form.get("unanswered") or [])
        return 1.0 if req == 0 else max(0.2, 1 - un / req)
    if st in ("closed",):
        return 0.0
    if job.get("ats") in ("greenhouse", "ashby", "lever"):
        return 0.5
    return 0.3


# ---------------------------------------------------------------------------
# TF-IDF similarity
# ---------------------------------------------------------------------------
_TOK = re.compile(r"[a-z][a-z0-9+#./-]{1,30}")
_STOP = set("""a an the and or of to in for on with at by from as is are be this that will you your we our us
our their they it its can have has who what how all any not but more most such into about over per than
role team work working job company years year experience strong ability skills including across using use
new build help make within well also other etc may must should would including""".split())


def _tokens(text):
    return [t for t in _TOK.findall((text or "").lower()) if t not in _STOP]


class Similarity:
    def __init__(self, jobs):
        self.n = len(jobs) + 1
        df = Counter()
        for j in jobs:
            df.update(set(_tokens(j.get("description", "") + " " + j.get("title", ""))))
        self.idf = {t: math.log((self.n + 1) / (c + 1)) + 1 for t, c in df.items()}
        self.res_vec = self._vec(resume_text())

    def _vec(self, text):
        tf = Counter(_tokens(text))
        v = {t: (1 + math.log(c)) * self.idf.get(t, math.log(self.n + 1) + 1) for t, c in tf.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1
        return {t: x / norm for t, x in v.items()}

    def cosine(self, job):
        jv = self._vec(job.get("title", "") + " " + (job.get("description") or ""))
        return sum(x * self.res_vec.get(t, 0) for t, x in jv.items())


# ---------------------------------------------------------------------------
def fit_score(job, sim=None, inv=None):
    inv = inv or inventory()
    weights = jd_skill_weights(job)
    sk, matched, missing = _skills_component(job, weights, inv)
    dom, dom_name = _domain_component(job, weights, inv)
    sal_pts, sal_note = salary.salary_points(job, W["salary"])
    cos = sim.cosine(job) if sim else 0.0
    parts = {
        "skills": W["skills"] * sk,
        "domain": W["domain"] * dom,
        "seniority": W["seniority"] * _seniority_component(job),
        "salary": sal_pts,
        "eligibility": W["eligibility"] * _eligibility_component(job),
        "similarity": W["similarity"] * min(1.0, cos / 0.22),
        "freshness": W["freshness"] * _freshness_component(job),
        "applyability": W["applyability"] * _applyability_component(job),
    }
    parts = {k: round(v, 1) for k, v in parts.items()}
    total = round(sum(parts.values()), 1)
    job.update(fit_score=total, fit_breakdown=parts, matched_skills=matched[:12], missing_skills=missing[:10],
               jd_skills=weights, domain=dom_name, salary_note=sal_note)
    return total


def rank(jobs):
    """Score all jobs and sort best-first."""
    sim = Similarity(jobs)
    inv = inventory()
    for j in jobs:
        if "salary" not in j:
            salary.extract(j)
        fit_score(j, sim, inv)
    jobs.sort(key=lambda j: -j["fit_score"])
    return jobs


def explain(job):
    b = job.get("fit_breakdown", {})
    return " · ".join(f"{k} {v:g}/{W[k]}" for k, v in b.items())
