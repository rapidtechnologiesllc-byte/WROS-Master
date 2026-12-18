"""Mirror each in-app reported issue to a GitHub issue, so the team works it where code is tracked.

HRMS keeps the issue log (the reporter's view and triage). This adds one GitHub issue per report and keeps the
HRMS ticket in its title, so the two can be matched. Only the report text, the screen and the severity go to
GitHub: never the reporter's name or email, the page address or the failed calls from the session, because those
can carry candidate or employee data.
"""
import logging
from typing import Optional

import requests

from app.core.config import settings

logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
TIMEOUT_SECONDS = 10


def _body(ticket: str, screen: str, description: str, severity: str, blocking: bool, issue_type: str) -> str:
    return (
        f"Reported in HRMS as **{ticket}**.\n\n"
        f"- Type: {issue_type}\n"
        f"- Screen: {screen}\n"
        f"- Severity: {severity}\n"
        f"- Blocking production: {'yes' if blocking else 'no'}\n\n"
        f"### What went wrong\n\n{description.strip()}\n"
    )


def mirror_reported_issue(ticket: str, screen: str, description: str, severity: str, blocking: bool,
                          issue_type: str = "BUG", summary: Optional[str] = None) -> Optional[int]:
    """Create the GitHub issue for an HRMS report. Returns its number, or None when mirroring is not configured.

    A GitHub failure is logged and raised as RuntimeError so the caller can see it; the HRMS report itself is
    already stored by then and is not lost."""
    token = settings.GITHUB_TOKEN
    repo = settings.GITHUB_ISSUES_REPO
    if not token or not repo:
        return None
    title = f"[{ticket}] {(summary or description).strip().splitlines()[0][:120]}"
    labels = ["reported-in-hrms", "blocking" if blocking else "triage"]
    try:
        response = requests.post(
            f"{GITHUB_API}/repos/{repo}/issues",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            json={"title": title, "body": _body(ticket, screen, description, severity, blocking, issue_type),
                  "labels": labels},
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        logger.error(f"[IssueMirror] GitHub issue for {ticket} was not created: {exc}", exc_info=True)
        raise RuntimeError(f"Report {ticket} is saved in HRMS, but the GitHub issue was not created: {exc}")
    return int(response.json()["number"])
