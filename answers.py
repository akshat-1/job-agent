"""
Truthful answer engine for application-form questions.

answer(label, kind, options, job) -> value or None
  kind: text | textarea | select | multiselect | checkbox | yesno | file | number | date
  options: list of option labels (for select-like kinds)
Returns None when we do not know a truthful answer — the caller then leaves an
optional field blank, or hands a required one back to the user ("apply manually").
"""
import re

from config import CANDIDATE_PROFILE as P, COVER_NOTE

def _skill_words():
    """Lower-cased skill names from the skills section of resume/master.yaml (fallback matcher)."""
    from resume.model import load_master
    out = []
    for items in (load_master().get("skills") or {}).values():
        for it in items:
            base = re.sub(r"\s*\(.*?\)", "", it).strip().lower()
            if base:
                out.append(re.escape(base))
    return out



DECLINE = r"decline|prefer not|don.?t wish|do not wish|not (?:to )?(?:say|disclose|answer|specify|identify)|" \
          r"rather not|choose not|i do not want|not declared|wish not"
FOREIGN_COUNTRIES = r"united states|\bu\.?s\.?a?\b|america|canada|\buk\b|united kingdom|britain|europe|\beu\b|" \
                    r"germany|france|australia|singapore|ireland|netherlands|japan|israel|switzerland|mexico|brazil"


def _l(s):
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def pick(options, *patterns):
    """First option (in pattern priority order) matching a regex."""
    opts = [o for o in (options or []) if o and o.strip()]
    for pat in patterns:
        rx = re.compile(pat, re.I)
        for o in opts:
            if rx.search(o.strip()):
                return o
    return None


def _yes(options, kind):
    if kind in ("select", "yesno", "radio") and options:
        return pick(options, r"^\s*yes\b", r"^\s*i (?:am|do|have|agree|confirm|acknowledge)", r"\byes\b")
    if kind == "checkbox":
        return True
    return "Yes"


def _no(options, kind):
    if kind in ("select", "yesno", "radio") and options:
        return pick(options, r"^\s*no\b", r"^\s*i (?:am|do|have) not\b", r"\bnever\b", r"\bno\b")
    if kind == "checkbox":
        return False
    return "No"


def _job_country_is_india(job):
    return (job or {}).get("category") in ("india", "remote_global")


def expected_ctc_lpa(job):
    """Expected CTC in LPA, within the EXPECTED_CTC_MIN/MAX_LPA band (EXPECTED_CTC_MIN/MAX_LPA), placed by
    how strong the match is and how well the company pays."""
    from config import EXPECTED_CTC_MIN_LPA as lo, EXPECTED_CTC_MAX_LPA as hi, HIGH_PAY_COMPANIES
    job = job or {}
    fit = job.get("fit_score") or 65
    x = min(1.0, max(0.0, (fit - 60) / 25)) * 0.5                  # strong match -> up to +50% of the band
    comp = (job.get("company") or "").lower()
    sal = job.get("salary") or {}
    if any(c in comp for c in HIGH_PAY_COMPANIES):
        x += 0.4                                                    # known high payer
    if sal.get("max_lpa"):
        if sal["max_lpa"] >= hi:
            x += 0.3
        elif sal["max_lpa"] < lo:
            x -= 0.3
    return int(round(lo + (hi - lo) * min(1.0, max(0.0, x))))


def expected_ctc_answer(q, kind, options, job):
    lpa = expected_ctc_lpa(job)
    if options:
        # buckets like "30 - 35 LPA", "> 40 LPA", "25-30 lakhs"
        best = None
        for o in options:
            nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", o.replace(",", ""))]
            if not nums:
                continue
            scale = 1e-5 if max(nums) > 1000 else 1          # rupee amounts -> lakhs
            nums = [n * scale for n in nums]
            low, high = (min(nums), max(nums)) if len(nums) > 1 else (
                (nums[0], 1e9) if re.search(r">|above|more|\+", o) else (0, nums[0]))
            if low <= lpa <= high:
                best = o
                break
        return best
    if kind == "number":
        return str(lpa * 100000) if re.search(r"\binr\b|rupees|in ₹|annual|per annum|amount", q) and \
            not re.search(r"lpa|lakh", q) else str(lpa)
    return f"{lpa} LPA"


