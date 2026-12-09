"""
Auto-apply engine for public, login-free ATS forms: Greenhouse, Lever and Ashby.

Principles
  * Never guess: every required question must have a truthful answer from answers.py,
    otherwise the job is returned as "manual" (listed in the e-mail for you to finish).
  * Never solve CAPTCHAs: if a visible challenge appears, the job becomes "manual_captcha".
  * Only report "applied" after the ATS shows its confirmation page/message.

apply(job, resume_path) -> (status, detail)
  status in: applied | dry_run_ok | manual_questions | manual_captcha | manual_verification |
             manual_phone | failed | closed | unsupported
"""
import os
import re
import time

import requests
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

from answers import answer, pick
from config import CANDIDATE_PROFILE as P, COVER_NOTE, DRY_RUN, HEADLESS, LOG_DIR

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
SCREEN_DIR = os.path.join(LOG_DIR, "screens")
SUPPORTED_ATS = ("greenhouse", "lever", "ashby")

SUCCESS_RE = re.compile(
    r"thank you for (applying|your application|submitting)|application (has been |was )?(successfully )?"
    r"(submitted|received)|we('ve| have) received your application|successfully submitted|"
    r"thanks for applying|your application is in", re.I)
SPAM_RE = re.compile(r"flagged as (possible )?spam|suspicious activity|unable to submit|try again later", re.I)
VERIFY_RE = re.compile(r"security code|verification code|verify (your|that you)|confirm you.?re (a )?human", re.I)


def log(msg):
    print(f"[Applier] {msg}", flush=True)


def _slug(text):
    return re.sub(r"[^a-zA-Z0-9]+", "_", text)[:80]


class Result(Exception):
    def __init__(self, status, detail=""):
        super().__init__(detail)
        self.status, self.detail = status, detail


_MONTHS = {m[:3].lower(): m for m in ("January", "February", "March", "April", "May", "June", "July", "August",
                                       "September", "October", "November", "December")}


def _internship_dates():
    """(start month, start year, end month, end year) of the first experience entry in the master resume, or None."""
    try:
        from resume.model import load_master
        dates = ((load_master().get("experience") or [{}])[0].get("dates") or "")
    except Exception:
        return None
    m = re.findall(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{4})", dates)
    if len(m) < 2 or m[0][0][:3].lower() not in _MONTHS or m[1][0][:3].lower() not in _MONTHS:
        return None
    return _MONTHS[m[0][0][:3].lower()], m[0][1], _MONTHS[m[1][0][:3].lower()], m[1][1]


