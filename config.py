"""
Central configuration for the job discovery + auto-apply agent.

Anything sensitive or personal that changes between machines is read from the
environment (or a local, git-ignored `.env` file). In GitHub Actions these come
from repository secrets.
"""
import os
import re
import sys

for _stream in (sys.stdout, sys.stderr):      # Windows: logs/pipes default to cp1252 and crash on "≈", "→", "₹"
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv(path=os.path.join(BASE_DIR, ".env")):
    """Minimal .env loader (KEY=VALUE lines). Real env vars always win."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


_load_dotenv()


def _env(name, default=""):
    val = os.environ.get(name, "").strip()
    return val if val else default


def _env_bool(name, default):
    val = os.environ.get(name, "").strip().lower()
    if not val:
        return default
    return val in ("1", "true", "yes", "on")


def _env_int(name, default):
    val = os.environ.get(name, "").strip()
    return int(val) if val.isdigit() else default


# ---------------------------------------------------------------------------
# Directories
# ---------------------------------------------------------------------------
RESUME_DIR = os.path.join(BASE_DIR, "resumes")
COOKIE_DIR = os.path.join(BASE_DIR, "cookies")
LOG_DIR = os.path.join(BASE_DIR, "logs")
DB_PATH = os.path.join(BASE_DIR, "applications.db")

# ---------------------------------------------------------------------------
# Candidate profile — edit profile.yaml (your details) and resume/master.yaml (your resume facts).
# Any CANDIDATE_<KEY> environment variable / secret overrides the matching profile.yaml key.
# ---------------------------------------------------------------------------
def _load_profile():
    import yaml
    path = _env("PROFILE_FILE", os.path.join(BASE_DIR, "profile.yaml"))
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


PROFILE = _load_profile()
_PREF = PROFILE.get("preferences") or {}


def _p(key, default=""):
    val = _env("CANDIDATE_" + key.upper(), "")
    if val:
        return val
    v = PROFILE.get(key, default)
    return default if v is None else v


# NOTE: the phone is intentionally NOT in profile.yaml (which you may commit). Set CANDIDATE_PHONE
# (GitHub secret or .env). Forms that *require* a phone are left for you until it is set.
def _phone():
    raw = _env("CANDIDATE_PHONE", "") or _env("CONTACT", "")
    cc = str(_p("phone_country_code", "+91")).strip()
    cc_digits = re.sub(r"\D", "", cc)
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return "", ""
    if raw.strip().startswith("+") or (cc_digits and digits.startswith(cc_digits) and len(digits) > 10):
        national = digits[len(cc_digits):] if digits.startswith(cc_digits) else digits
    else:
        national = digits[1:] if digits.startswith("0") else digits
    return f"{cc} {national}", national


_PHONE_INTL, _PHONE_NATIONAL = _phone()

CANDIDATE_PROFILE = {k: _p(k, d) for k, d in {
    "first_name": "", "last_name": "", "email": "", "linkedin": "", "github": "", "website": "",
    "city": "", "state": "", "country": "", "address_line1": "", "postal_code": "",
    "college": "", "college_short": "", "degree": "", "major": "", "grad_year": "", "grad_month": "",
    "cgpa": "", "cgpa_scale": "10", "years_experience": "0", "current_company": "", "current_title": "Student",
    "last_internship_company": "", "last_internship_title": "", "current_ctc": "0",
    "expected_ctc": "As per company standards", "notice_period": "", "notice_period_days": "0",
    "gender": "", "nationality": "",
}.items()}
CANDIDATE_PROFILE.update(
    phone=_PHONE_INTL, phone_national=_PHONE_NATIONAL,
    willing_to_relocate=bool(PROFILE.get("willing_to_relocate", True)),
    authorized_countries=[c.lower() for c in PROFILE.get("authorized_countries") or []],
)
CANDIDATE_PROFILE["name"] = f"{CANDIDATE_PROFILE['first_name']} {CANDIDATE_PROFILE['last_name']}".strip()
CANDIDATE_PROFILE["location"] = ", ".join(x for x in (CANDIDATE_PROFILE["city"], CANDIDATE_PROFILE["state"],
                                                      CANDIDATE_PROFILE["country"]) if x)

# Short, truthful cover note used ONLY for "cover letter" fields (never for company-specific "why us" essays).
COVER_NOTE = (PROFILE.get("cover_note") or "").strip()

# ---------------------------------------------------------------------------
# Feature flags / limits
# ---------------------------------------------------------------------------
# The agent NEVER submits on its own. When enabled it tailors a resume and autofills forms for review;
# you submit in the assisted browser (assist.py / review_server.py).
AUTO_APPLY_ENABLED = _env_bool("AUTO_APPLY_ENABLED", True)
DRY_RUN = _env_bool("DRY_RUN", False)                    # fill forms but never click submit
MAX_APPLICATIONS_PER_RUN = _env_int("MAX_APPLICATIONS_PER_RUN", 12)
MAX_APPLY_ATTEMPTS_PER_RUN = _env_int("MAX_APPLY_ATTEMPTS_PER_RUN", 30)
AUTO_APPLY_INTERNSHIPS = _env_bool("AUTO_APPLY_INTERNSHIPS", False)
MAX_JOB_AGE_DAYS = _env_int("MAX_JOB_AGE_DAYS", 14)       # listing: ignore postings older than this
AUTO_APPLY_MAX_AGE_DAYS = _env_int("AUTO_APPLY_MAX_AGE_DAYS", 60)  # auto-apply: still-open ATS roles up to this age
HEADLESS = _env_bool("HEADLESS", True)
EMAIL_MAX_ROWS_PER_SECTION = _env_int("EMAIL_MAX_ROWS_PER_SECTION", 150)

# ---------------------------------------------------------------------------
# Ranking / salary / tailoring
# ---------------------------------------------------------------------------
SALARY_MIN_LPA = float(_env("SALARY_MIN_LPA", str(_PREF.get("salary_min_lpa", 10))))        # floor (annual CTC, INR lakhs)
SALARY_TARGET_LPA = float(_env("SALARY_TARGET_LPA", str(_PREF.get("salary_target_lpa", 30))))  # full salary points at/above this
STIPEND_MIN_K = _env_int("STIPEND_MIN_K", int(_PREF.get("stipend_min_k", 30)))                 # internships: monthly stipend floor (INR thousands)
# INR per unit; refreshed daily from open.er-api.com when reachable (see salary.fx_rates)
FX_TO_INR = {"INR": 1.0, "USD": 88.0, "EUR": 102.0, "GBP": 117.0, "SGD": 68.0, "CAD": 63.0, "AUD": 58.0,
             "AED": 24.0, "CHF": 110.0, "JPY": 0.58,
             "MXN": 5.0, "BRL": 16.0, "PHP": 1.55, "ZAR": 5.0, "PLN": 24.0, "SEK": 9.0, "NZD": 52.0, "HKD": 11.3}
# Companies known to pay well when no salary is published (lower-case substrings of company name)
HIGH_PAY_COMPANIES = ["tower", "squarepoint", "jump", "imc", "worldquant", "databricks", "stripe", "rubrik",
                      "nvidia", "google", "microsoft", "coinbase", "anthropic", "atlassian", "uber", "cred",
                      "razorpay", "sarvam", "linkedin", "adobe", "salesforce", "palantir", "mongodb", "cloudflare"]
EXPECTED_CTC_MIN_LPA = _env_int("EXPECTED_CTC_MIN_LPA", int(_PREF.get("expected_ctc_min_lpa", 12)))   # answer to "expected CTC" questions:
EXPECTED_CTC_MAX_LPA = _env_int("EXPECTED_CTC_MAX_LPA", int(_PREF.get("expected_ctc_max_lpa", 18)))   # chosen in this band by fit + company pay level
TAILOR_TOP_N = _env_int("TAILOR_TOP_N", int(_PREF.get("tailor_top_n", 8)))                    # tailor + autofill this many best jobs per run
ATS_TARGET = _env_int("ATS_TARGET", 85)
RESUME_TEMPLATE = _env("RESUME_TEMPLATE", _PREF.get("resume_template", "classic"))
# Optional LLM (any OpenAI-compatible endpoint) used to rephrase resume bullets; rules-only without it
LLM_API_KEY = _env("LLM_API_KEY")
# Several keys for the same endpoint (LLM_API_KEY, LLM_API_KEY2, LLM_API_KEY3 ...): requests are spread
# round-robin and fail over when one is rate-limited or out of quota (tailor/rewrite.py).
LLM_API_KEYS = [k for k in [LLM_API_KEY] + [_env(f"LLM_API_KEY{i}") for i in range(2, 10)] if k]
LLM_BASE_URL = _env("LLM_BASE_URL", "")
LLM_MODEL = _env("LLM_MODEL", "")
LLM_WIRE_API = _env("LLM_WIRE_API", "chat")           # "chat" (POST /chat/completions) or "responses"

# Optional Firecrawl (extra discovery for Naukri / Instahyre / Wellfound job pages)
FIRECRAWL_API_KEY = _env("FIRECRAWL_API_KEY")
FIRECRAWL_BASE_URL = "https://api.firecrawl.dev/v2"

# ---------------------------------------------------------------------------
# Company career portals (all verified to respond on their public APIs)
# Greenhouse / Lever / Ashby boards are also auto-apply targets (no login).
# ---------------------------------------------------------------------------
GREENHOUSE_BOARDS = [
    # India presence / India-founded
    "razorpaysoftwareprivatelimited", "groww", "slice", "inmobi", "hackerrank", "druva", "sigmoid",
    "highradius", "observeai", "towerresearchcapital", "squarepointcapital", "rubrik", "purestorage",
    "zscaler", "okta", "mongodb", "twilio", "samsara", "toast", "agoda", "coinbase", "databricks",
    "stripe", "airbnb", "elastic", "datadog", "cloudflare", "intercom", "okx", "fivetran",
    "sumologic", "newrelic", "launchdarkly", "pagerduty", "mixpanel", "wise", "brex",
    # Remote-friendly
    "gitlab", "canonical", "grafanalabs", "mozilla", "wikimedia", "tailscale", "vercel", "netlify",
    "yugabyte", "cockroachlabs", "consensys", "fireblocks", "bitgo", "ripple", "gemini",
    # AI / robotics / hardware
    "anthropic", "scaleai", "togetherai", "coreweave", "tenstorrent", "graphcore", "figureai",
    "agilityrobotics", "flyzipline", "waymo", "nuro", "andurilindustries", "stabilityai", "typeface",
    # Other strong new-grad hirers
    "roblox", "singlestore", "wehrtyou", "seatgeek", "robinhood", "affirm", "chime", "gusto",
    "reddit", "pinterest", "dropbox", "discord", "figma", "asana", "instacart", "lyft",
    "duolingo", "nextdoor", "airtable",
    # India offices of trading / infra companies
    "commvault", "imc", "jumptrading", "worldquant",
]
LEVER_BOARDS = [
    "meesho", "paytm", "cred", "zeta", "mindtickle", "fampay", "contentsquare", "palantir", "spotify",
    "hevodata", "linkedin",
]
ASHBY_BOARDS = [
    "sarvam", "atlan", "cynlr", "tekion", "navi", "scaler", "bounce", "tiger", "thoughtworks", "river",
    "notion", "plaid", "perplexity", "cohere", "clickhouse", "sentry", "temporal", "docker", "redis",
    "amplitude", "writer", "harvey", "cerebras", "etched", "skydio", "abridge", "alchemy", "midjourney",
    "bureau", "sardine",
]
# Workday tenants: (tenant, wd-host-number, site). List-only (Workday needs an account to apply).
WORKDAY_SITES = [
    ("nvidia", 5, "NVIDIAExternalCareerSite"),
    ("intel", 1, "External"),
    ("salesforce", 12, "External_Career_Site"),
    ("adobe", 5, "external_experienced"),
    ("micron", 1, "External"),
    ("hpe", 5, "Jobsathpe"),
    ("kla", 1, "Search"),
    ("analogdevices", 1, "External"),
    ("visa", 5, "Visa"),
    ("motorolasolutions", 5, "Careers"),
    ("philips", 3, "jobs-and-careers"),
    ("redhat", 5, "jobs"),
    ("mastercard", 1, "CorporateCareers"),
    ("cisco", 5, "Cisco_Careers"),
]
WORKDAY_SEARCH_TERMS = ["software engineer India", "graduate engineer India", "machine learning India", "intern India"]

# LinkedIn public (guest, no-login) job search — listing only.
LINKEDIN_KEYWORDS = [
    "software engineer", "software developer", "SDE", "backend engineer",
    "machine learning engineer", "AI engineer", "computer vision engineer",
    "robotics engineer", "devops engineer", "security engineer", "graduate engineer trainee",
]
LINKEDIN_LOCATIONS = ["India"]
LINKEDIN_REMOTE_LOCATIONS = ["Worldwide"]

# ---------------------------------------------------------------------------
# Relevance filters
# ---------------------------------------------------------------------------
ROLE_KEYWORDS = [
    r"software", r"\bsde\b", r"\bswe\b", r"developer", r"programmer", r"backend", r"back[- ]end",
    r"full[- ]?stack", r"front[- ]?end", r"platform engineer", r"\bml\b", r"machine learning",
    r"\bai\b", r"artificial intelligence", r"deep learning", r"computer vision", r"\bcv\b", r"perception",
    r"robotic", r"autonomy", r"autonomous", r"embedded", r"controls? engineer", r"\bros\b",
    r"devops", r"devsecops", r"\bsre\b", r"site reliability", r"cloud engineer", r"infrastructure engineer",
    r"security engineer", r"cyber ?security", r"application security", r"product security",
    r"data engineer", r"data scientist", r"research engineer", r"applied scientist", r"\bllm\b",
    r"member of technical staff", r"quant developer",
    r"python", r"c\+\+", r"golang", r"java\b", r"automation engineer",
]
# Title must also contain one of these (so "AI Tool Admin" etc. don't slip through)
ROLE_NOUNS = r"engineer|developer|scientist|researcher|programmer|\bsde\b|\bswe\b|technical staff|\bmts\b|" \
             r"architect|analyst|intern|trainee|graduate|new grad|devops|\bsre\b|quant"
# Titles containing these are excluded entirely (wrong function).
EXCLUDE_TITLE_KEYWORDS = [
    r"sales", r"account executive", r"marketing", r"recruit", r"talent", r"\bhr\b", r"legal", r"counsel",
    r"finance", r"accountant", r"customer success", r"support engineer", r"business development",
    r"designer", r"content", r"writer", r"copywriter", r"paralegal", r"payroll", r"executive assistant",
    r"solutions? engineer", r"sales engineer", r"people systems?", r"\bhris\b", r"enterprise applications?",
    r"\badmin(istrator)?\b", r"business systems?", r"\bgtm\b", r"product manag", r"program manag", r"demo engineer", r"pre-?sales", r"technical account manager", r"\bbdr\b", r"\bsdr\b",
]
SENIOR_KEYWORDS = [
    r"\bsenior\b", r"\bsr\.?\b", r"\bstaff\b", r"principal", r"\blead\b", r"\bmanager\b", r"director",
    r"\bhead\b", r"architect", r"\bvp\b", r"vice president", r"distinguished", r"\biii\b", r"\biv\b",
    r"\bl[4-9]\b", r"\bsnr\b", r"sde[- ]?(?:iii|3)", r"engineer (?:iii|3)\b", r"expert", r"chief",
    r"(?:engineer|scientist|developer|sde|swe)[- ]?(?:[4-9]|iv|v)\b",
]
ENTRY_KEYWORDS = [
    r"new grad", r"newgrad", r"graduate", r"early career", r"entry[- ]level", r"\bjunior\b", r"\bjr\.?\b",
    r"\bfresher", r"campus", r"university", r"\b2026\b", r"\b2027\b", r"\bassociate\b", r"\bi\b$",
    r"engineer i\b", r"engineer 1\b", r"sde[- ]?(?:i|1)\b", r"trainee", r"apprentice",
    r"\b0-[12] ?(?:yrs|years)", r"residency", r"\bintern\b", r"internship",
]
INTERN_KEYWORDS = [r"\bintern\b", r"internship", r"co-?op\b", r"apprentice"]

INDIA_LOCATION_KEYWORDS = [
    "india", "bengaluru", "bangalore", "hyderabad", "chennai", "pune", "mumbai", "gurgaon", "gurugram",
    "noida", "delhi", "new delhi", "kolkata", "ahmedabad", "jaipur", "kochi", "trivandrum",
    "thiruvananthapuram", "coimbatore", "indore", "chandigarh", "mysore", "mysuru", "vadodara", "nagpur",
    "bhubaneswar", "goa", "karnataka", "telangana", "tamil nadu", "maharashtra", "haryana", "sanand",
]
# Remote scope keywords meaning someone in India may apply.
REMOTE_GLOBAL_KEYWORDS = [
    "worldwide", "anywhere", "global", "apac", "asia", "india", "emea & apac", "international",
    "all countries", "any location", "work from anywhere",
]
# Remote scope keywords meaning region-locked elsewhere (excluded from auto-apply; listed separately).
REMOTE_RESTRICTED_KEYWORDS = [
    "us", "usa", "u.s.", "united states", "canada", "north america", "americas", "latam", "europe",
    "eu", "uk", "united kingdom", "germany", "emea", "australia", "new zealand", "brazil", "mexico",
    "france", "spain", "poland", "netherlands", "ireland", "japan", "singapore", "philippines",
    "est", "pst", "cet", "us only", "us-only",
]

# Schedule (only used by `python main.py --schedule`; CI uses cron in the workflow)
SCHEDULE_TIMES = ["09:00", "12:00", "17:00"]
