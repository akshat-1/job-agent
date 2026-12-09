"""Master resume + skill taxonomy: load, match skills in free text, and derive the candidate's inventory."""
import os
import re
from functools import lru_cache

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
MASTER_PATH = os.environ.get("MASTER_FILE") or os.path.join(HERE, "master.yaml")   # MASTER_FILE: tests / alt resume
TAXONOMY_PATH = os.path.join(HERE, "skills_taxonomy.yaml")

# Single-letter / ambiguous language names need case-sensitive, context-aware patterns.
_SPECIAL = {
    "c": r"(?<![\w+#./-])C(?![\w+#&/-])(?!\s*(?:level|suite|corp))|\bc (?:language|programming)\b|\bc/c\+\+",
    "r": r"(?<![\w&./-])R(?![\w&+#/-])(?=\s*(?:,|/|and\b|or\b|\)|programming|language|studio))|\bR language\b|\brstudio\b",
    "swift": r"\bSwift\b(?!\s+Canvas)|\bswiftui\b",
    "go": r"\bgolang\b|(?<![\w-])Go(?=\s*(?:,|/|\)|and\b|or\b|programming|language|lang\b|developer))",
}


def _alias_regex(term):
    t = re.escape(term.lower()).replace(r"\ ", r"[\s-]?")
    # word boundaries that still work for terms like c++, c#, node.js, ci/cd
    return rf"(?<![a-z0-9.]){t}(?![a-z0-9+#])"


@lru_cache(maxsize=1)
def load_master():
    with open(MASTER_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache(maxsize=1)
def load_taxonomy():
    """Returns {canonical: {"category": str, "aliases": [..], "regex": compiled}}."""
    with open(TAXONOMY_PATH, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    tax = {}
    for category, skills in raw.items():
        for canon, aliases in (skills or {}).items():
            canon = str(canon).lower()
            aliases = [str(a).lower() for a in (aliases or [])]
            if canon in _SPECIAL:
                pats = [_SPECIAL[canon]] + [_alias_regex(a) for a in aliases if a not in ("c/c++",)]
                rx = re.compile("|".join(f"(?:{p})" for p in pats))
                case_sensitive = True
            else:
                rx = re.compile("|".join(_alias_regex(a) for a in [canon] + aliases), re.I)
                case_sensitive = False
            tax[canon] = {"category": category, "aliases": aliases, "regex": rx, "cs": case_sensitive}
    return tax


def find_skills(text):
    """Canonical skills mentioned in text -> number of mentions."""
    if not text:
        return {}
    found = {}
    for canon, t in load_taxonomy().items():
        n = len(t["regex"].findall(text))
        if n:
            found[canon] = n
    return found


def canonical(term):
    """Map a free-form skill string to a canonical taxonomy skill (or None)."""
    t = (term or "").strip().lower()
    tax = load_taxonomy()
    if t in tax:
        return t
    for canon, info in tax.items():
        if t in info["aliases"]:
            return canon
    hits = find_skills(term)
    # prefer the most specific (longest) skill name, e.g. "application security" over "security"
    return max(hits, key=lambda k: (hits[k], len(k))) if hits else None


# Bullet-bearing sections, in résumé order. "research" = research / final-year project.
SECTIONS = ("research", "experience", "projects", "leadership")


def iter_bullets(master=None):
    """Yield (section, entry, bullet) for every bullet in the master resume."""
    m = master or load_master()
    for a in m.get("achievements", []):
        yield "achievements", None, a
    for sec in SECTIONS:
        for entry in m.get(sec, []):
            for b in entry.get("bullets", []):
                yield sec, entry, b


@lru_cache(maxsize=1)
def inventory():
    """Canonical skills the candidate genuinely has (from bullet tags, bullet text and the skills section)."""
    m = load_master()
    have = set()
    texts = []
    for _, _, b in iter_bullets(m):
        texts.append(b["text"])
        for tag in b.get("skills", []):
            c = canonical(tag)
            if c:
                have.add(c)
    for items in m.get("skills", {}).values():
        texts.append(", ".join(items))
    texts += m.get("coursework", [])
    for e in m.get("education", []):
        texts.append(e.get("degree", ""))
    have.update(find_skills("\n".join(texts)))
    return frozenset(have)


def bullet_skills(bullet):
    """Canonical skills a given bullet may legitimately mention."""
    s = set(find_skills(bullet["text"]))
    for tag in bullet.get("skills", []):
        c = canonical(tag)
        if c:
            s.add(c)
    return s


def resume_text(master=None):
    """Plain text of the full master resume (for similarity scoring)."""
    m = master or load_master()
    parts = []
    for e in m.get("education", []):
        parts.append(f"{e.get('degree')} {e.get('school')}")
    for _, entry, b in iter_bullets(m):
        if entry:
            parts.append(f"{entry.get('title') or entry.get('name') or ''}")
        parts.append(b["text"])
    for g, items in m.get("skills", {}).items():
        parts.append(f"{g}: {', '.join(items)}")
    parts += m.get("coursework", [])
    return "\n".join(parts)


if __name__ == "__main__":
    inv = sorted(inventory())
    print(len(inv), "skills in inventory:\n", ", ".join(inv))
    tax = load_taxonomy()
    print("\nNot in inventory:", ", ".join(sorted(set(tax) - set(inv))))
