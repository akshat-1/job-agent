import json
import os
import shutil
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
sys.path.insert(0, ROOT)
# Tests run against fixed example data (tests/fixtures), never your own profile.yaml / master.yaml / .env,
# so they pass in your private copy too. Set before any project module is imported.
os.environ["PROFILE_FILE"] = os.path.join(FIXTURES, "profile.yaml")
os.environ["MASTER_FILE"] = os.path.join(FIXTURES, "master.yaml")
for _k in [k for k in os.environ if k.startswith("CANDIDATE_")] + ["CONTACT", "LLM_API_KEY", "LLM_BASE_URL"]:
    os.environ.pop(_k, None)
import config  # noqa: E402  (load once; then neutralise values a local .env may have injected)
for _k in [k for k in os.environ if k.startswith("CANDIDATE_")] + ["CONTACT"]:
    os.environ.pop(_k, None)
config.CANDIDATE_PROFILE["phone"] = config.CANDIDATE_PROFILE["phone_national"] = ""
config.LLM_API_KEYS[:] = []


def chromium_available():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            pw.chromium.launch().close()
        return True
    except Exception:
        return False


needs_browser = pytest.mark.skipif(os.environ.get("JOB_AGENT_NO_BROWSER") == "1" or not chromium_available(),
                                   reason="Chromium not installed")

ML_JOB = {"title": "Machine Learning Engineer", "company": "Acme", "category": "india", "location": "Bengaluru, India",
          "description": ("Requirements: Python, PyTorch, computer vision, Docker, Flask and REST APIs. "
                          "Experience with LLMs and RAG is a plus. 0-1 years of experience. ") * 4}


@pytest.fixture
def ml_job():
    return dict(ML_JOB)


@pytest.fixture
def packet(tmp_path, monkeypatch):
    """A review packet (tailored-resume PDF + metadata) in a temporary review/ directory."""
    import review_flow
    review_dir = tmp_path / "review"
    pid = "acme-machine-learning-engineer-1234abcd"
    d = review_dir / pid
    d.mkdir(parents=True)
    pdf = d / "Jordan_Example_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")
    (d / "job.json").write_text(json.dumps({"job_key": "x", "title": "Machine Learning Engineer", "company": "Acme",
                                            "location": "Bengaluru", "category": "india", "source": "greenhouse", "ats": "test",
                                            "url": "about:blank", "apply_url": "about:blank", "fit_score": 77.5,
                                            "pdf": pdf.name, "created": "2026-01-01 00:00 UTC"}))
    (d / "answers.json").write_text(json.dumps({"status": "ready_for_review", "fields": [], "unanswered": [],
                                                "overrides": {}}))
    (d / "ats.json").write_text(json.dumps({"total": 88.0}))
    monkeypatch.setattr(review_flow, "REVIEW_DIR", str(review_dir))
    return {"pid": pid, "dir": str(d), "pdf": str(pdf), "review_dir": str(review_dir)}


@pytest.fixture
def repo_copy(tmp_path):
    """Copies of the editable YAML files, so tests never modify the repo."""
    shutil.copy(os.path.join(FIXTURES, "profile.yaml"), tmp_path / "profile.yaml")
    (tmp_path / "resume").mkdir()
    shutil.copy(os.path.join(FIXTURES, "master.yaml"), tmp_path / "resume" / "master.yaml")
    return tmp_path
