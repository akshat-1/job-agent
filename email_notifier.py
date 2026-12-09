"""HTML e-mail report: applications submitted, jobs needing manual action, and new openings (India / Remote)."""
import csv
import html
import io
import os
import re
import smtplib
from datetime import datetime, timezone, timedelta
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from config import CANDIDATE_PROFILE, EMAIL_MAX_ROWS_PER_SECTION, LOG_DIR

SMTP_SERVER = os.environ.get("SMTP_SERVER", "").strip() or "smtp.gmail.com"
_port = os.environ.get("SMTP_PORT", "").strip()
SMTP_PORT = int(_port) if _port.isdigit() else 587
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "").strip()
RECIPIENT_EMAIL = os.environ.get("RECIPIENT_EMAIL", "").strip() or CANDIDATE_PROFILE["email"]

IST = timezone(timedelta(hours=5, minutes=30))

STATUS_TEXT = {
    "ready_for_review": "Form filled — check it and approve",
    "needs_input": "Form filled — a few questions need your answer",
    "tailored": "Resume tailored — apply on the site (login needed)",
    "unsupported": "Portal not supported for autofill",
    "manual_questions": "Has questions only you can answer",
    "manual_phone": "Needs your phone number (set CANDIDATE_PHONE)",
    "manual_captcha": "Blocked by CAPTCHA / bot check",
    "manual_verification": "ATS e-mailed a verification code",
    "failed": "Automation failed — apply manually",
}

LEVEL_BADGE = {"entry": ("#1b5e20", "#e8f5e9", "Entry"), "intern": ("#4a148c", "#f3e5f5", "Intern"),
               "unspecified": ("#37474f", "#eceff1", "—")}
CAT_LABEL = {"india": "India", "remote_global": "Remote (global/APAC)", "remote_unspecified": "Remote (region n/a)"}


def e(x):
    return html.escape(str(x or ""))


STYLE = """<style>
table.t{border-collapse:collapse;width:100%}
table.t th{text-align:left;padding:6px 8px;background:#0d2b45;color:#fff;font-size:12px;white-space:nowrap}
table.t td{padding:5px 8px;border-bottom:1px solid #e6e9ee;font-size:13px;vertical-align:top}
table.t a{color:#1565c0;text-decoration:none}
.b{border-radius:10px;padding:1px 7px;font-size:11px;font-weight:600}
.be{background:#e8f5e9;color:#1b5e20}.bi{background:#f3e5f5;color:#4a148c}.bu{color:#90a4ae}
.s{font-size:11px;color:#777}.aa{color:#2e7d32;font-size:11px}
</style>"""


def _th(cols):
    return "<tr>" + "".join(f"<th>{c}</th>" for c in cols) + "</tr>"


def _td(v, extra=""):
    return f'<td style="{extra}">{v}</td>' if extra else f"<td>{v}</td>"


def _link(url, text="Open"):
    return f'<a href="{e(url)}">{e(text)}</a>' if url else ""


def _badge(level):
    cls, txt = {"entry": ("be", "Entry"), "intern": ("bi", "Intern")}.get(level, ("bu", "·"))
    return f'<span class="b {cls}">{txt}</span>'



def _section(title, subtitle, rows_html, color="#0d2b45"):
    return (f'<h3 style="margin:26px 0 4px;color:{color};font-size:17px">{title}</h3>'
            f'<div style="color:#667;font-size:12px;margin-bottom:8px">{subtitle}</div>' + rows_html)


def _explain(job):
    try:
        from scoring import explain
        return explain(job)
    except Exception:
        return ""


