"""Turn scan results into the daily digest (Markdown for a GitHub issue)."""
from __future__ import annotations

from typing import Optional

from . import store
from .scan import ScanResult


def area_names(cfg: dict) -> dict[str, str]:
    """Display names for the priority areas in rules.yaml (labels win, else the key capitalized)."""
    loc = cfg.get("locations", {})
    labels = loc.get("labels") or {}
    names = {a: labels.get(a) or a.replace("_", " ").title() for a in (loc.get("priority") or {})}
    names["remote"] = labels.get("remote") or "Remote (US)"
    return names


def _pay(a: dict) -> str:
    lo, hi = a.get("posted_base_min"), a.get("posted_base_max")
    if lo and hi:
        return f"${lo/1000:.0f}K–${hi/1000:.0f}K base"
    if hi:
        return f"up to ${hi/1000:.0f}K base"
    return "pay not posted"


def _line(e: dict, names: dict[str, str]) -> str:
    a = e["assessment"]
    where = names.get(e.get("area", ""), e.get("area") or ", ".join(e.get("locations", [])[:2]))
    parts = [f"**{e['company']} – [{e['title']}]({e['url']})**", where, _pay(a)]
    if a.get("fit_score") is not None:
        parts.append(f"fit {a['fit_score']}")
    out = "- " + " · ".join(parts)
    if a.get("one_line_summary"):
        out += f"\n  {a['one_line_summary']}"
    if a.get("missing_requirements"):
        out += "\n  Gaps: " + "; ".join(a["missing_requirements"][:3])
    if a.get("flags"):
        out += "\n  Flags: " + "; ".join(a["flags"][:3])
    out += f"\n  Kit: comment `/kit {e['key']}`"
    return out


def _sort_key(e: dict):
    a = e["assessment"]
    return (e.get("far_stretch", False), e.get("years_gap", 0), -(a.get("fit_score") or 0))


def build(res: ScanResult, date: str, cfg: Optional[dict] = None) -> tuple[str, str]:
    names = area_names(store.rules() if cfg is None else cfg)
    priority_label = ", ".join(names.values())
    groups = {
        ("priority", "strong"): [],
        ("priority", "stretch"): [],
        ("other_us", "strong"): [],
        ("other_us", "stretch"): [],
    }
    unscored = []
    for e in res.scored:
        v = e["assessment"].get("verdict")
        if v in ("strong", "stretch"):
            groups[(e["tier"], v)].append(e)
        else:
            unscored.append(e)
    n = len(res.scored)
    title = f"Job digest {date}: {n} new role{'s' if n != 1 else ''}"

    lines = [
        f"Checked {res.companies_checked} companies and {res.postings_seen} open postings in their application "
        f"systems. **{n} new roles** passed your rules.",
        "",
        "To get a tailored resume, referral message and recruiter message for a role, comment "
        "`/kit <id>` on this issue (you can list several ids, one per line).",
    ]
    sections = [
        (("priority", "strong"), f"{priority_label}: you meet the requirements"),
        (("priority", "stretch"), f"{priority_label}: stretch roles (smallest gap first)"),
        (("other_us", "strong"), "Other US cities: you meet the requirements"),
        (("other_us", "stretch"), "Other US cities: stretch roles"),
    ]
    for key, heading in sections:
        items = sorted(groups[key], key=_sort_key)
        if not items:
            continue
        lines += ["", f"## {heading} ({len(items)})", ""]
        lines += [_line(e, names) for e in items]
    if unscored:
        lines += ["", f"## Not scored ({len(unscored)})", ""] + [_line(e, names) for e in unscored]

    if res.skipped:
        lines += ["", "<details><summary>Left out today</summary>", ""]
        lines += [f"- {reason}: {count}" for reason, count in sorted(res.skipped.items(), key=lambda x: -x[1])]
        lines += ["", "</details>"]
    if res.not_scored:
        lines += ["", f"{res.not_scored} more new roles will be checked in the next run (daily scoring limit)."]
    if res.board_errors:
        lines += ["", "<details><summary>Boards that failed</summary>", ""]
        lines += [f"- {err}" for err in res.board_errors] + ["", "</details>"]
    return title, "\n".join(lines)
