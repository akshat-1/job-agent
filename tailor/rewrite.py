"""
LLM pass: rephrase the selected bullets (and write a short headline/summary) so the resume surfaces
the JD's keywords the candidate genuinely has. Any OpenAI-compatible endpoint:
    LLM_BASE_URL   e.g. https://openrouter.ai/api/v1
    LLM_API_KEY, LLM_API_KEY2 ...   keys for the same endpoint (round-robin + failover)
    LLM_MODEL      model name on that endpoint
    LLM_WIRE_API   "responses" (POST /responses) or "chat" (POST /chat/completions)
Every response is filtered through tailor.guard before use.
"""
import json
import re
import time

import requests

from config import LLM_API_KEYS, LLM_BASE_URL, LLM_MODEL, LLM_WIRE_API
from resume.model import SECTIONS, bullet_skills, inventory, iter_bullets, load_master
from tailor.guard import apply_rewrite

SYSTEM = """You tailor a student's resume to one job posting so it scores higher in an ATS, WITHOUT inventing anything.
Hard rules (violations are automatically discarded):
- Only rephrase the bullets you are given, keyed by their id. Never add bullets, employers, titles, dates or projects.
- Keep every number exactly as written; never add new numbers, team sizes, percentages or durations.
- A bullet may only mention skills/tools listed in its "allowed_skills" or already in its text.
- Headline/summary may only mention skills from "candidate_skills".
- No new product, company or tool names.
- Keep each bullet about the same length (max +30%), start with a strong past-tense verb, no first person.
- Prefer the job description's exact wording for a skill when it means the same thing (e.g. "CI/CD pipelines").
Return ONLY a JSON object: {"headline": str, "summary": str, "bullets": {"<id>": "<new text>", ...}}.
The summary is 1-2 sentences (max 55 words) and must be factual about this candidate ({who})."""


class KeyPool:
    """Round-robin over several API keys for one endpoint.
    - each request starts at the next key, so token usage is spread evenly;
    - 429 / rate-limit  -> that key cools down (Retry-After or 60 s), try the next key now;
    - 402 / quota / credits exhausted -> key benched for the rest of the run;
    - 401 / 403 -> key disabled for the run (bad key);
    - 5xx / timeout -> one short retry, then the next key."""

    def __init__(self, keys):
        self.keys = list(keys)
        self.i = 0
        self.until = {k: 0.0 for k in self.keys}
        self.usage = {k: {"calls": 0, "tokens": 0, "errors": 0} for k in self.keys}

    def order(self):
        n = len(self.keys)
        start = self.i
        self.i = (self.i + 1) % max(n, 1)
        now = time.time()
        ready = [self.keys[(start + j) % n] for j in range(n) if self.until[self.keys[(start + j) % n]] <= now]
        return ready

    def bench(self, key, seconds):
        self.until[key] = time.time() + seconds

    def summary(self):
        return ", ".join(f"key{i + 1}: {u['calls']} calls / {u['tokens']} tok / {u['errors']} err"
                         for i, (k, u) in enumerate(self.usage.items()))


POOL = KeyPool(LLM_API_KEYS)


def _client_ready():
    return bool(POOL.keys and LLM_BASE_URL)


_URL = {"ok": None}


def _candidate_urls():
    if _URL["ok"]:
        return [_URL["ok"]]
    base = re.sub(r"/(chat/completions|responses)$", "", LLM_BASE_URL.strip().rstrip("/"))
    path = "/responses" if LLM_WIRE_API == "responses" else "/chat/completions"
    if re.search(r"/v\d+$", base):
        return [base + path]
    return [base + "/v1" + path, base + path]


def _payload(messages, temperature, max_tokens):
    if LLM_WIRE_API == "responses":
        sys_msg = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        body = {"model": LLM_MODEL, "max_output_tokens": max_tokens,
                "input": [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] != "system"]}
        if sys_msg:
            body["instructions"] = sys_msg
        return body
    return {"model": LLM_MODEL, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}


def _extract(data):
    """Text from a Responses-API or Chat-Completions response."""
    if "choices" in data:
        return data["choices"][0]["message"]["content"]
    if data.get("output_text"):
        return data["output_text"]
    parts = []
    for item in data.get("output") or []:
        for c in item.get("content") or []:
            if c.get("type") in ("output_text", "text") and c.get("text"):
                parts.append(c["text"])
    if parts:
        return "".join(parts)
    raise KeyError(f"no text in response (status {data.get('status')}, "
                   f"incomplete: {(data.get('incomplete_details') or {}).get('reason')})")