def _jobs_table(jobs, limit):
    rows = [_th(["Fit", "", "Role", "Company", "Location", "Salary", "Source", "Posted", ""])]
    for j in jobs[:limit]:
        form = (j.get("form") or {}).get("status")
        tag = ' <span class="aa">· form readable</span>' if form == "ok" else ""
        skills = ""
        if j.get("matched_skills") or j.get("missing_skills"):
            skills = (f'<br><span class="s">✓ {e(", ".join(j.get("matched_skills", [])[:6]))}'
                      + (f' &nbsp;✗ {e(", ".join(j.get("missing_skills", [])[:4]))}' if j.get("missing_skills") else "")
                      + "</span>")
        sal = (j.get("salary") or {}).get("display", "")
        sal_cls = ' style="color:#c62828"' if j.get("below_floor") else ""
        fit = j.get("fit_score")
        rows.append("<tr>" + _td(f'<b title="{e(_explain(j))}">{fit:.0f}</b>' if fit is not None else "") +
                    _td(_badge(j.get("level"))) +
                    _td(f'<b>{e(j["title"])}</b>{tag}{skills}') + _td(e(j.get("company"))) +
                    _td(e((j.get("location") or "")[:50])) + _td(f'<span{sal_cls}>{e(sal)}</span>') +
                    _td(e(j.get("source"))) + _td(e(j.get("posted_at") or "")) +
                    _td(_link(j.get("url"), "Apply")) + "</tr>")
    more = ""
    if len(jobs) > limit:
        more = f'<div class="s">+ {len(jobs) - limit} more in the attached CSV.</div>'
    return '<table class="t">' + "".join(rows) + "</table>" + more


def _btn(url, text, color="#1565c0"):
    if not url:
        return ""
    return (f'<a href="{e(url)}" style="display:inline-block;background:{color};color:#fff;padding:5px 11px;'
            f'border-radius:5px;font-size:12px;font-weight:600;text-decoration:none;margin:2px 4px 2px 0">{e(text)}</a>')


def _ready_table(ready):
    rows = [_th(["Fit", "ATS", "Role", "What the agent did", ""])]
    for r in ready:
        ats = r.get("ats") or {}
        tot = ats.get("total")
        if tot is None:
            ats_cell = "—"
        else:
            col = "#2e7d32" if r.get("ats_target_met") else "#ef6c00"
            ats_cell = f'<b style="color:{col}">{tot:.0f}</b>'
            if not r.get("ats_target_met"):
                ats_cell += f'<br><span class="s">max ≈{r.get("ats_max", 0):.0f}</span>'
        lack = ", ".join((ats.get("missing_lack") or [])[:5])
        why = STATUS_TEXT.get(r["status"], r["status"])
        un = r.get("unanswered") or []
        detail = (f'<br><span class="s">Needs: {e(" | ".join(u[:60] for u in un[:4]))}</span>' if un else "")
        detail += f'<br><span class="s">JD skills you lack (not added): {e(lack)}</span>' if lack else ""
        sal = (r.get("salary") or {}).get("display", "")
        buttons = ""
        if r.get("packet"):
            buttons += _btn(f"{LOCAL_REVIEW_URL}/open/{r['packet']}", "Open autofilled form", "#2e7d32")
        buttons += _btn(r.get("url"), "Open posting", "#546e7a")
        if r.get("issue_url"):
            buttons += f'<br><a class="s" href="{e(r["issue_url"])}">details (GitHub)</a>'
        rows.append("<tr>" + _td(f'<b>{r.get("fit_score", 0):.0f}</b>') + _td(ats_cell) +
                    _td(f'<b>{e(r["title"])}</b><br>{e(r.get("company"))} · <span class="s">{e(r.get("location"))}'
                        f'{" · " + e(sal) if sal else ""}</span>') +
                    _td(f'{e(why)}{detail}') + _td(buttons) + "</tr>")
    return '<table class="t">' + "".join(rows) + "</table>"


LOCAL_REVIEW_URL = "http://localhost:8765"   # review_server.py on your laptop (./install_local.sh)


