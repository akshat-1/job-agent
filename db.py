"""SQLite persistence: discovered jobs (for "new opening" detection) + application attempts."""
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from config import DB_PATH

# Statuses that mean "do not try this job again automatically".
FINAL_STATUSES = ("applied", "legacy_unverified", "dry_run_ok",
                  # prepared for the candidate's review — don't redo them every run
                  "ready_for_review", "needs_input", "tailored", "unknown")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def normalize_url(url):
    """Canonical form for de-duplication: https, no query/fragment, no trailing slash."""
    if not url:
        return ""
    url = url.strip()
    url = re.sub(r"^http://", "https://", url)
    url = url.split("#", 1)[0]
    # keep gh_jid style ids, drop tracking params
    m = re.search(r"[?&](gh_jid|token)=(\d+)", url)
    base = url.split("?", 1)[0].rstrip("/")
    if m:
        base += f"?{m.group(1)}={m.group(2)}"
    return base


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with connect() as conn:
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_url TEXT UNIQUE,
                title TEXT,
                company TEXT,
                portal TEXT,
                resume_used TEXT,
                jd_summary TEXT,
                applied_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                status TEXT
            )
        """)
        cols = [r[1] for r in c.execute("PRAGMA table_info(applications)")]
        for col, ddl in [
            ("jd_summary", "TEXT"), ("job_key", "TEXT"), ("detail", "TEXT"),
            ("attempts", "INTEGER DEFAULT 0"), ("updated_at", "TEXT"),
        ]:
            if col not in cols:
                c.execute(f"ALTER TABLE applications ADD COLUMN {col} {ddl}")

        c.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                job_key TEXT PRIMARY KEY,
                source TEXT,
                ats TEXT,
                company TEXT,
                title TEXT,
                location TEXT,
                category TEXT,
                url TEXT,
                apply_url TEXT,
                posted_at TEXT,
                first_seen TEXT,
                last_seen TEXT,
                score REAL,
                level TEXT
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen)")
        jcols = [r[1] for r in c.execute("PRAGMA table_info(jobs)")]
        for col in ("details", "fit_score"):
            if col not in jcols:
                c.execute(f"ALTER TABLE jobs ADD COLUMN {col} {'REAL' if col == 'fit_score' else 'TEXT'}")

        # One-time migration: the old pipeline recorded "applied" without ever verifying
        # that the form actually went through. Keep them for de-dup, but label honestly.
        c.execute("""
            UPDATE applications SET status='legacy_unverified'
            WHERE status='applied' AND (detail IS NULL OR detail='')
        """)
        # Normalise legacy URLs (http vs https duplicates etc.): delete dupes first, then rewrite.
        rows = c.execute("SELECT id, job_url FROM applications ORDER BY id").fetchall()
        keep = {}
        for r in rows:
            norm = normalize_url(r["job_url"])
            if norm in keep:
                c.execute("DELETE FROM applications WHERE id=?", (r["id"],))
            else:
                keep[norm] = r
        for norm, r in keep.items():
            if norm != r["job_url"]:
                c.execute("UPDATE applications SET job_url=? WHERE id=?", (norm, r["id"]))


# ---------------------------------------------------------------------------
# Jobs (discovery)
# ---------------------------------------------------------------------------
def upsert_jobs(jobs):
    """Insert jobs; returns the subset that had never been seen before."""
    ts = now_iso()
    new = []
    with connect() as conn:
        c = conn.cursor()
        for j in jobs:
            row = c.execute("SELECT job_key FROM jobs WHERE job_key=?", (j["job_key"],)).fetchone()
            if row:
                c.execute("UPDATE jobs SET last_seen=? WHERE job_key=?", (ts, j["job_key"]))
                continue
            c.execute("""
                INSERT INTO jobs (job_key, source, ats, company, title, location, category, url, apply_url,
                                  posted_at, first_seen, last_seen, score, level)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (j["job_key"], j.get("source"), j.get("ats"), j.get("company"), j.get("title"),
                  j.get("location"), j.get("category"), j.get("url"), j.get("apply_url"),
                  j.get("posted_at"), ts, ts, j.get("score", 0), j.get("level")))
            new.append(j)
    return new


