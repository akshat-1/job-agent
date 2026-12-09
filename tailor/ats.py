"""
ATS-style score (0-100) of a rendered resume PDF against one job, modelled on Jobscan-type checks.
It reads the PDF the way a parser does (extracted text), not the source data.

    Hard-skill keywords   45   JD skills found in the resume; JD's exact spelling = full credit, synonym = 75%
    Job title             10   JD title (core phrase) appears in the resume (headline)
    Other JD keywords     10   frequent JD terms (non-skill nouns: "pipelines", "inference", "firmware" ...)
    Education             10   degree level / field vs what the JD asks
    Experience             5   years required vs candidate (fresher)
    Parseability          20   text extractable, standard headings, contact info, 1 page, reading order, no images
"""
import re
import shutil
import subprocess
from collections import Counter

from pypdf import PdfReader

from resume.model import find_skills, inventory, load_taxonomy
from scoring import jd_skill_weights, _tokens

W = {"hard_skills": 45, "title": 10, "keywords": 10, "education": 10, "experience": 5, "format": 20}

_GENERIC = set("""
experience team teams work working company role roles candidate candidates opportunity opportunities
ability skills skill knowledge strong excellent good great plus preferred required requirements responsibilities
including include includes across within environment environments world people customer customers business
products product build building help join looking join us you your our we they their year years time
equal employer applicants application apply benefits salary location office remote hybrid based culture
must will can may also well new using use used etc job jobs position level senior junior intern engineer
engineering engineers software developer developers hiring bachelor degree computer science related field
global india bangalore bengaluru hyderabad pune mumbai chennai delhi gurgaon noida days week weeks month
please fortune mission believe best desired solutions problems problem tools tool etc vision values value
make makes making ensure ensuring understand understanding provide providing support supporting impact
grow growth passionate passion exciting excited fast-paced fast paced collaborate collaborative
communication written verbal opportunity employees employee diverse diversity inclusion gender race
religion disability veteran status national origin age sexual orientation identity accommodation
benefits insurance leave holidays compensation equity bonus pay range annual base offer offers
""".split())

_HEADINGS = {"education": r"\beducation\b", "experience": r"\b(?:professional )?experience\b",
             "projects": r"\bprojects?\b", "skills": r"\bskills\b"}


def extract_text(pdf_path):
    if shutil.which("pdftotext"):
        try:
            return subprocess.run(["pdftotext", "-enc", "UTF-8", pdf_path, "-"], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=30).stdout
        except Exception:
            pass
    return "\n".join(p.extract_text() or "" for p in PdfReader(pdf_path).pages)


def _surface_forms(job):
    """skill -> the literal spellings the JD uses for it."""
    tax = load_taxonomy()
    text = (job.get("title", "") + "\n" + (job.get("description") or ""))
    forms = {}
    for skill, t in tax.items():
        found = {m.group(0).strip().lower() for m in t["regex"].finditer(text)}
        if found:
            forms[skill] = found
    return forms


