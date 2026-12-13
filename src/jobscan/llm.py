"""Claude calls: score a job against the resume and rules, and write referral kits."""
from __future__ import annotations

import json
import logging
from typing import Optional, Type, TypeVar

import anthropic
import yaml
from pydantic import BaseModel

from .models import Job, JobAssessment

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

_client: Optional[anthropic.Anthropic] = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


class RefusedError(RuntimeError):
    pass


def parse(model: str, effort: str, system: list[dict], user: str, schema: Type[T], max_tokens: int = 16000) -> T:
    # Stream so large max_tokens never hits the SDK's 10-minute non-streaming limit.
    with client().messages.stream(
        model=model,
        max_tokens=max_tokens,
        system=system,
        thinking={"type": "adaptive"},
        output_config={"effort": effort},
        messages=[{"role": "user", "content": user}],
        output_format=schema,
    ) as stream:
        resp = stream.get_final_message()
    if resp.stop_reason == "refusal":
        raise RefusedError(str(getattr(resp, "stop_details", "")))
    if resp.parsed_output is None:
        raise RuntimeError(f"no structured output (stop_reason={resp.stop_reason})")
    return resp.parsed_output


# ------------------------------------------------------------------ scoring
SCORING_INSTRUCTIONS = """You screen job postings for one candidate, {name}. You get their resume and their rules, then one job posting.
Read the posting carefully and fill in the assessment.

How to judge:
- hard_blockers: only when the posting itself says something listed under hard_blockers in the rules.{sponsorship}
  Generic EEO text is not a blocker.
- Items listed under flags in the rules are flags, not blockers.
- missing_requirements: only required ("minimum", "basic", "must have") items, not "preferred" or "nice to have".
  Compare years against their {years} years of full-time experience. Skills listed on the resume count as met.
- verdict: "blocked" if any hard blocker; "strong" if nothing required is missing; otherwise "stretch".
  Stretch roles are wanted: the resume will be tailored for them.
- fit_score: how likely a tailored version of this resume gets an interview. Years gaps of 1-2 years with a
  strong stack match are still 55-75. A different core stack from the resume's is under 40.
- Salaries: only US base salary ranges stated in the posting. Null if none.
Be concise. Do not invent facts that are not in the posting."""


def scoring_system(resume: dict, rules: dict) -> list[dict]:
    from .store import profile

    prof = profile(rules, resume)
    need = prof["needs_sponsorship"]
    sponsorship = (f"\n  The candidate needs {need}, so \"no sponsorship\" or citizens-only wording is a blocker." if need else "")
    text = (
        SCORING_INSTRUCTIONS.format(name=prof["name"], years=resume.get("years_experience", 4), sponsorship=sponsorship)
        + "\n\n<resume>\n"
        + yaml.safe_dump(resume, sort_keys=False, allow_unicode=True)
        + "</resume>\n\n<rules>\n"
        + yaml.safe_dump(
            {k: rules[k] for k in ("hard_blockers", "flags", "pay", "stretch") if k in rules},
            sort_keys=False, allow_unicode=True,
        )
        + "</rules>"
    )
    # Same system prompt for every job in a run, so it is cached after the first call.
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def score_job(job: Job, system: list[dict], llm_cfg: dict) -> JobAssessment:
    desc = job.description[:40000]
    user = (
        f"<job>\nCompany: {job.company}\nTitle: {job.title}\nLocations: {', '.join(job.locations)}\n"
        f"Posted pay: {job.pay_text or 'see description'}\n\n{desc}\n</job>"
    )
    model = llm_cfg.get("scoring_model") or llm_cfg["model"]
    return parse(model, llm_cfg.get("scoring_effort", "low"), system, user, JobAssessment, max_tokens=8000)


# ------------------------------------------------------------------ kits
class TailoredRole(BaseModel):
    company: str
    title: str
    dates: str
    location: str
    bullets: list[str]


class SkillLine(BaseModel):
    category: str
    value: str


class Kit(BaseModel):
    summary: str
    skills: list[SkillLine]
    experience: list[TailoredRole]
    changes_made: list[str]
    interview_prep: list[str]
    subject_line: str
    referral_message: str
    recruiter_message: str


KIT_INSTRUCTIONS = """You tailor {name}'s one-page resume and write their outreach for one job. Follow every rule.

Resume rules:
- Keep the resume's format and sections. Return the summary, the skills lines (same category names, in the best
  order for this job), and every role with its bullets.
- NEVER change employers, job titles, dates, locations, or any number or metric. Never add a role.
  Total years of experience stay as they are.
- DO tailor fully: put the job's key programming languages, frameworks and tools into the skills lines (the
  candidate will defend them in interviews), rewrite the summary for this role, reorder bullets so the most
  relevant come first, and reword bullets in the job's own terms, keeping each bullet's facts and numbers.
- It must still fit on one page: keep the same number of bullets per role or fewer, each about the same length.
- changes_made: short list of what you changed, naming every skill you added that was not on the base resume.
- interview_prep: 3-5 topics to brush up on, starting with every added skill.{extra}

Message rules:
- subject_line exactly: "<Role title> (<Job ID>) – {signature}"
- referral_message: for an engineer on the team. Formal. Starts "Hello [Name],". Names the role and Job ID,
  one line on why the candidate fits, asks "Would you consider referring me?", says they are also open to other
  roles, ends "Thank you." Under 300 characters total.
- recruiter_message: sent after applying. Formal. Starts "Hello [Name], I applied for". Names role and Job ID,
  one line of fit, welcomes a conversation about this or other roles, ends "Thank you." Under 300 characters."""


def kit_instructions(prof: dict) -> str:
    extra = "".join(f"\n- {r}" for r in prof.get("kit_extra_rules", []))
    signature = prof["name"] + (f", {prof['tagline']}" if prof.get("tagline") else "")
    return KIT_INSTRUCTIONS.format(name=prof["name"], extra=extra, signature=signature)


def write_kit(job: Job, resume: dict, llm_cfg: dict, assessment: Optional[dict] = None, feedback: str = "",
              profile: Optional[dict] = None) -> Kit:
    prof = profile or {"name": resume.get("name") or "the candidate", "kit_extra_rules": []}
    system = [
        {
            "type": "text",
            "text": kit_instructions(prof)
            + "\n\n<base_resume>\n"
            + yaml.safe_dump(resume, sort_keys=False, allow_unicode=True)
            + "</base_resume>",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    user = (
        f"<job>\nCompany: {job.company}\nTitle: {job.title}\nJob ID: {job.job_id}\nLink: {job.url}\n"
        f"Locations: {', '.join(job.locations)}\n\n{job.description[:40000]}\n</job>"
    )
    if assessment:
        user += "\n\n<screening>\n" + json.dumps(assessment, indent=1) + "\n</screening>"
    if feedback:
        user += "\n\nFix these problems from your last attempt: " + feedback
    model = llm_cfg.get("kit_model") or llm_cfg["model"]
    return parse(model, llm_cfg.get("kit_effort", "high"), system, user, Kit, max_tokens=32000)
