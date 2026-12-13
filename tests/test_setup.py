"""The settings anyone edits for their own copy: profile, templates, and the first-time setup."""
import csv
import json

import yaml

from jobscan import digest, kit, llm, store
from jobscan.filters import Rules

EXAMPLES = store.ROOT / "examples"


def _example(name):
    return yaml.safe_load((EXAMPLES / f"{name}.example.yaml").read_text())


def test_templates_load_and_hold_no_personal_data():
    rules, resume = _example("rules"), _example("resume_base")
    Rules(rules)  # every regex compiles
    for key in ("profile", "locations", "titles", "pay", "hard_blockers", "flags", "stretch", "llm"):
        assert key in rules
    for key in ("name", "contact", "summary", "skills", "experience", "education", "years_experience"):
        assert key in resume
    personal = store.resume()
    if personal == resume:
        return  # config still holds the blank template
    text = (EXAMPLES / "rules.example.yaml").read_text() + (EXAMPLES / "resume_base.example.yaml").read_text()
    for value in (personal["name"], personal["contact"].split("|")[0].strip()):
        assert value not in text


def test_profile_defaults_to_resume_name():
    p = store.profile({}, {"name": "Ada Lovelace"})
    assert p == {"name": "Ada Lovelace", "tagline": "", "needs_sponsorship": "", "alumni_of": "", "kit_extra_rules": []}


def test_prompts_use_profile():
    resume = {"name": "Ada", "years_experience": 3}
    rules = {**_example("rules"), "profile": {"name": "Ada", "needs_sponsorship": ""}}
    text = llm.scoring_system(resume, rules)[0]["text"]
    assert "for one candidate, Ada" in text and "The candidate needs" not in text
    rules["profile"]["needs_sponsorship"] = "H-1B sponsorship"
    assert "needs H-1B sponsorship" in llm.scoring_system(resume, rules)[0]["text"]

    prof = store.profile({"profile": {"name": "Ada", "tagline": "Ex-Google SWE", "kit_extra_rules": ["No emojis."]}}, {})
    k = llm.kit_instructions(prof)
    assert "– Ada, Ex-Google SWE" in k and "- No emojis." in k
    assert "– Ada\"" in llm.kit_instructions(store.profile({"profile": {"name": "Ada"}}, {}))


def test_alumni_link_only_when_set():
    assert len(kit.linkedin_links("Stripe", "Software Engineer")) == 2
    links = kit.linkedin_links("Stripe", "Software Engineer", "Google")
    assert "Former Google colleagues there" in links


def test_area_names_from_config():
    names = digest.area_names(_example("rules"))
    assert names == {"seattle": "Seattle", "new_york": "New York City", "remote": "Remote (US)"}


def test_init_new_user(tmp_path, monkeypatch):
    for attr, rel in (("CONFIG", "config"), ("DATA", "data"), ("KITS", "kits"), ("SEEN", "data/seen.json"),
                      ("INDEX", "data/jobs_index.json"), ("TRACKER", "data/tracker.csv")):
        monkeypatch.setattr(store, attr, tmp_path / rel)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "rules.yaml").write_text("old: true\n")
    (tmp_path / "kits" / "2026-01-01_X_1").mkdir(parents=True)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "seen.json").write_text('{"a:1": "2026-01-01"}')

    store.init_new_user()  # without force, existing config is kept
    assert (tmp_path / "config" / "rules.yaml").read_text() == "old: true\n"
    assert (tmp_path / "config" / "resume_base.yaml").exists()

    store.init_new_user(force=True)
    assert yaml.safe_load((tmp_path / "config" / "rules.yaml").read_text()) == _example("rules")
    assert json.loads((tmp_path / "data" / "seen.json").read_text()) == {}
    with (tmp_path / "data" / "tracker.csv").open() as f:
        assert list(csv.reader(f)) == [store.TRACKER_FIELDS]
    assert [p.name for p in (tmp_path / "kits").iterdir()] == [".gitkeep"]
