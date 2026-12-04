"""Emails along a reported issue's life (2026-12-03: a reporter got no acknowledgment, no ticket number, no progress and no
word when it was fixed). The reporter hears: that it is logged (with its ticket number), each status change, every comment
by someone else, when the fix is ready for them to retest, and when it closes. The assignee hears when it is assigned
to them and when the reporter comments, retests or reopens it.

Each email is keyed on the issue's thread (the comment that recorded the step), so a step that happens again (reopened,
fixed again) is mailed again, and a retry never mails twice. Sent after the caller's commit; a failure never undoes it."""
import logging
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.reported_issue import ReportedIssue
from app.services.action_emails.core import Team, add, after_commit, send, user_name

logger = logging.getLogger(__name__)

MY_ISSUES = "/my-issues"
ISSUE_LOG = "/admin/system?view=issues"

# what the reporter is told when their issue reaches each status
_STATUS_NEWS = {
    "OPEN": ("is open again", "It is back in the queue and will be picked up again."),
    "IN_PROGRESS": ("is being worked on", "Someone is working on it now. You will hear from us when the fix is ready."),
    "READY_FOR_RETEST": ("is fixed: please retest", "A fix is ready. Please try it again and tell us whether it works: "
                         "open the issue and press \"It works\" to close it, or \"Still broken\" to reopen it."),
    "FIXED": ("is closed as fixed", "It is closed as fixed. If it happens again, reply on the issue or report it anew."),
    "WONT_FIX": ("is closed: it won't be changed", "It is closed without a change. The reason is below."),
    "DUPLICATE": ("is closed as a duplicate", "It is the same as another report, which is tracked instead."),
}


def _title(issue: ReportedIssue) -> str:
    return f"{issue.ticket}: {issue.summary}"


def _reporter(issue: ReportedIssue) -> Team:
    team: Team = {}
    add(team, issue.reported_by_user_id, "Reporter")
    return team


def _assignee(issue: ReportedIssue) -> Team:
    team: Team = {}
    add(team, issue.assignee_user_id, "Assignee")
    return team


def _step(db: Session, issue: ReportedIssue) -> int:
    """The issue's place in its thread: one email per step, again when the step happens again."""
    from app.services.reported_issue_service import comments

    return len(comments(db, issue.id))


def _details(issue: ReportedIssue, *, with_resolution: bool = False) -> List[str]:
    lines = [f"Ticket number: {issue.ticket}", f"Screen: {issue.screen}",
             f"Severity: {issue.severity}" + (" (blocking)" if issue.blocking else "")]
    if with_resolution and issue.resolution:
        lines.append(f"What was done: {issue.resolution}")
    return lines


def _to_reporter(db: Session, issue: ReportedIssue, step: str, subject: str, opening: str,
                 details: Optional[List[str]] = None, actor_id: Optional[str] = None) -> int:
    return send(db, _reporter(issue), actor_id=actor_id, key=f"issue-{step}-{issue.id}-{_step(db, issue)}",
                subject=subject, opening=opening, details=details or _details(issue),
                link_path=f"{MY_ISSUES}?issue={issue.id}", link_label=f"Open {issue.ticket}")


def _to_assignee(db: Session, issue: ReportedIssue, step: str, subject: str, opening: str,
                 details: Optional[List[str]] = None, actor_id: Optional[str] = None) -> int:
    return send(db, _assignee(issue), actor_id=actor_id, key=f"issue-{step}-{issue.id}-{_step(db, issue)}",
                subject=subject, opening=opening, details=details or _details(issue),
                link_path=f"{ISSUE_LOG}&issue={issue.id}", link_label=f"Open {issue.ticket}")


@after_commit("reported_issues")
def notify_reported(db: Session, issue: ReportedIssue) -> int:
    """The acknowledgment, with what the automatic check found: the reporter is the actor here, and is emailed anyway
    (actor_id None)."""
    from app.services.reported_issue_triage_service import VERDICT_LABELS

    found = []
    if issue.triage_verdict:
        found.append(f"We checked it automatically: {VERDICT_LABELS[issue.triage_verdict]}.")
        if issue.triage_verdict == "NEEDS_INFO":
            found.append("We found no error on record for it, so please reply on the issue with the exact steps, what "
                         "you expected and what you saw.")
        elif issue.root_cause:
            found.append(f"What we found: {issue.root_cause}")
    return _to_reporter(db, issue, "reported", f"We received your report: {_title(issue)}",
                        f"Thank you. Your report is logged as {issue.ticket} and is tracked until it is fixed. "
                        "Quote this ticket number in any follow-up. You will get an email when it is picked up, when the "
                        "fix is ready for you to retest, and when it closes.",
                        [*_details(issue), f"What you reported: {issue.description}", *found])


