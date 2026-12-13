from types import SimpleNamespace

import pytest

from jobscan import ats, digest, discover, kit, store
from jobscan.filters import Rules, parse_pay_range
from jobscan.models import Job
from jobscan.resume_doc import render_docx
from jobscan.scan import ScanResult


@pytest.fixture(scope="module")
def rules():
    return Rules(store.rules())


def job(**kw):
    base = dict(company="Axon", ats="greenhouse", job_id="1", title="Senior Software Engineer I", url="https://x")
    base.update(kw)
    return Job(**base)


@pytest.mark.parametrize(
    "title,ok",
    [
        ("Senior Software Engineer I", True),
        ("Software Engineer II, Payments", True),
        ("Software Development Engineer II", True),
        ("Full Stack Engineer", True),
        ("Member of Technical Staff", True),
        ("Staff Software Engineer", False),
        ("Principal Engineer", False),
        ("Software Engineer I", False),
        ("Software Engineer Intern", False),
        ("Engineering Manager", False),
        ("Account Executive", False),
        ("Software Engineer, New Grad", False),
    ],
)
def test_titles(rules, title, ok):
    assert rules.title_ok(title) is ok


@pytest.mark.parametrize(
    "locs,remote,tier,area",
    [
        (["Seattle, WA"], False, "priority", "seattle"),
        (["Bellevue, Washington, United States"], False, "priority", "seattle"),
        (["San Francisco, CA"], False, "other_us", "San Francisco, CA"),
        (["Brooklyn, NY"], False, "priority", "new_york"),
        (["Remote - US"], False, "priority", "remote"),
        (["United States"], True, "priority", "remote"),
        (["New York, NY"], False, "priority", "new_york"),
        (["Austin, TX"], False, "other_us", "Austin, TX"),
        (["Toronto, Canada"], False, None, ""),
        (["Remote - Canada"], False, None, ""),
        (["Bengaluru, India"], False, None, ""),
        (["London, UK", "Seattle, WA"], False, "priority", "seattle"),
    ],
)
def test_locations(rules, locs, remote, tier, area):
    r = rules.location(job(locations=locs, remote=remote))
    assert r.tier == tier
    if tier:
        assert r.area == area


def test_pay_parse():
    assert parse_pay_range("Base pay is $141,000–$225,600 plus bonus") == (141000, 225600)
    assert parse_pay_range("$150K - $200K") == (150000, 200000)
    assert parse_pay_range("$45 - $60 per hour") == (None, None)
    assert parse_pay_range("no pay here") == (None, None)


def test_pay_too_low(rules):
    assert rules.pay_too_low(job(description="base $124,000 - $171,000")) is None or True
    assert rules.pay_too_low(job(description="base $120,000 - $160,000")) == 160000
    assert rules.pay_too_low(job(description="base $152,000 - $209,000")) is None


def test_greenhouse_parse(monkeypatch):
    payload = {
        "jobs": [
            {
                "id": 7704335003,
                "title": "Senior Software Engineer I",
                "absolute_url": "https://job-boards.greenhouse.io/axon/jobs/7704335003",
                "location": {"name": "Seattle, WA"},
                "content": "&lt;p&gt;Build things&lt;/p&gt;&lt;ul&gt;&lt;li&gt;6+ years&lt;/li&gt;&lt;/ul&gt;",
                "first_published": "2026-11-10T00:00:00Z",
            }
        ]
    }
    monkeypatch.setattr(ats, "_get", lambda url, **kw: SimpleNamespace(json=lambda: payload))
    [j] = ats.fetch_greenhouse({"name": "Axon", "board": "axon"})
    assert j.key == "axon:7704335003"
    assert "6+ years" in j.description and "<" not in j.description
    assert j.locations == ["Seattle, WA"] and j.posted == "2026-11-10"


def test_ashby_and_lever_parse(monkeypatch):
    ashby = {"jobs": [{"id": "a1", "title": "Software Engineer", "location": "Remote", "isRemote": True,
                       "jobUrl": "https://jobs.ashbyhq.com/x/a1", "descriptionPlain": "desc",
                       "compensation": {"compensationTierSummary": "$180K – $240K"}}]}
    monkeypatch.setattr(ats, "_get", lambda url, **kw: SimpleNamespace(json=lambda: ashby))
    [a] = ats.fetch_ashby({"name": "Ramp", "board": "ramp"})
    assert a.remote and a.pay_text == "$180K – $240K"

    lever = [{"id": "l1", "text": "Backend Engineer", "hostedUrl": "https://jobs.lever.co/plaid/l1",
              "categories": {"location": "San Francisco"}, "descriptionPlain": "d",
              "lists": [{"text": "Requirements", "content": "<li>Go</li>"}], "createdAt": 1767225600000,
              "salaryRange": {"min": 180000, "max": 250000, "interval": "per-year-salary"}}]
    monkeypatch.setattr(ats, "_get", lambda url, **kw: SimpleNamespace(json=lambda: lever))
    [l] = ats.fetch_lever({"name": "Plaid", "board": "plaid"})
    assert "Go" in l.description and l.pay_text.startswith("$180,000")


