"""Salary extraction + normalisation to annual INR lakhs (LPA), and the salary part of the fit score.

Sources, in order of trust:
  1. structured ATS / board fields captured by the fetchers in job["salary_struct"]:
       list of {"min", "max", "currency", "period", "label"}   (period: year|month|hour)
  2. free text: job["salary_text"] (board summary strings) and the job description.
Ranges that clearly belong to another country (e.g. "United States Salary Range" on an India role)
are ignored rather than misread as the India pay.
"""
import re
import time

import requests

from config import (FX_TO_INR, SALARY_MIN_LPA, SALARY_TARGET_LPA, STIPEND_MIN_K, HIGH_PAY_COMPANIES)

LAKH = 100_000
_fx_cache = {"t": 0, "rates": dict(FX_TO_INR)}

_SYMBOLS = {"₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "$": "USD", "usd": "USD", "us$": "USD",
            "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP", "s$": "SGD", "sgd": "SGD", "cad": "CAD",
            "c$": "CAD", "a$": "AUD", "aud": "AUD", "aed": "AED", "chf": "CHF", "¥": "JPY", "jpy": "JPY"}
_PERIOD_WORDS = [("hour", r"/\s*h(?:ou)?r|per hour|hourly|an hour|/hr"),
                 ("month", r"/\s*mo(?:nth)?|per month|monthly|a month|p\.?m\.?\b|pm\b|/m\b|stipend"),
                 ("year", r"/\s*y(?:ea)?r|per year|annual|annum|p\.?a\.?\b|yearly|a year|ctc|lpa")]
_COUNTRY_WORDS = r"united states|\bus\b|\busa\b|u\.s\.|canada|\buk\b|united kingdom|europe|germany|ireland|" \
                 r"singapore|australia|new york|california|san francisco|seattle|london|netherlands|japan|israel"


def fx_rates():
    """INR per unit of currency; refreshed from a free API at most once a day, else config defaults."""
    if time.time() - _fx_cache["t"] < 86400:
        return _fx_cache["rates"]
    _fx_cache["t"] = time.time()
    try:
        r = requests.get("https://open.er-api.com/v6/latest/INR", timeout=10)
        data = r.json().get("rates", {})
        for cur in list(_fx_cache["rates"]):
            if data.get(cur):
                _fx_cache["rates"][cur] = round(1 / data[cur], 4)
    except Exception:
        pass
    return _fx_cache["rates"]


def _to_lpa(value, currency, period):
    rate = fx_rates().get((currency or "INR").upper())
    if rate is None or value is None:
        return None
    mult = {"hour": 2080, "month": 12, "year": 1}.get(period or "year", 1)
    return value * rate * mult / LAKH


def _num(s):
    s = s.replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _display(lo, hi, currency, period, lo_lpa, hi_lpa):
    def fmt_native(v):
        if currency == "INR":
            if period == "month":
                return f"₹{v / 1000:.0f}k"
            return f"₹{v / LAKH:.1f}L".replace(".0L", "L")
        sym = {"USD": "$", "EUR": "€", "GBP": "£"}.get(currency, currency + " ")
        return f"{sym}{v / 1000:.0f}k" if v >= 1000 else f"{sym}{v:.0f}"
    native = fmt_native(lo) if lo == hi else f"{fmt_native(lo)}–{fmt_native(hi)}"
    per = {"hour": "/hr", "month": "/mo"}.get(period, "")
    lpa = f"₹{lo_lpa:.0f}" if round(lo_lpa) == round(hi_lpa) else f"₹{lo_lpa:.0f}–{hi_lpa:.0f}"
    if currency == "INR" and period in (None, "year"):
        return f"{lpa} LPA"
    return f"{native}{per} (≈{lpa} LPA)"


def _make(lo, hi, currency, period, source):
    if lo is None and hi is None:
        return None
    lo = lo if lo is not None else hi
    hi = hi if hi is not None else lo
    if hi < lo:
        lo, hi = hi, lo
    lo_lpa, hi_lpa = _to_lpa(lo, currency, period), _to_lpa(hi, currency, period)
    if lo_lpa is None or not (0.5 <= hi_lpa <= 1000):   # sanity: ₹50k – ₹10 Cr a year
        return None
    return {"min_lpa": round(lo_lpa, 1), "max_lpa": round(hi_lpa, 1), "mid_lpa": round((lo_lpa + hi_lpa) / 2, 1),
            "currency": currency, "period": period or "year", "monthly": period == "month",
            "display": _display(lo, hi, currency, period, lo_lpa, hi_lpa), "source": source}


def _period_near(text):
    for name, pat in _PERIOD_WORDS:
        if re.search(pat, text, re.I):
            return name
    return None


_LPA_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*(?:lakhs?|lpa|l)?\s*(?:(?:-|–|to)\s*(\d{1,3}(?:\.\d+)?))?\s*(?:lpa|lakhs?\s*(?:per annum|p\.?a\.?|/\s*annum)?|l\.p\.a)",
                     re.I)
_MONEY_RE = re.compile(
    r"(₹|rs\.?|inr|us\$|usd|\$|€|eur|£|gbp|s\$|sgd|cad|c\$|a\$|aud|aed|chf)\s*"
    r"(\d[\d,]*(?:\.\d+)?)\s*(k|m|l|lakhs?|cr)?"
    r"(?:\s*(?:-|–|to)\s*(?:₹|rs\.?|inr|us\$|usd|\$|€|eur|£|gbp|s\$|sgd|cad|c\$|a\$|aud|aed|chf)?\s*"
    r"(\d[\d,]*(?:\.\d+)?)\s*(k|m|l|lakhs?|cr)?)?",
    re.I)
