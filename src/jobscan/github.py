"""Minimal GitHub REST helpers, using the token GitHub Actions provides."""
from __future__ import annotations

import os

import requests

API = "https://api.github.com"


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def repo() -> str:
    return os.environ["GITHUB_REPOSITORY"]


def create_issue(title: str, body: str, labels: list[str] | None = None) -> str:
    r = requests.post(
        f"{API}/repos/{repo()}/issues",
        headers=_headers(),
        json={"title": title, "body": body[:65000], "labels": labels or []},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["html_url"]


def comment(issue_number: int, body: str) -> str:
    r = requests.post(
        f"{API}/repos/{repo()}/issues/{issue_number}/comments",
        headers=_headers(),
        json={"body": body[:65000]},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["html_url"]
