"""Salary parsing, job classification and fit ranking."""
from salary import parse_text
from job_filter import evaluate
from scoring import rank


def test_salary_parsing():
    assert parse_text("CTC: ₹18–24 LPA", "india")["mid_lpa"] == 21.0
    s = parse_text("Stipend ₹40,000/month", "india")
    assert s["monthly"] and round(s["mid_lpa"], 1) == 4.8
    assert parse_text("Salary INR 15,00,000 per annum", "india")["mid_lpa"] == 15.0
    assert parse_text("The company raised $200B in funding", "india") is None


def test_classification():
    ml = evaluate({"title": "Machine Learning Engineer", "company": "A", "location": "Bengaluru, India"})
    assert ml["relevant"] and ml["category"] == "india"
    assert evaluate({"title": "Software Engineer", "company": "C", "location": "Remote - Worldwide",
                     "is_remote": True})["category"] == "remote_global"
    assert not evaluate({"title": "Senior Staff Software Engineer", "company": "B",
                         "location": "Bengaluru, India"})["relevant"]
    assert not evaluate({"title": "Accountant", "company": "D", "location": "Mumbai, India"})["relevant"]


def test_fit_ranking_prefers_matching_skills():
    good = evaluate({"title": "Machine Learning Engineer", "company": "A", "location": "Bengaluru, India",
                     "description": "Python PyTorch computer vision Docker Flask REST APIs " * 5})
    other = evaluate({"title": "Backend Engineer (Java)", "company": "B", "location": "Bengaluru, India",
                      "description": "Java Spring Kafka Kotlin microservices " * 5})
    ranked = rank([other, good])
    jobs = ranked if ranked else sorted([other, good], key=lambda j: -j["fit_score"])
    assert jobs[0]["title"] == "Machine Learning Engineer"
    assert 0 <= other["fit_score"] < good["fit_score"] <= 100
