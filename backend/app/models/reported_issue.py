"""Issues people report from the app (Ask Flash -> Report an Issue). CEO 2026-11-27: every reported issue is tracked
and tackled, visible under Admin -> System -> Reported issues; until then reports went to a text file on the server
that nobody saw. Status moves OPEN -> IN_PROGRESS -> READY_FOR_RETEST -> FIXED / WONT_FIX / DUPLICATE, with the fix and who
closed it. 2026-12-03: the reporter gets a ticket number (#42) and an email at every step; a fix goes to READY_FOR_RETEST
and the reporter closes it (works) or reopens it (still broken); one left untested for RETEST_AUTO_CLOSE_DAYS closes itself."""
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, func

from app.models.base import Base

ISSUE_STATUSES = ("OPEN", "IN_PROGRESS", "READY_FOR_RETEST", "FIXED", "WONT_FIX", "DUPLICATE")
CLOSED_STATUSES = ("FIXED", "WONT_FIX", "DUPLICATE")
ISSUE_SEVERITIES = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
ISSUE_TYPES = ("BUG", "IMPROVEMENT", "QUESTION")
# what the automatic triage concluded (reported_issue_triage_service), set the moment a report is logged:
#   CONFIRMED_BUG    a server error or a missing endpoint was recorded for the reporter: a real defect
#   ACCESS_DECISION  the reporter was refused access: grant it (a decision) or it works as designed
#   REFUSED_INPUT    the server refused the input (validation / conflict): the message or the rule may be wrong
#   NEEDS_INFO       nothing failed on record: the reporter is asked for steps
#   QUESTION         a how-to question, not a defect
TRIAGE_VERDICTS = ("CONFIRMED_BUG", "ACCESS_DECISION", "REFUSED_INPUT", "NEEDS_INFO", "QUESTION")


class ReportedIssue(Base):
    __tablename__ = "reported_issues"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # unique key of the report: "#<id>" since 2026-12-04; DEFECT-<utc timestamp> before, and for reports imported from
    # the old file (kept as the legacy reference). People see and quote the ticket number (#<id>, the `ticket` property)
    reference = Column(String(64), nullable=False, unique=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    reported_by_user_id = Column(String(512), ForeignKey("users.UserID", ondelete="SET NULL"), nullable=True, index=True)
    reporter_name = Column(String(512), nullable=True)
    screen = Column(String(255), nullable=False)
    # a Jira-style log: one-line summary (the description's first line unless given), type and assignee
    summary = Column(String(255), nullable=False)
    issue_type = Column(String(16), nullable=False, default="BUG", server_default="BUG")
    description = Column(Text, nullable=False)
    assignee_user_id = Column(String(512), ForeignKey("users.UserID", ondelete="SET NULL"), nullable=True, index=True)
    severity = Column(String(16), nullable=False, index=True)
    blocking = Column(Boolean, nullable=False, default=False)
    status = Column(String(16), nullable=False, default="OPEN", server_default="OPEN", index=True)
    resolution = Column(Text, nullable=True)  # what was done (or why not), and where: PR / commit
    resolved_by_user_id = Column(String(512), ForeignKey("users.UserID", ondelete="SET NULL"), nullable=True)
    resolved_at = Column(DateTime, nullable=True)  # when the fix was delivered (READY_FOR_RETEST) or it was closed
    created_at = Column(DateTime, nullable=False, server_default=func.now(), index=True)
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    # what the reporter's browser sent with the report: the page and its recent failed calls (JSON)
    client_context = Column(Text, nullable=True)
    # the automatic triage (2026-12-04): verdict, how sure, the root cause, the steps to fix it, the evidence (JSON:
    # the failed calls and server errors it rests on) and an earlier open issue with the same failure
    triage_verdict = Column(String(24), nullable=True, index=True)
    triage_confidence = Column(String(8), nullable=True)
    root_cause = Column(Text, nullable=True)
    fix_steps = Column(Text, nullable=True)  # JSON list of steps
    triage_evidence = Column(Text, nullable=True)
    failure_signature = Column(String(512), nullable=True, index=True)  # e.g. "500 POST /api/v1/jobs KeyError@crud.py:88"
    duplicate_of_id = Column(Integer, ForeignKey("reported_issues.id", ondelete="SET NULL"), nullable=True)
    triaged_at = Column(DateTime, nullable=True)

    @property
    def ticket(self) -> str:
        """The ticket number people see and quote: #1, #2, ... for every issue, old ones included (CEO 2026-12-04:
        "make the defect# easier, go from #1 and so on")."""
        return f"#{self.id}"

    @property
    def legacy_reference(self):
        """The old DEFECT-... reference of an issue reported before ticket numbers, so it can still be found."""
        return self.reference if self.reference and not self.reference.startswith("#") else None


class ReportedIssueComment(Base):
    """A comment on a reported issue: the reporter adding detail, whoever works on it saying what they found."""
    __tablename__ = "reported_issue_comments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    issue_id = Column(Integer, ForeignKey("reported_issues.id", ondelete="CASCADE"), nullable=False, index=True)
    author_user_id = Column(String(512), ForeignKey("users.UserID", ondelete="SET NULL"), nullable=True)
    author_name = Column(String(512), nullable=True)
    body = Column(Text, nullable=False)
    # a status change is recorded in the thread too, so the history reads top to bottom
    kind = Column(String(16), nullable=False, default="COMMENT", server_default="COMMENT")
    created_at = Column(DateTime, nullable=False, server_default=func.now())
