#!/usr/bin/env python3
"""
Job Agent setup wizard (Linux, macOS, Windows; Python 3.11+).

    python3 setup_wizard.py            # Linux / macOS
    py -3 setup_wizard.py              # Windows

Steps (each can be skipped; re-run any time, current values are offered as defaults):
  1. creates ./venv and installs the requirements + Chromium
  2. asks for your details        -> profile.yaml
  3. phone, e-mail, LLM keys      -> .env (git-ignored, never committed)
  4. starter master resume        -> resume/master.yaml (contact, education, skills, experience, projects)
  5. GitHub repository secrets    (via the GitHub CLI `gh`, if installed)
  6. laptop helper                (http://localhost:8765 started at login)

Options:  --skip-install   don't create the venv / install packages
          --only STEP      run one step: install | profile | env | resume | secrets | helper
"""
import argparse
import getpass
import json
import os
import platform
import re
import shutil
import subprocess
import sys

MIN_PY = (3, 11)
BASE = os.path.dirname(os.path.abspath(__file__))
WIN = os.name == "nt"
MAC = sys.platform == "darwin"
VENV = os.path.join(BASE, "venv")
VPY = os.path.join(VENV, "Scripts", "python.exe") if WIN else os.path.join(VENV, "bin", "python")
VPYW = os.path.join(VENV, "Scripts", "pythonw.exe") if WIN else VPY
PROFILE = os.path.join(BASE, "profile.yaml")
MASTER = os.path.join(BASE, "resume", "master.yaml")
ENV_FILE = os.path.join(BASE, ".env")
EXAMPLE_NAME = ("Jordan", "Example")
STEPS = ("install", "profile", "env", "resume", "secrets", "helper")

try:  # Windows consoles: allow non-ASCII names / ₹ without crashing
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass


# ---------------------------------------------------------------------------- console helpers
def _rel(path):
    """Path relative to the repo for messages (absolute if on another drive, e.g. C: vs D: on Windows)."""
    try:
        return os.path.relpath(path, BASE)
    except ValueError:
        return path



def head(title):
    print("\n" + "=" * 70 + f"\n  {title}\n" + "=" * 70)


def note(msg):
    print(f"  {msg}")


def ask(label, default="", required=False, check=None, hint=""):
    """Prompt; Enter keeps the default. `check(value) -> error message or None`."""
    while True:
        shown = f" [{default}]" if default not in (None, "") else ""
        try:
            val = input(f"  {label}{shown}{' (' + hint + ')' if hint else ''}: ").strip()
        except EOFError:
            val = ""
        if not val:
            val = "" if default is None else str(default)
        if not val and required:
            note("  -> required")
            continue
        if val and check:
            err = check(val)
            if err:
                note(f"  -> {err}")
                continue
        return val


def ask_secret(label, existing=""):
    shown = " [already set, Enter keeps it]" if existing else " (Enter to skip)"
    try:
        val = getpass.getpass(f"  {label}{shown}: ").strip()
    except (EOFError, getpass.GetPassWarning):
        val = ""
    return val or existing


def yes(label, default=True):
    d = "Y/n" if default else "y/N"
    try:
        v = input(f"  {label} [{d}]: ").strip().lower()
    except EOFError:
        v = ""
    return default if not v else v.startswith("y")


def choose(label, options, default):
    note(label)
    for i, (key, desc) in enumerate(options, 1):
        note(f"  {i}. {key:10} {desc}")
    keys = [k for k, _ in options]
    v = ask("Choice (number or name)", default=default,
            check=lambda x: None if x in keys or (x.isdigit() and 1 <= int(x) <= len(keys)) else "pick one of the list")
    return keys[int(v) - 1] if v.isdigit() else v


def run(cmd, **kw):
    note("$ " + " ".join(cmd))
    return subprocess.run(cmd, cwd=BASE, **kw)


# validators
def v_email(x):
    return None if re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", x) else "not an e-mail address"


