# Job Agent

**Finds new jobs, ranks them by fit to your resume, tailors a one-page resume per job to an 85+ ATS score, and
fills in the application form. You review it and click Submit.**

Built for students and early-career engineers looking for jobs in India and remote roles. It runs free on
GitHub Actions three times a day and e-mails you a report. A small helper on your laptop opens each application
in a browser with everything already filled in.

> **Honesty rules (built in, not optional)**
> * It **never submits** an application on its own. You always click Submit.
> * It **never solves CAPTCHAs** and never logs in for you.
> * It **never invents** skills, numbers, employers or answers. Everything comes from your own `profile.yaml` and
>   `resume/master.yaml`, and a truth guard rejects anything else. Questions it can't answer truthfully are
>   left blank for you.

---

## Contents
1. [Features](#features)
2. [With an LLM vs. without](#with-an-llm-vs-without)
3. [Setup](#setup)
   * [Quick setup: the wizard](#quick-setup-the-wizard)
   * [1. Make your own private copy](#1-make-your-own-private-copy)
   * [2. Fill in your profile](#2-fill-in-your-profile-profileyaml)
   * [3. Write your master resume](#3-write-your-master-resume-resumemasteryaml)
   * [4. Add the secrets](#4-add-the-secrets)
   * [5. Turn on GitHub Actions](#5-turn-on-github-actions)
   * [6. Install the laptop helper](#6-install-the-laptop-helper)
4. [LLM integration](#llm-integration)
5. [Daily use](#daily-use)
6. [Customisation](#customisation)
7. [Running locally / commands](#running-locally--commands)
8. [How it works](#how-it-works)
   * [Tests & CI](#tests--ci)
9. [Troubleshooting](#troubleshooting)
10. [FAQ](#faq)

---

## Features

### 1. Job discovery
Scans these public sources on every run and keeps a database so you only hear about **new** openings:

| Source | How | Notes |
|---|---|---|
| Greenhouse company boards | public JSON API | ~85 companies preconfigured; form can be autofilled |
| Lever company boards | public JSON API | form can be autofilled |
| Ashby company boards | public JSON API / GraphQL | form can be autofilled (often shows a CAPTCHA; you solve it) |
| Workday career sites | public CXS API | applying needs a Workday login |
| LinkedIn | public guest job search | Easy Apply is filled in the assisted browser after you log in |
| RemoteOK, Remotive, Himalayas, Jobicy, WeWorkRemotely | public feeds | remote jobs |
| Naukri / Instahyre / Wellfound pages | Firecrawl (optional key) | |

Jobs are classified as **India**, **Remote (worldwide)** or **Remote (region not stated)**. Senior roles, other
countries' on-site roles, and stale postings (older than `MAX_JOB_AGE_DAYS`, default 14) are filtered out.

### 2. Full job details
For every relevant job it collects the **full job description** (including Workday and LinkedIn), the **salary**
(ATS pay fields, or text like "₹18–24 LPA", "$90k–110k", "₹40,000/month") converted to INR LPA using live exchange
rates, and the **application form's questions**.

### 3. Fit score (0–100) and ranking
Every job is scored against your master resume:

| Component | Points | What it measures |
|---|---|---|
| Hard skills | 35 | skills the JD asks for that you have (requirement sections ×2, nice-to-have ×½) |
| Domain / title | 15 | how close the role is to your domains (ML/CV, robotics, security, DevOps, SWE…) |
| Seniority | 15 | entry level / 0–1 years scores best |
| Salary | 12 | 0 below your floor, full marks at your target, neutral when not disclosed |
| Location | 10 | India > remote worldwide > remote (region unclear) |
| Text similarity | 7 | TF-IDF similarity between JD and your resume |
| Freshness + form | 3 + 3 | newer postings; forms the agent can fill |

### 4. Tailored resume per job (target ATS 85+)
For the best jobs (`tailor_top_n`, default 8 per run) it builds a **one-page PDF** from your master resume:

* picks the bullets and projects that cover the JD's skills, and orders bullets and skills JD-first;
* adds a "Core Skills for this Role" line using the **JD's own spelling** of skills you have (only exact
  synonyms, e.g. "K8s" for Kubernetes);
* adds a headline built from the job title, your degree and your matched skills;
* for bullets you wrote in several versions (`group:`), uses the best-matching one, and swaps in shorter ones when
  the page is full;
* fits everything on one page, never dropping a skill the JD wants if it appears nowhere else on the page;
* scores the PDF with an **ATS-style checker**, reading the PDF text the way an ATS parser would:

| ATS part | Points |
|---|---|
| Hard-skill keywords from the JD | 45 |
| Job title in headline | 10 |
| Other JD keywords | 10 |
| Education match | 10 |
| Experience level match | 5 |
| Format and parseability (1 page, headings, contact details, reading order) | 20 |

If 85 can't be reached truthfully, the report shows the best score and **which JD skills you don't have**, instead
of padding your resume. Four templates: `classic`, `modern`, `compact`, `table` (table style with a locked
education block).

### 5. Autofill without submitting
* **Greenhouse, Lever and Ashby:** the agent fills the whole form in CI (name, contact, links, education,
  work authorisation, salary expectations, notice period, EEO "prefer not to say", resume upload…), takes a
  screenshot and **stops before Submit**.
* **Everything else** (LinkedIn Easy Apply, Workday, Naukri, company sites) is filled in the assisted browser on
  your laptop (see below).
* Answers come from `profile.yaml` and your master resume. Examples:
  * "Do you have experience with X?" → Yes only if X is in your resume.
  * "Years of experience with X" → 1 if X appears in your internship bullets, otherwise 0.
  * "Expected CTC" → a number inside your band, higher for strong matches and well-paying companies.
* Essays ("Why do you want to work here?") are never generated. They're left for you.

### 6. Review e-mail and GitHub issues
One e-mail per run with:
* **Ready for your review:** fit, ATS score, an **Open autofilled form** button and the tailored PDF attached;
* all new **India** and **Remote** openings ranked by fit, with salary and matched/missing skills, plus a CSV.

Each prepared job also gets a GitHub issue in your repo with every filled answer, a screenshot and the resume.

### 7. Assisted browser and review page (on your laptop)
* `http://localhost:8765` lists every job waiting for you, with a **search bar**, **sort by Fit / sort by ATS**
  and **hide submitted**. Each job has these buttons:
  * **Open**: a browser window opens on the application with everything filled in and the tailored resume attached;
  * **View resume**: opens that job's tailored PDF in a new tab;
  * **Download**: saves it as `<Your_Name>_Resume_<Company>.pdf`.
* **⏻ Quit** (top right) stops the helper and closes any assisted browser windows it opened. It stays stopped
  until you log in again, or until you start it yourself: `systemctl --user start job-agent-review` (Linux),
  `launchctl kickstart gui/$(id -u)/com.jobagent.review` (macOS) or `venv/bin/python review_server.py`.
  On macOS, re-run the wizard's step 6 once, so that launchd stops restarting the helper after Quit.
* An agent box on every page in that browser has:
  * **⚡ Autofill this page** for any site; LinkedIn Easy Apply steps are also filled automatically as you click Next;
  * **📎 Attach tailored resume**;
  * **✅ I submitted it**, which closes the job's issue as applied.
* The browser keeps its own profile, so your LinkedIn, Naukri or Workday logins persist.

---

## With an LLM vs. without

An LLM is **optional**. Everything works without one; an LLM only improves the wording of the tailored resume.

| | Without an LLM (default) | With an LLM |
|---|---|---|
| Job discovery, details, salary | ✅ | ✅ (same) |
| Fit score and ranking | ✅ | ✅ (same; never uses the LLM) |
| Resume: choose and reorder bullets, projects and skills for the JD | ✅ | ✅ |
| Resume: JD spelling of skills, headline, alternative bullet versions | ✅ | ✅ |
| Resume: **rephrase bullets** to use the JD's wording for things you really did | ❌ | ✅ |
| Resume: **short tailored summary** (classic/modern/compact templates) | ❌ | ✅ |
| ATS score | strong matches typically reach 85–95; weaker ones 70–84 | can lift jobs that are below 85 by using the JD's wording (results depend on the model) |
| Truth guard | n/a (nothing is rewritten) | ✅ every rewrite is checked; rejected ones fall back to your original text |
| Form answers | ✅ rule-based, from your profile | ✅ same (the LLM never answers form questions) |
| Cost | free | your provider's per-token price (~3 calls per tailored job, only when below 85) |

**What the LLM is allowed to do:** rephrase the bullets that were already selected, and write a 1–2 sentence
summary, so they use the job description's vocabulary for skills you genuinely have.

**What the truth guard enforces** on every LLM response:
* each bullet keeps its id: no new bullets, employers, titles or dates;
* no **new numbers** (every %, count or metric must already be in that bullet);
* a bullet may only mention skills from its own `skills:` tags; the summary only skills from your resume;
* no new proper nouns (tools, companies, products);
* max +30% length (no keyword stuffing).

It runs at most 3 rounds per job, only while the score is below the target, and keeps the best-scoring version.

---

## Setup

### Quick setup: the wizard
After making your private copy (step 1 below) and cloning it, run the setup wizard. It works on **Linux, macOS and
Windows** with **Python 3.11 or newer**:

```bash
./setup.sh                    # Linux / macOS   (or: python3 setup_wizard.py)
                              # macOS Finder:   double-click setup-macos.command
setup.bat                     # Windows         (or: py -3 setup_wizard.py)
```

It walks you through everything and can be re-run any time (current values are offered as defaults):

| Step | What it does |
|---|---|
| 1. Install | creates `venv/`, installs the requirements and Chromium |
| 2. Profile | asks for your details (identity, location, education, work status, salary, template, cover note) and writes `profile.yaml`, keeping its comments |
| 3. Private values | phone, Gmail + App Password, optional LLM provider/keys, optional Firecrawl key → `.env` (hidden input, git-ignored, readable only by you) |
| 4. Master resume | builds a starter `resume/master.yaml` from your answers: school rows, skills, internships, projects, positions, coursework, achievements; detects the skills in each bullet automatically |
| 5. GitHub secrets | uploads the `.env` values as repository secrets with the GitHub CLI (`gh`), and warns if your repo is public |
| 6. Laptop helper | starts `http://localhost:8765` at login (systemd on Linux, launchd on macOS, Startup folder on Windows) |

Run one step only: `python3 setup_wizard.py --only profile` (`install`, `profile`, `env`, `resume`, `secrets`,
`helper`). Skip package installation: `--skip-install`.

The sections below explain each step in detail, in case you prefer to do it by hand.

### Requirements
You need a GitHub account, a Gmail account (for sending the report), and for the laptop helper a computer with
**Python 3.11+** (Linux, macOS or Windows) and git. On macOS the built-in `python3` is too old (3.9): install
Python from [python.org](https://www.python.org/downloads/macos/) or with `brew install python@3.13`.

### 1. Make your own private copy
Your copy will hold your resume, your application history and your answers, so **keep it private**.

* **Easiest:** click **Use this template → Create a new repository**, choose **Private**.
* Or download the package for your computer from the latest [release](../../releases), create a new **private**
  repository and push the files to it:

  | Your computer | Download | Then |
  |---|---|---|
  | macOS (Apple silicon or Intel) | `job-agent-vX.Y.Z-macos.zip` | unzip, double-click **`setup-macos.command`** |
  | Linux | `job-agent-vX.Y.Z-linux.tar.gz` | `tar xzf …` then `./setup.sh` |
  | Windows | `job-agent-vX.Y.Z-windows.zip` | unzip, double-click **`setup.bat`** |

  The first time on macOS, Finder may say it can't verify the developer (the script isn't signed). Right-click
  `setup-macos.command` → **Open** → **Open**, or allow it under System Settings → Privacy & Security.
  `SHA256SUMS.txt` in the release lists the checksums of every package.

Don't put your details in a regular *fork*: forks of public repos are always public.

### 2. Fill in your profile (`profile.yaml`)
This file answers application-form questions. Replace the example person (`Jordan Example`) with your details:

| Key | Example | Used for |
|---|---|---|
| `first_name`, `last_name`, `email` | | name/e-mail fields, report recipient |
| `phone_country_code` | `"+91"` | phone fields (the number itself is a secret, see step 4) |
| `linkedin`, `github`, `website` | URLs | profile-link fields |
| `city`, `state`, `country`, `nationality` | | location, citizenship questions |
| `address_line1`, `postal_code` | | address and PIN/ZIP fields |
| `authorized_countries` | `[india]` | "Are you authorised to work in…" / "Do you need sponsorship?" |
| `willing_to_relocate` | `true` | relocation questions |
| `college`, `college_short`, `degree`, `major`, `grad_year`, `grad_month`, `cgpa`, `cgpa_scale` | | education fields, resume headline |
| `years_experience`, `current_company`, `current_title`, `last_internship_*`, `current_ctc` | | employment questions |
| `notice_period`, `notice_period_days` | | notice-period questions |
| `gender` | `""` | only used if a form *requires* it with no "prefer not to say" |
| `cover_note` | | only for generic "cover letter" boxes, never for essays |
| `preferences.salary_min_lpa` / `salary_target_lpa` | `10` / `30` | salary part of the fit score |
| `preferences.expected_ctc_min_lpa` / `max_lpa` | `12` / `18` | the band for "Expected CTC" answers |
| `preferences.stipend_min_k` | `30` | internships: monthly stipend floor (₹ thousands) |
| `preferences.resume_template` | `classic` | `classic` \| `modern` \| `compact` \| `table` |
| `preferences.tailor_top_n` | `8` | jobs tailored + autofilled per run |

Any key can be overridden by an environment variable / secret named `CANDIDATE_<KEY>` (e.g. `CANDIDATE_EMAIL`).

### 3. Write your master resume (`resume/master.yaml`)
This is **the only source of facts** for tailored resumes. Put *everything* in it, even things that won't fit on
one page; the agent picks what fits each job.

```yaml
experience:
  - id: exp_intern
    title: Software Engineering Intern
    org: Example Corp
    dates: May 2026 – Jul 2026
    bullets:
      - id: ex1                      # unique id
        text: Built a REST API in Python and Flask serving 50,000 requests per day.
        skills: [python, flask, rest apis]   # what this bullet may claim
```

* **`skills:` tags** list what each bullet is allowed to mention (also after LLM rewriting).
* **Alternative wordings:** give several bullets the same `group:` (e.g. a long and a short version). At most one
  per group is used: the best match for the job, or a shorter one when space is tight. `overlaps: [other_group]`
  stops two points that say the same thing from appearing together.
* Sections: `contact`, `education`, `education_fixed` (locked block for the `table` template), `achievements`,
  `research` (+ `research_heading`, e.g. "Final-Year Project"), `experience`, `projects` (with `link`),
  `leadership`, `coursework`, `skills` (groups).
* Numbers are sacred: tailoring (and the LLM) can never change or add one.

Tip: paste your current resume into any chatbot and ask it to convert it into this format. Then **check every
line**, because the agent treats this file as true.

`resume/skills_taxonomy.yaml` lists how skills are recognised in job descriptions (with aliases). Add skills that
are missing; aliases must be **true synonyms** (e.g. `k8s` for kubernetes), never related-but-different skills.

### 4. Add the secrets
GitHub → your repo → **Settings → Secrets and variables → Actions → New repository secret**.

#### Required
| Secret | Value |
|---|---|
| `SMTP_USER` | the Gmail address that sends the report |
| `SMTP_PASSWORD` | a Gmail **App Password**, not your normal password. Google Account → Security → 2-Step Verification (turn on) → **App passwords** → create one → paste the 16 letters |

#### Recommended
| Secret | Value |
|---|---|
| `CANDIDATE_PHONE` | your phone number, digits only, e.g. `9876543210` (country code comes from `profile.yaml`). Most forms require a phone; without it those jobs are left for you. It is never written to logs or files in the repo. |
| `RECIPIENT_EMAIL` | where to send the report, if not the e-mail in `profile.yaml` |

#### Optional
| Secret | Value |
|---|---|
| `LLM_BASE_URL` | OpenAI-compatible API base URL, see [LLM integration](#llm-integration) |
| `LLM_API_KEY` | API key for that endpoint |
| `LLM_API_KEY2` … `LLM_API_KEY9` | extra keys for the **same** endpoint: requests rotate between keys and fail over when one is rate-limited or out of credit |
| `LLM_MODEL` | model name on that endpoint |
| `LLM_WIRE_API` | `chat` (default, `/chat/completions`) or `responses` (OpenAI Responses API) |
| `FIRECRAWL_API_KEY` | [firecrawl.dev](https://firecrawl.dev) key for extra Naukri / Instahyre / Wellfound discovery (free tier works) |
| `SMTP_SERVER`, `SMTP_PORT` | only for non-Gmail mail (defaults `smtp.gmail.com`, `587`) |
| `CANDIDATE_GENDER` | only used when a form requires it and offers no "prefer not to say" |

`GITHUB_TOKEN` is provided automatically; it lets the workflow commit the job database and open review issues.

### 5. Turn on GitHub Actions
1. Open the **Actions** tab and enable workflows if asked.
2. Select **Job Agent — discover, rank, tailor & prepare for review** → **Run workflow**. Tick **Dry run** the
   first time (no issues, no database writes) and check the e-mail.
3. Then run it once normally. After that it runs automatically at **09:00, 13:00 and 18:00 IST** (change the
   `cron` line in `.github/workflows/auto_apply.yml`; times are UTC).

Other workflow options: **Only list/rank jobs** (no tailoring/autofill) and **Only test the LLM keys**.

### 6. Install the laptop helper
The e-mail's **Open autofilled form** button and the review page run on your own computer.

```bash
git clone https://github.com/<you>/<your-private-repo>.git job-agent && cd job-agent
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/playwright install chromium
echo "CANDIDATE_PHONE=9876543210" > .env        # local secrets file (git-ignored)
gh auth login                                   # GitHub CLI: lets "I submitted it" close the issue
./install_local.sh                              # Linux: starts http://localhost:8765 as a user service
```

* **macOS / Windows:** run `venv/bin/python review_server.py` (Windows: `venv\Scripts\python review_server.py`)
  and keep it open, or run `python assist.py <packet-id>` for a single job.
* The e-mail links point to `http://localhost:8765`, so they only work on the computer running the helper.
* The page pulls new jobs from your repo automatically (`git pull`) when you open it.

---

## LLM integration

Any **OpenAI-compatible** API works. Set `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` as secrets (and in
`.env` for local runs):

| Provider | `LLM_BASE_URL` | Example `LLM_MODEL` | `LLM_WIRE_API` |
|---|---|---|---|
| OpenRouter | `https://openrouter.ai/api/v1` | any model on OpenRouter | `chat` |
| OpenAI | `https://api.openai.com/v1` | a current GPT model | `chat` or `responses` |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` | `chat` |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | a Gemini model | `chat` |
| Groq | `https://api.groq.com/openai/v1` | any hosted model | `chat` |
| Local (Ollama / LM Studio) | `http://localhost:11434/v1` | your local model | `chat` (local runs only) |

* **Several keys:** add `LLM_API_KEY2`, `LLM_API_KEY3`… for the same endpoint. Each request starts at the next key
  (spreading token usage). A rate-limited key cools down, and a key that's invalid or out of credit is skipped for
  the rest of the run.
* **Check your setup:** Actions → Run workflow → tick **Only test the LLM keys**, or locally
  `venv/bin/python -m tailor.rewrite`. It tests each key, then tailors 3 real jobs with and without the LLM and
  prints both ATS scores and anything the truth guard rejected.
* The LLM is only called for jobs whose rules-only score is below `ATS_TARGET` (85), up to 3 times per job.
* Some gateways only accept their own client apps and answer scripts with `401 unauthorized client`. Use a
  provider that allows API access from scripts.
* The prompt sends the job description, your selected bullets and your skill list. It never sends your phone,
  address or e-mail.

---

## Daily use
1. Open the e-mail. **Ready for your review** lists the prepared jobs, best fit first.
2. Click **Open autofilled form** (or open `http://localhost:8765`, which has search and sorting).
3. In the browser window: log in if the site asks, solve any CAPTCHA, check every answer, fill anything left
   empty (the agent box lists it), then click the **site's Submit button**.
4. Press **✅ I submitted it** in the agent box and close the window. The issue is closed as applied.
5. Not interested? Close the job's GitHub issue.

Updated your master resume? Re-tailor all pending jobs:
```bash
venv/bin/python retailor.py          # all open review issues
venv/bin/python retailor.py 12 15    # only these issue numbers
git add review && git commit -m "re-tailor" && git push
```

---

## Customisation
| What | Where |
|---|---|
| Companies to scan | `GREENHOUSE_BOARDS`, `LEVER_BOARDS`, `ASHBY_BOARDS`, `WORKDAY_SITES` in `config.py` |
| LinkedIn searches | `LINKEDIN_KEYWORDS`, `LINKEDIN_LOCATIONS`, `LINKEDIN_REMOTE_LOCATIONS` |
| Which titles count as relevant / excluded / senior | `ROLE_KEYWORDS`, `EXCLUDE_TITLE_KEYWORDS`, `SENIOR_KEYWORDS`, `ENTRY_KEYWORDS` |
| Companies treated as high-paying when salary is hidden | `HIGH_PAY_COMPANIES` |
| Fit-score weights | `W` in `scoring.py` |
| ATS target | `ATS_TARGET` env (default 85) |
| Internships | `AUTO_APPLY_INTERNSHIPS=true` env to also prepare internships |
| Max job age | `MAX_JOB_AGE_DAYS` env (default 14) |
| Answer rules | `answers.py` (unknown questions → left blank, never guessed) |
| Resume look | `tailor/templates/*.html` (Jinja2 + CSS, rendered to PDF with Chromium) |

Environment variables can be set as repository **variables/secrets** and added to the `env:` block of
`.github/workflows/auto_apply.yml`, or in `.env` locally.

---

## Running locally / commands
```bash
venv/bin/python main.py                         # one full cycle (what CI runs)
venv/bin/python main.py --dry-run --no-email    # no DB writes / issues; packets in logs/review_dryrun
venv/bin/python main.py --no-apply              # only discover + rank (+ e-mail)
venv/bin/python main.py --top 4                 # tailor + autofill only the 4 best jobs
venv/bin/python main.py --sources greenhouse lever
venv/bin/python main.py --tailor-only <job url> # tailor one job already in the DB, print the ATS report
venv/bin/python job_sources.py                  # print the ranked job list
venv/bin/python -m tailor.rewrite               # test the LLM endpoint/keys
venv/bin/python assist.py <packet-id|issue#>    # open one job in the assisted browser
venv/bin/python review.py --list                # list review packets
venv/bin/python retailor.py                     # re-tailor all pending jobs
```

---

## How it works
```
 sources ─► job_sources.py ─► job_filter.py (relevant? India/remote? senior?)
                │
                ▼
         job_details.py (full JD, salary, form questions) ─► salary.py
                │
                ▼
         scoring.py  fit score 0–100, ranking
                │  top N
                ▼
   tailor/pipeline.py ── rules pass ──► render (Chromium PDF) ─► tailor/ats.py score
          │                                   ▲
          └─(score < 85 and LLM set)─► tailor/rewrite.py ─► tailor/guard.py (truth guard)
                │
                ▼
   applier.py + answers.py  fill form, screenshot, NO submit
                │
                ▼
   review_flow.py  review/<job>/ (PDF, answers, screenshot) + GitHub issue
                │
                ▼
   email_notifier.py  report e-mail  ─►  you click "Open autofilled form"
                                          │
                       review_server.py (localhost:8765) ─► assist.py (browser, you submit)
```

| File | Purpose |
|---|---|
| `main.py` | pipeline driver / CLI |
| `config.py` | settings; loads `profile.yaml` |
| `job_sources.py`, `job_details.py` | discovery; full JDs, salary, forms |
| `job_filter.py`, `scoring.py`, `salary.py` | relevance, fit score, salary normalisation |
| `resume/` | master resume, skill taxonomy, loader |
| `tailor/` | templates, rules pass, ATS scorer, truth guard, LLM rewriter |
| `applier.py`, `answers.py` | form filling and truthful answers |
| `review_flow.py` | review packets + GitHub issues |
| `assist.py`, `review_server.py`, `install_local.sh` | assisted browser, localhost review page, service installer |
| `retailor.py`, `review.py` | re-tailor pending jobs; list/open packets |
| `setup_wizard.py`, `setup.sh`, `setup.bat`, `setup-macos.command` | interactive setup (Linux / macOS / Windows; the `.command` file opens it from Finder) |
| `tests/`, `.github/workflows/tests.yml` | test suite and the cross-platform CI matrix |
| `.github/workflows/release.yml` | on a `v*` tag: builds the macOS / Linux / Windows downloads, test-installs the macOS one on a Mac, attaches them to the release |
| `email_notifier.py` | HTML report + CSV + PDFs |
| `db.py` | SQLite: seen jobs, cached details, application states (`applications.db`, committed by CI) |

### Tests & CI
`.github/workflows/tests.yml` runs on every push and pull request across **Linux, macOS and Windows × Python 3.11,
3.12, 3.13 and 3.14** (12 combinations). Each one:
1. installs everything with the setup wizard (`setup_wizard.py --only install`), the same way you would;
2. compiles and imports every module;
3. runs the test suite (`tests/`) against fixed example data in `tests/fixtures/`, never your own files:

| Tests | What they check |
|---|---|
| `test_profile_and_answers.py` | profile loading, phone formats, env overrides, form answers, no fabricated answers, years-of-experience rule, expected-CTC band |
| `test_ranking.py` | salary parsing (LPA, monthly stipends, ignoring funding amounts), India/remote/senior classification, fit ranking |
| `test_tailoring.py` | truth guard (rejects new numbers/skills, accepts honest rephrasing), locked education block, one-page PDF + ATS score for all 4 templates |
| `test_wizard.py` | YAML editing keeps comments, profile / `.env` / master-resume steps with scripted answers, `.env` permissions |
| `test_review_server.py` | review page, resume view/download, rejects bad paths |
| `test_assist.py` | assisted-browser autofill on a sample form: hidden radios, country-code dropdown, resume upload, essays left blank |

Run them locally:
```bash
venv/bin/pip install -r requirements-dev.txt
venv/bin/python -m pytest -v
```
In a **private** copy the matrix only runs when you start it (Actions → Tests → Run workflow), because macOS minutes
count 10× against the free quota there.

The scheduled **Job Agent** workflow skips itself while `profile.yaml` still holds the example person, so a fresh
copy never runs half-configured.

---

## Troubleshooting
| Problem | Fix |
|---|---|
| No e-mail | Check the Actions run log. `SMTP_PASSWORD` must be an App Password (2-Step Verification on). |
| E-mail button shows "can't connect" | The helper isn't running on this computer: `./install_local.sh` or `python review_server.py`. |
| GitHub issue links show 404 | Your repo is private, so sign in to GitHub in that browser. |
| "Phone number required" / jobs need input | Add the `CANDIDATE_PHONE` secret (and `.env` locally). |
| ATS scores stuck below 85 | The report lists the JD skills you lack. Add real skills/bullets to `master.yaml` (with `skills:` tags), add missing skills to `skills_taxonomy.yaml`, or configure an LLM. |
| LLM check: `401 unauthorized client` / HTML response | The gateway doesn't allow script access, or `LLM_BASE_URL` isn't the API base (should usually end in `/v1`). |
| Resume is 2 pages | It trims automatically; if it can't, shorten bullets in `master.yaml` or use the `compact` template. |
| Agent box doesn't appear on a site | Reload the page; press ⚡ Autofill manually. Report the site in an issue. |
| Workflow fails to push | Settings → Actions → General → Workflow permissions → **Read and write**. |

---

## FAQ
**Will it apply to jobs without me?** No. It prepares applications; only you submit.

**Is my data shared anywhere?** Your profile and resume stay in your private repo. Job sites receive only what
you submit. If you configure an LLM, the JD, your selected bullets and your skill list are sent to that provider.

**Does it work outside India?** Discovery, classification and salary handling are tuned for India + remote roles
(INR, LPA, Indian cities). Other regions need edits to the location keywords in `config.py`.

**Can it log in to LinkedIn / Naukri for me?** No. You log in once in the assisted browser and it remembers the
session. Passwords are never stored.

## License
MIT. See [LICENSE](LICENSE).
