"""Truth guard, resume rendering, ATS scoring."""
import copy

import pytest

from conftest import needs_browser


def test_guard_rejects_invented_facts(ml_job):
    from resume.model import load_master
    from tailor.guard import apply_rewrite
    from tailor.pipeline import rules_tailor
    doc, _ = rules_tailor(ml_job)
    exp = doc["experience"][0]["bullets"]
    first = exp[0]
    rewrite = {"bullets": {first["id"]: first["text"].rstrip(".") + " for 75 teams using Kubernetes and Terraform."}}
    new_doc, rejected = apply_rewrite(copy.deepcopy(doc), rewrite, load_master())
    assert rejected and rejected[0][0] == first["id"]
    assert new_doc["experience"][0]["bullets"][0]["text"] == first["text"]   # original kept


def test_guard_accepts_truthful_rephrase(ml_job):
    from resume.model import load_master
    from tailor.guard import apply_rewrite
    from tailor.pipeline import rules_tailor
    doc, _ = rules_tailor(ml_job)
    b = doc["experience"][0]["bullets"][0]
    new_text = "Developed" + b["text"][len(b["text"].split()[0]):]
    _, rejected = apply_rewrite(copy.deepcopy(doc), {"bullets": {b["id"]: new_text}}, load_master())
    assert not rejected


def test_rules_tailor_keeps_education_locked(ml_job):
    from resume.model import load_master
    from tailor.pipeline import rules_tailor
    doc, info = rules_tailor(ml_job)
    assert doc["education_fixed"] == load_master()["education_fixed"]
    assert "pytorch" in info["matched"] and "python" in info["matched"]


@needs_browser
@pytest.mark.parametrize("template", ["classic", "modern", "compact", "table"])
def test_tailored_pdf_one_page_and_ats(template, ml_job, tmp_path):
    from pypdf import PdfReader
    from tailor.pipeline import tailor
    res = tailor(ml_job, str(tmp_path / template), template=template, use_llm=False)
    assert len(PdfReader(res["pdf"]).pages) == 1
    assert res["ats"]["total"] >= 80, res["ats"]
    from tailor.ats import extract_text
    text = extract_text(res["pdf"])
    assert "jordan example" in text.lower() and "PyTorch" in text
