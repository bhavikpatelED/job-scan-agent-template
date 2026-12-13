# Job scan agent

A personal job search assistant that runs on GitHub Actions. Every morning it checks company job boards, keeps
the roles that pass your rules, and opens a GitHub issue with the day's digest. Comment `/kit <id>` on a role
and it builds a referral kit: a tailored resume (PDF and Word), a referral message, a recruiter message,
LinkedIn search links, and a tracker row.

Everything personal lives in two files you edit:

| File | What's in it |
|---|---|
| `config/rules.yaml` | Your profile (name, tagline, visa needs), target locations, job titles, pay floor, hard rules, flags, Claude settings |
| `config/resume_base.yaml` | Your resume. Every job is scored against it and every tailored resume is built from it |

Blank templates with explanations are in [`examples/`](examples/). Your Claude API key is a GitHub secret and is
never stored in the repo.

## Set up your own copy

You need a GitHub account and a Claude API key. It takes about 15 minutes and everything is done on github.com.

1. **Make your own copy of this repo.** Click **Use this template → Create a new repository** (or **Fork**) and
   make your copy **private**, because it will hold your resume and your job tracker.
2. **Turn on Actions and Issues.** In your copy, open the **Actions** tab and enable workflows if GitHub asks.
   If you forked, also tick **Issues** in **Settings → General → Features** (forks start with Issues off, and the
   digests are posted as issues).
3. This copy already starts with blank templates and an empty history. If you ever want to start over, run
   **Actions → First-time setup (new copy) → Run workflow** and type `RESET`.
4. **Fill in your resume.** Edit `config/resume_base.yaml` on GitHub (open the file, click the pencil). Keep the
   same shape: summary, skills lines, every role with its bullets, education, and `years_experience`.
5. **Set your rules.** Edit `config/rules.yaml`:
   - `profile`: your name, a short tagline for the email subject line, whether you need visa sponsorship,
     and an optional former employer to search LinkedIn for alumni.
   - `locations.priority`: the areas you want first, each with the words that appear in job locations
     (for example `austin: [austin, round rock]`). Set `include_other_us: false` to see only those areas and remote.
   - `titles`: regex patterns for the titles you want and the ones to drop (seniority, management, intern...).
   - `pay`: the lowest posted base-pay maximum you will look at, and your total-pay target.
   - `hard_blockers` and `flags`: what removes a role completely, and what is only worth a note.
     If you need sponsorship, uncomment the sponsorship and citizenship lines.
   - `llm`: which Claude models to use (see Cost below).
6. **Add your Claude API key.** **Settings → Secrets and variables → Actions → New repository secret**, name
   `ANTHROPIC_API_KEY`. Get a key at <https://platform.claude.com/settings/keys>.
7. **Pick your schedule.** The daily scan runs at 12:00 UTC. To change it, edit the `cron` line in
   `.github/workflows/daily-scan.yml` (GitHub uses UTC; <https://crontab.guru> helps). Monthly discovery is in
   `.github/workflows/discover.yml`.
8. **Run it once by hand.** **Actions → Daily job scan → Run workflow**. The first digest shows up under
   **Issues**. To get an email for each digest, click **Watch → All activity** on your repo.
9. Optional: **edit `data/companies.yaml`** to add the companies you care about or set `enabled: false` on ones
   you don't, and run **Actions → Monthly company discovery** to add more from public H-1B filing data.

Only the repo owner's `/kit` comments build kits, so other people can't spend your API credits.

## How it works

| When | What | Code |
|---|---|---|
| Daily | Pull every open posting from each company's own application system (Greenhouse, Lever, Ashby, Workday, amazon.jobs). If a job is listed there, its apply link is live. | `ats.py` |
| | Rule filter: titles, priority areas then other US cities, posted base pay. | `filters.py`, `config/rules.yaml` |
| | Claude reads each new job description against your resume: hard blockers from your rules, years and skills gaps, flags, pay, fit score. | `llm.py` |
| | Digest issue: priority areas first, roles you meet first, then stretch roles with the smallest gap first. | `digest.py` |
| On `/kit <id>` comment | Tailored one-page resume, messages under 300 characters, LinkedIn links, tracker row. Employers, titles, dates and numbers are checked against the base resume and never changed. | `kit.py`, `resume_doc.py` |
| Monthly | Find new companies from the Department of Labor's public H-1B and green card filings: high software salaries, regular green card filings, grants stock, pays in your target range. Adds them to `data/companies.yaml` and finds their job board. | `discover.py` |

## Day to day

- **Get a kit:** comment on a digest issue:
  ```
  /kit axon:7704335003
  ```
  Several ids in one comment work too. The reply has the resume links, both messages and who to message.
  Files are saved under `kits/`. You can also run **Actions → Referral kit → Run workflow** with the ids.
- **Track outreach:** edit `data/tracker.csv` on GitHub (status, referral contact, messaged on, applied on).
- **Change the rules:** edit `config/rules.yaml`.
- **Add or remove a company:** edit `data/companies.yaml` (`enabled: false` stops scanning it).
- **Update your resume:** edit `config/resume_base.yaml`. Every kit is built from it.

## Cost

GitHub Actions is free for this (well under the 2,000 private-repo minutes a month).
Claude API: scoring uses `claude-opus-5-5` at low effort, roughly 3–4 cents per new job read. With about 30–60
new matching jobs a day that is about $1–2 a day; each kit is about 10–20 cents. To cut scoring cost by
roughly 30x, set `llm.scoring_model: claude-haiku-5-5` in `config/rules.yaml`; kits stay on Opus.
Tighter `titles` and `locations` rules also mean fewer jobs read.

## Running locally

```
pip install -e ".[dev]"
pytest
python -m jobscan init                                     # copy the templates into config/ if missing
python -m jobscan scan --dry-run --no-llm --company Axon   # print a digest, no Claude, no issue
```
