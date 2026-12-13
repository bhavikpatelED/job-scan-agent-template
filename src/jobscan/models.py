"""Shared data types."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Literal, Optional

from pydantic import BaseModel, Field


@dataclass
class Job:
    company: str
    ats: str
    job_id: str
    title: str
    url: str
    locations: list[str] = field(default_factory=list)
    remote: bool = False
    description: str = ""
    posted: str = ""
    pay_text: str = ""

    @property
    def key(self) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", self.company.lower()).strip("-")
        return f"{slug}:{self.job_id}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["key"] = self.key
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        d = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**d)


class JobAssessment(BaseModel):
    """What Claude returns for one job description."""

    hard_blockers: list[str] = Field(
        description="Rules that rule the job out completely: citizenship-only, no sponsorship, "
        "security/CJIS clearance, U.S.-person only. Quote the job's own words briefly. Empty if none."
    )
    flags: list[str] = Field(
        description="Worth knowing but not disqualifying: export license, firearms questions, heavy travel, "
        "no relocation, onsite days. Empty if none."
    )
    years_required: Optional[float] = Field(description="Minimum years of experience the job asks for, or null.")
    missing_requirements: list[str] = Field(
        description="Required (not preferred) qualifications the resume does not show, most important first. "
        "Include the years gap if any, e.g. 'asks 6+ years, has 4.4'."
    )
    matched_strengths: list[str] = Field(description="Up to 3 short phrases: where the resume matches best.")
    posted_base_min: Optional[int] = Field(description="Lowest posted US base salary in dollars per year, or null.")
    posted_base_max: Optional[int] = Field(description="Highest posted US base salary in dollars per year, or null.")
    fit_score: int = Field(description="0-100: how likely this resume, tailored, gets an interview.")
    verdict: Literal["strong", "stretch", "blocked"] = Field(
        description="strong: meets every required qualification. stretch: misses some, still worth applying. "
        "blocked: has a hard blocker."
    )
    one_line_summary: str = Field(description="One plain sentence: what the team does and why it fits or not.")
