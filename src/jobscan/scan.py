"""The daily scan: fetch, filter, score, and build the digest."""
from __future__ import annotations

import logging
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import ats, store
from .filters import Rules, parse_pay_range
from .models import Job

log = logging.getLogger(__name__)


@dataclass
class ScanResult:
    scored: list[dict] = field(default_factory=list)  # index entries for new jobs that passed
    skipped: dict[str, int] = field(default_factory=dict)  # reason -> count
    board_errors: list[str] = field(default_factory=list)
    companies_checked: int = 0
    postings_seen: int = 0
    not_scored: int = 0  # new jobs left for the next run because of the per-run cap


def _skip(res: ScanResult, reason: str) -> None:
    res.skipped[reason] = res.skipped.get(reason, 0) + 1


def fetch_all(companies: list[dict], rules: Rules, workers: int = 8) -> tuple[list[Job], list[str]]:
    jobs: list[Job] = []
    errors: list[str] = []

    def one(c: dict):
        try:
            return c, ats.fetch_company(c, title_ok=rules.title_ok), None
        except Exception as e:  # noqa: BLE001 - report every failure in the digest
            return c, [], f"{c['name']} ({c['ats']}): {type(e).__name__}: {str(e)[:120]}"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for c, got, err in pool.map(one, companies):
            if err:
                errors.append(err)
                log.warning(err)
            jobs.extend(got)
    return jobs, errors


def run(use_llm: bool = True, only: list[str] | None = None) -> ScanResult:
    cfg = store.rules()
    rules = Rules(cfg)
    resume = store.resume()
    companies = [c for c in store.companies() if c.get("enabled", True)]
    if only:
        wanted = {o.lower() for o in only}
        companies = [c for c in companies if c["name"].lower() in wanted]

    res = ScanResult(companies_checked=len(companies))
    jobs, res.board_errors = fetch_all(companies, rules)
    res.postings_seen = len(jobs)

    seen = store.load_seen()
    index = store.load_index()
    today = store.today()

    candidates: list[tuple[Job, object]] = []
    for job in jobs:
        if job.key in seen:
            continue
        if not rules.title_ok(job.title):
            _skip(res, "title not a fit")
            seen[job.key] = today
            continue
        loc = rules.location(job)
        if not loc.tier:
            _skip(res, "outside the US or unwanted location")
            seen[job.key] = today
            continue
        low = rules.pay_too_low(job)
        if low:
            _skip(res, "posted base pay too low")
            seen[job.key] = today
            continue
        candidates.append((job, loc))

    llm_cfg = cfg["llm"]
    cap = llm_cfg.get("max_jobs_scored_per_run", 120)
    # Priority locations first, and companies take turns, so the daily cap never fills up with one company.
    candidates = _interleave(candidates)
    res.not_scored = max(0, len(candidates) - cap)
    candidates = candidates[:cap]

    if use_llm and candidates and not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Add it under Settings > Secrets and variables > Actions > "
            "Repository secrets, with exactly that name."
        )

    system = None
    if use_llm and candidates:
        from . import llm

        system = llm.scoring_system(resume, cfg)

    def assess(item):
        job, loc = item
        entry = {
            **job.to_dict(),
            "tier": loc.tier,
            "area": loc.area,
            "first_seen": today,
        }
        if not use_llm:
            lo, hi = parse_pay_range(job.pay_text + "\n" + job.description)
            entry["assessment"] = {"verdict": "unscored", "posted_base_min": lo, "posted_base_max": hi}
            return entry
        from . import llm

        try:
            a = llm.score_job(job, system, llm_cfg)
            entry["assessment"] = a.model_dump()
        except Exception as e:  # noqa: BLE001
            log.warning("scoring failed for %s: %s", job.key, e)
            entry["assessment"] = {"verdict": "error", "error": str(e)[:200]}
        return entry

    with ThreadPoolExecutor(max_workers=4) as pool:
        entries = list(pool.map(assess, candidates))

    max_gap = cfg.get("stretch", {}).get("max_years_gap_to_show", 4)
    years_have = float(resume.get("years_experience", 4))
    for e in entries:
        a = e["assessment"]
        v = a.get("verdict")
        if v == "error":
            continue  # not marked seen: retried tomorrow
        seen[e["key"]] = today
        if v == "blocked":
            _skip(res, "hard rule (citizenship, clearance or no sponsorship)")
            continue
        hi = a.get("posted_base_max")
        if hi and hi < rules.min_base_max:
            _skip(res, "posted base pay too low")
            continue
        yr = a.get("years_required")
        e["years_gap"] = max(0.0, (yr or 0) - years_have)
        e["far_stretch"] = e["years_gap"] > max_gap
        index[e["key"]] = e
        res.scored.append(e)

    store.save_seen(seen)
    store.save_index(index)
    return res


def _interleave(candidates: list) -> list:
    out = []
    for tier in ("priority", "other_us"):
        by_company: dict[str, list] = defaultdict(list)
        for jl in candidates:
            if jl[1].tier == tier:
                by_company[jl[0].company].append(jl)
        queues = list(by_company.values())
        while queues:
            for q in list(queues):
                out.append(q.pop(0))
                if not q:
                    queues.remove(q)
    return out
