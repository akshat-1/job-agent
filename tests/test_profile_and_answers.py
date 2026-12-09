"""profile.yaml loading and the truthful answer engine."""
import os
import subprocess
import sys

from conftest import ROOT


def test_example_profile_loads():
    from config import CANDIDATE_PROFILE as P, COVER_NOTE, RESUME_TEMPLATE
    assert P["name"] == "Jordan Example"
    assert P["email"].endswith("@example.com")
    assert P["phone"] == ""                       # never stored in profile.yaml
    assert COVER_NOTE and RESUME_TEMPLATE in ("classic", "modern", "compact", "table")


def _phone_with(raw):
    code = "import config; print(config.CANDIDATE_PROFILE['phone'], '|', config.CANDIDATE_PROFILE['phone_national'])"
    env = dict(os.environ, CANDIDATE_PHONE=raw)
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def test_phone_formats():
    assert _phone_with("98765 43210") == "+91 9876543210 | 9876543210"
    assert _phone_with("+91-9876543210") == "+91 9876543210 | 9876543210"
    assert _phone_with("09876543210") == "+91 9876543210 | 9876543210"


def test_env_override_wins():
    env = dict(os.environ, CANDIDATE_CITY="Pune")
    out = subprocess.run([sys.executable, "-c", "import config; print(config.CANDIDATE_PROFILE['city'])"], cwd=ROOT,
                         env=env, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "Pune"


def test_identity_and_location_answers():
    from answers import answer
    assert answer("First Name") == "Jordan"
    assert answer("Last name") == "Example"
    assert answer("Email address") == "jordan.example@example.com"
    assert answer("City") == "Bengaluru"
    assert answer("PIN Code") == "560001"
    assert answer("Street address") == "221B Example Street"
    assert answer("Address Line 2") is None
    assert answer("University", "select", ["Other", "Example Institute of Technology"]) == \
        "Example Institute of Technology"


def test_never_fabricates():
    from answers import answer
    assert answer("Why do you want to work here?", "textarea") is None
    assert answer("Do you have experience with Kotlin?", "select", ["Yes", "No"]) is None   # not in resume
    assert answer("Do you have experience with Flask?", "select", ["Yes", "No"]) == "Yes"


def test_years_of_experience_rule():
    from answers import answer
    assert answer("How many years of experience do you have with Docker?") == "1"     # internship bullet
    assert answer("How many years of experience do you have with PyTorch?") == "0"    # project only
    assert answer("How many years of total work experience do you have?") == "0"
    assert answer("How many years of experience do you have with GitHub Actions?") == "1"


def test_expected_ctc_within_band():
    from answers import expected_ctc_lpa
    from config import EXPECTED_CTC_MAX_LPA as hi, EXPECTED_CTC_MIN_LPA as lo
    for fit in (40, 70, 95):
        assert lo <= expected_ctc_lpa({"company": "Acme", "fit_score": fit, "category": "india"}) <= hi


def test_greenhouse_education_uses_only_profile_facts():
    import inspect
    import applier
    from config import CANDIDATE_PROFILE as P
    assert applier._internship_dates() == ("May", "2026", "July", "2026")        # from the master resume
    src = inspect.getsource(applier.AutoApplier._greenhouse_sections)
    assert "Institute" not in src and '"2022"' not in src                         # nothing hard-coded
    assert P["college"] == "Example Institute of Technology"


def test_date_and_degree_answers_come_from_profile():
    from answers import answer
    assert answer("Start date month", "select") is None          # education / job-history dates: left for you
    assert answer("Start date year") is None
    assert answer("When can you start?") == "After graduation, mid-2027 (flexible)"
    assert answer("Highest level of education", "select", ["High school", "Bachelor's Degree", "Master's Degree"]) \
        == "Bachelor's Degree"
    assert answer("Expected graduation date", "date") == "2027-05-28"