def chat(messages, temperature=0.2, max_tokens=8000, timeout=180):
    body = _payload(messages, temperature, max_tokens)
    last_err = "no usable API key"
    for key in POOL.order():
        u = POOL.usage[key]
        for attempt, url in enumerate(_candidate_urls() * 2 if len(_candidate_urls()) == 1 else _candidate_urls()):
            try:
                r = requests.post(url, timeout=timeout, json=body,
                                  headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            except requests.RequestException as e:
                last_err = f"network: {type(e).__name__}"
                time.sleep(3)
                continue
            text = r.text[:300].lower()
            if r.status_code == 200:
                try:
                    data = r.json()
                    content = _extract(data)
                except KeyError as e:
                    last_err = f"200 but {e}"
                    continue
                except (ValueError, IndexError, TypeError):
                    ctype = r.headers.get("content-type", "?")
                    title = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.S | re.I)
                    last_err = (f"200 but not an OpenAI chat response (content-type {ctype}, page title "
                                f"{(title.group(1).strip()[:60] if title else '?')!r}, final host path "
                                f"{re.sub(r'^https?://[^/]+', '', r.url)[:40]!r}) — is LLM_BASE_URL the API base, "
                                f"e.g. https://host/v1 ?")
                    continue
                _URL["ok"] = url
                u["calls"] += 1
                u["tokens"] += int((data.get("usage") or {}).get("total_tokens") or 0)
                return content
            if r.status_code in (404, 405) and len(_candidate_urls()) > 1:
                last_err = f"HTTP {r.status_code} on one path variant"
                continue
            u["errors"] += 1
            last_err = f"HTTP {r.status_code}: {r.text[:160]}"
            if r.status_code in (401, 403):
                POOL.bench(key, 10 ** 9)
                break
            if r.status_code == 402 or re.search(r"quota|insufficient|credit|billing|exceeded your", text):
                POOL.bench(key, 10 ** 9)
                break
            if r.status_code == 429 or "rate limit" in text:
                ra = r.headers.get("Retry-After", "")
                POOL.bench(key, float(ra) if ra.replace(".", "", 1).isdigit() else 60)
                break
            if r.status_code >= 500:
                time.sleep(4)
                continue
            break   # other 4xx: request problem, try next key anyway
    raise RuntimeError(f"all LLM keys failed ({last_err})")


def _parse_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def _who():
    from config import CANDIDATE_PROFILE as P
    return ", ".join(str(x) for x in (P["current_title"], P["degree"], P["college_short"] or P["college"],
                                      P["grad_year"]) if x)


def build_prompt(doc, job, ats):
    bullets = []
    for sec in SECTIONS:
        for e in doc.get(sec, []):
            for b in e.get("bullets", []):
                bullets.append({"id": b["id"], "section": sec,
                                "context": e.get("title") or e.get("name"), "text": b["text"],
                                "allowed_skills": sorted(bullet_skills(b))})
    focus = {
        "jd_skills_candidate_has_but_resume_underplays": ats.get("missing_have", []) +
        [f"{s} (JD calls it '{alt}')" for s, alt in ats.get("synonym_only", [])],
        "jd_keywords_to_use_where_truthful": ats.get("missing_keywords", []),
        "jd_title": job.get("title"),
    }
    return [
        {"role": "system", "content": SYSTEM.replace("{who}", _who())},
        {"role": "user", "content": json.dumps({
            "job_title": job.get("title"), "company": job.get("company"),
            "job_description": (job.get("description") or "")[:6000],
            "focus": focus,
            "candidate_skills": sorted(inventory()),
            "current_headline": doc.get("headline", ""),
            "bullets": bullets,
        }, ensure_ascii=False)},
    ]


def llm_improve(doc, job, ats, log=print):
    """One guarded rewrite round. Returns the improved doc, or None if the LLM isn't available/usable."""
    if not _client_ready():
        return None
    try:
        out = chat(build_prompt(doc, job, ats))
    except Exception as e:
        log(f"[Tailor] LLM call failed: {e}")
        return None
    rw = _parse_json(out)
    if not rw:
        log("[Tailor] LLM returned no JSON")
        return None
    new_doc, rejected = apply_rewrite(doc, rw, load_master())
    for rid, why, _ in rejected:
        log(f"[Tailor]   guard rejected {rid}: {why}")
    new_doc.setdefault("_guard_rejections", [])
    new_doc["_guard_rejections"] = [f"{rid}: {why}" for rid, why, _ in rejected]
    return new_doc


def check():
    """CI smoke test: each key answers? then one guarded LLM tailoring vs the rules-only version."""
    global POOL
    import os
    import sqlite3
    print(f"[LLM] endpoint set: {bool(LLM_BASE_URL)} | api: {LLM_WIRE_API} | model: {LLM_MODEL} | keys: {len(POOL.keys)}")
    for i, k in enumerate(POOL.keys):
        saved, POOL = POOL, KeyPool([k])
        try:
            out = chat([{"role": "user", "content": "Reply with the single word OK."}], max_tokens=400)
            print(f"[LLM] key{i + 1}: OK ({out.strip()[:20]!r})")
        except Exception as e:
            print(f"[LLM] key{i + 1}: FAILED {str(e)[:200]}")
        POOL = saved
    from config import DB_PATH, LOG_DIR
    from db import get_details
    from job_filter import evaluate
    from scoring import rank
    from tailor.pipeline import tailor
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT * FROM jobs WHERE details IS NOT NULL ORDER BY fit_score DESC LIMIT 40").fetchall()
    jobs = []
    for r in rows:
        j = dict(r)
        j.update(get_details([j["job_key"]]).get(j["job_key"], {}))
        if len(j.get("description") or "") > 800:
            evaluate(j)
            jobs.append(j)
    rank(jobs)
    for j in jobs[:3]:
        base = tailor(j, os.path.join(LOG_DIR, "llm_check", "rules"), use_llm=False)
        res = tailor(j, os.path.join(LOG_DIR, "llm_check", j["job_key"][-12:].replace("/", "_")), use_llm=True)
        print(f"[LLM] {j['company']} | {j['title'][:50]}: rules {base['ats']['total']} -> with LLM "
              f"{res['ats']['total']} ({res['stage']}; max ≈{res['max_possible']}); "
              f"guard rejections: {res['doc'].get('_guard_rejections', [])[:4]}")
    print(f"[LLM] usage: {POOL.summary()}")


if __name__ == "__main__":
    check()
