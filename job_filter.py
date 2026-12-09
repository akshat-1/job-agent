"""Relevance scoring: role fit, seniority, location (India / remote) and freshness."""
import re
from datetime import datetime, timezone, timedelta

from config import (ROLE_KEYWORDS, EXCLUDE_TITLE_KEYWORDS, SENIOR_KEYWORDS, ENTRY_KEYWORDS,
                    INTERN_KEYWORDS, INDIA_LOCATION_KEYWORDS, REMOTE_GLOBAL_KEYWORDS,
                    REMOTE_RESTRICTED_KEYWORDS, ROLE_NOUNS, MAX_JOB_AGE_DAYS, AUTO_APPLY_MAX_AGE_DAYS)


def _compile(words):
    return [re.compile(w, re.I) for w in words]


_ROLE = _compile(ROLE_KEYWORDS)
_EXCL = _compile(EXCLUDE_TITLE_KEYWORDS)
_SENIOR = _compile(SENIOR_KEYWORDS)
_ENTRY = _compile(ENTRY_KEYWORDS)
_INTERN = _compile(INTERN_KEYWORDS)

# Domain boosts reflecting the candidate's background
_DOMAIN_BOOSTS = [
    (re.compile(r"robot|ros\b|autonom|perception|controls?\b|embedded", re.I), 3),
    (re.compile(r"computer vision|\bcv\b|deep learning|machine learning|\bml\b|\bai\b|llm|research engineer", re.I), 3),
    (re.compile(r"devsecops|security|devops|\bsre\b|platform|infrastructure|cloud", re.I), 2),
    (re.compile(r"software|backend|sde|swe|developer|python|c\+\+", re.I), 2),
]

_YEARS_RE = re.compile(
    r"(?:(?:minimum|min\.?|at least|over|more than)\s+(?:of\s+)?)?"
    r"(\d{1,2})\s*\+?\s*(?:-|–|to)?\s*(\d{1,2})?\s*\+?\s*(?:years?|yrs?)\b(?:\s*\'?s?)"
    r"[^.\n;]{0,70}?\b(?:experience|exp\b|industry|professional|working|hands-on|track record)",
    re.I)
_MID_RE = re.compile(r"\b(ii|2|e3|intermediate|mid[- ]?level|sde[- ]?2|level 2)\b", re.I)


def _any(patterns, text):
    return any(p.search(text) for p in patterns)


def _word_in(keywords, text):
    for k in keywords:
        if re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", text):
            return True
    return False


_REMOTE_WORDS = re.compile(r"\b(remote|fully|full|100%|work from home|wfh|distributed|hybrid|based|only|"
                           r"position|role|friendly|first|eligible|optional|or|and|in|the|of|from|any|time ?zones?)\b",
                           re.I)


def classify_location(location, is_remote_flag=False, remote_scope="", title=""):
    """Return one of: 'india', 'remote_global', 'remote_unspecified', 'remote_restricted', 'other'."""
    loc = (location or "").lower()
    scope = (remote_scope or "").lower()
    # Region tags in the title, e.g. "Software Engineer Intern (USA)"
    t_low = (title or "").lower()
    title_tags = " ".join(re.findall(r"\(([^)]*)\)", t_low))
    # ... or a trailing ", EMEA" / " - US" segment
    tail = re.split(r",|\s[-–|]\s", t_low)
    if len(tail) > 1:
        title_tags += " " + tail[-1]
    remote = is_remote_flag or bool(re.search(r"remote|work from home|wfh|distributed|anywhere", loc))
    india = _word_in(INDIA_LOCATION_KEYWORDS, loc) or _word_in(INDIA_LOCATION_KEYWORDS, scope)

    if india:
        return "india"  # includes "Remote - India"
    if remote:
        text = f"{loc} {scope}"
        if _word_in(REMOTE_RESTRICTED_KEYWORDS, title_tags):
            return "remote_restricted"
        if _word_in(REMOTE_GLOBAL_KEYWORDS, text):
            return "remote_global"
        if _word_in(REMOTE_RESTRICTED_KEYWORDS, text):
            return "remote_restricted"
        # Anything left after removing generic remote words is a specific place (e.g. "Remote - Estonia")
        residue = re.sub(r"[^a-z ]", " ", _REMOTE_WORDS.sub(" ", text)).strip()
        return "remote_restricted" if residue else "remote_unspecified"
    return "other"


