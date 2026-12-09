"""
Application assistant: opens the job in a visible browser with everything the agent knows filled in.
YOU do the rest — log in, solve CAPTCHAs, check the answers, click Submit. The agent never submits here.

    venv/bin/python assist.py <packet-id | issue-number>

* Greenhouse / Ashby / Lever forms are filled automatically on open (with the tailored resume attached).
* Every other site (LinkedIn, Workday, Naukri, WeWorkRemotely, company career pages…): log in / click "Apply"
  as usual, then press the floating "⚡ Autofill this page" button on each form page.
* When you've submitted, press "✅ I submitted it" — the GitHub issue is closed as applied.
* The browser keeps its own profile (~/.local/share/job-agent/browser), so you stay logged in to
  LinkedIn / Naukri / Workday between applications.

Usually started by clicking "Open autofilled form" in the e-mail (see review_server.py).
"""
import json
import os
import re
import subprocess
import sys
import time

if not (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")):
    try:
        os.environ["GITHUB_TOKEN"] = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True,
                                                    timeout=10).stdout.strip()
    except Exception:
        pass

from playwright.sync_api import sync_playwright, Error as PWError, TimeoutError as PWTimeout  # noqa: E402

import review_flow  # noqa: E402
from answers import answer  # noqa: E402
from config import CANDIDATE_PROFILE as P  # noqa: E402

PROFILE_DIR = os.path.expanduser("~/.local/share/job-agent/browser")
FORM_ATS = ("greenhouse", "ashby", "lever")


def log(msg):
    print(f"[Assist] {msg}", flush=True)


TOOLBAR_JS = r"""
(() => {
  if (window.top !== window || window.__jaToolbar) return;
  window.__jaToolbar = true;
  const mount = () => {
    if (!document.body || document.getElementById('__ja_host')) return;
    const host = document.createElement('div');
    host.id = '__ja_host';
    host.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:2147483647;';
    const root = host.attachShadow({mode: 'open'});
    // Built with DOM calls, not innerHTML: LinkedIn (Trusted Types) silently blocks innerHTML.
    const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls;
                                      if (text) e.textContent = text; return e; };
    const st = el('style');
    st.textContent = `.box{font:13px system-ui,sans-serif;background:#111;color:#fff;border-radius:10px;padding:10px;
         box-shadow:0 4px 18px rgba(0,0,0,.35);width:230px}
      .t{font-weight:600;margin-bottom:6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      button{display:block;width:100%;margin:4px 0;padding:7px;border:0;border-radius:6px;cursor:pointer;
             font:600 13px system-ui,sans-serif}
      .f{background:#1f6feb;color:#fff}.r{background:#444;color:#fff}.d{background:#2e7d32;color:#fff}
      .m{font-size:12px;color:#ccc;margin-top:4px;min-height:1em;max-height:140px;overflow:auto}
      .x{float:right;cursor:pointer;color:#aaa}`;
    const box = el('div', 'box');
    box.append(el('span', 'x', '✕'), el('div', 't', 'Job agent'), el('button', 'f', '⚡ Autofill this page'),
               el('button', 'r', '📎 Attach tailored resume'), el('button', 'd', '✅ I submitted it'), el('div', 'm'));
    root.append(st, box);
    const msg = root.querySelector('.m');
    const call = async (action) => {
      msg.textContent = 'working…';
      try { msg.textContent = await window.__jobAgent(action); } catch (e) { msg.textContent = 'error: ' + e; }
    };
    root.querySelector('.f').onclick = () => call('fill');
    root.querySelector('.r').onclick = () => call('resume');
    root.querySelector('.d').onclick = () => call('submitted');
    root.querySelector('.x').onclick = () => host.remove();
    // Auto-fill when a new form step appears (e.g. LinkedIn Easy Apply "Next"): only empty fields are touched.
    let sig = '', timer = null;
    const scan = () => {
      const scope = document.querySelector('[role=dialog] form, [role=dialog], .jobs-easy-apply-modal') || document;
      const ids = [...scope.querySelectorAll('input:not([type=hidden]):not([type=search]), select, textarea')]
        .filter(e => e.offsetParent !== null || e.type === 'radio' || e.type === 'file')
        .map(e => e.id || e.name).filter(Boolean);
      const s = ids.join('|');
      if (scope !== document && ids.length && s !== sig) { sig = s; call('auto'); }
    };
    if (!window.__jaObs) { window.__jaObs = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(scan, 900); });
      window.__jaObs.observe(document.documentElement, {childList: true, subtree: true}); }
    window.__jaInfo = (t) => { root.querySelector('.t').textContent = t; };
    window.__jaMsg = (t) => { msg.textContent = t; };
    document.documentElement.appendChild(host);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount); else mount();
  setInterval(mount, 1500);   // SPAs that replace <body>
})();
"""

