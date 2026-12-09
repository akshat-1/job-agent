"""
Tailor the master resume to one job and push its ATS score to >= ATS_TARGET without inventing anything.

    1. rules pass  - pick the bullets/projects that cover the JD's skills, order skills JD-first using
                     the JD's own spelling, add a target-role headline, fit to one page
    2. LLM passes  - (if a key is configured and still < target) rephrase chosen bullets to surface
                     JD keywords the candidate genuinely has; every rewrite goes through tailor.guard
    3. keep the best version; if still < target, report what's missing and why
"""
import copy
import json
import os
import re

from config import ATS_TARGET, RESUME_TEMPLATE, LLM_API_KEYS, LLM_BASE_URL
from resume.model import load_master, bullet_skills, find_skills, inventory, load_taxonomy
from scoring import jd_skill_weights
from tailor.ats import ats_score, max_achievable, title_core, _surface_forms
from tailor.render import Renderer

# File name recruiters see when the resume is uploaded
PDF_NAME = re.sub(r"\s+", "_", load_master()["contact"]["name"]) + "_Resume.pdf"
MIN_BULLETS = {"research": 3, "experience": 2, "projects": 2, "leadership": 1}
# skill -> {JD spelling: how to show it}; only genuine equivalents (same thing, different name)
TRUE_SYNONYMS = {
    "kubernetes": {"k8s": "K8s"}, "ci/cd": {"continuous integration": "Continuous Integration", "cicd": "CICD",
                                             "continuous delivery": "Continuous Delivery"},
    "ros 2": {"ros2": "ROS2"}, "c++": {"cpp": "CPP"}, "scikit-learn": {"sklearn": "sklearn"},
    "node.js": {"nodejs": "NodeJS"}, "hugging face": {"huggingface": "HuggingFace"}, "git": {"version control": "Version Control"},
    "rest apis": {"restful": "RESTful", "rest": "REST"}, "cnn": {"convolutional neural networks": "Convolutional Neural Networks",
                                                                 "convolutional neural network": "Convolutional Neural Networks"},
    "vae": {"variational autoencoder": "Variational Autoencoder", "variational autoencoders": "Variational Autoencoders"},
    "nlp": {"natural language processing": "Natural Language Processing"}, "hpc": {"high-performance computing":
        "High-Performance Computing", "high performance computing": "High Performance Computing"},
    "machine learning": {"ml": "ML"}, "deep learning": {"dl": "DL"}, "computer vision": {"image processing": "Image Processing"},
    "slam": {"simultaneous localization and mapping": "Simultaneous Localization and Mapping"},
    "devsecops": {"dev sec ops": "DevSecOps"}, "cybersecurity": {"cyber security": "Cyber Security",
                                                                  "information security": "Information Security"},
}
LIMITS = {"research_bullets": 5, "projects": 3, "leadership": 2, "achievements": 2, "coursework": 6}


def _bullet_value(bullet, weights, section):
    skills = bullet_skills(bullet)
    v = sum(weights.get(s, 0) for s in skills)
    v += {"research": 0.9, "experience": 0.8, "projects": 0.4, "leadership": 0.1, "achievements": 0.2}.get(section, 0)
    if re.search(r"\d+%|\d{2,}", bullet["text"]):
        v += 0.3
    return v


def _variants(master=None):
    """bullet id -> all alternative wordings of the same point (same entry + `group`), from the master."""
    m = master or load_master()
    out = {}
    for sec in ("research", "experience", "projects"):
        for e in m.get(sec, []):
            groups = {}
            for b in e.get("bullets", []):
                groups.setdefault(b.get("group") or b["id"], []).append(b)
            for g in groups.values():
                for b in g:
                    out[b["id"]] = g
    return out


def _pick_variants(bullets, weights, section, limit=None):
    """One bullet per `group`: the most JD-relevant wording (shorter wins ties). Ordered by relevance."""
    best = {}
    for b in bullets:
        g = b.get("group") or b["id"]
        key = (_bullet_value(b, weights, section), -len(b["text"]))
        if g not in best or key > best[g][0]:
            best[g] = (key, b)
    chosen, used = [], set()
    for _, b in sorted(best.values(), key=lambda kb: kb[0], reverse=True):
        g, ov = b.get("group") or b["id"], set(b.get("overlaps") or [])
        if ov & used or any(g in (c.get("overlaps") or []) for c in chosen):
            continue        # says the same thing as a point already chosen
        chosen.append(b)
        used.add(g)
    if limit and section == "research":
        # beyond the minimum, keep a point only if it covers something this JD asks for
        keep = MIN_BULLETS["research"]
        chosen = chosen[:keep] + [b for b in chosen[keep:] if any(weights.get(s, 0) > 0 for s in bullet_skills(b))]
    chosen = chosen[:limit] if limit else chosen
    if section == "research":   # tell the project as a story: model -> data -> ... in the master's order
        order = {}
        for b in bullets:
            order.setdefault(b.get("group") or b["id"], len(order))
        chosen.sort(key=lambda b: order[b.get("group") or b["id"]])
    return chosen