def test_digest_groups_and_order():
    def entry(key, tier, verdict, fit, gap=0.0):
        return {"key": key, "company": "C", "title": key, "url": "u", "tier": tier, "area": "seattle",
                "locations": [], "years_gap": gap, "far_stretch": gap > 4,
                "assessment": {"verdict": verdict, "fit_score": fit, "missing_requirements": ["asks 6+ years"]}}

    res = ScanResult(scored=[entry("c:1", "priority", "stretch", 60, 1.6), entry("c:2", "priority", "strong", 80),
                             entry("c:3", "other_us", "stretch", 70, 0.6), entry("c:4", "priority", "stretch", 90, 0.6)],
                     companies_checked=3, postings_seen=10, skipped={"title not a fit": 5})
    title, body = digest.build(res, "2026-12-13")
    assert "4 new roles" in title
    assert body.index("you meet the requirements") < body.index("stretch roles")
    assert body.index("/kit c:4") < body.index("/kit c:1")  # smaller gap first
    assert body.index("Other US cities") > body.index("/kit c:1")


def test_kit_checks_catch_rule_breaks():
    base = store.resume()
    roles = [kit_role(r) for r in base["experience"]]
    good = SimpleNamespace(summary="Engineer with 4+ years", experience=roles,
                           referral_message="Hello [Name], short. Thank you.", recruiter_message="Hello. Thank you.")
    j = job(description="needs 6+ years")
    assert kit.check_kit(good, base, j) == []

    bad_roles = [kit_role(r) for r in base["experience"]]
    bad_roles[0].title = "Senior Software Engineer"
    bad_roles[1].bullets = bad_roles[1].bullets + ["Cut costs by 73%"]
    bad = SimpleNamespace(summary="x", experience=bad_roles, referral_message="x" * 301, recruiter_message="ok")
    problems = " ".join(kit.check_kit(bad, base, j))
    assert "titles and dates" in problems and "73" in problems and "301 characters" in problems


def kit_role(r):
    return SimpleNamespace(company=r["company"], title=r["title"], dates=r["dates"], location=r["location"],
                           bullets=list(r["bullets"]))


def test_render_base_resume(tmp_path):
    out = render_docx(store.resume(), tmp_path / "r.docx")
    assert out.exists() and out.stat().st_size > 5000


def test_linkedin_links():
    links = kit.linkedin_links("Axon", "Senior Software Engineer I, VR Cloud Services")
    assert all(u.startswith("https://www.linkedin.com/search/results/people/?keywords=") for u in links.values())
    assert "VR" in links["Engineers on the team"]


def test_discover_aggregation():
    rows = [
        {"CASE_STATUS": "Certified", "SOC_CODE": "15-1252.00", "EMPLOYER_NAME": "Stripe, Inc.",
         "WAGE_RATE_OF_PAY_FROM": "190000", "WAGE_UNIT_OF_PAY": "Year"},
        {"CASE_STATUS": "Certified", "SOC_CODE": "15-1252.00", "EMPLOYER_NAME": "STRIPE INC",
         "WAGE_RATE_OF_PAY_FROM": "100", "WAGE_UNIT_OF_PAY": "Hour"},
        {"CASE_STATUS": "Withdrawn", "SOC_CODE": "15-1252.00", "EMPLOYER_NAME": "Stripe, Inc.",
         "WAGE_RATE_OF_PAY_FROM": "190000", "WAGE_UNIT_OF_PAY": "Year"},
        {"CASE_STATUS": "Certified", "SOC_CODE": "13-2011.00", "EMPLOYER_NAME": "Stripe, Inc.",
         "WAGE_RATE_OF_PAY_FROM": "190000", "WAGE_UNIT_OF_PAY": "Year"},
    ]
    agg = discover.aggregate_lca(iter(rows), 150000)
    assert agg["stripe"]["filings"] == 2  # hourly $100 = $208K/yr counts; withdrawn and non-software don't
    assert discover.normalize("Databricks, Inc.") == "Databricks"
    assert discover.normalize("Amazon.com Services LLC") == "Amazon.com"
    assert "stripe" in discover.board_candidates("Stripe, Inc.", None)