def generate_email_html(applied, manual, failed, new_jobs, stats, totals, dry_run=False):
    """applied = jobs prepared for review (tailored + autofilled, NOT submitted); manual = problems."""
    india = [j for j in new_jobs if j.get("category") == "india"]
    remote = [j for j in new_jobs if j.get("category", "").startswith("remote")]
    now = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")

    parts = [f'''<html><head><meta charset="utf-8">{STYLE}</head><body style="margin:0;padding:0;background:#f4f6f9">
<div style="max-width:980px;margin:0 auto;padding:18px;font-family:Segoe UI,Roboto,Arial,sans-serif;color:#222">
<div style="background:#0d2b45;color:#fff;padding:16px 20px;border-radius:8px">
  <div style="font-size:20px;font-weight:700">Job Agent Report{" (DRY RUN)" if dry_run else ""}</div>
  <div style="font-size:13px;opacity:.85;margin-top:4px">{now}</div>
  <table style="margin-top:12px;color:#fff;font-size:13px"><tr>
    <td style="padding-right:22px"><div style="font-size:24px;font-weight:700">{len(applied)}</div>ready for your review</td>
    <td style="padding-right:22px"><div style="font-size:24px;font-weight:700">{len(india)}</div>new · India</td>
    <td style="padding-right:22px"><div style="font-size:24px;font-weight:700">{len(remote)}</div>new · Remote</td>
  </tr></table>
</div>''']

    if not CANDIDATE_PROFILE.get("phone"):
        parts.append('<div style="background:#fff3e0;border-left:4px solid #ef6c00;padding:10px 14px;margin-top:14px;'
                     'font-size:13px"><b>Action needed:</b> most ATS forms require a phone number. Add a '
                     '<code>CANDIDATE_PHONE</code> repository secret (e.g. <code>+91 98xxxxxxxx</code>) so the agent '
                     'can submit them — until then those jobs are listed under “Needs you”.</div>')

    # Ready for review (nothing was submitted)
    if applied:
        parts.append(_section("📝 Ready for your review",
                              "Best-fit jobs: resume tailored to each JD (attached) and the application form filled in — "
                              "<b>nothing has been submitted</b>. On your laptop click <i>Open autofilled form</i>: a browser "
                              "opens with the application filled in — log in / solve the CAPTCHA if asked, check it and "
                              f"click Submit yourself. All pending jobs: <a href=\"{LOCAL_REVIEW_URL}/\">{LOCAL_REVIEW_URL}</a>",
                              _ready_table(applied), "#1b5e20"))
    else:
        parts.append(_section("📝 Ready for your review", "No new best-fit jobs to prepare this run.", ""))

    if manual or failed:
        rows = [_th(["Role", "Company", "Problem", ""])]
        for m in manual + failed:
            rows.append("<tr>" + _td(f'<b>{e(m["title"])}</b>') + _td(e(m.get("company"))) +
                        _td(f'{e(STATUS_TEXT.get(m["status"], m["status"]))}<br><span class="s">{e(m.get("detail", ""))[:220]}</span>') +
                        _td(_link(m.get("apply_url") or m.get("url"), "Apply manually")) + "</tr>")
        parts.append(_section("⚠️ Could not prepare", "Apply to these directly.",
                              '<table class="t">' + "".join(rows) + "</table>", "#e65100"))

    parts.append(_section(f"🇮🇳 New openings — India ({len(india)})",
                          "First seen this run · ranked by fit to your resume (skills, level, salary, location) · "
                          "✓ skills you have · ✗ skills the JD asks for that you don't list.",
                          _jobs_table(india, EMAIL_MAX_ROWS_PER_SECTION) if india else
                          '<div style="font-size:13px">Nothing new since the last run.</div>'))
    parts.append(_section(f"🌍 New openings — Remote ({len(remote)})",
                          "Remote roles open to candidates in India (global / APAC / region not stated).",
                          _jobs_table(remote, EMAIL_MAX_ROWS_PER_SECTION) if remote else
                          '<div style="font-size:13px">Nothing new since the last run.</div>'))

    # Source health
    src_rows = " · ".join(f'{e(k)}: {v.get("relevant", 0)}/{v.get("raw", 0)}' for k, v in sorted(stats.items()))
    parts.append(f'''<div style="margin-top:26px;padding-top:10px;border-top:1px solid #dde;font-size:11px;color:#778">
Sources (relevant/raw): {src_rows}<br>
Tracked: {totals.get("jobs", 0)} jobs · applications by status: {e(totals.get("apps", {}))}<br>
The agent never submits on its own. Forms on login-free portals (Greenhouse, Ashby, Lever) are filled for your review;
LinkedIn, Workday, Naukri and remote boards get a tailored resume for you to apply with.
</div></div></body></html>''')
    return "".join(parts)