def v_url(x):
    return None if re.match(r"https?://\S+\.\S+", x) else "should start with https://"


def v_num(x):
    try:
        float(x)
        return None
    except ValueError:
        return "enter a number"


def v_year(x):
    return None if re.fullmatch(r"(19|20)\d\d", x) else "four-digit year"


def v_phone(x):
    d = re.sub(r"\D", "", x)
    return None if 7 <= len(d) <= 15 else "enter digits only, e.g. 9876543210"


# ---------------------------------------------------------------------------- step 1: install
def step_install():
    head("1/6  Install (virtual environment, packages, Chromium)")
    if not os.path.exists(VPY):
        if run([sys.executable, "-m", "venv", VENV]).returncode != 0:
            sys.exit("Could not create the virtual environment. On Debian/Ubuntu: sudo apt install python3-venv")
    run([VPY, "-m", "pip", "install", "--upgrade", "pip", "-q"])
    if run([VPY, "-m", "pip", "install", "-r", os.path.join(BASE, "requirements.txt"), "-q"]).returncode != 0:
        sys.exit("pip install failed (see the error above).")
    if run([VPY, "-m", "playwright", "install", "chromium"]).returncode != 0:
        note("Chromium download failed; retry later with:  venv python -m playwright install chromium")
    if sys.platform.startswith("linux"):
        note("If the browser later fails to start on Linux, install its system libraries once with:")
        note(f"  sudo {VPY} -m playwright install-deps chromium")
    if not shutil.which("git"):
        note("Note: git is not installed. The review page uses `git pull` to fetch new jobs.")


def in_venv():
    return os.path.abspath(sys.prefix) == os.path.abspath(VENV)