def filter_new_jobs(jobs):
    """Read-only variant of upsert_jobs (used by dry runs)."""
    with connect() as conn:
        return [j for j in jobs
                if not conn.execute("SELECT 1 FROM jobs WHERE job_key=?", (j["job_key"],)).fetchone()]


DETAIL_KEYS = ("description", "salary_struct", "salary_text", "seniority", "commitment", "form",
               "ats", "ats_board", "ats_job_id", "apply_url", "resolved_from")


def save_details(jobs):
    """Cache fetched descriptions / forms / salary for jobs already in the table."""
    with connect() as conn:
        for j in jobs:
            d = {k: j.get(k) for k in DETAIL_KEYS if j.get(k)}
            if "description" in d:
                d["description"] = d["description"][:15000]
            conn.execute("UPDATE jobs SET details=?, fit_score=? WHERE job_key=?",
                         (json.dumps(d, ensure_ascii=False), j.get("fit_score"), j["job_key"]))


def get_details(job_keys):
    """{job_key: details dict} for cached jobs."""
    out = {}
    if not job_keys:
        return out
    with connect() as conn:
        for i in range(0, len(job_keys), 500):
            chunk = job_keys[i:i + 500]
            q = f"SELECT job_key, details FROM jobs WHERE details IS NOT NULL AND job_key IN ({','.join('?' * len(chunk))})"
            for k, d in conn.execute(q, chunk).fetchall():
                try:
                    out[k] = json.loads(d)
                except ValueError:
                    pass
    return out


def count_jobs():
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]


def prune_old_jobs(days=120):
    """Keep the committed DB small: forget jobs not seen for a long time."""
    with connect() as conn:
        conn.execute("DELETE FROM jobs WHERE last_seen < datetime('now', ?)", (f"-{days} days",))


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
def get_application(job_url):
    with connect() as conn:
        return conn.execute("SELECT * FROM applications WHERE job_url=?",
                            (normalize_url(job_url),)).fetchone()


def is_already_applied(job_url):
    row = get_application(job_url)
    return bool(row and row["status"] in FINAL_STATUSES)


def should_attempt(job_url, max_attempts=2, phone_available=False):
    """True if we never tried, or earlier tries failed for transient reasons."""
    row = get_application(job_url)
    if not row:
        return True
    if row["status"] in FINAL_STATUSES:
        return False
    if row["status"] == "manual_phone":
        return phone_available  # retry once a phone number has been configured
    if row["status"] and row["status"].startswith("manual"):
        return False  # already surfaced to the user for manual action
    return (row["attempts"] or 0) < max_attempts


def record_application(job_url, title, company, portal, resume_used, jd_summary="", status="applied",
                       detail="", job_key=""):
    url = normalize_url(job_url)
    ts = now_iso()
    with connect() as conn:
        c = conn.cursor()
        row = c.execute("SELECT id, attempts FROM applications WHERE job_url=?", (url,)).fetchone()
        if row:
            c.execute("""
                UPDATE applications SET status=?, detail=?, attempts=?, updated_at=?, resume_used=?,
                       applied_at=CASE WHEN ?='applied' THEN ? ELSE applied_at END
                WHERE id=?
            """, (status, detail[:1000], (row["attempts"] or 0) + 1, ts, resume_used, status, ts, row["id"]))
        else:
            c.execute("""
                INSERT INTO applications (job_url, title, company, portal, resume_used, jd_summary, status,
                                          detail, job_key, attempts, applied_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,1,?,?)
            """, (url, title, company, portal, resume_used, (jd_summary or "")[:500], status,
                  detail[:1000], job_key, ts, ts))


def get_recent_applications(limit=50, status=None):
    q = "SELECT * FROM applications"
    args = []
    if status:
        q += " WHERE status=?"
        args.append(status)
    q += " ORDER BY applied_at DESC LIMIT ?"
    args.append(limit)
    with connect() as conn:
        return [dict(r) for r in conn.execute(q, args).fetchall()]


def application_stats():
    with connect() as conn:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT status, COUNT(*) FROM applications GROUP BY status").fetchall()}


if __name__ == "__main__":
    init_db()
    print("DB ready:", application_stats(), "jobs:", count_jobs())