def _skill_label(skill, forms):
    tax = load_taxonomy()
    pretty = {"c++": "C++", "ci/cd": "CI/CD", "ros 2": "ROS 2", "pytorch": "PyTorch", "opencv": "OpenCV",
              "github actions": "GitHub Actions", "hugging face": "Hugging Face", "scikit-learn": "Scikit-learn",
              "node.js": "Node.js", "sql": "SQL", "slam": "SLAM", "cnn": "CNNs", "vae": "VAE", "nlp": "NLP",
              "hpc": "HPC", "rest apis": "REST APIs", "devsecops": "DevSecOps", "devops": "DevOps",
              "teamcity": "TeamCity", "matlab": "MATLAB", "numpy": "NumPy", "rviz": "RViz2", "clip": "CLIP",
              "mediapipe": "MediaPipe", "cad": "CAD (Fusion 360)", "pid control": "PID Control",
              "rag": "RAG", "llms": "LLMs", "llm": "LLM", "mlops": "MLOps", "hpc": "HPC"}
    base = pretty.get(skill, skill.title() if skill.islower() else skill)
    base = re.sub(r"\b(Ai|Ml|Api|Apis|Gpu|Cli|Llm|Cv|Ui|Sre|Oss|Ci|Cd)\b", lambda m: m.group(1).upper(), base)
    # Show the JD's spelling next to ours ONLY when it is an exact equivalent (never a broader/related term).
    for alt in sorted(forms.get(skill, []), key=len):
        if alt in TRUE_SYNONYMS.get(skill, ()) and alt.lower() not in base.lower():
            return f"{base} ({TRUE_SYNONYMS[skill][alt]})"
    return base


def rules_tailor(job, master=None):
    """Return (doc, info). doc has the master's shape with a selection/ordering for this job."""
    m = copy.deepcopy(master or load_master())
    weights = jd_skill_weights(job)
    forms = _surface_forms(job)
    inv = inventory()

    # Education is LOCKED (candidate's instruction): copied verbatim, never selected, trimmed or rewritten.
    doc = {"contact": m["contact"], "education": m["education"], "education_fixed": m.get("education_fixed")}

    # Research / final-year project: one wording per point, best points first
    doc["research_heading"] = m.get("research_heading")
    doc["research"] = [dict(r, bullets=_pick_variants(r["bullets"], weights, "research", LIMITS["research_bullets"]))
                       for r in m.get("research", [])]

    # Experience: all entries, bullets ordered by relevance
    doc["experience"] = []
    for x in m.get("experience", []):
        bs = sorted(x["bullets"], key=lambda b: -_bullet_value(b, weights, "experience"))
        doc["experience"].append(dict(x, bullets=bs))

    # Projects: top N by summed relevance; bullets ordered
    projs = []
    for p in m.get("projects", []):
        bs = sorted(p["bullets"], key=lambda b: -_bullet_value(b, weights, "projects"))
        projs.append((sum(_bullet_value(b, weights, "projects") for b in bs[:2]), dict(p, bullets=bs)))
    projs.sort(key=lambda t: -t[0])
    doc["projects"] = [p for _, p in projs[:LIMITS["projects"]]]

    # Leadership: most relevant entries, fewer bullets
    leads = []
    for x in m.get("leadership", []):
        bs = sorted(x["bullets"], key=lambda b: -_bullet_value(b, weights, "leadership"))
        leads.append((sum(_bullet_value(b, weights, "leadership") for b in bs), dict(x, bullets=bs[:2])))
    leads.sort(key=lambda t: -t[0])
    doc["leadership"] = [x for _, x in leads[:LIMITS["leadership"]]]

    ach = sorted(m.get("achievements", []), key=lambda a: -_bullet_value(a, weights, "achievements"))
    doc["achievements"] = ach[:LIMITS["achievements"]]

    # Skills: a JD-first "Core skills" line (only skills the candidate has), then original groups reordered
    matched = [s for s, w in sorted(weights.items(), key=lambda kv: -kv[1]) if s in inv]
    core = [_skill_label(s, forms) for s in matched][:14]
    groups = list(m["skills"].items())

    def grp_rel(item):
        text = ", ".join(item[1]).lower()
        return -sum(w for s, w in weights.items() if s in inv and re.search(re.escape(s.split()[0]), text))
    groups.sort(key=grp_rel)
    skills = {}
    if core:
        skills["Core Skills for this Role"] = core
    for g, items in groups:
        skills[g] = items
    doc["skills"] = skills

    cw = m.get("coursework", [])
    cw = sorted(cw, key=lambda c: -sum(weights.get(s, 0) for s in jd_skill_weights({"description": c, "title": ""})))
    doc["coursework"] = cw[:LIMITS["coursework"]]

    tcore = title_core(job.get("title", ""))
    top = [_skill_label(s, forms) for s in matched[:4]]
    from config import CANDIDATE_PROFILE as P
    edu = f"{P['degree']} {P['college_short'] or P['college']}".strip() + (f" ({P['grad_year']})" if P["grad_year"] else "")
    doc["headline"] = " · ".join(filter(None, [f"{tcore}" if tcore else "", edu,
                                               ", ".join(top)]))
    return doc, {"matched": matched, "weights": weights}


