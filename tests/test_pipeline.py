"""End-to-end scan and kit runs with the network and Claude replaced by fakes."""
import json

import pytest

from jobscan import ats, kit, llm, scan, store
from jobscan.llm import Kit, SkillLine, TailoredRole
from jobscan.models import Job, JobAssessment


@pytest.fixture
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(store, "SEEN", tmp_path / "seen.json")
    monkeypatch.setattr(store, "INDEX", tmp_path / "index.json")
    monkeypatch.setattr(store, "TRACKER", tmp_path / "tracker.csv")
    monkeypatch.setattr(store, "KITS", tmp_path / "kits")
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(store, "companies", lambda: [{"name": "Axon", "ats": "greenhouse", "board": "axon"}])
    return tmp_path


JOBS = [
    Job("Axon", "greenhouse", "1", "Senior Software Engineer I", "u1", ["Seattle, WA"], description="$141,000 - $225,600"),
    Job("Axon", "greenhouse", "2", "Site Reliability Engineer II", "u2", ["Seattle, WA"]),  # title filter
    Job("Axon", "greenhouse", "3", "Software Engineer", "u3", ["Toronto, Canada"]),  # location
    Job("Axon", "greenhouse", "4", "Software Engineer", "u4", ["Austin, TX"], description="$100,000 - $140,000"),  # pay
    Job("Axon", "greenhouse", "5", "Backend Engineer", "u5", ["New York, NY"]),  # blocked by Claude
]


def fake_score(job, system, cfg):
    blocked = job.job_id == "5"
    return JobAssessment(hard_blockers=["US citizens only"] if blocked else [], flags=[], years_required=6,
                         missing_requirements=["asks 6+ years, has 4.4"], matched_strengths=["AWS"],
                         posted_base_min=141000, posted_base_max=225600, fit_score=65,
                         verdict="blocked" if blocked else "stretch", one_line_summary="Cloud team.")


def test_scan_end_to_end(tmp_store, monkeypatch):
    monkeypatch.setattr(ats, "fetch_company", lambda c, title_ok=None: list(JOBS))
    monkeypatch.setattr(llm, "score_job", fake_score)
    monkeypatch.setattr(llm, "scoring_system", lambda r, c: [])
    res = scan.run()
    assert [e["key"] for e in res.scored] == ["axon:1"]
    assert res.skipped["title not a fit"] == 1
    assert res.skipped["outside the US or unwanted location"] == 1
    assert res.skipped["posted base pay too low"] == 1
    assert res.skipped["hard rule (citizenship, clearance or no sponsorship)"] == 1
    assert res.scored[0]["years_gap"] == pytest.approx(6 - store.resume()["years_experience"])
    # A second run sees nothing new.
    assert scan.run().scored == []


def test_kit_end_to_end(tmp_store, monkeypatch):
    monkeypatch.setattr(ats, "fetch_company", lambda c, title_ok=None: list(JOBS[:1]))
    monkeypatch.setattr(llm, "score_job", fake_score)
    monkeypatch.setattr(llm, "scoring_system", lambda r, c: [])
    scan.run()
    base = store.resume()

    def fake_kit(job, resume, cfg, assessment=None, feedback="", profile=None):
        return Kit(summary="Backend engineer with 4+ years on AWS.", skills=[SkillLine(category=k, value=v) for k, v in {**resume["skills"], "Languages": "Java, Go, Scala"}.items()],
                   experience=[TailoredRole(**{k: r[k] for k in ("company", "title", "dates", "location", "bullets")})
                               for r in resume["experience"]],
                   changes_made=["Added Scala"], interview_prep=["Scala basics"],
                   subject_line="Senior Software Engineer I (1) – Your Full Name, Software Engineer",
                   referral_message="Hello [Name], I am applying for the Senior Software Engineer I role (Job ID 1). Would you consider referring me? I am also open to other roles. Thank you.",
                   recruiter_message="Hello [Name], I applied for the Senior Software Engineer I role (Job ID 1). I would welcome a conversation about this or other roles. Thank you.")

    monkeypatch.setattr(llm, "write_kit", fake_kit)
    monkeypatch.setattr(kit, "to_pdf", lambda p: None)
    out = kit.build("axon:1")
    assert out["problems"] == []
    assert out["docx"].exists()
    readme = (out["folder"] / "README.md").read_text()
    assert "Referral message" in readme and "linkedin.com" in readme
    rows = store.tracker_rows()
    assert rows[0]["key"] == "axon:1" and rows[0]["status"] == "kit ready"
