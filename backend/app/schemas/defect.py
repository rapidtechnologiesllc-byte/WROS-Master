"""Defect reporting schemas."""
import logging
from typing import List, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

class DefectReportRequest(BaseModel):
    """User-reported defect/issue."""
    description: str  # Issue description
    affected_screen: str  # Which screen/feature has the issue -- one of the app's real nav module labels, picked from a dropdown client-side
    severity: str = "MEDIUM"  # LOW, MEDIUM, HIGH, CRITICAL
    blocking_production: bool = False  # If true, backend forces severity to CRITICAL regardless of the value above
    summary: str | None = None  # one line; the description's first line when not given
    issue_type: str = "BUG"  # BUG, IMPROVEMENT, QUESTION
    # what the browser saw (2026-12-04): the page it was reported from and its recent failed calls, so the report is
    # triaged against what actually failed (reported_issue_triage_service)
    page_url: Optional[str] = Field(default=None, max_length=1000)
    recent_failures: List[dict] = Field(default_factory=list, max_length=30)

class DefectReportResponse(BaseModel):
    """Response after defect is logged."""
    defect_id: str  # the ticket number the reporter quotes (#42)
    issue_id: int | None = None  # opens it under My reported issues (/my-issues?issue=<id>)
    triage_verdict: str | None = None  # what the automatic check concluded (TRIAGE_VERDICTS)
    triage_label: str | None = None
    root_cause: str | None = None
    timestamp: str  # ISO timestamp
    message: str  # Confirmation message