def jobs_csv(jobs):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["fit_score", "category", "level", "title", "company", "location", "salary", "salary_lpa_mid",
                "matched_skills", "missing_skills", "form", "source", "posted", "score_breakdown", "url"])
    for j in jobs:
        sal = j.get("salary") or {}
        w.writerow([j.get("fit_score"), CAT_LABEL.get(j.get("category"), j.get("category")), j.get("level"),
                    j.get("title"), j.get("company"), j.get("location"), sal.get("display", ""), sal.get("mid_lpa", ""),
                    ", ".join(j.get("matched_skills", [])), ", ".join(j.get("missing_skills", [])),
                    (j.get("form") or {}).get("status", ""), j.get("source"), j.get("posted_at"), _explain(j),
                    j.get("url")])
    return buf.getvalue()


def send_report(applied, manual, failed, new_jobs, stats, totals, dry_run=False, send=True):
    html_body = generate_email_html(applied, manual, failed, new_jobs, stats, totals, dry_run)
    os.makedirs(LOG_DIR, exist_ok=True)
    report_path = os.path.join(LOG_DIR, "latest_email_report.html")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(html_body)
    csv_text = jobs_csv(new_jobs)
    with open(os.path.join(LOG_DIR, "latest_new_jobs.csv"), "w", encoding="utf-8", newline="") as f:
        f.write(csv_text)
    print(f"[Email] Report saved to {report_path}")

    india = sum(1 for j in new_jobs if j.get("category") == "india")
    remote = len(new_jobs) - india
    subject = (f"{'[DRY RUN] ' if dry_run else ''}Job Agent: {len(applied)} ready to review"
               f" · {india} new India · {remote} new Remote")

    if not send:
        print("[Email] Sending disabled for this run.")
        return False
    if not SMTP_USER or not SMTP_PASSWORD:
        print("[Email] SMTP_USER / SMTP_PASSWORD not set — skipping send.")
        return False
    try:
        msg = MIMEMultipart("mixed")
        msg["Subject"] = subject
        msg["From"] = SMTP_USER
        msg["To"] = RECIPIENT_EMAIL
        msg.attach(MIMEText(html_body, "html", "utf-8"))
        if new_jobs:
            part = MIMEApplication(csv_text.encode("utf-8"), Name="new_jobs.csv")
            part["Content-Disposition"] = 'attachment; filename="new_jobs.csv"'
            msg.attach(part)
        for r in applied:
            pdf = r.get("tailored_pdf")
            if pdf and os.path.exists(pdf):
                name = re.sub(r"[^A-Za-z0-9]+", "_", f"{r.get('company', '')}_{r.get('title', '')}")[:70] + ".pdf"
                with open(pdf, "rb") as fh:
                    part = MIMEApplication(fh.read(), Name=name)
                part["Content-Disposition"] = f'attachment; filename="{name}"'
                msg.attach(part)
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=60) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.sendmail(SMTP_USER, [RECIPIENT_EMAIL], msg.as_string())
        print(f"[Email] Sent report to {RECIPIENT_EMAIL}: {subject}")
        return True
    except Exception as ex:
        print(f"[Email] ERROR sending e-mail: {ex}")
        return False


# Backwards-compatible name used by older scripts
def send_daily_email_report(current_run_apps=None):
    return send_report(current_run_apps or [], [], [], [], {}, {})