# ---------------------------------------------------------------------------- YAML editing (keeps comments)
def _scalar(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return json.dumps(v, ensure_ascii=False)
    return json.dumps(str(v), ensure_ascii=False)        # a JSON string is a valid YAML double-quoted scalar


def set_yaml_key(text, path, value):
    """Replace `key: value` (top level or one level under a parent), keeping the trailing comment."""
    parts = path.split(".")
    if len(parts) == 2:
        parent, key = parts
        m = re.search(rf"(?m)^{re.escape(parent)}:\s*\n((?:[ \t]+.*\n?|\s*\n)*)", text)
        if not m:
            return text.rstrip("\n") + f"\n{parent}:\n  {key}: {_scalar(value)}\n"
        block = m.group(1)
        new_block, n = re.subn(rf"(?m)^([ \t]+){re.escape(key)}:[ \t]*([^#\n]*?)([ \t]+#.*)?$",
                               lambda mm: f"{mm.group(1)}{key}: {_scalar(value)}{mm.group(3) or ''}", block, count=1)
        if not n:
            new_block = block.rstrip("\n") + f"\n  {key}: {_scalar(value)}\n"
        return text[:m.start(1)] + new_block + text[m.end(1):]
    key = parts[0]
    if isinstance(value, str) and "\n" in value:                  # block scalar (cover note)
        body = "".join(f"  {ln}\n" if ln.strip() else "\n" for ln in value.strip("\n").split("\n"))
        pat = rf"(?m)^{re.escape(key)}:[ \t]*\|[^\n]*\n(?:(?:[ \t]+.*)?\n)*"
        if re.search(pat, text):
            return re.sub(pat, lambda _: f"{key}: |\n{body}\n", text, count=1)
        return text.rstrip("\n") + f"\n{key}: |\n{body}"
    new, n = re.subn(rf"(?m)^{re.escape(key)}:[ \t]*([^#\n]*?)([ \t]+#.*)?$",
                     lambda mm: f"{key}: {_scalar(value)}{mm.group(2) or ''}", text, count=1)
    return new if n else text.rstrip("\n") + f"\n{key}: {_scalar(value)}\n"


def load_yaml(path):
    import yaml
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ---------------------------------------------------------------------------- step 2: profile
def step_profile():
    head("2/6  Your details  ->  profile.yaml")
    note("Used to answer application-form questions. Enter keeps the value in [brackets].")
    cur = load_yaml(PROFILE)
    example = (cur.get("first_name"), cur.get("last_name")) == EXAMPLE_NAME
    pref = cur.get("preferences") or {}

    def d(key, fallback=""):  # don't offer the fictional example person's details as defaults
        keep_example = key in ("country", "nationality", "phone_country_code", "cgpa_scale", "years_experience",
                               "current_title", "current_ctc", "notice_period_days", "degree", "grad_month")
        v = cur.get(key)
        return fallback if (example and not keep_example) or v in (None, "") else v

    a = {}
    note("\n-- Identity --")
    a["first_name"] = ask("First name", d("first_name"), required=True)
    a["last_name"] = ask("Last name", d("last_name"), required=True)
    a["email"] = ask("E-mail (used on applications)", d("email"), required=True, check=v_email)
    a["phone_country_code"] = ask("Phone country code", d("phone_country_code", "+91"),
                                  check=lambda x: None if re.fullmatch(r"\+\d{1,4}", x) else "like +91")
    a["linkedin"] = ask("LinkedIn URL", d("linkedin"), check=v_url, hint="optional")
    a["github"] = ask("GitHub URL", d("github"), check=v_url, hint="optional")
    a["website"] = ask("Portfolio / website URL", d("website"), check=v_url, hint="optional")

    note("\n-- Location --")
    a["city"] = ask("City", d("city"), required=True)
    a["state"] = ask("State / province", d("state"))
    a["country"] = ask("Country", d("country", "India"), required=True)
    a["nationality"] = ask("Nationality", d("nationality", "Indian"))
    a["address_line1"] = ask("Address line (street / hostel / building)", d("address_line1"))
    a["postal_code"] = ask("PIN / ZIP code", d("postal_code"))
    auth = ask("Countries where you can work WITHOUT visa sponsorship (comma-separated)",
               ", ".join(cur.get("authorized_countries") or []) if not example else a["country"].lower())
    a["authorized_countries"] = [c.strip().lower() for c in auth.split(",") if c.strip()]
    a["willing_to_relocate"] = yes("Willing to relocate?", bool(cur.get("willing_to_relocate", True)))

    note("\n-- Education --")
    a["college"] = ask("College / university (full name)", d("college"), required=True)
    a["college_short"] = ask("Short name (e.g. IIT Bombay, BITS Pilani)", d("college_short"))
    a["degree"] = ask("Degree (e.g. B.Tech, B.E., M.Tech, B.Sc)", d("degree", "B.Tech"), required=True)
    a["major"] = ask("Major / branch", d("major"), required=True)
    a["grad_year"] = int(ask("Graduation year", d("grad_year"), required=True, check=v_year))
    a["grad_month"] = ask("Graduation month", d("grad_month", "May"))
    a["cgpa"] = ask("CGPA / percentage", d("cgpa"), check=v_num)
    a["cgpa_scale"] = ask("Out of (10 / 4 / 100)", d("cgpa_scale", "10"), check=v_num)

    note("\n-- Work status --")
    a["years_experience"] = ask("Years of full-time work experience", d("years_experience", "0"), check=v_num)
    a["current_title"] = ask("Current title", d("current_title", "Student"))
    a["current_company"] = ask("Current company / college", d("current_company", f"{a['college']} (Student)"))
    a["last_internship_company"] = ask("Most recent internship company", d("last_internship_company"), hint="optional")
    a["last_internship_title"] = ask("Most recent internship title", d("last_internship_title"), hint="optional")
    a["current_ctc"] = ask("Current CTC (0 if student)", d("current_ctc", "0"))
    a["notice_period_days"] = ask("Notice period in days", d("notice_period_days", "0"), check=v_num)
    a["notice_period"] = ask("Notice period (as a sentence)",
                             d("notice_period", f"Available to join after graduation ({a['grad_year']}); "
                                                f"{a['notice_period_days']} days notice"))
    a["gender"] = ask("Gender (only used when a form requires it)", d("gender"), hint="optional, Enter to skip")

    note("\n-- Salary & preferences (annual CTC in INR lakhs) --")
    p = {}
    p["salary_min_lpa"] = float(ask("Minimum acceptable CTC (LPA)", pref.get("salary_min_lpa", 10), check=v_num))
    p["salary_target_lpa"] = float(ask("Target CTC (LPA)", pref.get("salary_target_lpa", 30), check=v_num))
    p["expected_ctc_min_lpa"] = int(float(ask("'Expected CTC' answers from (LPA)", pref.get("expected_ctc_min_lpa", 12),
                                              check=v_num)))
    p["expected_ctc_max_lpa"] = int(float(ask("... up to (LPA)", pref.get("expected_ctc_max_lpa", 18), check=v_num)))
    p["stipend_min_k"] = int(float(ask("Internships: minimum monthly stipend (INR thousands)",
                                       pref.get("stipend_min_k", 30), check=v_num)))
    p["resume_template"] = choose("Resume template:", [
        ("classic", "single column, serif headings"), ("modern", "single column, sans-serif"),
        ("compact", "dense, fits more on one page"), ("table", "table style (education table, label column)")],
        pref.get("resume_template", "classic"))
    p["tailor_top_n"] = int(float(ask("Jobs to tailor + autofill per run", pref.get("tailor_top_n", 8), check=v_num)))

    note("\n-- Cover note (used only for generic 'cover letter' boxes, never for essays) --")
    if example or not cur.get("cover_note") or yes("Rewrite the cover note?", False):
        intern = (f" I interned as a {a['last_internship_title']} at {a['last_internship_company']}."
                  if a["last_internship_company"] else "")
        draft = (f"Hello,\n\nI am a final-year {a['degree']} student in {a['major']} at {a['college']}, graduating in "
                 f"{a['grad_year']}.{intern} I would be glad to bring my skills to your team. My resume is attached."
                 f"\n\nThank you for your consideration,\n{a['first_name']} {a['last_name']}")
        note("Draft:\n" + "\n".join("    " + ln for ln in draft.split("\n")))
        if yes("Use this draft? (edit profile.yaml later to change it)", True):
            a["cover_note"] = draft

    text = open(PROFILE, encoding="utf-8").read()
    for k, v in a.items():
        if k in ("grad_year",):
            text = set_yaml_key(text, k, v)
        elif k == "cgpa_scale" or k == "cgpa":
            text = set_yaml_key(text, k, str(v))
        else:
            text = set_yaml_key(text, k, v)
    for k, v in p.items():
        text = set_yaml_key(text, f"preferences.{k}", v)
    import yaml
    check = yaml.safe_load(text)                       # never write a file that doesn't parse
    assert check["first_name"] == a["first_name"] and check["preferences"]["resume_template"] == p["resume_template"]
    with open(PROFILE, "w", encoding="utf-8") as f:
        f.write(text)
    note(f"\nSaved {_rel(PROFILE)}")
    return a


# ---------------------------------------------------------------------------- step 3: .env
def read_env():
    out = {}
    if os.path.exists(ENV_FILE):
        for line in open(ENV_FILE, encoding="utf-8"):
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def write_env(env):
    lines = ["# Local secrets for Job Agent (git-ignored). The same values go into GitHub repository secrets."]
    lines += [f"{k}={v}" for k, v in env.items() if v not in (None, "")]
    with open(ENV_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    if not WIN:
        os.chmod(ENV_FILE, 0o600)


def step_env():
    head("3/6  Private values  ->  .env (never committed)")
    note("Typed values are hidden. Enter keeps what is already set.")
    env = read_env()
    ph = ask_secret("Phone number (digits only, without country code)", env.get("CANDIDATE_PHONE", ""))
    if ph and v_phone(ph):
        note("  -> doesn't look like a phone number; not saved")
        ph = env.get("CANDIDATE_PHONE", "")
    env["CANDIDATE_PHONE"] = re.sub(r"[^\d+]", "", ph) if ph else ""

    note("\nE-mail report (Gmail + App Password: Google Account > Security > 2-Step Verification > App passwords)")
    env["SMTP_USER"] = ask("Gmail address that sends the report", env.get("SMTP_USER", ""), check=v_email,
                           hint="Enter to skip")
    if env["SMTP_USER"]:
        env["SMTP_PASSWORD"] = ask_secret("Gmail App Password (16 letters)", env.get("SMTP_PASSWORD", "")).replace(" ", "")
        env["RECIPIENT_EMAIL"] = ask("Send the report to", env.get("RECIPIENT_EMAIL", "") or env["SMTP_USER"],
                                     check=v_email)

    note("\nOptional LLM for rephrasing resume bullets (any OpenAI-compatible API; see README > LLM integration)")
    if yes("Configure an LLM?", bool(env.get("LLM_BASE_URL"))):
        presets = {"openrouter": ("https://openrouter.ai/api/v1", ""), "openai": ("https://api.openai.com/v1", ""),
                   "deepseek": ("https://api.deepseek.com/v1", "deepseek-chat"),
                   "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", ""),
                   "groq": ("https://api.groq.com/openai/v1", ""), "other": ("", "")}
        prov = choose("Provider:", [(k, v[0] or "enter the base URL yourself") for k, v in presets.items()],
                      "openrouter")
        url, model = presets[prov]
        env["LLM_BASE_URL"] = ask("API base URL", env.get("LLM_BASE_URL") or url, required=True, check=v_url)
        env["LLM_MODEL"] = ask("Model name", env.get("LLM_MODEL") or model, required=True)
        env["LLM_API_KEY"] = ask_secret("API key", env.get("LLM_API_KEY", ""))
        if yes("Add a second key for the same endpoint (round-robin)?", bool(env.get("LLM_API_KEY2"))):
            env["LLM_API_KEY2"] = ask_secret("Second API key", env.get("LLM_API_KEY2", ""))
        env["LLM_WIRE_API"] = ask("API style: chat or responses", env.get("LLM_WIRE_API", "chat"),
                                  check=lambda x: None if x in ("chat", "responses") else "chat or responses")
    if yes("Add a Firecrawl key (extra Naukri / Instahyre discovery)?", bool(env.get("FIRECRAWL_API_KEY"))):
        env["FIRECRAWL_API_KEY"] = ask_secret("Firecrawl API key", env.get("FIRECRAWL_API_KEY", ""))
    write_env(env)
    note(f"Saved {_rel(ENV_FILE)}" + ("" if WIN else " (readable only by you)"))
    return env


# ---------------------------------------------------------------------------- step 4: master resume
def _bullets(prompt):
    note(prompt + " (one per line; empty line to finish). Keep every number exactly true.")
    out = []
    while True:
        try:
            b = input("    - ").strip()
        except EOFError:
            b = ""
        if not b:
            return out
        out.append(b.rstrip("."))


def _tags(text, extra=()):
    sys.path.insert(0, BASE)
    from resume.model import find_skills
    return sorted(set(find_skills(text)) | {e.lower() for e in extra})


def step_resume(prof=None):
    head("4/6  Master resume  ->  resume/master.yaml")
    note("This file is the ONLY source of facts for tailored resumes. Put everything in it; the agent picks")
    note("what fits each job. You can always edit it by hand (see README > Write your master resume).")
    cur = load_yaml(MASTER)
    is_example = (cur.get("contact") or {}).get("name") == " ".join(EXAMPLE_NAME)
    if not is_example and not yes("You already have a master resume. Replace it with a new one built here?", False):
        if prof and yes("Update its contact block from your profile?", True):
            text = open(MASTER, encoding="utf-8").read()
            for k, v in (("name", f"{prof['first_name']} {prof['last_name']}"), ("email", prof["email"]),
                         ("github", prof["github"]), ("linkedin", prof["linkedin"]), ("portfolio", prof["website"])):
                text = set_yaml_key(text, f"contact.{k}", v)
            load_yaml_text(text)
            open(MASTER, "w", encoding="utf-8").write(text)
            note("Contact block updated.")
        return
    prof = prof or load_yaml(PROFILE)
    name = f"{prof['first_name']} {prof['last_name']}"
    import yaml
    doc = {
        "contact": {"name": name, "roll": "", "email": prof["email"], "alt_email": "", "phone": "",
                    "location": ", ".join(x for x in (prof.get("city"), prof.get("country")) if x),
                    "github": prof.get("github", ""), "linkedin": prof.get("linkedin", ""),
                    "portfolio": prof.get("website", "")},
        "education_fixed": {"header": f"{name} | {prof['college'].upper()}", "rows": [
            {"program": f"{prof['degree']} ({prof['major']})", "institute": prof["college"],
             "score": str(prof.get("cgpa", "")), "year": str(prof["grad_year"])}], "notes": []},
        "education": [{"id": "edu_ug", "degree": f"{prof['degree']} in {prof['major']}", "short": prof["degree"],
                       "school": prof["college"],
                       "score": f"CGPA {prof.get('cgpa')}/{prof.get('cgpa_scale', 10)}" if prof.get("cgpa") else "",
                       "year": str(prof["grad_year"])}],
        "achievements": [], "research": [], "experience": [], "projects": [], "leadership": [], "coursework": [],
        "skills": {},
    }
    note("\n-- School rows (shown by the table template; Enter to skip) --")
    for lvl in ("STD XII", "STD X"):
        board = ask(f"{lvl} board", "")
        if board:
            doc["education_fixed"]["rows"].append({"program": lvl, "institute": board,
                                                   "score": ask(f"{lvl} score (e.g. 92%)", ""),
                                                   "year": ask(f"{lvl} year", "", check=v_year)})

    note("\n-- Skills (comma-separated; only what you can defend in an interview) --")
    for group, hint in (("Programming Languages", "Python, C++, SQL"),
                        ("AI & Machine Learning", "PyTorch, Scikit-learn, LLMs"),
                        ("Tools & DevOps", "Docker, Git, GitHub Actions, Linux"),
                        ("Frameworks & Libraries", "Flask, React, NumPy, Pandas")):
        items = [s.strip() for s in ask(group, "", hint=f"e.g. {hint}").split(",") if s.strip()]
        if items:
            doc["skills"][group] = items

    def entries(kind, section, fields):
        n = 0
        while yes(f"Add {'another' if n else 'a'} {kind}?", n == 0):
            n += 1
            e = {"id": f"{section[:3]}{n}"}
            for f, label, req in fields:
                e[f] = ask(label, "", required=req)
            bl = _bullets("  What did you do / achieve?")
            e["bullets"] = [{"id": f"{e['id']}_{i + 1}", "text": b + ".", "skills": _tags(b)} for i, b in enumerate(bl)]
            for b in e["bullets"]:
                note(f"    skills found in '{b['text'][:50]}...': {', '.join(b['skills']) or '(none, add tags later)'}")
            doc[section].append({k: v for k, v in e.items() if v not in ("", None)})

    note("\n-- Experience (internships / jobs) --")
    entries("internship or job", "experience", [("title", "Title", True), ("org", "Company", True),
                                                 ("dates", "Dates (e.g. May 2026 – Jul 2026)", True)])
    note("\n-- Projects --")
    entries("project", "projects", [("name", "Project name", True), ("link", "Link (GitHub/demo)", False)])
    note("\n-- Positions of responsibility / leadership --")
    entries("position", "leadership", [("title", "Role", True), ("org", "Organisation", True),
                                       ("dates", "Dates", False)])
    cw = ask("Relevant courses (comma-separated)", "", hint="optional")
    doc["coursework"] = [c.strip() for c in cw.split(",") if c.strip()]
    ach = _bullets("Achievements (ranks, awards, competitions)")
    doc["achievements"] = [{"id": f"ach{i + 1}", "text": a + ".", "skills": _tags(a)} for i, a in enumerate(ach)]

    if os.path.exists(MASTER):
        shutil.copy(MASTER, MASTER + ".bak")
    header = ("# MASTER RESUME: the ONLY source of facts for tailored resumes (generated by setup_wizard.py).\n"
              "# Edit freely. Each bullet's `skills:` list is what that bullet may claim; numbers must stay true.\n"
              "# Bullets with the same `group:` are alternative wordings (see README).\n\n")
    with open(MASTER, "w", encoding="utf-8") as f:
        f.write(header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120))
    note(f"\nSaved {_rel(MASTER)}" + (" (previous version: master.yaml.bak)"
                                                         if os.path.exists(MASTER + ".bak") else ""))
    note("Review it once: add any skills a bullet uses that weren't detected to its `skills:` list.")