@after_commit("reported_issues")
def notify_status(db: Session, issue: ReportedIssue, *, previous: str, actor_id: Optional[str]) -> int:
    if previous == issue.status or issue.status not in _STATUS_NEWS:
        return 0
    headline, opening = _STATUS_NEWS[issue.status]
    sent = _to_reporter(db, issue, f"status-{issue.status.lower()}", f"{issue.ticket} {headline}",
                        f"Your report \"{issue.summary}\" {headline}. {opening}",
                        _details(issue, with_resolution=True), actor_id=actor_id)
    return sent


@after_commit("reported_issues")
def notify_assigned(db: Session, issue: ReportedIssue, *, actor_id: Optional[str]) -> int:
    if not issue.assignee_user_id:
        return 0
    by = user_name(db, actor_id) or "Someone"
    return _to_assignee(db, issue, "assigned", f"Assigned to you: {_title(issue)}",
                        f"{by} assigned reported issue {issue.ticket} to you.",
                        [*_details(issue), f"Reported by: {issue.reporter_name or 'unknown'}",
                         f"What was reported: {issue.description}"], actor_id=actor_id)


@after_commit("reported_issues")
def notify_comment(db: Session, issue: ReportedIssue, *, author_id: Optional[str], body: str) -> int:
    """A comment by the reporter goes to the assignee; anyone else's goes to the reporter (and the assignee)."""
    author = user_name(db, author_id) or "Someone"
    sent = 0
    if author_id != issue.reported_by_user_id:
        sent += _to_reporter(db, issue, "comment", f"New comment on {issue.ticket}",
                             f"{author} commented on your report \"{issue.summary}\": {body}", actor_id=author_id)
    sent += _to_assignee(db, issue, "comment", f"New comment on {issue.ticket}",
                         f"{author} commented on \"{issue.summary}\": {body}", actor_id=author_id)
    return sent


@after_commit("reported_issues")
def notify_retested(db: Session, issue: ReportedIssue, *, passed: bool, note: Optional[str]) -> int:
    """The reporter's answer goes to whoever is working it (the assignee, else whoever delivered the fix); the
    reporter gets the closing (or reopened) confirmation."""
    team = _assignee(issue)
    if not team and issue.resolved_by_user_id:
        add(team, issue.resolved_by_user_id, "Fixed by")
    outcome = "it works; closed as fixed" if passed else f"still broken; reopened. {note or ''}".strip()
    sent = send(db, team, actor_id=issue.reported_by_user_id,
                key=f"issue-retest-{issue.id}-{_step(db, issue)}",
                subject=f"{issue.ticket} retested: {'works' if passed else 'still broken'}",
                opening=f"{issue.reporter_name or 'The reporter'} retested \"{issue.summary}\": {outcome}",
                details=_details(issue), link_path=f"{ISSUE_LOG}&issue={issue.id}", link_label=f"Open {issue.ticket}")
    sent += _to_reporter(db, issue, "retest-confirmed",
                         f"{issue.ticket} {'is closed as fixed' if passed else 'is reopened'}",
                         "Thanks for retesting. " + ("The issue is closed as fixed." if passed else
                                                     "It is reopened and back in the queue; you will hear when the "
                                                     "next fix is ready."))
    return sent


@after_commit("reported_issues")
def notify_auto_closed(db: Session, issue: ReportedIssue) -> int:
    from app.core.config import settings

    return _to_reporter(db, issue, "auto-closed", f"{issue.ticket} is closed as fixed",
                        f"Your report \"{issue.summary}\" was ready for retest for {settings.RETEST_AUTO_CLOSE_DAYS} "
                        "days without an answer, so it is closed as fixed. If it still goes wrong, comment on it or "
                        "report it again.", _details(issue, with_resolution=True))