def _coverage(doc):
    """How many items on the page mention each skill (what the ATS will actually see)."""
    from collections import Counter
    cov = Counter()
    for sec in ("research", "experience", "projects", "leadership"):
        for e in doc.get(sec, []):
            for b in e["bullets"]:
                cov.update(find_skills(b["text"]).keys())
    for a in doc.get("achievements", []):
        cov.update(find_skills(a["text"]).keys())
    for items in doc.get("skills", {}).values():
        cov.update(find_skills(", ".join(items)).keys())
    cov.update(find_skills(doc.get("headline", "")).keys())
    return cov


def _unique_loss(texts_removed, cov, weights, texts_added=()):
    """JD weight of skills that would vanish from the page if these texts were removed."""
    gone = set()
    for t in texts_removed:
        gone |= set(find_skills(t))
    for t in texts_added:
        gone -= set(find_skills(t))
    return sum(weights.get(s, 0) for s in gone if cov.get(s, 0) <= 1 and weights.get(s, 0) > 0)


def _trim_once(doc, weights):
    """Shorten or remove the item whose loss costs the least: first JD skills that would disappear from the page
    entirely, then general relevance. Keeps section minimums. Returns False if nothing is left to trim."""
    cands = []
    cov = _coverage(doc)
    variants = _variants()

    def cost(removed, value, added=()):
        return 3.0 * _unique_loss(removed, cov, weights, added) + 0.3 * value

    for ei, e in enumerate(doc.get("research", [])):     # swap a long bullet for a shorter wording of it
        for bi, b in enumerate(e["bullets"]):
            shorter = [v for v in variants.get(b["id"], []) if len(v["text"]) < len(b["text"]) - 25]
            if shorter:
                sv = max(shorter, key=lambda v: (_bullet_value(v, weights, "research"), -len(v["text"])))
                loss = max(0.0, _bullet_value(b, weights, "research") - _bullet_value(sv, weights, "research"))
                cands.append((0.01 + cost([b["text"]], loss, [sv["text"]]), "research", (ei, bi, sv), "shorten"))
    for sec in ("leadership", "projects", "research", "experience"):
        entries = doc.get(sec, [])
        for ei, e in enumerate(entries):
            if len(e["bullets"]) > MIN_BULLETS[sec]:
                bi, b = min(enumerate(e["bullets"]), key=lambda ib: (
                    cost([ib[1]["text"]], _bullet_value(ib[1], weights, sec)), -ib[0]))
                cands.append((cost([b["text"]], _bullet_value(b, weights, sec)), sec, (ei, bi), "bullet"))
            elif sec not in ("experience", "research") and len(entries) > (0 if sec == "leadership" else 2):
                texts = [b["text"] for b in e["bullets"]]
                cands.append((cost(texts, sum(_bullet_value(b, weights, sec) for b in e["bullets"])) - 0.2,
                              sec, ei, "entry"))
    if doc.get("achievements"):
        a = doc["achievements"][-1]
        cands.append((cost([a["text"]], _bullet_value(a, weights, "achievements")), "achievements", -1, "ach"))
    if doc.get("coursework"):
        cands.append((0.02 * len(doc["coursework"]) / 6, "coursework", -1, "cw"))
    groups = [g for g in doc.get("skills", {}) if g != "Core Skills for this Role"]
    if len(groups) > 2:
        for g in groups:
            cands.append((0.1 + cost([", ".join(doc["skills"][g])], 0), "skills", g, "group"))
    if not cands:
        return False
    _, sec, ei, kind = min(cands, key=lambda c: c[0])
    if kind == "shorten":
        e_i, b_i, short = ei
        doc["research"][e_i]["bullets"][b_i] = short
    elif kind == "bullet":
        e_i, b_i = ei
        doc[sec][e_i]["bullets"].pop(b_i)
    elif kind == "entry":
        doc[sec].pop(ei)
    elif kind == "ach":
        doc["achievements"].pop()
    elif kind == "group":
        doc["skills"].pop(ei)
    else:
        doc["coursework"].pop()
    return True


