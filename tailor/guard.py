"""
Truth guard for LLM rewrites. A rewritten bullet / headline / summary is accepted only if it:
  * maps to a real master bullet (by id) — no new bullets, roles, employers or dates;
  * mentions only skills that bullet supports (its tags + its original text); summary/headline only
    skills from the candidate's inventory;
  * uses only numbers that appear in the original (bullet) or anywhere in the master (summary);
  * introduces no new proper nouns / tool names absent from the master resume;
  * doesn't balloon in length (keyword stuffing).
Anything failing reverts to the original text. Returns (clean_doc, rejections).
"""
import copy
import re

from resume.model import bullet_skills, find_skills, inventory, iter_bullets, load_master, resume_text, SECTIONS

_NUM = re.compile(r"\d[\d,.]*")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#./-]*")
_SAFE_CAPS = set("""A An The I In On For With Using Built Developed Designed Engineered Implemented Led Managed
Achieved Reduced Improved Optimized Automated Created Deployed Integrated Architected Simulated Applied
Leveraged Enabled Computed Coordinated Represented Worked Showcased Awarded Delivered Drove Owned Analyzed
Trained Evaluated Ensured Collaborated Contributed Wrote Tested Debugged Maintained Streamlined Scaled
Final Year Student Engineer Engineering Software Robotics Machine Learning Vision Computer Security DevOps
Cloud Platform Research Data Systems Infrastructure B.Tech B.E. M.Tech B.Sc Institute Technology University
Seeking Aspiring Candidate Graduate New Grad Intern Internship Analyst Experience Hands-on Strong
And Of To By At As From Across Into Via Over Under End-to-end Real-time Proof-of-Concept""".split())


def _numbers(text):
    return {n.strip(".,").replace(",", "") for n in _NUM.findall(text or "") if n.strip(".,")}


def _master_vocab(master):
    from config import CANDIDATE_PROFILE as P
    words = set(w.lower().strip(".,") for w in _WORD.findall(resume_text(master)))
    for k in ("college", "college_short", "degree", "major", "city", "country"):
        words.update(w.lower() for w in _WORD.findall(str(P.get(k) or "")))
    for e in master.get("research", []) + master.get("experience", []) + master.get("leadership", []):
        words.update(w.lower() for w in _WORD.findall(f"{e.get('title')} {e.get('org')}"))
    for p in master.get("projects", []):
        words.update(w.lower() for w in _WORD.findall(p.get("name", "")))
    for _, _, b in iter_bullets(master):
        for t in b.get("skills", []):
            words.update(w.lower() for w in _WORD.findall(t))
    return words


def _new_proper_nouns(text, vocab):
    out = []
    for i, w in enumerate(_WORD.findall(text or "")):
        w2 = w.strip(".,;:")
        looks_named = (w2[:1].isupper() and w2 not in _SAFE_CAPS) or re.search(r"[A-Z].*[A-Z]|\d|[+#]", w2[1:])
        if looks_named and w2.lower() not in vocab and w2.lower().rstrip("s") not in vocab:
            out.append(w2)
    return out


def check_bullet(new, original, vocab):
    """Return None if OK, else a reason string."""
    if not new or not isinstance(new, str):
        return "empty"
    if len(new) > len(original["text"]) * 1.4 + 25:
        return "too long (keyword stuffing)"
    extra_nums = _numbers(new) - _numbers(original["text"])
    if extra_nums:
        return f"new numbers {sorted(extra_nums)}"
    allowed = bullet_skills(original)
    extra_sk = set(find_skills(new)) - allowed - set(find_skills(original["text"]))
    if extra_sk:
        return f"skills not supported by this bullet: {sorted(extra_sk)}"
    nouns = _new_proper_nouns(new, vocab)
    if nouns:
        return f"new names/tools: {nouns[:4]}"
    return None


def check_free_text(text, master, vocab, max_len=260):
    """Headline / summary: skills ⊆ inventory, numbers ⊆ master numbers, no new names."""
    if not text:
        return None
    if len(text) > max_len:
        return "too long"
    inv = inventory()
    extra = set(find_skills(text)) - inv
    if extra:
        return f"skills the candidate doesn't have: {sorted(extra)}"
    from config import CANDIDATE_PROFILE as P
    master_nums = _numbers(resume_text(master)) | {str(P.get(k)) for k in ("grad_year", "cgpa", "cgpa_scale") if P.get(k)}
    extra_nums = _numbers(text) - master_nums
    if extra_nums:
        return f"new numbers {sorted(extra_nums)}"
    nouns = _new_proper_nouns(text, vocab)
    if nouns:
        return f"new names/tools: {nouns[:4]}"
    return None


def apply_rewrite(doc, rewrite, master=None):
    """Merge an LLM rewrite {headline, summary, bullets: {id: text}} into doc, guarded."""
    master = master or load_master()
    vocab = _master_vocab(master)
    originals = {b["id"]: b for _, _, b in iter_bullets(master)}
    out = copy.deepcopy(doc)
    rejected = []

    for key in ("headline", "summary"):
        val = (rewrite.get(key) or "").strip()
        if not val:
            continue
        why = check_free_text(val, master, vocab, max_len=160 if key == "headline" else 420)
        if why:
            rejected.append((key, why, val))
        else:
            out[key] = val

    new_bullets = rewrite.get("bullets") or {}
    for sec in SECTIONS:
        for entry in out.get(sec, []):
            for b in entry.get("bullets", []):
                if b["id"] in new_bullets and b["id"] in originals:
                    why = check_bullet(new_bullets[b["id"]], originals[b["id"]], vocab)
                    if why:
                        rejected.append((b["id"], why, new_bullets[b["id"]]))
                    else:
                        b["text"] = new_bullets[b["id"]].strip()
    for b in out.get("achievements", []):
        if b["id"] in new_bullets and b["id"] in originals:
            why = check_bullet(new_bullets[b["id"]], originals[b["id"]], vocab)
            if why:
                rejected.append((b["id"], why, new_bullets[b["id"]]))
            else:
                b["text"] = new_bullets[b["id"]].strip()
    unknown = [k for k in new_bullets if k not in originals]
    for k in unknown:
        rejected.append((k, "not a real bullet id (invented content)", new_bullets[k]))
    return out, rejected