_SCALE = {"k": 1e3, "m": 1e6, "l": LAKH, "lakh": LAKH, "lakhs": LAKH, "cr": 1e7}


def parse_text(text, job_category=None):
    """Best salary statement found in free text, or None."""
    if not text:
        return None
    for m in _LPA_RE.finditer(text):
        lo, hi = _num(m.group(1)), _num(m.group(2) or m.group(1))
        ctx = text[max(0, m.start() - 40): m.end() + 10].lower()
        if re.search(r"turnover|revenue|funding|users|customers", ctx):
            continue
        res = _make(lo * LAKH, hi * LAKH, "INR", "year", "text")
        if res:
            return res
    for m in _MONEY_RE.finditer(text):
        cur = _SYMBOLS.get(m.group(1).lower(), "USD")
        s1 = _SCALE.get((m.group(3) or "").lower(), 1)
        s2 = _SCALE.get((m.group(5) or m.group(3) or "").lower(), 1)
        lo = _num(m.group(2))
        hi = _num(m.group(4)) if m.group(4) else None
        if lo is None:
            continue
        lo *= s1
        hi = hi * s2 if hi is not None else None
        after = text[m.end(): m.end() + 30]
        if re.match(r"\s*(?:b\b|bn\b|billion|million|mn\b|\+? (?:users|customers|companies))", after, re.I):
            continue
        before = text[max(0, m.start() - 60): m.start()]
        if re.search(r"funding|raised|valuation|revenue|arr\b|series [a-e]|billion|million in|bonus", before + after, re.I):
            continue
        period = _period_near(after) or _period_near(before[-25:])
        if period is None:   # guess from magnitude
            ref = hi or lo
            if cur == "INR":
                period = "month" if ref < 2.5 * LAKH else "year"
            elif ref < 15000:
                continue  # small foreign amount with no "/hr" or "/month": not a salary statement
            else:
                period = "year"
        if job_category == "india" and cur != "INR" and re.search(_COUNTRY_WORDS, before, re.I):
            continue
        res = _make(lo, hi, cur, period, "text")
        if res:
            return res
    return None


def from_struct(items, job_category=None, location=""):
    """Pick the structured range that applies to this job's location."""
    best = None
    for it in items or []:
        cur = (it.get("currency") or "USD").upper()
        label = (it.get("label") or "").lower()
        if job_category == "india":
            if cur != "INR" and not re.search(r"india", label):
                continue  # e.g. a US pay-transparency range attached to an India posting
        elif label and re.search(_COUNTRY_WORDS, label) and "remote" not in label and \
                not re.search(re.escape(label.split()[0]), (location or "").lower()):
            # A country-specific tier that doesn't match the remote job's location: still informative.
            pass
        res = _make(it.get("min"), it.get("max"), cur, it.get("period") or "year", "ats")
        if res and (best is None or "india" in label):
            best = res
    return best


def extract(job):
    """Fill job['salary'] (dict or None) using structured data first, then text."""
    cat = job.get("category")
    sal = from_struct(job.get("salary_struct"), cat, job.get("location", ""))
    if not sal and job.get("salary_text"):
        sal = parse_text(job["salary_text"], cat)
        if sal:
            sal["source"] = "board"
    if not sal:
        sal = parse_text(job.get("description", "")[:20000], cat)
    job["salary"] = sal
    return sal


def salary_points(job, max_pts=12):
    """Points for the fit score + a short note."""
    sal = job.get("salary") if "salary" in job else extract(job)
    is_intern = job.get("level") == "intern"
    if not sal:
        pts = max_pts / 2
        comp = (job.get("company") or "").lower()
        if any(c in comp for c in HIGH_PAY_COMPANIES):
            return pts + 2, "not disclosed (high-pay company)"
        return pts, "not disclosed"
    if is_intern or sal["monthly"] and sal["mid_lpa"] < 6:
        monthly_k = sal["mid_lpa"] * LAKH / 12 / 1000
        if monthly_k < STIPEND_MIN_K:
            return max_pts * 0.25, f"stipend {sal['display']} below ₹{STIPEND_MIN_K}k/mo"
        return max_pts, f"stipend {sal['display']}"
    mid = sal["mid_lpa"]
    if mid < SALARY_MIN_LPA:
        job["below_floor"] = True
        return 0.0, f"{sal['display']} — below your ₹{SALARY_MIN_LPA:g} LPA floor"
    if mid >= SALARY_TARGET_LPA:
        return float(max_pts), sal["display"]
    frac = (mid - SALARY_MIN_LPA) / (SALARY_TARGET_LPA - SALARY_MIN_LPA)
    return round(max_pts * (0.35 + 0.65 * frac), 1), sal["display"]


if __name__ == "__main__":
    tests = ["CTC: 12-18 LPA", "Stipend ₹40,000 per month", "Salary range $80k – $100k per year",
             "The base salary range is $115,200 - $162,000 USD", "€50,000/yr", "INR 15,00,000 per annum",
             "We raised $40M Series B", "Pay: $45/hour", "₹ 25 Lakhs - 35 Lakhs"]
    for t in tests:
        print(f"{t!r:55} -> {(parse_text(t) or {}).get('display')}")
