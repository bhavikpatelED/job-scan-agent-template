"""Files in the repo that remember what the scan has already seen."""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
from pathlib import Path

import yaml

def _find_root() -> Path:
    """The repo folder: JOBSCAN_ROOT, else the current folder, else next to the source."""
    for cand in (os.environ.get("JOBSCAN_ROOT"), Path.cwd(), Path(__file__).resolve().parents[2]):
        if cand and ((Path(cand) / "config" / "rules.yaml").exists()
                     or (Path(cand) / "examples" / "rules.example.yaml").exists()):
            return Path(cand)
    raise FileNotFoundError("Run from the job-scan-agent folder (config/rules.yaml not found).")


ROOT = _find_root()
CONFIG = ROOT / "config"
EXAMPLES = ROOT / "examples"
DATA = ROOT / "data"
KITS = ROOT / "kits"
SEEN = DATA / "seen.json"
INDEX = DATA / "jobs_index.json"
TRACKER = DATA / "tracker.csv"
COMPANIES = DATA / "companies.yaml"

TRACKER_FIELDS = [
    "key", "company", "role", "job_id", "location", "link", "verdict", "fit_score", "kit_date", "kit_folder",
    "status", "referral_contact", "messaged_on", "referral_submitted", "applied_on", "recruiter_contact", "notes",
]


def today() -> str:
    return dt.date.today().isoformat()


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def rules() -> dict:
    return load_yaml(CONFIG / "rules.yaml")


def resume() -> dict:
    return load_yaml(CONFIG / "resume_base.yaml")


def profile(cfg: dict | None = None, resume_data: dict | None = None) -> dict:
    """The `profile` section of rules.yaml, with the name falling back to the resume's name."""
    cfg = rules() if cfg is None else cfg
    p = dict(cfg.get("profile") or {})
    if not p.get("name"):
        r = resume() if resume_data is None else resume_data
        p["name"] = r.get("name") or "the candidate"
    p.setdefault("tagline", "")
    p.setdefault("needs_sponsorship", "")
    p.setdefault("alumni_of", "")
    p["kit_extra_rules"] = list(p.get("kit_extra_rules") or [])
    return p


def companies() -> list[dict]:
    return load_yaml(COMPANIES).get("companies", [])


def _load_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def load_seen() -> dict[str, str]:
    return _load_json(SEEN, {})


def save_seen(seen: dict[str, str], keep_days: int = 120) -> None:
    cutoff = (dt.date.today() - dt.timedelta(days=keep_days)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    SEEN.write_text(json.dumps(seen, indent=0, sort_keys=True))


def load_index() -> dict[str, dict]:
    return _load_json(INDEX, {})


def save_index(index: dict[str, dict], keep_days: int = 60) -> None:
    cutoff = (dt.date.today() - dt.timedelta(days=keep_days)).isoformat()
    index = {k: v for k, v in index.items() if v.get("first_seen", "9999") >= cutoff}
    INDEX.write_text(json.dumps(index, indent=1, sort_keys=True))


def tracker_rows() -> list[dict]:
    if not TRACKER.exists():
        return []
    with TRACKER.open(newline="") as f:
        return list(csv.DictReader(f))


def upsert_tracker(row: dict) -> None:
    rows = tracker_rows()
    for r in rows:
        if r.get("key") == row["key"]:
            r.update({k: v for k, v in row.items() if v not in (None, "")})
            break
    else:
        rows.append(row)
    with TRACKER.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TRACKER_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in TRACKER_FIELDS})


def init_new_user(force: bool = False, reset_data: bool = True) -> list[str]:
    """Set the repo up for a new person: template config files, and an empty history.

    Copies examples/*.example.yaml into config/ (only when missing, unless force), and with reset_data clears the
    previous owner's seen jobs, job index, tracker and kits. The company list is kept. Returns what was done.
    """
    import shutil

    done = []
    CONFIG.mkdir(exist_ok=True)
    for name in ("rules", "resume_base"):
        src, dst = EXAMPLES / f"{name}.example.yaml", CONFIG / f"{name}.yaml"
        if force or not dst.exists():
            shutil.copyfile(src, dst)
            done.append(f"wrote config/{name}.yaml from the template")
    if reset_data:
        DATA.mkdir(exist_ok=True)
        SEEN.write_text("{}")
        INDEX.write_text("{}")
        with TRACKER.open("w", newline="") as f:
            csv.writer(f).writerow(TRACKER_FIELDS)
        done.append("cleared data/seen.json, data/jobs_index.json and data/tracker.csv")
        KITS.mkdir(exist_ok=True)
        removed = 0
        for child in KITS.iterdir():
            if child.name == ".gitkeep":
                continue
            shutil.rmtree(child) if child.is_dir() else child.unlink()
            removed += 1
        (KITS / ".gitkeep").touch()
        done.append(f"removed {removed} old kit folder(s)")
    return done
