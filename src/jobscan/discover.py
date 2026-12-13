"""Monthly discovery: find companies worth scanning without a hand-made list.

1. Download the Department of Labor's public H-1B (LCA) and green card (PERM) disclosure files.
2. Keep employers that filed many software-engineer H-1Bs at high salaries and also file green cards.
3. Ask Claude, once per new company, whether it grants stock and pays in the target range from rules.yaml.
4. Guess the company's Greenhouse / Lever / Ashby board name and keep the ones that exist.
New companies are appended to data/companies.yaml; hand edits there are never overwritten.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import statistics
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Iterator, Optional

import requests
import yaml
from pydantic import BaseModel, Field

from . import ats, store

log = logging.getLogger(__name__)

DOL_PAGE = "https://www.dol.gov/agencies/eta/foreign-labor/performance"
DOL_FILES = "https://www.dol.gov/sites/dolgov/files/ETA/oflc/pdfs/"
BROWSER_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"}
SOFTWARE_SOC = ("15-1252", "15-1132", "15-1133", "15-1253", "15-1299.08")
SUFFIXES = re.compile(
    r"[,.]?\s+(inc|incorporated|llc|l\.l\.c|corp|corporation|co|company|ltd|limited|lp|llp|plc|pbc|holdings?|"
    r"technologies|technology|services|usa|us|america|labs?|group|software|systems)\.?$",
    re.I,
)


# ------------------------------------------------------------------ DOL files
def latest_disclosure_urls(kind: str) -> list[str]:
    """Newest-first URLs for kind 'LCA' or 'PERM'. Reads the DOL page, falls back to the usual naming pattern."""
    urls: list[str] = []
    try:
        page = requests.get(DOL_PAGE, headers=BROWSER_UA, timeout=60).text
        found = re.findall(rf'href="([^"]*{kind}_Disclosure_Data_FY(\d{{4}})(?:_Q(\d))?\.xlsx)"', page, re.I)
        found.sort(key=lambda m: (int(m[1]), int(m[2] or 4)), reverse=True)
        for href, *_ in found:
            urls.append(href if href.startswith("http") else "https://www.dol.gov" + href)
    except requests.RequestException as e:
        log.warning("could not read DOL page: %s", e)
    year = dt.date.today().year + (1 if dt.date.today().month >= 10 else 0)
    for fy in (year, year - 1):
        for q in (4, 3, 2, 1):
            urls.append(f"{DOL_FILES}{kind}_Disclosure_Data_FY{fy}_Q{q}.xlsx")
    return list(dict.fromkeys(urls))


def download_first(urls: list[str], dest: Path) -> Optional[str]:
    for url in urls:
        try:
            with requests.get(url, headers=BROWSER_UA, timeout=600, stream=True) as r:
                if r.status_code != 200:
                    continue
                with dest.open("wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
            log.info("downloaded %s", url)
            return url
        except requests.RequestException as e:
            log.warning("download failed %s: %s", url, e)
    return None


def iter_rows(xlsx: Path) -> Iterator[dict]:
    from openpyxl import load_workbook

    wb = load_workbook(xlsx, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = [str(h or "").strip().upper() for h in next(rows)]
    for row in rows:
        yield dict(zip(header, row))


def yearly(amount, unit) -> Optional[float]:
    try:
        a = float(str(amount).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return None
    u = str(unit or "Year").lower()
    return a * {"hour": 2080, "week": 52, "bi-weekly": 26, "month": 12}.get(u, 1)


def normalize(name: str) -> str:
    n = " ".join(str(name or "").replace("&amp;", "&").split())
    prev = None
    while prev != n:
        prev, n = n, SUFFIXES.sub("", n).strip(" ,.")
    return n


def aggregate_lca(rows: Iterator[dict], min_wage: float) -> dict[str, dict]:
    out: dict[str, dict] = defaultdict(lambda: {"filings": 0, "wages": [], "names": defaultdict(int)})
    for r in rows:
        if not str(r.get("CASE_STATUS", "")).lower().startswith("certified"):
            continue
        if not str(r.get("SOC_CODE", "")).startswith(SOFTWARE_SOC):
            continue
        w = yearly(r.get("WAGE_RATE_OF_PAY_FROM"), r.get("WAGE_UNIT_OF_PAY"))
        if not w or w < min_wage:
            continue
        raw = r.get("EMPLOYER_NAME", "")
        key = normalize(raw).lower()
        if not key:
            continue
        e = out[key]
        e["filings"] += 1
        e["wages"].append(w)
        e["names"][normalize(raw)] += 1
    return out


def aggregate_perm(rows: Iterator[dict]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        name = r.get("EMPLOYER_NAME") or r.get("EMP_BUSINESS_NAME") or ""
        status = str(r.get("CASE_STATUS", "")).lower()
        if "certified" in status:
            counts[normalize(name).lower()] += 1
    return counts


# ------------------------------------------------------------------ company checks
class CompanyCheck(BaseModel):
    name: str
    grants_stock: bool = Field(description="True if software engineers get RSUs or stock options.")
    is_staffing_or_consulting: bool = Field(description="True for IT staffing, outsourcing or consulting firms.")
    est_total_comp_mid_level: Optional[int] = Field(
        description="Typical yearly total pay (base+bonus+stock) for a software engineer at the experience level "
        "given in the instructions, in dollars, from what you know (e.g. Levels.fyi). Null if unknown."
    )
    confidence: str = Field(description="high, medium or low")
    careers_board_guess: Optional[str] = Field(
        description="Your best guess at the company's Greenhouse/Lever/Ashby board name, e.g. 'stripe'. Null if unsure."
    )


class CompanyChecks(BaseModel):
    companies: list[CompanyCheck]


def check_companies(names: list[str], llm_cfg: dict, years: float = 4.5) -> list[CompanyCheck]:
    from . import llm

    system = [
        {
            "type": "text",
            "text": "You know US tech employers. For each company name, give your best knowledge. "
            f"Estimate pay for a software engineer with about {years:g} years of experience. "
            "Be honest about uncertainty: use confidence 'low' and null values rather than guessing.",
        }
    ]
    results: list[CompanyCheck] = []
    for i in range(0, len(names), 40):
        batch = names[i : i + 40]
        out = llm.parse(llm_cfg["model"], "low", system, "Companies:\n" + "\n".join(batch), CompanyChecks)
        results.extend(out.companies)
    return results


def board_candidates(name: str, guess: Optional[str]) -> list[str]:
    base = normalize(name).lower()
    words = re.sub(r"[^a-z0-9 ]", "", base).split()
    cands = [guess] if guess else []
    if words:
        cands += ["".join(words), "-".join(words), words[0], "".join(words) + "inc", "".join(words) + "hq"]
    return [c for c in dict.fromkeys(cands) if c]


def find_board(name: str, guess: Optional[str]) -> Optional[tuple[str, str]]:
    for slug in board_candidates(name, guess):
        for system in ("greenhouse", "ashby", "lever"):
            if ats.board_has_jobs(system, slug) > 0:
                return system, slug
    return None


# ------------------------------------------------------------------ main
def run(min_wage: float = 150000, min_filings: int = 15, min_median: float = 165000, min_perm: int = 3,
        max_new: int = 150, lca_file: Optional[Path] = None, perm_file: Optional[Path] = None) -> dict:
    cfg = store.rules()
    tmp = Path(tempfile.mkdtemp())
    report: dict = {"date": store.today()}

    lca_path = lca_file or tmp / "lca.xlsx"
    if not lca_file:
        report["lca_source"] = download_first(latest_disclosure_urls("LCA"), lca_path)
        if not report["lca_source"]:
            raise RuntimeError("Could not download the H-1B (LCA) disclosure file from dol.gov.")
    lca = aggregate_lca(iter_rows(lca_path), min_wage)

    perm_counts: dict[str, int] = {}
    perm_path = perm_file or tmp / "perm.xlsx"
    if perm_file or download_first(latest_disclosure_urls("PERM"), perm_path):
        perm_counts = aggregate_perm(iter_rows(perm_path))
        report["perm_used"] = True
    else:
        log.warning("PERM file unavailable; skipping the green card check this month")

    existing = store.companies()
    known = {normalize(c["name"]).lower() for c in existing}
    known |= {normalize(c.get("lca_name", "")).lower() for c in existing if c.get("lca_name")}
    rejected = set(store.load_yaml(store.DATA / "discovery_rejected.yaml").get("rejected", [])) \
        if (store.DATA / "discovery_rejected.yaml").exists() else set()

    shortlist = []
    for key, e in lca.items():
        if key in known or key in rejected or e["filings"] < min_filings:
            continue
        med = statistics.median(e["wages"])
        if med < min_median:
            continue
        if perm_counts and perm_counts.get(key, 0) < min_perm:
            continue
        display = max(e["names"].items(), key=lambda x: x[1])[0]
        shortlist.append({"key": key, "name": display, "filings": e["filings"], "median": int(med),
                          "perm": perm_counts.get(key)})
    shortlist.sort(key=lambda s: -s["filings"])
    shortlist = shortlist[:max_new]
    report["shortlist"] = len(shortlist)

    checks = {c.name.lower(): c for c in check_companies([s["name"] for s in shortlist], cfg["llm"],
                                                store.resume().get("years_experience", 4.5))} \
        if shortlist else {}
    target_min = cfg["pay"]["target_total_min"]
    added, no_board, newly_rejected = [], [], []
    for s in shortlist:
        c = checks.get(s["name"].lower())
        if c and (c.is_staffing_or_consulting or not c.grants_stock or
                  (c.est_total_comp_mid_level and c.est_total_comp_mid_level < target_min * 0.9)):
            newly_rejected.append(s["key"])
            continue
        found = find_board(s["name"], c.careers_board_guess if c else None)
        entry = {
            "name": s["name"],
            "lca_name": s["key"],
            "source": "discovered",
            "h1b_software_filings": s["filings"],
            "h1b_median_wage": s["median"],
            "perm_filings": s["perm"],
            "est_total_comp": c.est_total_comp_mid_level if c else None,
            "stock_check_confidence": c.confidence if c else "unchecked",
            "added": store.today(),
        }
        if found:
            entry.update({"ats": found[0], "board": found[1], "enabled": True})
            added.append(entry)
        else:
            entry.update({"ats": "unknown", "enabled": False})
            no_board.append(entry)

    _append_companies(added + no_board)
    if newly_rejected:
        path = store.DATA / "discovery_rejected.yaml"
        path.write_text(yaml.safe_dump({"rejected": sorted(rejected | set(newly_rejected))}))
    report.update(added=[a["name"] for a in added], no_board=[n["name"] for n in no_board],
                  rejected=len(newly_rejected))
    return report


def _append_companies(new: list[dict]) -> None:
    """Append entries as YAML text so the hand-written comments in the file stay put."""
    if not new:
        return
    lines = [f"\n  # Discovered {store.today()}"]
    for e in new:
        clean = {k: v for k, v in e.items() if v is not None}
        lines.append("  - " + yaml.safe_dump(clean, default_flow_style=True, sort_keys=False, width=1000).strip())
    with store.COMPANIES.open("a") as f:
        f.write("\n".join(lines) + "\n")
