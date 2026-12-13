"""Fetch open postings straight from each company's application system.

A posting returned here is live in the system you actually apply through, which is the
check that the career-site page alone can't give (career sites keep closed jobs up).
"""
from __future__ import annotations

import html
import logging
import re
import time
from typing import Callable, Iterable

import requests

from .models import Job

log = logging.getLogger(__name__)

UA = {"User-Agent": "job-scan-agent/1.0 (personal job search)"}
TIMEOUT = 30
SEARCH_TERMS = ["software engineer", "software developer", "full stack", "backend"]


BROWSER = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36",
    "Accept": "application/json",
    "Accept-Language": "en-US",
}


def _request(method: str, url: str, headers: dict, tries: int = 4, **kw) -> requests.Response:
    """Retry rate limits and server errors with backoff (Workday answers 429 when hit quickly)."""
    for attempt in range(tries):
        r = requests.request(method, url, headers=headers, timeout=TIMEOUT, **kw)
        if r.status_code in (429, 500, 502, 503, 504) and attempt < tries - 1:
            wait = r.headers.get("Retry-After")
            time.sleep(float(wait) if wait and wait.isdigit() else 3 * 2**attempt)
            continue
        r.raise_for_status()
        return r
    return r


def _get(url: str, **kw) -> requests.Response:
    return _request("GET", url, UA, **kw)


def _wd_get(url: str) -> requests.Response:
    return _request("GET", url, BROWSER)


def _post(url: str, json: dict) -> requests.Response:
    return _request("POST", url, {**BROWSER, "Content-Type": "application/json"}, json=json)


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")


def html_to_text(s: str) -> str:
    if not s:
        return ""
    s = html.unescape(s)  # Greenhouse double-escapes
    s = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", s)
    s = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", s)
    s = _TAG.sub("", html.unescape(s))
    s = _WS.sub(" ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    return s.strip()


# ---------------------------------------------------------------- Greenhouse
def fetch_greenhouse(company: dict) -> list[Job]:
    board = company["board"]
    data = _get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs", params={"content": "true"}).json()
    jobs = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        offices = [o.get("location") or o.get("name", "") for o in j.get("offices", []) if o]
        locations = [x for x in [loc, *offices] if x]
        jobs.append(
            Job(
                company=company["name"],
                ats="greenhouse",
                job_id=str(j["id"]),
                title=j.get("title", "").strip(),
                url=j.get("absolute_url", ""),
                locations=list(dict.fromkeys(locations)),
                remote="remote" in loc.lower(),
                description=html_to_text(j.get("content", "")),
                posted=(j.get("first_published") or j.get("updated_at") or "")[:10],
            )
        )
    return jobs


# ---------------------------------------------------------------- Lever
def fetch_lever(company: dict) -> list[Job]:
    board = company["board"]
    data = _get(f"https://api.lever.co/v0/postings/{board}", params={"mode": "json"}).json()
    jobs = []
    for j in data:
        cats = j.get("categories") or {}
        locs = cats.get("allLocations") or [cats.get("location", "")]
        desc_parts = [j.get("descriptionPlain", "")]
        for lst in j.get("lists", []) or []:
            desc_parts.append(lst.get("text", "") + "\n" + html_to_text(lst.get("content", "")))
        desc_parts.append(j.get("additionalPlain", ""))
        pay = ""
        sr = j.get("salaryRange")
        if sr and sr.get("min"):
            pay = f"${sr['min']:,}-${sr.get('max', sr['min']):,} {sr.get('interval', '')}".strip()
        created = j.get("createdAt")
        jobs.append(
            Job(
                company=company["name"],
                ats="lever",
                job_id=j["id"],
                title=j.get("text", "").strip(),
                url=j.get("hostedUrl", ""),
                locations=[x for x in locs if x],
                remote=(j.get("workplaceType") == "remote"),
                description="\n\n".join(p for p in desc_parts if p),
                posted=time.strftime("%Y-%m-%d", time.gmtime(created / 1000)) if created else "",
                pay_text=pay,
            )
        )
    return jobs


# ---------------------------------------------------------------- Ashby
def fetch_ashby(company: dict) -> list[Job]:
    board = company["board"]
    data = _get(
        f"https://api.ashbyhq.com/posting-api/job-board/{board}", params={"includeCompensation": "true"}
    ).json()
    jobs = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")] + [
            (s.get("location") if isinstance(s, dict) else str(s)) for s in j.get("secondaryLocations", []) or []
        ]
        comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        jobs.append(
            Job(
                company=company["name"],
                ats="ashby",
                job_id=j.get("id", ""),
                title=j.get("title", "").strip(),
                url=j.get("jobUrl") or j.get("applyUrl", ""),
                locations=[x for x in locs if x],
                remote=bool(j.get("isRemote")),
                description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", "")),
                posted=(j.get("publishedAt") or "")[:10],
                pay_text=comp,
            )
        )
    return jobs