def _internship_years(topic):
    """True if every skill named in `topic` was used in one of the candidate's internships
    (experience section of resume/master.yaml); False if any isn't, or no known skill is named."""
    from resume.model import bullet_skills, find_skills, load_master
    asked = set(find_skills(topic))
    if not asked:
        return False
    used = set()
    for x in load_master().get("experience", []):
        for b in x.get("bullets", []):
            used |= set(bullet_skills(b)) | set(find_skills(b["text"]))
    any_of = re.search(r"\bor\b|/", topic)
    return bool(asked & used) if any_of else asked <= used



def _month_num(name):
    months = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
    n = str(name or "").strip()[:3].lower()
    return months.index(n) + 1 if n in months else 5

def answer(label, kind="text", options=None, job=None, required=False):
    q = _l(label)
    company = _l((job or {}).get("company", ""))
    options = options or []
    sel = kind in ("select", "yesno", "radio", "multiselect")

    if not q:
        return None

    # Essay / motivation prompts — never fabricate (checked first so "why ... work at X" isn't a yes/no)
    if kind in ("text", "textarea") and re.search(
            r"^(why|tell us|describe|explain|what (excites|interests|motivates|makes|do you)|share|walk us|"
            r"how would you|give (us )?an example|please (describe|explain|elaborate|share))|"
            r"\bwhy (do|are|would) you\b|in (\d+|a few) (words|sentences)", q):
        if re.search(r"cover letter", q):
            return COVER_NOTE
        return None

    # ---------------- identity / contact ----------------
    if re.search(r"preferred (first )?name|nick ?name", q):
        return P["first_name"]
    if re.search(r"\bfirst name|given name|forename", q):
        return P["first_name"]
    if re.search(r"\blast name|surname|family name", q):
        return P["last_name"]
    if re.search(r"^(full |legal |your )?name\*?$|full name|legal name|candidate name", q):
        return P["name"]
    if re.search(r"e-?mail", q) and not re.search(r"referr|manager|reference", q):
        return P["email"]
    if re.search(r"phone|mobile|contact number|whatsapp|cell", q):
        return P["phone"] or None
    if "linkedin" in q:
        return P["linkedin"]
    if "github" in q and not re.search(r"github actions|experience|years|familiar|proficien|have you used", q):
        return P["github"]
    if re.search(r"portfolio|personal (web)?site|website|blog|\burl\b", q) and "linkedin" not in q:
        return P["website"] or P["github"]
    if re.search(r"twitter|\bx\.com|facebook|instagram|kaggle|leetcode|codeforces|stack ?overflow|dribbble", q):
        return None

    # ---------------- EEO / demographic: always decline ----------------
    if re.search(r"gender|\bsex\b|race|ethnic|hispanic|latino|veteran|disabilit|sexual orientation|"
                 r"transgender|pronoun|lgbt|caste|religion|marital", q):
        if sel:
            choice = pick(options, DECLINE)
            if not choice and re.search(r"gender|\bsex\b", q) and P.get("gender"):
                choice = pick(options, rf"^{re.escape(P['gender'])}$")
            return choice
        return None

    # ---------------- export control / sanctions ----------------
    if re.search(r"cuba|iran|north korea|syria|crimea|sanction|export (control|administration)|\bitar\b|\bear\b", q):
        if sel or kind == "multiselect":
            return pick(options, r"none of the above", r"not a u\.?s\.? person,? and i am not",
                        r"^no\b", r"not (?:a )?(?:current )?(?:citizen|resident)")
        return None
    if re.search(r"citizenship|nationality|citizen of", q) and not re.search(r"authori|sponsor", q):
        if sel:
            return pick(options, rf"\b{re.escape(P['country'].lower()[:5])}", r"none of the above",
                        r"other|foreign|non-?u\.?s") if P["country"] else None
        return P["nationality"] or None

    # ---------------- work authorisation / sponsorship ----------------
    if re.search(r"sponsor|visa|work permit|h-?1b|immigration", q):
        foreign = re.search(FOREIGN_COUNTRIES, q) and "india" not in q
        need = bool(foreign) or not _job_country_is_india(job)
        return _yes(options, kind) if need else _no(options, kind)
    if re.search(r"authori[sz]ed|eligible to work|right to work|legally (?:able|permitted|allowed)|work eligibility", q):
        foreign = re.search(FOREIGN_COUNTRIES, q) and "india" not in q
        ok = ("india" in q) or (not foreign and _job_country_is_india(job))
        if kind in ("select", "radio") and options:
            if ok:
                return pick(options, r"^\s*yes\b", r"citizen", r"authori[sz]ed")
            return pick(options, r"^\s*no\b", r"not authori", r"require")
        return _yes(options, kind) if ok else _no(options, kind)

    # ---------------- location ----------------
    m = re.search(r"(?:are you|currently) (?:based|located|living|residing) (?:out of|in|at|near) ([a-z ,]+)", q)
    if m and re.search(r"relocat", q):
        return _yes(options, kind)  # "based in X or open to relocate?"
    if m:
        place = m.group(1)
        here = any(x and x in place for x in (P["city"].lower(), P["state"].lower())) or \
            (place.strip(" ,") == P["country"].lower())
        return _yes(options, kind) if here else _no(options, kind)
    if re.search(r"relocat", q):
        return _yes(options, kind)
    if re.search(r"(work|working) (from|in|at) (the )?office|on-?site|in-?office|hybrid|commute|in person", q):
        return _yes(options, kind)
    if re.search(r"time ?zone", q):
        if sel:
            return pick(options, r"ist|india|utc\s*\+\s*5|gmt\s*\+\s*5|asia", r"apac")
        return "IST (UTC+5:30)"
    if re.search(r"^country\b|country of residence|which country|country\*?$|country (in which|where) you", q):
        if sel:
            city = P["city"].lower()
            return pick(options, r"^india$", rf"india.*{re.escape(city)}",
                        r"india.*outside" if city not in ("bangalore", "bengaluru") else r"india.*bangalore",
                        r"india")
        return P["country"]
    if options and any(re.search(r"relocat", o, re.I) for o in options) and re.search(
            r"present in|located in|based in|relocat|on-?site|situation", q):
        here = pick(options, rf"(currently|already) (in|based in|located in) {re.escape(P['city'])}")
        return here or pick(options, r"(can|willing to|open to|happy to|able to) relocate", r"relocat")
    if re.search(r"primary (programming )?language|main (programming )?language", q):
        return _yes(options, kind) if re.search(r"python|c\+\+", q) else _no(options, kind)
    if re.search(r"location preference|preferred (work )?location|preferred city", q):
        if sel:
            return pick(options, re.escape(P["city"]), r"other|any|flexible|open", r".")
        return f"{P['city']} / open to relocation"
    if re.search(r"\bstate\b|province|region", q) and not re.search(r"statement", q):
        return pick(options, re.escape(P["state"])) if sel else P["state"]
    if re.search(r"postal|zip|pin ?code|post ?code", q):
        return P["postal_code"]
    if re.search(r"(street|address)( address)?( line)? ?(1|one)?$|^address line|street address|^address\*?$|"
                 r"(current|permanent|residential|home|mailing|full|correspondence) address", q) \
            and not re.search(r"e-?mail|ip address|web", q) and not sel:
        if re.search(r"line ?2|address 2", q):
            return None
        if re.search(r"street|line|^address\*?$", q):
            return P["address_line1"]
        return f"{P['address_line1']}, {P['city']}, {P['state']} {P['postal_code']}, {P['country']}"
    if re.search(r"\bcity\b", q):
        return P["city"]
    if re.search(r"location|where (are|do) you (currently )?(based|live|located|reside)|current address|"
                 r"where are you located|address", q):
        return pick(options, *[re.escape(x.lower()) for x in (P["country"], P["city"]) if x], r"apac|asia") \
            if sel else P["location"]

    # ---------------- education ----------------
    if re.search(r"highest (level of )?(education|degree|qualification)|education level|level of education", q):
        master = str(P.get("degree") or "").upper().startswith("M")
        if sel:
            return (pick(options, r"master", r"m\.?\s?tech|m\.?s\b|post.?grad") if master else
                    pick(options, r"bachelor", r"b\.?\s?tech", r"undergrad", r"college"))
        return f"{'Master' if master else 'Bachelor'}'s ({P['degree'] or 'degree'}, in progress)"
    if re.search(r"graduat(e|ion)|degree (completion|expected)|expected (to )?graduat|class of|passing year|batch", q):
        if sel:
            gy = int(P["grad_year"] or 0)
            return pick(options, rf"{gy}", rf"after {gy - 1}|after {gy}")
        if kind == "date":
            return f"{P['grad_year']}-{_month_num(P['grad_month']):02d}-28"
        if re.search(r"month", q):
            return P["grad_month"]
        return f"{P['grad_month']} {P['grad_year']}" if re.search(r"date|when", q) else str(P["grad_year"])
    if re.search(r"gpa|cgpa|grade point|percentage|academic score", q):
        return f"{P['cgpa']}/{P['cgpa_scale']}" if kind != "number" else P["cgpa"]
    if re.search(r"\b(school|college|university|institut|alma mater)", q):
        pats = [re.escape(P["college"].lower())] if P["college"] else []
        pats += [rf"\b{re.escape(P['college_short'].lower())}\b"] if P["college_short"] else []
        return pick(options, *pats, r"^other$") if sel else P["college"]
    if re.search(r"discipline|major|field of study|branch|speciali[sz]ation", q):
        words = [re.escape(w) for w in re.findall(r"[a-z]{4,}", P["major"].lower())
                 if w not in ("engineering", "with", "and", "dual", "degree")]
        return P["major"] if not sel else pick(options, *(words[:3] + [r"engineering", r"other"]))
    if re.search(r"\bdegree\b", q):
        return pick(options, r"bachelor", r"b\.?\s?tech", r"b\.?e\b") if sel else P["degree"]
    if re.search(r"currently (a )?(student|enrolled)|are you (a )?student|enrolled in", q):
        return _yes(options, kind)

    # ---------------- experience & employment ----------------
    if re.search(r"non-?compete|non-?solicit|restrictive covenant|bound by|employment agreements?|"
                 r"post-employment restriction", q):
        return _no(options, kind)
    if re.search(r"years? of (relevant |professional |work |total |industry )?experience|how many years|"
                 r"total experience|experience in years|work experience \(years\)|"
                 r"^(total|relevant) (professional |work |relevant )?experience\??$", q):
        # Skill-specific ("...experience do you have with Python?"): 1 year if used in an internship
        # (internship skills count as 1 year), else 0. Overall work experience stays 0 (student).
        m = re.search(r"experience[^?]*?\b(?:with|in|using|on|of working with)\b\s+(.+)", q)
        if m and _internship_years(m.group(1)):
            if sel:
                return pick(options, r"^\s*1\s*(year|yr)?s?\s*$", r"^\s*1\b", r"1\s*-\s*2|1\s*-\s*3|1\+|one year",
                            r"0\s*-\s*1|less than 1|< ?1")
            return "1"
        if sel:
            return pick(options, r"fresher", r"^\s*0\b", r"less than 1|< ?1|0\s*-\s*1|none|no experience|entry")
        return "0" if kind == "number" else P["years_experience"]
    if re.search(r"(current|present|most recent) (company|employer|organi[sz]ation)|company name|employer|\borg\b", q):
        return P["current_company"] if not sel else pick(options, r"fresher|student|^none|not applicable|^others?$")
    if re.search(r"(current|present|most recent) (title|designation|role|position)|job title|designation", q):
        return P["current_title"] if not sel else pick(options, r"student|fresher|intern")
    if re.search(r"notice period|how soon can you join|joining time", q):
        if sel:
            return pick(options, r"immediate|^0|15 days|less than|< ?15|serving")
        return P["notice_period_days"] if kind == "number" else P["notice_period"]
    if re.search(r"salary currency|currency (of|for) (your )?(salary|compensation|ctc)", q):
        return pick(options, r"\binr\b|rupee|india") if sel else "INR"
    if re.search(r"(current|present|most recent|last) (base )?(ctc|salary|compensation|package|fixed|base)", q) or \
            re.search(r"(most recent|current|last).{0,20}(bonus|stock|equity|variable|esop)", q):
        # Student: no salaried job yet.
        if sel:
            return pick(options, r"^0\b|fresher|student|not applicable|n/?a|none|^\s*<")
        return "0" if kind == "number" else "0 (student, no full-time salary yet)"
    if re.search(r"expected (ctc|salary|compensation|package|pay)|salary expectation|compensation expectation|"
                 r"desired (salary|compensation|ctc)|expectations? (on|for|regarding) (salary|compensation)|"
                 r"(ctc|salary) expect", q):
        return expected_ctc_answer(q, kind, options, job)
    if re.search(r"start date|when can you start|available to start|availability|earliest (start|date)", q) and \
            not re.search(r"\b(month|year)\b", q):          # "Start date month/year" = education/job history
        return f"After graduation, mid-{P['grad_year']} (flexible)" if kind != "date" else None

    # Previously employed / applied / referred
    target = rf"(us|{re.escape(company)}|this company|our company|the company)" if company else r"(us|this company|our company)"
    if re.search(r"(previously|ever|formerly|currently|past) .{0,40}(employed|worked|interned|contracted|consulted)"
                 r" (by|for|at|with) " + target, q) or re.search(
            r"(former|ex-?)\s?employee|(employed|worked) (by|for|at) " + target + r" (before|previously|in the past)", q):
        return _no(options, kind)
    if re.search(r"(previously|already|before) applied|applied (to|at|with) .* (before|previously|in the past)", q):
        return _no(options, kind)
    if re.search(r"refer(red|ral)", q):
        if re.search(r"name|who|email", q):
            return None
        return _no(options, kind)
    if re.search(r"relative|family member|related to (anyone|an employee)|conflict of interest|close personal", q):
        return _no(options, kind)
    if re.search(r"criminal|convicted|felony|background check", q):
        if re.search(r"consent|agree|willing|authori[sz]e", q):
            return _yes(options, kind)
        return _no(options, kind)

    # How did you hear
    if re.search(r"how did you (hear|find|learn|come|get to know|discover)|where did you (hear|find|see)|"
                 r"come to know|come across|source of (application|hire)|"
                 r"how .* (hear|learn) about", q):
        if sel:
            return pick(options, r"company (web)?site|career(s)? ?(page|site|portal)|careers|company job", r"website",
                        r"job ?board|job site|online job", r"internet|online", r"^others?$", r"linkedin")
        return "Company careers page"

    # Age / legal
    if re.search(r"18 years|at least 18|over 18|of legal age|age of majority", q):
        return _yes(options, kind)

    # Consent / acknowledgement
    if re.search(r"consent|agree|acknowledge|privacy|terms|certify|confirm|attest|i understand|accurate|"
                 r"accept|data (protection|processing)|gdpr|declaration|truthful", q):
        if kind == "multiselect":
            return [o for o in options if re.search(r"agree|yes|accept|acknowledge|consent|confirm|understand", o, re.I)][:1] or None
        return _yes(options, kind)

    # Language
    if re.search(r"english", q) and re.search(r"proficien|fluent|speak|communicat|level", q):
        return pick(options, r"fluent|native|professional|advanced|proficient", r"^\s*yes") if sel else "Fluent"

    # Comfortable / willing (generic, low-risk)
    if re.search(r"(are you )?(comfortable|okay|ok|fine|happy) (with|to|working)|willing to (work|learn|commit|undergo)", q):
        if re.search(r"travel\s+\d{2,}|night shift|weekends", q):
            return None
        return _yes(options, kind)

    # Skills: "Do you have experience with Python?"
    m = re.search(r"(experience|proficien|familiar|knowledge|worked) (with|in|using|of) (.+)", q)
    if m:
        topic = m.group(3)
        # Skills come from the master resume inventory (resume/master.yaml), never guessed.
        from resume.model import find_skills, inventory
        asked = set(find_skills(topic))
        if asked:
            have = asked & inventory()
            need_all = re.search(r"\band\b|\bboth\b|&", topic) and not re.search(r"\bor\b|/", topic)
            if (have == asked) if need_all else bool(have):
                return _yes(options, kind)
            return None
        if any(re.search(rf"(?<![\w+]){sk}(?![\w+])", topic) for sk in _skill_words()):
            return _yes(options, kind)
        return None

    # Cover letter (generic note only)
    if re.search(r"cover letter|covering letter|motivation letter", q) and kind in ("textarea", "text"):
        return COVER_NOTE

    # Pure essay prompts — never fabricate
    if re.search(r"why|tell us|describe|explain|what (excites|interests|motivates)|share|walk us|example of", q):
        return None

    return None