def fit_one_page(doc, weights, renderer, out_pdf, template):
    for _ in range(60):
        pages = renderer.pdf(doc, out_pdf, template)
        if pages <= 1:
            return True
        if not _trim_once(doc, weights):
            return False
    return False


def tailor(job, out_dir, template=None, renderer=None, use_llm=None):
    """Tailor + render + score. Returns dict(pdf, ats, doc, target_met, max_possible)."""
    template = template or RESUME_TEMPLATE
    use_llm = bool(LLM_API_KEYS and LLM_BASE_URL) if use_llm is None else use_llm
    os.makedirs(out_dir, exist_ok=True)
    own = renderer is None
    renderer = renderer or Renderer().__enter__()
    try:
        doc, info = rules_tailor(job)
        pdf = os.path.join(out_dir, PDF_NAME)
        fit_one_page(doc, info["weights"], renderer, pdf, template)
        best = {"doc": doc, "ats": ats_score(pdf, job), "stage": "rules"}
        best_pdf = pdf

        # Compact research project (3 points, shortest wordings) frees room for JD keywords elsewhere;
        # keep it if it scores better.
        if doc.get("research") and any(len(e["bullets"]) > MIN_BULLETS["research"] or
                                       any(len(_variants().get(b["id"], [])) > 1 for b in e["bullets"])
                                       for e in doc["research"]):
            alt, _ = rules_tailor(job)
            var = _variants()
            for e in alt["research"]:
                e["bullets"] = [min(var.get(b["id"], [b]), key=lambda v: len(v["text"]))
                                for b in e["bullets"][:MIN_BULLETS["research"]]]
            p2 = os.path.join(out_dir, "resume_llm0.pdf")
            fit_one_page(alt, info["weights"], renderer, p2, template)
            a2 = ats_score(p2, job)
            if a2["total"] > best["ats"]["total"]:
                best, best_pdf = {"doc": alt, "ats": a2, "stage": "rules-compact"}, p2

        if use_llm and best["ats"]["total"] < ATS_TARGET:
            from tailor.rewrite import llm_improve
            for attempt in range(3):
                cand = llm_improve(best["doc"], job, best["ats"])
                if not cand:
                    break
                p = os.path.join(out_dir, f"resume_llm{attempt + 1}.pdf")
                fit_one_page(cand, info["weights"], renderer, p, template)
                a = ats_score(p, job)
                if a["total"] > best["ats"]["total"]:
                    best, best_pdf = {"doc": cand, "ats": a, "stage": f"llm{attempt + 1}"}, p
                if best["ats"]["total"] >= ATS_TARGET:
                    break
        final = os.path.join(out_dir, PDF_NAME)
        if best_pdf != final:
            os.replace(best_pdf, final)
        for f in os.listdir(out_dir):
            if f.startswith("resume_llm"):
                os.remove(os.path.join(out_dir, f))
        with open(os.path.join(out_dir, "resume.json"), "w", encoding="utf-8") as fh:
            json.dump(best["doc"], fh, indent=1, ensure_ascii=False)
        res = {"pdf": final, "ats": best["ats"], "doc": best["doc"], "stage": best["stage"],
               "target_met": best["ats"]["total"] >= ATS_TARGET, "max_possible": max_achievable(job)}
        with open(os.path.join(out_dir, "ats.json"), "w", encoding="utf-8") as fh:
            json.dump({k: v for k, v in res.items() if k != "doc"}, fh, indent=1, ensure_ascii=False)
        return res
    finally:
        if own:
            renderer.__exit__(None, None, None)