def title_core(title):
    t = re.sub(r"\([^)]*\)|\[[^]]*\]", " ", title or "")
    t = re.split(r"\s[-–|/]\s|,|:", t)[0]
    t = re.sub(r"\b(intern(ship)?|junior|jr\.?|graduate|new grad|entry[- ]level|associate|trainee|fresher|"
               r"i{1,3}|[0-9]|20\d\d|early career|campus|apprentice|level)\b", " ", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


def jd_keywords(job, n=10):
    """Frequent non-skill JD terms (what an ATS 'other keywords' check looks for)."""
    desc = job.get("description") or ""
    skill_words = set()
    for s in find_skills(desc):
        skill_words.update(s.split())
    company = set(re.findall(r"[a-z]{3,}", (job.get("company") or "").lower()))
    toks = [t.strip(".-/") for t in _tokens(desc)]
    counts = Counter(t for t in toks if len(t) >= 4 and t not in _GENERIC and t not in skill_words
                     and t not in company and not t.isdigit() and not re.search(r"\d", t))
    return [w for w, c in counts.most_common(n * 2) if c >= 2][:n]


def _education_part(job):
    d = (job.get("description") or "").lower()
    if re.search(r"\b(ph\.?d|doctorate)\b", d) and not re.search(r"bachelor|b\.?tech|b\.?e\b|b\.?s\b|undergrad", d):
        return 0.3, "asks for PhD"
    if re.search(r"master'?s|m\.?tech|m\.?s\b", d) and not re.search(r"bachelor|b\.?tech|b\.?e\b|b\.?s\b|undergrad|or equivalent", d):
        return 0.5, "asks for a Master's"
    if re.search(r"computer science|\bcs\b|software engineering|information technology", d) and \
            not re.search(r"related (?:field|discipline)|equivalent|engineering|stem|technical (?:field|degree)", d):
        return 0.7, "asks specifically for CS"
    return 1.0, "B.Tech matches"


def _experience_part(job):
    yrs = job.get("min_years")
    if yrs is None or yrs == 0:
        return 1.0
    return {1: 0.8, 2: 0.4}.get(yrs, 0.0)


def _format_part(pdf_path, text, name):
    notes = []
    low = text.lower()
    pts = 0.0
    if len(text.strip()) > 600:
        pts += 4
    else:
        notes.append("text not extractable")
    found = {k: re.search(rx, low) for k, rx in _HEADINGS.items()}
    pts += sum(1 for v in found.values() if v)
    notes += [f"no '{k}' heading" for k, v in found.items() if not v]
    if re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text):
        pts += 1.5
    else:
        notes.append("email not parsed")
    if re.search(r"(?:\+?\d[\s-]?){10,13}", text):
        pts += 1.5
    else:
        notes.append("phone not parsed")
    if "linkedin" in low:
        pts += 1
    reader = PdfReader(pdf_path)
    pages = len(reader.pages)
    pts += 3 if pages == 1 else 1 if pages == 2 else 0
    if pages > 1:
        notes.append(f"{pages} pages")
    # reading order: name first, then headings in a sane order
    order_ok = name and low.find(name.lower()) in range(0, 120)
    idx = [found[k].start() for k in ("education", "skills") if found.get(k)]
    if order_ok and idx == sorted(idx):
        pts += 3
    else:
        notes.append("reading order looks scrambled")
    images = 0
    for p in reader.pages:
        xo = (p.get("/Resources") or {}).get("/XObject") or {}
        images += sum(1 for o in xo.values() if o.get_object().get("/Subtype") == "/Image")
    pts += 2 if images == 0 else 0
    if images:
        notes.append("contains images")
    return pts / 20, notes


def ats_score(pdf_path, job, name=None):
    if name is None:
        from resume.model import load_master
        name = load_master()["contact"]["name"]
    text = extract_text(pdf_path)
    low = text.lower()
    present = find_skills(text)
    weights = jd_skill_weights(job)
    forms = _surface_forms(job)
    inv = inventory()

    got, total = 0.0, 0.0
    missing_have, missing_lack, synonym_only = [], [], []
    for s, w in sorted(weights.items(), key=lambda kv: -kv[1]):
        total += w
        if s in present:
            literal = any(re.search(r"(?<![a-z0-9])" + re.escape(f) + r"(?![a-z0-9])", low) for f in forms.get(s, ()))
            got += w if literal or not forms.get(s) else 0.75 * w
            if not literal and forms.get(s):
                synonym_only.append((s, sorted(forms[s])[0]))
        elif s in inv:
            missing_have.append(s)
        else:
            missing_lack.append(s)
    hard = got / total if total else 1.0

    core = title_core(job.get("title", ""))
    if core and core.lower() in low:
        title = 1.0
    else:
        words = [w for w in re.findall(r"[a-z+#]+", core.lower()) if len(w) > 2]
        title = 0.7 * (sum(1 for w in words if w in low) / len(words)) if words else 0.5

    kws = jd_keywords(job)
    kw_hit = [k for k in kws if k in low]
    kw = len(kw_hit) / len(kws) if kws else 1.0

    edu, edu_note = _education_part(job)
    exp = _experience_part(job)
    fmt, fmt_notes = _format_part(pdf_path, text, name)

    parts = {"hard_skills": W["hard_skills"] * hard, "title": W["title"] * title, "keywords": W["keywords"] * kw,
             "education": W["education"] * edu, "experience": W["experience"] * exp, "format": W["format"] * fmt}
    parts = {k: round(v, 1) for k, v in parts.items()}
    return {
        "total": round(sum(parts.values()), 1),
        "parts": parts,
        "missing_have": missing_have,          # candidate has these but the resume doesn't show them
        "missing_lack": missing_lack,          # JD asks, candidate doesn't have -> never added
        "synonym_only": synonym_only,          # (skill, JD spelling) shown only under another name
        "missing_keywords": [k for k in kws if k not in kw_hit],
        "title_core": core,
        "notes": fmt_notes + ([edu_note] if edu < 1 else []),
        "text_chars": len(text),
    }


def max_achievable(job):
    """Upper bound if every skill the candidate truly has were shown with the JD's spelling."""
    weights = jd_skill_weights(job)
    inv = inventory()
    total = sum(weights.values()) or 1
    hard = sum(w for s, w in weights.items() if s in inv) / total if weights else 1
    edu, _ = _education_part(job)
    return round(W["hard_skills"] * hard + W["title"] + W["keywords"] * 0.8 + W["education"] * edu
                 + W["experience"] * _experience_part(job) + W["format"], 1)
