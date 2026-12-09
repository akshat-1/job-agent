"""setup_wizard.py: YAML editing and the interactive steps (with scripted input)."""
import builtins
import os
import stat

import yaml

import setup_wizard as w


def test_set_yaml_key_keeps_comments(repo_copy):
    p = repo_copy / "profile.yaml"
    text = p.read_text(encoding="utf-8")
    text = w.set_yaml_key(text, "city", "Pune")
    text = w.set_yaml_key(text, "website", "https://me.example.org")
    text = w.set_yaml_key(text, "preferences.salary_min_lpa", 15.5)
    text = w.set_yaml_key(text, "authorized_countries", ["india", "nepal"])
    text = w.set_yaml_key(text, "cover_note", "Hello,\n\nLine two: with a colon.\n")
    data = yaml.safe_load(text)
    assert data["city"] == "Pune" and data["website"] == "https://me.example.org"
    assert data["preferences"]["salary_min_lpa"] == 15.5 and data["preferences"]["resume_template"]
    assert data["authorized_countries"] == ["india", "nepal"]
    assert data["cover_note"].startswith("Hello,") and "colon" in data["cover_note"]
    assert "# portfolio URL, optional" in text          # trailing comment kept
    assert " " not in text


def _feed(monkeypatch, answers, secrets=()):
    it, sit = iter(answers), iter(secrets)
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(it))
    monkeypatch.setattr(w.getpass, "getpass", lambda prompt="": next(sit))


def test_profile_step(repo_copy, monkeypatch):
    monkeypatch.setattr(w, "PROFILE", str(repo_copy / "profile.yaml"))
    _feed(monkeypatch, ["Priya", "Sharma", "priya@example.org", "", "", "", "", "Pune", "Maharashtra", "", "",
                        "Flat 4", "411001", "", "y", "College of Engineering Pune", "COEP", "", "Electronics", "2026",
                        "", "8.9", "", "", "", "", "", "", "", "", "", "", "15", "35", "16", "22", "40", "2", "6",
                        "y"])
    w.step_profile()
    p = yaml.safe_load((repo_copy / "profile.yaml").read_text(encoding="utf-8"))
    assert (p["first_name"], p["city"], p["postal_code"], p["grad_year"]) == ("Priya", "Pune", "411001", 2026)
    assert p["preferences"]["resume_template"] == "modern" and p["preferences"]["tailor_top_n"] == 6
    assert "Priya Sharma" in p["cover_note"]


def test_env_step(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "ENV_FILE", str(tmp_path / ".env"))
    _feed(monkeypatch, ["sender@example.org", "", "n", "n"], ["98765 43210", "abcd efgh ijkl mnop"])
    env = w.step_env()
    assert env["CANDIDATE_PHONE"] == "9876543210" and env["SMTP_PASSWORD"] == "abcdefghijklmnop"
    content = (tmp_path / ".env").read_text()
    assert "CANDIDATE_PHONE=9876543210" in content and "RECIPIENT_EMAIL=sender@example.org" in content
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(tmp_path / ".env").st_mode) == 0o600


def test_resume_step_builds_valid_master(repo_copy, monkeypatch):
    monkeypatch.setattr(w, "MASTER", str(repo_copy / "resume" / "master.yaml"))
    prof = {"first_name": "Priya", "last_name": "Sharma", "email": "priya@example.org", "github": "", "linkedin": "",
            "website": "", "city": "Pune", "country": "India", "college": "College of Engineering Pune",
            "degree": "B.Tech", "major": "Electronics", "grad_year": 2026, "cgpa": "8.9", "cgpa_scale": "10"}
    _feed(monkeypatch, ["", "", "Python, C++", "PyTorch", "Docker", "",
                        "y", "ML Intern", "Acme Labs", "May 2025 – Jul 2025",
                        "Trained a PyTorch CNN on 12,000 images reaching 93% accuracy", "", "n",
                        "n", "n", "", ""])
    w.step_resume(prof)
    m = yaml.safe_load((repo_copy / "resume" / "master.yaml").read_text(encoding="utf-8"))
    assert m["contact"]["name"] == "Priya Sharma"
    b = m["experience"][0]["bullets"][0]
    assert "pytorch" in b["skills"] and "12,000" in b["text"]
    assert m["skills"]["Programming Languages"] == ["Python", "C++"]


def test_python_version_gate():
    assert w.MIN_PY == (3, 11)