# ---------------------------------------------------------------- Workday
def _workday_base(company: dict) -> tuple[str, str]:
    t, wd, site = company["tenant"], company["wd"], company["site"]
    host = f"https://{t}.{wd}.myworkdayjobs.com"
    return host, f"{host}/wday/cxs/{t}/{site}"


def fetch_workday(company: dict, title_ok: Callable[[str], bool] | None = None, max_details: int = 80) -> list[Job]:
    """Workday has no bulk export, so search a few terms, then open matching postings for details."""
    host, api = _workday_base(company)
    seen: dict[str, dict] = {}
    for term in SEARCH_TERMS:
        offset = 0
        while offset < 400:
            data = _post(f"{api}/jobs", {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term}).json()
            posts = data.get("jobPostings", [])
            for p in posts:
                path = p.get("externalPath")
                if path and path not in seen:
                    seen[path] = p
            offset += 20
            time.sleep(0.5)
            if offset >= data.get("total", 0) or not posts:
                break
    jobs = []
    for path, p in seen.items():
        title = p.get("title", "").strip()
        if title_ok and not title_ok(title):
            continue
        if len(jobs) >= max_details:
            break
        try:
            info = _wd_get(f"{api}{path}").json().get("jobPostingInfo", {})
            time.sleep(0.3)
        except requests.RequestException as e:
            log.warning("workday detail failed %s: %s", path, e)
            continue
        locs = [info.get("location", "")] + list(info.get("additionalLocations", []) or [])
        req_id = info.get("jobReqId") or path.rsplit("_", 1)[-1]
        jobs.append(
            Job(
                company=company["name"],
                ats="workday",
                job_id=str(req_id),
                title=info.get("title", title),
                url=info.get("externalUrl") or f"{host}/{company['site']}{path}",
                locations=[x for x in locs if x],
                remote="remote" in (info.get("remoteType", "") or "").lower(),
                description=html_to_text(info.get("jobDescription", "")),
                posted=info.get("startDate", "") or p.get("postedOn", ""),
            )
        )
    return jobs


# ---------------------------------------------------------------- Amazon
def fetch_amazon(company: dict, title_ok: Callable[[str], bool] | None = None, limit: int = 500) -> list[Job]:
    jobs, offset = [], 0
    while offset < limit:
        data = _get(
            "https://www.amazon.jobs/en/search.json",
            params={
                "base_query": "software development engineer",
                "country": "USA",
                "result_limit": 100,
                "offset": offset,
                "sort": "recent",
            },
        ).json()
        batch = data.get("jobs", [])
        for j in batch:
            title = j.get("title", "").strip()
            if title_ok and not title_ok(title):
                continue
            desc = "\n\n".join(
                [
                    html_to_text(j.get("description", "")),
                    "BASIC QUALIFICATIONS\n" + html_to_text(j.get("basic_qualifications", "")),
                    "PREFERRED QUALIFICATIONS\n" + html_to_text(j.get("preferred_qualifications", "")),
                ]
            )
            jobs.append(
                Job(
                    company="Amazon",
                    ats="amazon",
                    job_id=str(j.get("id_icims") or j.get("id")),
                    title=title,
                    url="https://www.amazon.jobs" + j.get("job_path", ""),
                    locations=[j.get("normalized_location") or j.get("location", "")],
                    remote="virtual" in (j.get("location", "") or "").lower(),
                    description=desc,
                    posted=j.get("posted_date", ""),
                )
            )
        offset += 100
        if len(batch) < 100:
            break
    return jobs


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "workday": fetch_workday,
    "amazon": fetch_amazon,
}


def fetch_company(company: dict, title_ok: Callable[[str], bool] | None = None) -> list[Job]:
    fn = FETCHERS[company["ats"]]
    if company["ats"] in ("workday", "amazon"):
        return fn(company, title_ok=title_ok)
    return fn(company)


def board_has_jobs(ats: str, board: str) -> int:
    """Used by discovery: how many postings a guessed board name has (0 if it doesn't exist)."""
    try:
        if ats == "greenhouse":
            return len(_get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs").json().get("jobs", []))
        if ats == "lever":
            return len(_get(f"https://api.lever.co/v0/postings/{board}", params={"mode": "json"}).json())
        if ats == "ashby":
            return len(_get(f"https://api.ashbyhq.com/posting-api/job-board/{board}").json().get("jobs", []))
    except (requests.RequestException, ValueError):
        return 0
    return 0
