"""Command line: python -m jobscan {scan,kit,discover,init}."""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys

from . import store


def cmd_scan(args) -> int:
    from . import digest, scan

    res = scan.run(use_llm=not args.no_llm, only=args.company)
    title, body = digest.build(res, store.today(), store.rules())
    if args.dry_run or not os.environ.get("GITHUB_TOKEN"):
        print(title)
        print(body)
        return 0
    if res.scored or res.board_errors:
        from . import github

        print(github.create_issue(title, body, labels=["digest"]))
    else:
        print("No new roles today; no issue created.")
    return 0


def cmd_kit(args) -> int:
    from . import kit

    keys = list(args.keys)
    if args.from_comment:
        if args.from_comment.lstrip().startswith("/kit"):
            keys += re.findall(r"`?([a-z0-9-]+:[A-Za-z0-9_.-]+)`?", args.from_comment)
    keys = list(dict.fromkeys(keys))
    if not keys:
        print("No /kit ids found.")
        return 1

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    replies = []
    built = 0
    for key in keys:
        try:
            out = kit.build(key)
        except Exception as e:  # noqa: BLE001 - report back on the issue
            replies.append(f"### `{key}`\nCould not build this kit: {e}")
            continue
        built += 1
        k, job = out["kit"], out["job"]
        rel = out["folder"].relative_to(store.ROOT)
        base = f"https://github.com/{repo}/blob/{branch}/{rel}"
        files = [f"[Word]({base}/{out['docx'].name})"]
        if out["pdf"]:
            files.insert(0, f"[PDF]({base}/{out['pdf'].name})")
        part = [
            f"### {job.company} – {job.title} ({job.job_id})",
            f"Resume: {' · '.join(files)} · [full kit]({base}/README.md) · [apply]({job.url})",
            "",
            f"**Subject:** {k.subject_line}",
            "",
            f"**Referral message** ({len(k.referral_message)} chars):",
            f"> {k.referral_message}",
            "",
            f"**Recruiter message** ({len(k.recruiter_message)} chars, after you apply):",
            f"> {k.recruiter_message}",
            "",
            "**Who to message:** " + " · ".join(f"[{l}]({u})" for l, u in out["links"].items()),
            "",
            "**Added to resume / brush up on:** " + "; ".join(k.interview_prep[:5]),
        ]
        if out["problems"]:
            part += ["", "**Check by hand:** " + " ".join(out["problems"])]
        if out["pages"] and out["pages"] > 1:
            part += ["", f"**Note:** PDF is {out['pages']} pages; trim a bullet before sending."]
        replies.append("\n".join(part))

    body = "\n\n---\n\n".join(replies)
    if built:
        body += "\n\nAdded to `data/tracker.csv`. Wait for the referral before you apply."
    if args.issue and os.environ.get("GITHUB_TOKEN"):
        from . import github

        github.comment(args.issue, body)
    print(body)
    return 0


def cmd_discover(args) -> int:
    from . import discover

    report = discover.run(min_filings=args.min_filings, max_new=args.max_new)
    print(json.dumps(report, indent=1))
    if os.environ.get("GITHUB_TOKEN") and (report.get("added") or report.get("no_board")):
        from . import github

        body = [f"Monthly company discovery from the H-1B and green card filing data ({report.get('lca_source')}).", ""]
        body += [f"**Added and now scanned daily ({len(report['added'])}):** " + (", ".join(report["added"]) or "none")]
        if report["no_board"]:
            body += ["", f"**Found but job board unknown ({len(report['no_board'])}).** They are in "
                     "`data/companies.yaml` with `enabled: false`. Add their board details to scan them: "
                     + ", ".join(report["no_board"])]
        body += ["", f"Left out {report['rejected']} as staffing firms, no stock, or pay under range."]
        github.create_issue(f"New companies {store.today()}", "\n".join(body), labels=["discovery"])
    return 0


def cmd_init(args) -> int:
    for line in store.init_new_user(force=args.force, reset_data=not args.keep_data):
        print(line)
    print("Next: edit config/rules.yaml and config/resume_base.yaml, then add the ANTHROPIC_API_KEY secret.")
    return 0


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="jobscan")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="fetch, filter, score, and post the digest")
    s.add_argument("--dry-run", action="store_true", help="print the digest instead of opening an issue")
    s.add_argument("--no-llm", action="store_true", help="skip Claude scoring (rules only)")
    s.add_argument("--company", action="append", help="only scan this company (repeatable)")
    s.set_defaults(fn=cmd_scan)

    k = sub.add_parser("kit", help="build referral kits for job ids from a digest")
    k.add_argument("keys", nargs="*")
    k.add_argument("--from-comment", default="", help="issue comment text containing /kit lines")
    k.add_argument("--issue", type=int, help="issue number to reply on")
    k.set_defaults(fn=cmd_kit)

    d = sub.add_parser("discover", help="monthly: add companies from H-1B / green card data")
    d.add_argument("--min-filings", type=int, default=15)
    d.add_argument("--max-new", type=int, default=150)
    d.set_defaults(fn=cmd_discover)

    i = sub.add_parser("init", help="set up a fresh copy: template config files and empty job history")
    i.add_argument("--force", action="store_true", help="overwrite existing config files with the templates")
    i.add_argument("--keep-data", action="store_true", help="keep data/ history and kits/")
    i.set_defaults(fn=cmd_init)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
