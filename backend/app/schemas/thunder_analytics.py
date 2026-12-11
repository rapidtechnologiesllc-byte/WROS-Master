"""Pydantic Schemas -- S-071/HRMS-0471 AI Recruiter Performance Analytics."""
import logging
from typing import List, Optional

from pydantic import BaseModel

logger = logging.getLogger(__name__)

class AnalyticsSummary(BaseModel):
    qualification_rate: int
    escalation_rate: float
    ghosting_rate: float
    avg_days_to_qualify: Optional[float] = None
    avg_messages_per_candidate: float
    human_intervention_rate: float
    human_dependency_target_pct: int
    candidates_reached: int = 0
    candidates_responded: int = 0
    jobs_connected_to_thunder: int = 0

class TrendPoint(BaseModel):
    date: str
    qualifications: int
    escalations: int
    ghostings: int
    new_candidates: int
    emails_sent: int = 0
    replies: int = 0

class TopRiskCandidate(BaseModel):
    candidate_id: str
    name: str
    drop_risk_score: int
    risk_level: str

class AgentActionsBreakdown(BaseModel):
    thunder_actions: int
    human_actions: int
    thunder_pct: float

class HeldReason(BaseModel):
    reason: str
    count: int

class EmailActivity(BaseModel):
    emails_sent: int
    replies_received: int
    candidates_reached: int
    candidates_responded: int
    reply_rate: float
    bounced: int
    jobs_connected: int
    thunder_emails: int
    personal_emails: int
    held_now: List[HeldReason]

class ThunderAnalyticsResponse(BaseModel):
    summary: AnalyticsSummary
    trends: List[TrendPoint]
    top_risk_candidates: List[TopRiskCandidate]
    agent_actions_breakdown: AgentActionsBreakdown
    email: Optional[EmailActivity] = None