class AutoApplier:
    def __init__(self, headless=HEADLESS, dry_run=DRY_RUN):
        self.headless = headless
        self.dry_run = dry_run
        self.lenient = False          # review mode: record unanswerable questions instead of aborting
        self.last = {}
        self._pw = None
        self._browser = None

    # ------------------------------------------------------------------ lifecycle
    def __enter__(self):
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless)
        os.makedirs(SCREEN_DIR, exist_ok=True)
        return self

    def __exit__(self, *exc):
        try:
            if self._browser:
                self._browser.close()
        finally:
            if self._pw:
                self._pw.stop()

    def _new_page(self):
        ctx = self._browser.new_context(locale="en-US", viewport={"width": 1366, "height": 900},
                                        timezone_id="Asia/Kolkata")
        page = ctx.new_page()
        page.set_default_timeout(15000)
        return ctx, page

    def _shot(self, page, job, tag):
        try:
            path = os.path.join(SCREEN_DIR, f"{_slug(job.get('company', ''))}_{_slug(job.get('title', ''))}_{tag}.png")
            page.screenshot(path=path, full_page=True)
            return path
        except Exception:
            return ""

    # ------------------------------------------------------------------ public
    def apply(self, job, resume_path, mode=None, answers_override=None):
        """mode: "review"      fill the form, screenshot it, NEVER submit -> ready_for_review / needs_input
                 "submit"      fill and submit (only after the candidate approved it)
                 "interactive" visible browser: fill, then the candidate checks and clicks Submit themselves
        Default: "review" when dry_run else "submit"."""
        mode = mode or ("review" if self.dry_run else "submit")
        self.lenient = mode != "submit"
        self.last = {"mode": mode, "fields": [], "unanswered": [], "screenshot": ""}
        self._override = answers_override or {}
        ats = job.get("ats")
        if ats not in SUPPORTED_ATS:
            return "unsupported", f"{ats} needs login or is list-only"
        if not resume_path or not os.path.exists(resume_path):
            return "failed", "resume file missing"
        log(f"→ {ats.upper()} | {job.get('company')} | {job.get('title')} | {job.get('apply_url')}")
        ctx = page = None
        try:
            if ats == "greenhouse":
                plan = self._greenhouse_plan(job, strict=not self.lenient)
            elif ats == "ashby":
                plan = self._ashby_plan(job, strict=not self.lenient)
            else:
                plan = None  # Lever: discovered from the DOM
            if plan and self._override:
                for f in plan:
                    if f["label"] in self._override and self._override[f["label"]] not in (None, ""):
                        f["value"] = self._override[f["label"]]
            if plan:
                self.last["unanswered"] += [f["label"] for f in plan if f["required"] and f["value"] in (None, "", [])]
            ctx, page = self._new_page()
            if ats == "greenhouse":
                self._greenhouse_fill(page, job, plan, resume_path)
            elif ats == "ashby":
                self._ashby_fill(page, job, plan, resume_path)
            else:
                self._lever_fill(page, job, resume_path)
            if mode == "submit":
                return self._submit_and_verify(page, job)
            self._capture(page, job)
            if mode == "interactive":
                return self._await_user_submit(page, job)
            un = list(dict.fromkeys(self.last["unanswered"]))
            self.last["unanswered"] = un
            if un:
                return "needs_input", "Filled; needs your answer: " + " | ".join(u[:80] for u in un[:6])
            return "ready_for_review", "Form filled and checked — not submitted"
        except Result as r:
            if page is not None and r.status not in ("applied", "dry_run_ok"):
                self._shot(page, job, r.status)
            return r.status, r.detail
        except PWTimeout as e:
            if page is not None:
                self._shot(page, job, "timeout")
            return "failed", f"timeout: {str(e)[:200]}"
        except Exception as e:
            if page is not None:
                self._shot(page, job, "error")
            return "failed", f"{type(e).__name__}: {str(e)[:300]}"
        finally:
            if ctx is not None:
                try:
                    ctx.close()
                except Exception:
                    pass

    # ------------------------------------------------------------------ shared helpers
    @staticmethod
    def _require_answers(plan):
        missing = [f["label"] for f in plan if f["required"] and f["value"] in (None, "", [])]
        if missing:
            phone_only = all(re.search(r"phone|mobile", m, re.I) for m in missing)
            if phone_only:
                raise Result("manual_phone", "Phone number required — set CANDIDATE_PHONE secret")
            raise Result("manual_questions", "Needs your answer: " + " | ".join(m[:80] for m in missing[:6]))

    def _fill_text(self, loc, value):
        loc.scroll_into_view_if_needed()
        loc.fill(str(value))

    def _react_select(self, page, inp, value):
        """Choose `value` in a react-select style combobox (Greenhouse new boards / Ashby).
        Only *visible* options are considered (pages also carry hidden phone-country lists)."""
        value = str(value)
        inp.scroll_into_view_if_needed()
        inp.click()
        page.wait_for_timeout(400)
        opts = page.locator("[role='option']:visible")

        def choose(patterns):
            try:
                opts.first.wait_for(timeout=3000)
            except PWTimeout:
                return False
            labels = [t.strip() for t in opts.all_inner_texts()]
            target = pick(labels, *patterns)
            if target is None:
                return False
            opts.nth(labels.index(target)).click()
            page.wait_for_timeout(300)
            return True

        exact = [rf"^{re.escape(value)}$"]
        if choose(exact):
            return True
        # type to filter (long lists / async search such as school or location)
        try:
            inp.fill(value[:40])
        except Exception:
            page.keyboard.type(value[:40], delay=25)
        page.wait_for_timeout(1500)
        if choose(exact + [rf"^{re.escape(value)}", re.escape(value)]):
            return True
        page.keyboard.press("Escape")
        return False

    @staticmethod
    def _dismiss_overlays(page):
        """Close cookie / consent banners that can cover the submit button."""
        for pat in (r"^(necessary|essential) (cookies )?only$", r"^only (necessary|essential)", r"^reject( all)?$",
                    r"^decline( all)?$", r"^accept( all)?( cookies)?$", r"^got it$", r"^i agree$", r"^ok$"):
            btn = page.get_by_role("button", name=re.compile(pat, re.I))
            try:
                if btn.count() and btn.first.is_visible():
                    btn.first.click(timeout=2000)
                    page.wait_for_timeout(400)
                    return
            except Exception:
                pass

    def _ensure_resume(self, page, resume_path, selector):
        """Make sure the resume file name is visible on the form; re-upload once if not."""
        fname = os.path.basename(resume_path)
        for attempt in range(2):
            if page.get_by_text(fname, exact=False).count():
                return
            loc = page.locator(selector)
            if not loc.count():
                loc = page.locator("input[type=file]")
            log(f"   resume not shown on form — uploading (attempt {attempt + 1})")
            loc.first.set_input_files([])          # same file twice fires no change event
            page.wait_for_timeout(500)
            loc.first.set_input_files(resume_path)
            page.wait_for_timeout(2500)
        if not page.get_by_text(fname, exact=False).count():
            raise Result("failed", "Resume upload could not be confirmed")

    def _submit_and_verify(self, page, job):
        if self.dry_run:
            self._shot(page, job, "dryrun")
            try:
                vals = page.evaluate("""() => [...document.querySelectorAll('input,textarea,select')]
                  .filter(e => !['hidden','file','submit','search'].includes(e.type) && e.offsetParent !== null)
                  .map(e => [(e.id||e.name||'').slice(0,40), e.type, (e.type==='checkbox'||e.type==='radio') ? (e.checked?'[x]':'[ ]') : (e.value||'').slice(0,50)])""")
                for v in vals:
                    shown = v[2]
                    if v[1] == "tel" or re.search(r"phone|mobile", v[0], re.I) or \
                            len(re.sub(r"\D", "", str(shown))) >= 8:
                        shown = "<redacted>" if shown else ""
                    log(f"   field {v[0]:<40} {v[1]:<10} {shown}")
            except Exception:
                pass
            raise Result("dry_run_ok", "Form filled (dry run — not submitted)")

        self._dismiss_overlays(page)
        btn = None
        for cand in (page.get_by_role("button", name=re.compile(r"^\s*submit( your| my)? application", re.I)),
                     page.locator("#btn-submit:visible"),
                     page.get_by_role("button", name=re.compile(r"^\s*(submit|apply)\s*$", re.I)),
                     page.locator("button[type=submit]:visible, input[type=submit]:visible")):
            vis = cand.filter(visible=True) if hasattr(cand, "filter") else cand
            if vis.count():
                btn = vis.last
                break
        if btn is None:
            raise Result("failed", "Submit button not found")
        net = []

        def on_response(resp):
            try:
                if resp.request.method == "POST" and not re.search(r"google|recaptcha|hcaptcha|analytics|sentry|"
                                                                   r"segment|datadog|cookie", resp.url, re.I):
                    body = ""
                    try:
                        body = resp.text()[:600]
                    except Exception:
                        pass
                    net.append(f"{resp.status} {resp.url[:110]} {body}")
            except Exception:
                pass
        page.on("response", on_response)
        challenged = []
        page.on("request", lambda r: challenged.append(r.url) if re.search(
            r"recaptcha/(api2|enterprise)/payload|hcaptcha\.com/getcaptcha|/getcaptcha|"
            r"challenges\.cloudflare\.com/cdn-cgi/challenge", r.url) else None)
        btn.scroll_into_view_if_needed()
        start_url = page.url
        try:
            before = page.inner_text("body")[:50000]
        except Exception:
            before = ""
        before_hits = len(SUCCESS_RE.findall(before))
        before_verify = len(VERIFY_RE.findall(before))
        before_spam = len(SPAM_RE.findall(before))
        btn.click()

        deadline = time.time() + 40
        while time.time() < deadline:
            page.wait_for_timeout(1500)
            body = ""
            try:
                body = page.inner_text("body")[:50000]
            except Exception:
                pass
            url = page.url
            try:
                submit_gone = not btn.is_visible(timeout=500)
            except Exception:
                submit_gone = True
            # Success needs NEW confirmation text (JDs often contain "thank you…") or a confirmation URL.
            new_success = len(SUCCESS_RE.findall(body)) > before_hits
            has_success = bool(SUCCESS_RE.search(body))
            if re.search(r"/(thanks|confirmation|submitted|application_confirmation)\b", url) or \
                    (has_success and submit_gone) or (new_success and url != start_url):
                self._shot(page, job, "confirmed")
                raise Result("applied", f"Confirmed by ATS ({url})")
            if len(VERIFY_RE.findall(body)) > before_verify:
                raise Result("manual_verification", "ATS asked for an e-mailed security code / human check")
            if len(SPAM_RE.findall(body)) > before_spam:
                raise Result("manual_captcha", "ATS bot-protection rejected the automated submission")
            if challenged and not has_success:
                page.wait_for_timeout(1500)
                self._shot(page, job, "captcha")
                raise Result("manual_captcha", "ATS served a CAPTCHA challenge to the automated browser")
            if self._visible_captcha_challenge(page):
                raise Result("manual_captcha", "Visible CAPTCHA challenge appeared")
            errs = self._visible_errors(page)
            if errs and url == start_url and time.time() > deadline - 25:
                raise Result("failed", "Form validation errors: " + " | ".join(errs[:5]))
        for line in net[-6:]:
            log(f"   POST after submit: {line}")
        joined = " ".join(net)
        if re.search(r"spam|captcha|recaptcha|bot", joined, re.I):
            raise Result("manual_captcha", "ATS bot-protection rejected the automated submission")
        self._shot(page, job, "after_submit")
        raise Result("failed", "No confirmation seen after submit" + (f" | {net[-1][:200]}" if net else ""))

    @staticmethod
    def _visible_captcha_challenge(page):
        for sel in ("iframe[src*='hcaptcha'][src*='challenge']", "iframe[title*='challenge' i]",
                    "iframe[src*='recaptcha'][src*='bframe']"):
            loc = page.locator(sel)
            for i in range(min(loc.count(), 3)):
                try:
                    box = loc.nth(i).bounding_box()
                    if box and box["width"] > 100 and box["height"] > 100 and loc.nth(i).is_visible():
                        return True
                except Exception:
                    pass
        return False

    @staticmethod
    def _visible_errors(page):
        out = []
        loc = page.locator("[class*='error' i]:visible, [role='alert']:visible, [aria-invalid='true']")
        for i in range(min(loc.count(), 10)):
            try:
                t = loc.nth(i).inner_text().strip()
                if t and len(t) < 200:
                    out.append(t)
            except Exception:
                pass
        return out

    # ================================================================== GREENHOUSE
    def _greenhouse_plan(self, job, strict=True):
        url = (f"https://boards-api.greenhouse.io/v1/boards/{job['ats_board']}/jobs/{job['ats_job_id']}"
               f"?questions=true")
        r = requests.get(url, timeout=25)
        if r.status_code == 404:
            raise Result("closed", "Posting no longer exists")
        r.raise_for_status()
        data = r.json()
        plan = []

        def add(label, required, ftype, name, values, group="questions"):
            options = [v.get("label", "") for v in (values or [])]
            kind = {"input_text": "text", "textarea": "textarea", "input_file": "file", "input_hidden": "hidden",
                    "multi_value_single_select": "select", "multi_value_multi_select": "multiselect"}.get(ftype, ftype)
            value = None
            if name in ("first_name", "last_name", "email", "phone", "preferred_name"):
                value = {"first_name": P["first_name"], "last_name": P["last_name"], "email": P["email"],
                         "phone": P["phone"] or None, "preferred_name": P["first_name"]}[name]
            elif name == "resume":
                value = "__RESUME__"
            elif name == "resume_text":
                return
            elif name == "cover_letter":
                value = "__COVER_TEXT__" if required else None
            elif name == "cover_letter_text":
                return
            elif kind == "hidden":
                return
            elif name == "location":
                value = P["city"]
            elif kind == "file":
                value = None
            else:
                value = answer(label, kind, options, job, required)
            # map chosen option labels -> option values (for checkbox ids)
            opt_values = {}
            for v in values or []:
                opt_values[v.get("label", "")] = str(v.get("value", ""))
            plan.append({"label": label, "required": bool(required), "kind": kind, "name": name,
                         "options": options, "opt_values": opt_values, "value": value, "group": group})

        for q in data.get("questions", []):
            fields = q.get("fields", [])
            if not fields:
                continue
            f = fields[0]
            add(q.get("label", ""), q.get("required"), f.get("type"), f.get("name"), f.get("values"))
        for q in data.get("location_questions", []) or []:
            for f in q.get("fields", []):
                if f.get("type") != "input_hidden":
                    add(q.get("label", "Location"), q.get("required"), f.get("type"), f.get("name"), f.get("values"),
                        group="location")
        for block in data.get("demographic_questions", []) or [] if isinstance(
                data.get("demographic_questions"), list) else [data.get("demographic_questions") or {}]:
            for q in (block or {}).get("questions", []) or []:
                opts = [{"label": a.get("label"), "value": a.get("id")} for a in q.get("answer_options", [])]
                t = "multi_value_multi_select" if q.get("type") == "multi_value_multi_select" else "multi_value_single_select"
                add(q.get("label", ""), q.get("required"), t, f"demographic_{q.get('id')}", opts, group="demographic")
        for block in data.get("compliance", []) or []:
            for q in block.get("questions", []):
                if q.get("required"):
                    f = q["fields"][0]
                    add(q.get("label", ""), True, f.get("type"), f.get("name"), f.get("values"), group="compliance")

        if strict:
            self._require_answers(plan)
        return plan

    def _greenhouse_fill(self, page, job, plan, resume_path):
        page.goto(job["apply_url"], wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector("#first_name, input[name='job_application[first_name]']", timeout=20000)
        except PWTimeout:
            body = page.inner_text("body")[:2000]
            if re.search(r"no longer|not found|closed|isn.t accepting", body, re.I):
                raise Result("closed", "Posting closed")
            raise Result("failed", "Application form did not load")
        # The React form ignores file uploads made before it has finished initialising.
        try:
            page.wait_for_load_state("networkidle", timeout=12000)
        except PWTimeout:
            pass
        page.wait_for_timeout(1500)

        for f in plan:
            v, name, kind = f["value"], f["name"], f["kind"]
            if v in (None, "", []):
                continue
            try:
                if name == "phone" and page.locator("input#country").count() and P.get("phone_national"):
                    # New boards have a separate phone-country picker (set to India below): national digits only.
                    self._fill_text(page.locator("[id='phone']").first, P["phone_national"])
                elif name == "resume":
                    page.locator("input#resume[type=file], input[type=file]").first.set_input_files(resume_path)
                    page.wait_for_timeout(1500)
                elif name == "cover_letter" and v == "__COVER_TEXT__":
                    grp = page.locator("#cover_letter").locator("xpath=ancestor::div[contains(@class,'file-upload')][1]")
                    btn = grp.locator("button:has-text('Enter manually')")
                    if btn.count():
                        btn.first.click()
                        page.locator("textarea#cover_letter_text").fill(COVER_NOTE)
                elif name == "location":
                    loc = page.locator("#candidate-location")
                    if loc.count():
                        self._react_select(page, loc.first, P["city"])
                elif f["group"] == "demographic":
                    self._gh_choice(page, name.replace("demographic_", ""), f)
                elif kind in ("text", "textarea"):
                    loc = page.locator(f"[id='{name}']")
                    if loc.count():
                        self._fill_text(loc.first, v)
                elif kind in ("select", "multiselect"):
                    self._gh_choice(page, name, f)
            except PWTimeout:
                if f["required"]:
                    raise Result("failed", f"Could not fill required field: {f['label'][:80]}")

        # Country + phone country on new boards
        country = page.locator("input#country")
        if country.count() and not self._react_value(page, "country"):
            self._react_select(page, country.first, "India")

        self._greenhouse_sections(page)
        self._ensure_resume(page, resume_path, "input#resume[type=file]")
        self._dom_required_pass(page, job)

    def _react_value(self, page, input_id):
        """Text shown in a react-select container (empty if nothing selected)."""
        try:
            return page.locator(f"[id='{input_id}']").locator(
                "xpath=ancestor::div[contains(@class,'select__control')][1]").locator(
                "[class*='single-value'], [class*='multi-value__label']").first.inner_text(timeout=800)
        except Exception:
            return ""

    def _gh_choice(self, page, name, f):
        v = f["value"]
        values = v if isinstance(v, list) else [v]
        # Checkbox style multi-select: ids like question_123[]_456
        boxes = page.locator(f"input[type=checkbox][name='{name}[]']")
        if boxes.count():
            for val in values:
                oid = f["opt_values"].get(val)
                cb = page.locator(f"input[type=checkbox][id='{name}[]_{oid}']") if oid else None
                if cb is not None and cb.count():
                    cb.first.check()
                else:
                    page.get_by_label(val, exact=True).first.check()
            return
        inp = page.locator(f"[id='{name}']")
        if not inp.count():
            # Legacy <select>
            sel = page.locator(f"select[name*='{name}']")
            if sel.count():
                sel.first.select_option(label=values[0])
            return
        for val in values:
            self._react_select(page, inp.first, val)

    def _greenhouse_sections(self, page):
        """Education / employment blocks some boards require (not exposed by the questions API).
        Only facts from profile.yaml and the master resume are used; anything unknown is left for you."""
        exp = _internship_dates()
        if page.locator("[id='company-name-0']").count():
            entries = [("company-name-0", P["last_internship_company"]), ("title-0", P["last_internship_title"])]
            if exp:
                entries += [("start-date-year-0", exp[1]), ("end-date-year-0", exp[3])]
            for fid, val in entries:
                loc = page.locator(f"[id='{fid}']")
                if val and loc.count() and not loc.first.input_value():
                    loc.first.fill(val)
            if exp:
                for fid, val in (("start-date-month-0", exp[0]), ("end-date-month-0", exp[2])):
                    loc = page.locator(f"[id='{fid}']")
                    if loc.count() and not self._react_value(page, fid):
                        self._react_select(page, loc.first, val)
        deg = (P.get("degree") or "").strip().upper()
        degree = ("Bachelor's Degree" if deg.startswith("B") else "Master's Degree" if deg.startswith("M")
                  else "Doctorate" if deg.startswith("PH") else "")
        for fid, val in (("school--0", P.get("college")), ("degree--0", degree), ("discipline--0", P.get("major"))):
            loc = page.locator(f"[id='{fid}']")
            if not val or not loc.count() or self._react_value(page, fid):
                continue
            ok = self._react_select(page, loc.first, val)
            if not ok and fid == "school--0":
                self._react_select(page, loc.first, "Other")
            if not ok and fid == "degree--0" and degree.startswith("Bachelor"):
                self._react_select(page, loc.first, "Bachelor")
        years = [("end-year--0", str(P.get("grad_year") or ""))]
        if P.get("start_year"):
            years.append(("start-year--0", str(P["start_year"])))
        for fid, val in years:
            loc = page.locator(f"[id='{fid}']")
            if val and loc.count() and not loc.first.input_value():
                loc.first.fill(val)
        months = [("end-month--0", _MONTHS.get((P.get("grad_month") or "")[:3].lower(), ""))]
        if P.get("start_month"):
            months.append(("start-month--0", _MONTHS.get(str(P["start_month"])[:3].lower(), "")))
        for fid, val in months:
            loc = page.locator(f"[id='{fid}']")
            if val and loc.count() and not self._react_value(page, fid):
                self._react_select(page, loc.first, val)

    # ------------------------------------------------------------------ DOM fallback
    _LABEL_JS = """(el) => {
        let t = '';
        if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t = l.innerText; }
        if (!t && el.getAttribute('aria-labelledby')) {
            t = el.getAttribute('aria-labelledby').split(' ').map(i => (document.getElementById(i)||{}).innerText||'').join(' ');
        }
        if (!t && el.getAttribute('aria-label')) t = el.getAttribute('aria-label');
        if (!t) { const c = el.closest('fieldset, .field, [class*=field], .application-question, label'); if (c) t = c.innerText; }
        return (t || '').replace(/\\s+/g, ' ').trim().slice(0, 300);
    }"""

    def _dom_required_pass(self, page, job):
        """Find required inputs still empty; answer them by label or give up as manual."""
        missing = []
        loc = page.locator("input[aria-required='true'], input[required], textarea[required], "
                           "textarea[aria-required='true'], select[required]")
        n = loc.count()
        for i in range(n):
            el = loc.nth(i)
            try:
                if not el.is_visible():
                    continue
                typ = (el.get_attribute("type") or "text").lower()
                if typ in ("hidden", "file", "submit", "search"):
                    continue
                role = el.get_attribute("role") or ""
                label = el.evaluate(self._LABEL_JS)
                if typ in ("checkbox", "radio"):
                    name = el.get_attribute("name") or ""
                    if name and page.locator(f"input[name='{name}']:checked").count():
                        continue
                    group = page.locator(f"input[name='{name}']") if name else el
                    opts = [g.evaluate(self._LABEL_JS) for g in group.all()[:20]]
                    val = answer(label if len(opts) < 2 else self._group_label(el), "select" if typ == "radio" else "multiselect", opts, job, True)
                    if isinstance(val, list):
                        val = val[0] if val else None
                    if typ == "checkbox" and val in (None,) and len(opts) == 1:
                        val = answer(label, "checkbox", [], job, True) and opts[0]
                    if not val:
                        missing.append(label)
                        continue
                    idx = opts.index(val) if val in opts else 0
                    group.nth(idx).check(force=True)
                    continue
                if role == "combobox":
                    if self._react_value(page, el.get_attribute("id") or "__"):
                        continue
                    if el.input_value():
                        continue
                    val = answer(label, "select", [], job, True)
                    if not val or not self._react_select(page, el, str(val)):
                        missing.append(label)
                    continue
                if el.evaluate("e => e.tagName") == "SELECT":
                    if el.input_value():
                        continue
                    opts = el.locator("option").all_inner_texts()
                    val = answer(label, "select", opts, job, True)
                    if not val:
                        missing.append(label)
                        continue
                    el.select_option(label=val)
                    continue
                if el.input_value().strip():
                    continue
                val = answer(label, "textarea" if typ == "textarea" else ("number" if typ == "number" else "text"),
                             [], job, True)
                if typ == "number" and val not in (None, ""):
                    num = re.search(r"-?\d+(\.\d+)?", str(val))
                    val = num.group(0) if num else None
                if val in (None, ""):
                    missing.append(label)
                    continue
                el.fill(str(val))
            except PWTimeout:
                continue
            except Exception:                 # one odd field must not stop the rest of the form
                missing.append(label if "label" in locals() else "")
                continue
        missing = [m for m in missing if m]
        if missing:
            self._missing(missing)

    def _missing(self, labels):
        if self.lenient:
            self.last["unanswered"] += labels
            return
        if all(re.search(r"phone|mobile", m, re.I) for m in labels):
            raise Result("manual_phone", "Phone number required — set CANDIDATE_PHONE secret")
        raise Result("manual_questions", "Needs your answer: " + " | ".join(m[:80] for m in labels[:6]))

    # ------------------------------------------------------------------ review capture
    _FIELDS_JS = """() => {
        const lab = %s;
        const out = []; const seen = new Set();
        for (const e of document.querySelectorAll('input,textarea,select')) {
            if (['hidden','submit','search','button'].includes(e.type) || e.offsetParent === null) continue;
            if ((e.type === 'radio' || e.type === 'checkbox')) {
                if (!e.checked) continue;
            }
            let v = e.type === 'file' ? (e.files && e.files.length ? e.files[0].name : '') :
                    (e.tagName === 'SELECT' ? (e.selectedOptions[0] || {}).text || '' : e.value);
            if (e.type === 'radio' || e.type === 'checkbox') v = lab(e) || 'checked';
            let l = e.type === 'radio' || e.type === 'checkbox'
                ? ((e.closest('fieldset, [role=group], [role=radiogroup], .application-question, [class*=field]') || {}).innerText || '').split('\\n')[0]
                : lab(e);
            if (e.getAttribute('role') === 'combobox') {
                const c = e.closest('[class*=select__control], [class*=control]');
                const sv = c && c.querySelector('[class*=single-value], [class*=multi-value__label]');
                if (sv) v = sv.innerText;
            }
            const key = l + '|' + v;
            if (seen.has(key)) continue; seen.add(key);
            out.push({label: (l || e.name || e.id || '').slice(0, 200), value: String(v || '').slice(0, 1500),
                      required: e.required || e.getAttribute('aria-required') === 'true', type: e.type || e.tagName});
        }
        return out;
    }"""

    def _capture(self, page, job):
        """Record every visible field + value and a full-page screenshot for the review packet."""
        try:
            self.last["fields"] = page.evaluate(self._FIELDS_JS % self._LABEL_JS)
        except Exception as e:
            log(f"   field capture failed: {e}")
        self.last["fields"] = [f for f in self.last["fields"] if f.get("label") or f.get("value")]
        try:
            os.makedirs(SCREEN_DIR, exist_ok=True)
            path = os.path.join(SCREEN_DIR, f"{_slug(job.get('company', ''))}_{_slug(job.get('title', ''))}_review.jpg")
            page.screenshot(path=path, full_page=True, type="jpeg", quality=55)
            self.last["screenshot"] = path
        except Exception:
            pass
        empty_req = [f["label"] for f in self.last["fields"] if f.get("required") and not f.get("value")]
        self.last["unanswered"] += [l for l in empty_req if l]

    def _await_user_submit(self, page, job, minutes=20):
        """Visible browser: the candidate reviews, solves any CAPTCHA and clicks Submit. We only watch."""
        log("   Form is filled. Review it in the browser window, solve any CAPTCHA, and click Submit yourself.")
        start_url = page.url
        try:
            before_hits = len(SUCCESS_RE.findall(page.inner_text("body")[:50000]))
        except Exception:
            before_hits = 0
        deadline = time.time() + minutes * 60
        while time.time() < deadline:
            try:
                page.wait_for_timeout(2000)
                body = page.inner_text("body")[:50000]
                url = page.url
            except Exception:
                return "unknown", "Browser closed before a confirmation was seen"
            if re.search(r"/(thanks|confirmation|submitted|application_confirmation)\b", url) or \
                    (len(SUCCESS_RE.findall(body)) > before_hits and (url != start_url or SUCCESS_RE.search(body))):
                self._shot(page, job, "confirmed")
                return "applied", f"Submitted by you; confirmed by ATS ({url})"
        return "unknown", "No confirmation seen within the time limit"

    @staticmethod
    def _group_label(el):
        try:
            return el.evaluate("""(e) => { const c = e.closest('fieldset, .application-question, [class*=field], [role=group], [role=radiogroup]');
                const l = c && (c.querySelector('legend, label, .application-label, [class*=label]'));
                return ((l && l.innerText) || (c && c.innerText) || '').replace(/\\s+/g,' ').trim().slice(0,300); }""")
        except Exception:
            return ""

    # ================================================================== LEVER
    def _lever_fill(self, page, job, resume_path):
        url = job["apply_url"] if job["apply_url"].rstrip("/").endswith("/apply") else job["url"].rstrip("/") + "/apply"
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector("input[name='email']", timeout=20000)
        except PWTimeout:
            raise Result("closed", "Lever form not available (posting closed?)")

        page.locator("#resume-upload-input, input[type=file][name='resume']").first.set_input_files(resume_path)
        try:
            page.wait_for_selector(".resume-upload-success, .resume-upload-label:has-text('.pdf')", timeout=15000)
        except PWTimeout:
            pass
        page.wait_for_timeout(1500)  # Lever parses the resume and may pre-fill fields

        basics = [("name", P["name"]), ("email", P["email"]), ("phone", P["phone"]),
                  ("org", P["current_company"]), ("urls[LinkedIn]", P["linkedin"]),
                  ("urls[GitHub]", P["github"]), ("urls[Github]", P["github"]),
                  ("urls[Portfolio]", P["website"] or P["github"])]
        for name, val in basics:
            loc = page.locator(f"input[name='{name}']")
            if loc.count() and val:
                loc.first.fill(val)
        loc = page.locator("input[name='location']")
        if loc.count():
            loc.first.fill(P["location"])
            page.wait_for_timeout(1200)
            opt = page.locator(".dropdown-location .dropdown-results div, .location-dropdown li").first
            if opt.count():
                try:
                    opt.click(timeout=2000)
                except PWTimeout:
                    pass

        # Custom question cards
        missing = []
        for q in page.locator(".application-question.custom-question, li.application-question").all():
            label_el = q.locator(".application-label, .text")
            label = label_el.first.inner_text().strip() if label_el.count() else q.inner_text()[:200]
            required = bool(q.locator(".required, [required]").count()) or "✱" in label
            label = label.replace("✱", "").strip()
            radios = q.locator("input[type=radio]")
            checks = q.locator("input[type=checkbox]")
            sel = q.locator("select")
            text = q.locator("input[type=text], input:not([type]), textarea")
            if radios.count():
                opts = [r.evaluate("e => (e.closest('label')||e.parentElement).innerText.trim()") for r in radios.all()]
                val = answer(label, "select", opts, job, required)
                if val in opts:
                    radios.nth(opts.index(val)).check(force=True)
                elif required:
                    missing.append(label)
            elif checks.count():
                opts = [c.evaluate("e => (e.closest('label')||e.parentElement).innerText.trim()") for c in checks.all()]
                val = answer(label, "multiselect" if len(opts) > 1 else "checkbox", opts, job, required)
                if val is True and len(opts) == 1:
                    checks.first.check(force=True)
                elif isinstance(val, list) and val:
                    for v in val:
                        checks.nth(opts.index(v)).check(force=True)
                elif isinstance(val, str) and val in opts:
                    checks.nth(opts.index(val)).check(force=True)
                elif required:
                    missing.append(label)
            elif sel.count():
                opts = [o for o in sel.first.locator("option").all_inner_texts()]
                val = answer(label, "select", opts, job, required)
                if val:
                    sel.first.select_option(label=val)
                elif required:
                    missing.append(label)
            elif text.count():
                kind = "textarea" if text.first.evaluate("e => e.tagName") == "TEXTAREA" else "text"
                if text.first.input_value().strip():
                    continue
                val = answer(label, kind, [], job, required)
                if val:
                    text.first.fill(str(val))
                elif required:
                    missing.append(label)

        # EEO selects (optional) -> decline where offered
        for s in page.locator("select[name^='eeo']").all():
            opts = s.locator("option").all_inner_texts()
            val = pick(opts, r"decline|prefer not|don.t wish")
            if val:
                s.select_option(label=val)

        if not P["phone"] and page.locator("input[name='phone'][required]").count():
            raise Result("manual_phone", "Phone number required — set CANDIDATE_PHONE secret")
        if missing:
            self._missing(missing)
        self._dom_required_pass(page, job)

    # ================================================================== ASHBY
    _ASHBY_Q = """query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) {
      jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) {
        id title isListed
        applicationForm { id sections { title fieldEntries { ... on FormFieldEntry { id field isRequired } } } }
      } }"""

    def _ashby_plan(self, job, strict=True):
        r = requests.post("https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting", timeout=25,
                          headers={"User-Agent": UA},
                          json={"operationName": "ApiJobPosting", "query": self._ASHBY_Q,
                                "variables": {"organizationHostedJobsPageName": job["ats_board"],
                                              "jobPostingId": job["ats_job_id"]}})
        r.raise_for_status()
        jp = (r.json().get("data") or {}).get("jobPosting")
        if not jp:
            raise Result("closed", "Posting no longer exists")
        plan = []
        for sec in jp["applicationForm"]["sections"]:
            for fe in sec.get("fieldEntries") or []:
                f = fe.get("field") or {}
                ftype, path, label = f.get("type"), f.get("path"), f.get("title", "")
                options = [v.get("label", "") for v in f.get("selectableValues") or []]
                req = bool(fe.get("isRequired"))
                kind = {"String": "text", "Email": "text", "Phone": "text", "LongText": "textarea", "File": "file",
                        "Boolean": "yesno", "ValueSelect": "select", "MultiValueSelect": "multiselect",
                        "Location": "text", "Number": "number", "Date": "date", "Score": "select"}.get(ftype, "text")
                if path == "_systemfield_name":
                    value = P["name"]
                elif path == "_systemfield_email":
                    value = P["email"]
                elif ftype == "Phone":
                    value = P["phone"] or None
                elif path == "_systemfield_resume":
                    value = "__RESUME__"
                elif ftype == "File":
                    value = None
                elif ftype == "Location":
                    value = P["city"]
                elif ftype == "Boolean":
                    value = answer(label, "yesno", ["Yes", "No"], job, req)
                else:
                    value = answer(label, kind, options, job, req)
                plan.append({"label": label, "required": req, "kind": kind, "name": path, "type": ftype,
                             "options": options, "value": value})
        if strict:
            self._require_answers(plan)
        return plan

    def _ashby_fill(self, page, job, plan, resume_path):
        page.goto(job["apply_url"], wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector("#_systemfield_email, input[name='_systemfield_email']", timeout=25000)
        except PWTimeout:
            raise Result("closed", "Ashby form did not load (posting closed?)")

        # Upload resume first: Ashby may auto-fill fields from it, we overwrite after.
        page.locator("input#_systemfield_resume[type=file], [id='_systemfield_resume'] input[type=file]").first \
            .set_input_files(resume_path)
        page.wait_for_timeout(3000)

        for f in plan:
            v, path, t = f["value"], f["name"], f["type"]
            if v in (None, "", []) or path == "_systemfield_resume":
                continue
            if t in ("String", "Email", "Phone", "LongText", "Number") or \
                    t not in ("Location", "Boolean", "ValueSelect", "Score", "MultiValueSelect", "Date", "File"):
                loc = page.locator(f"[id='{path}'], [name='{path}']")
                if loc.count():
                    self._fill_text(loc.first, v)
            elif t == "Location":
                entry = self._ashby_entry(page, f["label"], path)
                loc = entry.locator("input").first
                loc.fill(P["city"])
                page.wait_for_timeout(2000)
                opts = page.locator("[role='option']:visible")
                if opts.count():
                    labels = opts.all_inner_texts()
                    target = pick(labels, rf"{P['city']}.*{P['state']}", rf"{P['city']}.*india", P["city"])
                    opts.nth(labels.index(target) if target else 0).click()
                elif f["required"]:
                    raise Result("failed", "Location autocomplete gave no suggestions")
            elif t == "Boolean":
                entry = self._ashby_entry(page, f["label"], path)
                entry.get_by_role("button", name=re.compile(rf"^{v}$", re.I)).first.click()
            elif t in ("ValueSelect", "Score"):
                entry = self._ashby_entry(page, f["label"], path)
                radio = entry.get_by_label(v, exact=True)
                if radio.count():
                    radio.first.check(force=True)
                else:
                    combo = entry.locator("input[role=combobox], input").first
                    self._react_select(page, combo, v)
            elif t == "MultiValueSelect":
                entry = self._ashby_entry(page, f["label"], path)
                for val in (v if isinstance(v, list) else [v]):
                    entry.get_by_label(val, exact=True).first.check(force=True)
            elif t == "Date":
                loc = page.locator(f"[id='{path}'], [name='{path}']")
                if loc.count():
                    loc.first.fill(v)
        self._ensure_resume(page, resume_path, "input#_systemfield_resume[type=file]")

    @staticmethod
    def _ashby_entry(page, label, path):
        entry = page.locator(f"[data-field-path='{path}']")
        if entry.count():
            return entry.first
        lab = page.locator("label, [class*=question-title]", has_text=label[:60]).first
        return lab.locator("xpath=ancestor::div[contains(@class,'fieldEntry')][1]")


def apply_one(job, resume_path, dry_run=None):
    """Convenience wrapper for ad-hoc testing: python -c 'from applier import apply_one; ...'"""
    with AutoApplier(dry_run=DRY_RUN if dry_run is None else dry_run) as a:
        return a.apply(job, resume_path)