def load_yaml_text(text):
    import yaml
    return yaml.safe_load(text)


# ---------------------------------------------------------------------------- step 5: GitHub secrets
def _gh_repo():
    if not shutil.which("gh"):
        return None, "GitHub CLI (gh) not installed: https://cli.github.com"
    if subprocess.run(["gh", "auth", "status"], capture_output=True).returncode != 0:
        return None, "GitHub CLI not logged in: run `gh auth login`"
    r = subprocess.run(["gh", "repo", "view", "--json", "nameWithOwner,visibility"], cwd=BASE,
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None, "this folder isn't linked to a GitHub repo (git remote add origin <url> && git push)"
    info = json.loads(r.stdout)
    return info, None


def step_secrets(env=None):
    head("5/6  GitHub repository secrets")
    env = env or read_env()
    info, err = _gh_repo()
    names = ["CANDIDATE_PHONE", "SMTP_USER", "SMTP_PASSWORD", "RECIPIENT_EMAIL", "LLM_BASE_URL", "LLM_API_KEY",
             "LLM_API_KEY2", "LLM_MODEL", "LLM_WIRE_API", "FIRECRAWL_API_KEY"]
    have = [n for n in names if env.get(n)]
    if err:
        note(f"Skipped: {err}.")
        note("Add these in GitHub > your repo > Settings > Secrets and variables > Actions:")
        for n in have:
            note(f"  {n}")
        return
    repo = info["nameWithOwner"]
    if info.get("visibility", "").upper() == "PUBLIC":
        note(f"WARNING: {repo} is PUBLIC. Your resume, answers and application history will be committed there.")
        note("Make it private first (Settings > General > Danger zone > Change visibility).")
        if not yes("Continue anyway?", False):
            return
    if not have:
        note("No values in .env to upload (run the .env step first).")
        return
    note(f"Will set {len(have)} secret(s) on {repo}: {', '.join(have)}")
    if not yes("Upload them now?", True):
        return
    for n in have:
        r = subprocess.run(["gh", "secret", "set", n, "-R", repo], input=env[n], text=True, capture_output=True)
        note(f"  {n}: {'ok' if r.returncode == 0 else 'FAILED ' + r.stderr.strip()[:100]}")
    note("Also commit and push profile.yaml and resume/master.yaml so GitHub Actions can use them:")
    note("  git add profile.yaml resume/master.yaml && git commit -m 'My profile' && git push")


# ---------------------------------------------------------------------------- step 6: laptop helper
def step_helper():
    head("6/6  Laptop helper (http://localhost:8765, behind the e-mail buttons)")
    if not yes("Start the helper automatically when you log in?", True):
        note(f"Start it yourself when needed:  {VPY} review_server.py")
        return
    server = os.path.join(BASE, "review_server.py")
    if sys.platform.startswith("linux") and shutil.which("systemctl"):
        run(["bash", os.path.join(BASE, "install_local.sh")])
    elif MAC:
        plist = os.path.expanduser("~/Library/LaunchAgents/com.jobagent.review.plist")
        os.makedirs(os.path.dirname(plist), exist_ok=True)
        with open(plist, "w", encoding="utf-8") as f:
            f.write(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.jobagent.review</string>
  <key>ProgramArguments</key><array><string>{VPY}</string><string>{server}</string></array>
  <key>WorkingDirectory</key><string>{BASE}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>StandardOutPath</key><string>{os.path.join(BASE, 'logs', 'review_server.log')}</string>
  <key>StandardErrorPath</key><string>{os.path.join(BASE, 'logs', 'review_server.log')}</string>
</dict></plist>
""")
        os.makedirs(os.path.join(BASE, "logs"), exist_ok=True)
        subprocess.run(["launchctl", "unload", plist], capture_output=True)
        run(["launchctl", "load", plist])
    elif WIN:
        startup = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup")
        os.makedirs(startup, exist_ok=True)
        vbs = os.path.join(startup, "job-agent-review.vbs")
        with open(vbs, "w") as f:   # starts the server hidden at login
            f.write(f'CreateObject("WScript.Shell").Run """{VPYW}"" ""{server}""", 0, False\n')
        subprocess.Popen([VPYW, server], cwd=BASE, creationflags=0x00000008 | 0x00000200)  # detached
        note(f"Added to Startup: {vbs}")
    else:
        note(f"Unknown system: start it yourself with  {VPY} review_server.py")
        return
    note("Helper running: open http://localhost:8765")


# ---------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Job Agent setup wizard")
    ap.add_argument("--skip-install", action="store_true")
    ap.add_argument("--only", choices=STEPS)
    ap.add_argument("--in-venv", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if sys.version_info < MIN_PY:
        sys.exit(f"Python {MIN_PY[0]}.{MIN_PY[1]}+ is required (this is {platform.python_version()}). "
                 "Install it from https://www.python.org/downloads/")

    if not a.in_venv:
        print(f"Job Agent setup  |  {platform.system()} {platform.release()}  |  Python {platform.python_version()}")
        if a.only in (None, "install") and not a.skip_install:
            step_install()
        if a.only == "install":
            return 0
        if not os.path.exists(VPY):
            sys.exit("No virtual environment yet: run without --skip-install first.")
        # continue inside the venv (PyYAML etc. are installed there)
        args = [VPY, os.path.abspath(__file__), "--in-venv"] + (["--only", a.only] if a.only else [])
        return subprocess.call(args, cwd=BASE)

    try:
        prof = env = None
        if a.only in (None, "profile"):
            prof = step_profile()
        if a.only in (None, "env"):
            env = step_env()
        if a.only in (None, "resume"):
            step_resume(prof)
        if a.only in (None, "secrets"):
            step_secrets(env)
        if a.only in (None, "helper"):
            step_helper()
    except KeyboardInterrupt:
        print("\nStopped. Files from completed steps were saved; re-run to continue (--only STEP).")
        return 1
    head("Done")
    note("Next:")
    note("  1. Review profile.yaml and resume/master.yaml.")
    note("  2. git add profile.yaml resume/master.yaml && git commit -m 'My profile' && git push")
    note("  3. GitHub > Actions > Job Agent > Run workflow (tick 'Dry run' the first time).")
    note("  Try a local dry run:  " + (r"venv\Scripts\python" if WIN else "venv/bin/python")
         + " main.py --dry-run --no-email --top 2")
    return 0


if __name__ == "__main__":
    sys.exit(main())