def min_years_required(description):
    """Smallest 'N years experience' figure in the JD, or None if not stated."""
    if not description:
        return None
    vals = []
    for m in _YEARS_RE.finditer(description[:20000]):
        try:
            v = int(m.group(1))
            if v <= 20:
                vals.append(v)
        except ValueError:
            pass
    return min(vals) if vals else None


def parse_date(value):
    """Parse ISO strings / epoch ms / epoch s into aware datetime (UTC)."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)):
            v = float(value)
            if v > 1e12:
                v /= 1000.0
            return datetime.fromtimestamp(v, tz=timezone.utc)
        s = str(value).strip()
        if s.isdigit():
            return parse_date(int(s))
        if re.match(r"^\d{4}-\d{2}-\d{2}", s):
            dt = datetime.fromisoformat(s.replace("Z", "+00:00")[:32])
        else:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(s)
        if dt and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        try:
            from email.utils import parsedate_to_datetime
            return parsedate_to_datetime(str(value))
        except Exception:
            return None


def evaluate(job):
    """
    Annotates job dict in place with: relevant, category, level, score, auto_apply_ok, reasons.
    Returns the job.
    """
    title = (job.get("title") or "").strip()
    t = title.lower()
    desc = job.get("description") or ""
    reasons = []

    category = classify_location(job.get("location"), job.get("is_remote", False), job.get("remote_scope", ""),
                                 title)
    job["category"] = category

    role_ok = _any(_ROLE, t) and not _any(_EXCL, t) and bool(re.search(ROLE_NOUNS, t))
    senior = _any(_SENIOR, t)
    entry = _any(_ENTRY, t)
    intern = _any(_INTERN, t)
    years = min_years_required(desc)

    strong_entry = bool(re.search(r"new ?grad|early career|graduate|fresher|campus|entry[- ]level|20(?:26|27)", t))
    if senior and not strong_entry:
        level = "senior"
    elif intern:
        level = "intern"
    elif entry:
        level = "entry"
    elif _MID_RE.search(t):
        level = "mid"
    elif years is not None and years <= 1:
        level = "entry"
    elif years is not None and years >= 3:
        level = "experienced"
    else:
        level = "unspecified"
    job["level"] = level
    job["min_years"] = years

    # freshness
    posted = parse_date(job.get("posted_at"))
    fresh, apply_fresh = True, True
    if posted:
        job["posted_at"] = posted.strftime("%Y-%m-%d")
        now = datetime.now(timezone.utc)
        fresh = posted >= now - timedelta(days=MAX_JOB_AGE_DAYS)
        apply_fresh = posted >= now - timedelta(days=AUTO_APPLY_MAX_AGE_DAYS)

    core = (role_ok and level not in ("senior", "experienced", "mid")
            and category in ("india", "remote_global", "remote_unspecified"))
    relevant = core and fresh

    score = 0.0
    if core:
        score += 5 if level == "entry" else 3 if level == "intern" else 1
        for pat, boost in _DOMAIN_BOOSTS:
            if pat.search(t):
                score += boost
                break
        score += 2 if category == "india" else 1 if category == "remote_global" else 0
        if re.search(r"2027|new grad|graduate|fresher|campus", t):
            score += 3
        if years is not None and years == 0:
            score += 1

    # Auto-apply gate: clearly entry-level, location the candidate can legally work in.
    auto_ok = core and apply_fresh and category in ("india", "remote_global") and (
        level == "entry"
        or (level == "unspecified" and years is not None and years <= 1)
        # JD fetched and it states no experience requirement at all
        or (level == "unspecified" and years is None and len(desc) > 400)
        or (level == "intern" and _auto_intern_allowed()))
    if not role_ok:
        reasons.append("role")
    if level in ("senior", "experienced", "mid"):
        reasons.append(f"level:{level}")
    if not fresh:
        reasons.append("stale")

    job.update(relevant=relevant, score=round(score, 1), auto_apply_ok=auto_ok, reasons=reasons)
    return job


def _auto_intern_allowed():
    from config import AUTO_APPLY_INTERNSHIPS
    return AUTO_APPLY_INTERNSHIPS
