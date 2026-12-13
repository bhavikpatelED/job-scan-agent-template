"""Fast rule checks that run before Claude reads a job description."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .models import Job

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA",
    "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}
US_STATE_NAMES = [
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
    "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska",
    "nevada", "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio",
    "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
    "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming",
]
US_CITIES = [
    "new york", "nyc", "boston", "austin", "chicago", "denver", "atlanta", "los angeles", "san diego", "portland",
    "dallas", "houston", "phoenix", "salt lake", "pittsburgh", "philadelphia", "washington, d", "arlington",
    "raleigh", "durham", "nashville", "minneapolis", "detroit", "columbus", "irvine", "boulder", "cambridge",
]
NON_US = [
    "canada", "toronto", "vancouver", "montreal", "ontario", "london", "united kingdom", " uk", "ireland", "dublin",
    "india", "bengaluru", "bangalore", "hyderabad", "pune", "mumbai", "chennai", "germany", "berlin", "munich",
    "france", "paris", "netherlands", "amsterdam", "spain", "madrid", "barcelona", "poland", "warsaw", "israel",
    "tel aviv", "japan", "tokyo", "singapore", "australia", "sydney", "melbourne", "brazil", "são paulo", "sao paulo",
    "mexico", "china", "shanghai", "beijing", "korea", "seoul", "taiwan", "emea", "apac", "latam", "europe",
    "costa rica", "argentina", "colombia", "romania", "serbia", "czech", "portugal", "lisbon", "sweden", "denmark",
    "philippines", "vietnam", "malaysia", "switzerland", "zurich", "italy", "milan", "belgium",
]


@dataclass
class LocationResult:
    tier: Optional[str]  # "priority" | "other_us" | None (not US / not wanted)
    area: str = ""  # seattle / bay_area / miami / remote / other city text


class Rules:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        t = cfg["titles"]
        self.include = [re.compile(p, re.I) for p in t["include"]]
        self.exclude = [re.compile(p, re.I) for p in t["exclude"]]
        loc = cfg["locations"]
        self.priority = {area: [w.lower() for w in words] for area, words in loc["priority"].items()}
        self.remote_words = [w.lower() for w in loc["remote_words"]]
        self.include_other_us = loc.get("include_other_us", True)
        self.min_base_max = cfg["pay"]["min_posted_base_max"]

    # ---- titles
    def title_ok(self, title: str) -> bool:
        t = " ".join(title.split())
        return any(p.search(t) for p in self.include) and not any(p.search(t) for p in self.exclude)

    # ---- locations
    def _one_location(self, raw: str, remote_flag: bool) -> LocationResult:
        s = f" {raw.lower()} "
        is_remote = remote_flag or any(w in s for w in self.remote_words) or s.strip() == "remote"
        non_us = any(w in s for w in NON_US)
        for area, words in self.priority.items():
            if any(_word_in(w, s) for w in words):
                return LocationResult("priority", area)
        if is_remote and not non_us:
            return LocationResult("priority", "remote")
        if non_us:
            return LocationResult(None)
        if self.include_other_us and _looks_us(raw):
            return LocationResult("other_us", raw.strip())
        return LocationResult(None)

    def location(self, job: Job) -> LocationResult:
        best = LocationResult(None)
        for raw in job.locations or ([""] if job.remote else []):
            r = self._one_location(raw, job.remote)
            if r.tier == "priority":
                return r
            if r.tier and not best.tier:
                best = r
        return best

    # ---- pay
    def pay_too_low(self, job: Job) -> Optional[int]:
        """Return the posted base max if it is below the floor, else None."""
        lo, hi = parse_pay_range(job.pay_text + "\n" + job.description)
        if hi and hi < self.min_base_max:
            return hi
        return None


def _word_in(word: str, s: str) -> bool:
    if word.endswith(",") or " " in word:
        return word in s
    return re.search(rf"\b{re.escape(word)}\b", s) is not None


def _looks_us(raw: str) -> bool:
    s = raw.lower()
    if "united states" in s or re.search(r"\b(usa|u\.s\.|us)\b", s):
        return True
    if any(c in s for c in US_CITIES) or any(n in s for n in US_STATE_NAMES):
        return True
    return any(tok in US_STATES for tok in re.findall(r"\b[A-Z]{2}\b", raw))


_MONEY = r"\$\s?(\d{2,3}(?:,\d{3})+|\d{2,3}(?:\.\d+)?\s?[kK])"
_RANGE = re.compile(_MONEY + r"\s*(?:-|–|—|to)\s*(?:USD\s*)?" + _MONEY)


def _money(s: str) -> int:
    s = s.replace(",", "").replace(" ", "").lower()
    if s.endswith("k"):
        return int(float(s[:-1]) * 1000)
    return int(float(s))


def parse_pay_range(text: str) -> tuple[Optional[int], Optional[int]]:
    """Find yearly base ranges like '$141,000 - $225,600' or '$150K–$200K'. Returns the widest US range found."""
    lo = hi = None
    for m in _RANGE.finditer(text or ""):
        a, b = _money(m.group(1)), _money(m.group(2))
        if a < 40000 or b > 1_500_000 or b < a:
            continue  # hourly or noise
        lo = a if lo is None else min(lo, a)
        hi = b if hi is None else max(hi, b)
    return lo, hi
