"""Referral kit for one role: tailored resume (Word + PDF), messages, LinkedIn search links, tracker row."""
from __future__ import annotations

import logging
import re
import urllib.parse
from pathlib import Path

from . import store
from .models import Job
from .resume_doc import pdf_pages, render_docx, to_pdf

log = logging.getLogger(__name__)
MAX_MSG = 300


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def check_kit(kit, base: dict, job: Job) -> list[str]:
    """Return problems that break the resume rules (empty list if the kit is fine)."""
    problems = []
    base_roles = {(r["company"], r["title"], r["dates"]) for r in base["experience"]}
    got_roles = {(r.company, r.title, r.dates) for r in kit.experience}
    if got_roles != base_roles:
        problems.append("Employers, titles and dates must match the base resume exactly, with every role included.")
    base_nums = _numbers(str(base["experience"]) + base["summary"])
    new_text = kit.summary + " ".join(b for r in kit.experience for b in r.bullets)
    invented = _numbers(new_text) - base_nums - _numbers(job.description)
    invented = {n for n in invented if len(n) > 1}  # single digits are usually counts like "3 environments"
    if invented:
        problems.append(f"These numbers are not in the base resume, remove them: {sorted(invented)}")
    for name, msg in (("referral_message", kit.referral_message), ("recruiter_message", kit.recruiter_message)):
        if len(msg) >= MAX_MSG:
            problems.append(f"{name} is {len(msg)} characters; it must be under {MAX_MSG}.")
    base_bullets = sum(len(r["bullets"]) for r in base["experience"])
    if sum(len(r.bullets) for r in kit.experience) > base_bullets:
        problems.append("Too many bullets for one page; keep the same number or fewer.")
    return problems


def linkedin_links(company: str, title: str, alumni_of: str = "") -> dict[str, str]:
    def people(q: str) -> str:
        return "https://www.linkedin.com/search/results/people/?" + urllib.parse.urlencode({"keywords": q})

    team = re.sub(r"(?i)\b(senior|sr\.?|staff|ii|iii|i|software engineer|engineer)\b", " ", title)
    team = " ".join(team.replace(",", " ").split())[:40]
    links = {
        "Engineers on the team": people(f"{company} software engineer {team}".strip()),
        "Recruiters": people(f"{company} technical recruiter"),
    }
    if alumni_of:
        links[f"Former {alumni_of} colleagues there"] = people(f"{company} software engineer {alumni_of}")
    return links


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:50]


def build(key: str, use_llm: bool = True) -> dict:
    index = store.load_index()
    entry = index.get(key)
    if not entry:
        raise KeyError(f"No job with id {key} in the last 60 days of digests.")
    job = Job.from_dict(entry)
    base = store.resume()
    cfg = store.rules()
    prof = store.profile(cfg, base)

    from . import llm

    kit = llm.write_kit(job, base, cfg["llm"], entry.get("assessment"), profile=prof)
    problems = check_kit(kit, base, job)
    if problems:
        log.info("kit retry for %s: %s", key, problems)
        kit = llm.write_kit(job, base, cfg["llm"], entry.get("assessment"), feedback=" ".join(problems), profile=prof)
        problems = check_kit(kit, base, job)

    tailored = {
        **base,
        "summary": kit.summary,
        "skills": {line.category: line.value for line in kit.skills},
        "experience": [r.model_dump() for r in kit.experience],
    }
    folder = store.KITS / f"{store.today()}_{_slug(job.company)}_{_slug(job.job_id)}"
    stem = f"{_slug(prof['name'])}_Resume_{_slug(job.company)}_{_slug(job.title)}"
    docx = render_docx(tailored, folder / f"{stem}.docx")
    pdf = to_pdf(docx)
    pages = pdf_pages(pdf) if pdf else None

    links = linkedin_links(job.company, job.title, prof.get("alumni_of", ""))
    md = [
        f"# {job.company} – {job.title}",
        "",
        f"- Job ID: {job.job_id}",
        f"- Apply: {job.url}",
        f"- Locations: {', '.join(job.locations)}",
        "",
        "## Subject line",
        "",
        kit.subject_line,
        "",
        f"## Referral message ({len(kit.referral_message)} characters)",
        "",
        kit.referral_message,
        "",
        f"## Recruiter message ({len(kit.recruiter_message)} characters). Send after you apply.",
        "",
        kit.recruiter_message,
        "",
        "## Who to message",
        "",
        *[f"- [{label}]({url})" for label, url in links.items()],
        "",
        "Wait until your contact has submitted the referral before you apply, so it links to your application.",
        "",
        "## What changed in the resume",
        "",
        *[f"- {c}" for c in kit.changes_made],
        "",
        "## Brush up before interviews",
        "",
        *[f"- {c}" for c in kit.interview_prep],
    ]
    if problems:
        md += ["", "## Check these by hand", "", *[f"- {p}" for p in problems]]
    if pages and pages > 1:
        md += ["", f"Note: the PDF came out at {pages} pages. Trim a bullet before sending."]
    (folder / "README.md").write_text("\n".join(md) + "\n")

    a = entry.get("assessment", {})
    store.upsert_tracker(
        {
            "key": key,
            "company": job.company,
            "role": job.title,
            "job_id": job.job_id,
            "location": entry.get("area") or ", ".join(job.locations[:2]),
            "link": job.url,
            "verdict": a.get("verdict", ""),
            "fit_score": str(a.get("fit_score", "")),
            "kit_date": store.today(),
            "kit_folder": str(folder.relative_to(store.ROOT)),
            "status": "kit ready",
        }
    )
    return {
        "folder": folder,
        "docx": docx,
        "pdf": pdf,
        "pages": pages,
        "kit": kit,
        "links": links,
        "problems": problems,
        "job": job,
    }