# Collects the visible, empty form controls of one frame and tags them with data-ja-idx.
COLLECT_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const clean = t => (t || '').replace(/\s+/g, ' ').replace(/\*/g, '').trim().slice(0, 220);
  const textOf = n => { if (!n) return ''; const c = n.cloneNode(true);
    c.querySelectorAll('input,select,textarea,option,button,script,style').forEach(x => x.remove());
    return clean(c.textContent); };
  const labelOf = el => {
    let t = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t = textOf(l); }
    if (!t && el.closest('label')) t = textOf(el.closest('label'));
    if (!t && el.getAttribute('aria-labelledby'))
      t = clean(el.getAttribute('aria-labelledby').split(/\s+/).map(i => textOf(document.getElementById(i))).join(' '));
    if (!t) t = clean(el.getAttribute('aria-label'));
    if (!t) { let p = el.parentElement;
      for (let k = 0; k < 4 && p && !t; k++, p = p.parentElement) { const s = textOf(p); if (s && s.length < 220) t = s; } }
    if (!t) t = clean(el.placeholder || el.name || el.id);
    return t;
  };
  const out = []; let n = 0; const radios = {};
  for (const el of document.querySelectorAll('input, textarea, select')) {
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'password', 'search'].includes(type)) continue;
    if (el.disabled || el.readOnly) continue;
    if (type === 'file') { el.setAttribute('data-ja-idx', n);
      out.push({idx: n++, kind: 'file', label: labelOf(el), filled: el.files && el.files.length > 0}); continue; }
    const lab = el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : el.closest('label');
    if (!vis(el) && !((type === 'radio' || type === 'checkbox') && lab && vis(lab))) continue;
    if (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-autocomplete')) {
      // type-ahead: only location/city ones are handled (type, then pick the suggestion)
      const l = labelOf(el);
      if (/city|location/i.test(l) && el.tagName === 'INPUT') {
        el.setAttribute('data-ja-idx', n); out.push({idx: n++, kind: 'combo', label: l, filled: !!el.value});
      }
      continue;
    }
    if (type === 'radio' || type === 'checkbox') {
      const key = el.name || ('__' + n);
      const fs = el.closest('fieldset'); const lg = fs && fs.querySelector('legend');
      let q = lg ? textOf(lg) : '';
      if (!q) { let p = el.parentElement; for (let k = 0; k < 5 && p && !q; k++, p = p.parentElement) {
        const c = p.cloneNode(true); c.querySelectorAll('label,input').forEach(x => x.remove());
        const s = clean(c.textContent); if (s && s.length < 220) q = s; } }
      el.setAttribute('data-ja-idx', n);
      if (!radios[key]) { radios[key] = {idx: [], kind: type === 'radio' ? 'radio' : 'checkbox', label: q || labelOf(el),
                                         options: [], filled: false}; out.push(radios[key]); }
      radios[key].idx.push(n++); radios[key].options.push(labelOf(el));
      if (el.checked) radios[key].filled = true;
      continue;
    }
    el.setAttribute('data-ja-idx', n);
    if (el.tagName === 'SELECT') {
      out.push({idx: n++, kind: 'select', label: labelOf(el), filled: el.selectedIndex > 0 && !!el.value,
                options: [...el.options].map(o => clean(o.textContent))});
    } else {
      out.push({idx: n++, kind: el.tagName === 'TEXTAREA' ? 'textarea' : (type === 'number' ? 'number' : 'text'),
                label: labelOf(el), filled: !!el.value, itype: type});
    }
  }
  return out;
}
"""

RESUME_RE = re.compile(r"resume|\bcv\b|curriculum", re.I)
COVER_RE = re.compile(r"cover|transcript|portfolio|photo|picture|other|additional", re.I)


class Assistant:
    def __init__(self, pid):
        self.pid = pid
        self.job, self.answers, self.pdf = review_flow.load_packet(pid)
        self.overrides = {k: v for k, v in (self.answers.get("overrides") or {}).items() if v not in (None, "")}
        self.submitted = False
        self.queue = []

    # ---------------------------------------------------------------- values
    def value_for(self, label, kind, options):
        for k, v in self.overrides.items():
            if k.lower() in label.lower() or label.lower() in k.lower():
                return v
        try:
            return answer(label, kind=kind, options=options, job=self.job)
        except Exception:
            return None

    # ---------------------------------------------------------------- actions
    def fill_frame(self, frame):
        filled, skipped = 0, []
        try:
            fields = frame.evaluate(COLLECT_JS)
        except PWError:
            return 0, []
        files = [f for f in fields if f["kind"] == "file"]
        split_phone = any(re.search(r"country code|phone code|dial code", f["label"], re.I) for f in fields)
        for f in fields:
            if f.get("filled"):
                continue
            try:
                if f["kind"] == "file":
                    lab = f["label"]
                    if RESUME_RE.search(lab) or (len(files) == 1 and not COVER_RE.search(lab)):
                        frame.locator(f'[data-ja-idx="{f["idx"]}"]').set_input_files(self.pdf)
                        filled += 1
                    continue
                kind = {"radio": "radio", "checkbox": "multiselect"}.get(f["kind"], f["kind"])
                opts = [o for o in f.get("options") or [] if o and not re.match(r"^(select|choose)( an)? option", o, re.I)]
                if re.search(r"country code|phone code|dial code", f["label"], re.I):
                    val = next((o for o in opts if "+91" in o), None) or next((o for o in opts if re.search(
                        r"\bindia\b", o, re.I)), None)
                elif split_phone and f["kind"] == "text" and re.search(r"phone|mobile", f["label"], re.I):
                    val = P.get("phone_national")
                else:
                    val = self.value_for(f["label"], kind, opts)
                if val in (None, "", []):
                    if f["label"]:
                        skipped.append(f["label"][:60])
                    continue
                if f["kind"] == "combo":
                    filled += self._typeahead(frame, f["idx"], P["city"])
                    continue
                if f["kind"] in ("radio", "checkbox"):
                    vals = val if isinstance(val, list) else [val]
                    hit = False
                    for i, opt in zip(f["idx"], f["options"]):
                        if any(str(v).strip().lower() == opt.strip().lower() for v in vals):
                            self._check(frame, i)
                            hit = True
                    filled += hit
                    if not hit:
                        skipped.append(f["label"][:60])
                elif f["kind"] == "select":
                    v = str(val[0] if isinstance(val, list) else val).strip().lower()
                    idx = next((k for k, o in enumerate(f["options"]) if o.strip().lower() == v), None)
                    if idx is None:
                        idx = next((k for k, o in enumerate(f["options"]) if o and v in o.lower()), None)
                    if idx is None:
                        skipped.append(f["label"][:60])
                        continue
                    frame.locator(f'[data-ja-idx="{f["idx"]}"]').select_option(index=idx)
                    filled += 1
                else:
                    v = ", ".join(val) if isinstance(val, list) else str(val)
                    frame.locator(f'[data-ja-idx="{f["idx"]}"]').fill(v)
                    filled += 1
            except PWError:
                if f.get("label"):
                    skipped.append(f["label"][:60])
        return filled, skipped

    @staticmethod
    def _typeahead(frame, i, text):
        """Type into a suggestion box (LinkedIn "Location (city)") and pick the first suggestion containing text."""
        loc = frame.locator(f'[data-ja-idx="{i}"]')
        loc.click()
        loc.fill("")
        loc.press_sequentially(text, delay=80)
        opt = frame.locator('[role="option"], [role="listbox"] li, .basic-typeahead__selectable').filter(
            has_text=re.compile(re.escape(text), re.I))
        try:
            opt.first.wait_for(state="visible", timeout=5000)
            india = opt.filter(has_text=re.compile("india", re.I))
            (india.first if india.count() else opt.first).click()
        except PWError:
            loc.press("ArrowDown")
            loc.press("Enter")
        return 1

    @staticmethod
    def _check(frame, i):
        """Tick a radio/checkbox; sites like LinkedIn hide the input, so click its label instead."""
        loc = frame.locator(f'[data-ja-idx="{i}"]')
        el_id = loc.get_attribute("id")
        try:
            if el_id:
                lab = frame.locator(f'label[for="{el_id}"]')
                if lab.count() and lab.first.is_visible():
                    lab.first.click()
                    if loc.is_checked():
                        return
            loc.check(force=True)
        except PWError:
            loc.evaluate("e => { e.click(); e.dispatchEvent(new Event('change', {bubbles: true})); }")

    def fill_page(self, page):
        total, skipped = 0, []
        for fr in page.frames:
            n, s = self.fill_frame(fr)
            total += n
            skipped += s
        skipped = list(dict.fromkeys(skipped))
        msg = f"Filled {total} field(s)."
        if skipped:
            msg += f" Left for you: {'; '.join(skipped[:4])}{'…' if len(skipped) > 4 else ''}"
        return msg

    def attach_resume(self, page):
        n = 0
        for fr in page.frames:
            for loc in fr.locator("input[type=file]").all():
                try:
                    lab = loc.evaluate("e => (e.name||'')+' '+(e.id||'')+' '+(e.getAttribute('aria-label')||'')+' '"
                                       "+((e.closest('label,div')||{}).textContent||'').slice(0,200)")
                    if not COVER_RE.search(lab) or RESUME_RE.search(lab):
                        loc.set_input_files(self.pdf)
                        n += 1
                except PWError:
                    pass
        return f"Attached the resume to {n} upload field(s)." if n else "No resume upload field found on this page."

    def on_action(self, source, action):
        """Toolbar click. Playwright can't be driven from inside this callback, so queue it for pump()."""
        if action == "submitted":
            self.submitted = True
            return "Noted — the issue will be closed as applied when you close the browser."
        self.queue.append((source["page"], action))
        return "working…"

    def do_action(self, page, action):
        try:
            if action in ("fill", "auto"):
                return ("Auto-filled this step. " if action == "auto" else "") + self.fill_page(page)
            if action == "resume":
                return self.attach_resume(page)
        except Exception as e:
            return f"error: {type(e).__name__}: {str(e)[:120]}"
        return "?"

    # ---------------------------------------------------------------- ATS prefill
    def prefill_ats(self, page):
        from applier import AutoApplier, Result
        ap = AutoApplier.__new__(AutoApplier)
        ap.headless, ap.dry_run, ap.lenient = False, False, True
        ap.last = {"mode": "interactive", "fields": [], "unanswered": [], "screenshot": ""}
        ap._override = self.overrides
        ats = self.job["ats"]
        try:
            plan = None
            if ats == "greenhouse":
                plan = ap._greenhouse_plan(self.job, strict=False)
            elif ats == "ashby":
                plan = ap._ashby_plan(self.job, strict=False)
            if plan and self.overrides:
                for f in plan:
                    if f["label"] in self.overrides:
                        f["value"] = self.overrides[f["label"]]
            {"greenhouse": lambda: ap._greenhouse_fill(page, self.job, plan, self.pdf),
             "ashby": lambda: ap._ashby_fill(page, self.job, plan, self.pdf),
             "lever": lambda: ap._lever_fill(page, self.job, self.pdf)}[ats]()
            return "Form filled — check it, solve any CAPTCHA, then click the site's Submit."
        except Result as r:
            if page.url.startswith("about:"):
                try:
                    page.goto(self.job.get("apply_url") or self.job.get("url"), wait_until="domcontentloaded")
                except PWError:
                    pass
            return f"Prefill stopped: {r.detail[:120]} — finish by hand or press Autofill."
        except Exception as e:
            log(f"prefill error: {type(e).__name__}: {str(e)[:200]}")
            return "Couldn't prefill everything — press ⚡ Autofill or fill by hand."

    # ---------------------------------------------------------------- main
    def open(self, pw, headless=False):
        """Launch the browser, prefill, show the toolbar. Returns (context, page)."""
        os.makedirs(PROFILE_DIR, exist_ok=True)
        j = self.job
        log(f"{j['title']} — {j['company']}  |  resume: {self.pdf}")
        for u in self.answers.get("unanswered") or []:
            log(f"  needs you: {u}")
        if True:
            ctx = pw.chromium.launch_persistent_context(
                PROFILE_DIR, headless=headless, viewport=None, locale="en-US", timezone_id="Asia/Kolkata",
                args=["--start-maximized"], ignore_default_args=["--enable-automation"])
            ctx.expose_binding("__jobAgent", self.on_action)
            ctx.add_init_script(TOOLBAR_JS)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.set_default_timeout(20000)
            if j.get("ats") in FORM_ATS:
                status = self.prefill_ats(page)
            else:
                url = j.get("apply_url") or j.get("url")
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                except PWError:
                    pass
                status = ("Log in / click Apply if needed, then press ⚡ Autofill on each form page. "
                          "You submit.")
            try:
                page.evaluate("([t, m]) => { window.__jaInfo && __jaInfo(t); window.__jaMsg && __jaMsg(m); }",
                              [f"{j['company']} — {j['title']}"[:60], status])
            except PWError:
                pass
            log(status)
            return ctx, page

    def run(self):
        with sync_playwright() as pw:
            ctx, page = self.open(pw)
            log("Browser is yours. Close it when you're done.")
            while self.pump(ctx, 1000):   # handle toolbar clicks until the window is closed
                pass
            try:
                ctx.close()
            except PWError:
                pass
        self.finish()

    def pump(self, ctx, ms):
        """Wait up to ms for events, run queued toolbar actions. False once the browser is closed."""
        try:
            ctx.wait_for_event("close", timeout=ms)
            return False
        except PWTimeout:
            pass
        except PWError:
            return False
        while self.queue:
            page, action = self.queue.pop(0)
            msg = self.do_action(page, action)
            log(msg)
            try:
                page.evaluate("m => window.__jaMsg && __jaMsg(m)", msg)
            except PWError:
                pass
        return bool(ctx.pages)

    def finish(self):
        if not self.submitted:
            log("Closed without marking as submitted — the issue stays open.")
            return
        issue = review_flow.find_issue_for_packet(self.pid)
        if issue:
            review_flow.comment(issue, "✅ Submitted by you in the assisted browser.", close=True,
                                add_labels=["applied"], remove_label="submit")
            log(f"Issue #{issue} closed as applied.")
        mark_local(self.pid)


DONE_FILE = os.path.expanduser("~/.local/share/job-agent/done.json")


def done_packets():
    try:
        with open(DONE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def mark_local(pid):
    """Remember locally (outside the repo, so git pulls stay clean) that this packet is done."""
    d = done_packets()
    d[pid] = time.strftime("%Y-%m-%d %H:%M")
    os.makedirs(os.path.dirname(DONE_FILE), exist_ok=True)
    with open(DONE_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)


def resolve(arg):
    if arg.isdigit():
        return review_flow.packet_from_issue(int(arg))
    return arg


def main(arg):
    pid = resolve(arg)
    if not pid:
        print("That issue has no review packet.")
        return 1
    if not os.path.isdir(os.path.join(review_flow.REVIEW_DIR, pid)):
        subprocess.run(["git", "pull", "--ff-only", "-q"], cwd=os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isdir(os.path.join(review_flow.REVIEW_DIR, pid)):
        print(f"Packet {pid} not found.")
        return 1
    Assistant(pid).run()
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    sys.exit(main(sys.argv[1]))
