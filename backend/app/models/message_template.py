"""
S-014/HRMS-0414 -- Message Template Engine.

tenant_id here follows this subsystem's real convention (the org-owner
Users.UserID -- see ai_conversation_service.resolve_thunder_config's
docstring), not the separate app.models.tenant.Tenant table.
"""
import logging
from sqlalchemy import Boolean, Column, DateTime, Enum, Integer, String, Text, UniqueConstraint, func

from app.models.base import Base

TEMPLATE_CHANNELS = ("WHATSAPP", "EMAIL", "SMS", "PORTAL", "ANY")

# Fixed system keys only -- BR: "Fixed system keys only. No freetext
# entry. Prevents breaking system references." Extend this tuple (and
# the matching migration widening the CHECK constraint) as more
# first-engagement/templated sends get built.
TEMPLATE_KEYS = ("GREETING_WHATSAPP", "GREETING_EMAIL", "EMPLOYEE_WELCOME_EMAIL",
                 # every pipeline status change emails the candidate (app.services.candidate_status_notifications)
                 "CANDIDATE_STATUS_APPLIED", "CANDIDATE_STATUS_SCREENING", "CANDIDATE_STATUS_INTERVIEW",
                 "CANDIDATE_STATUS_FINAL_REVIEW", "CANDIDATE_STATUS_PRE_ONBOARDING", "CANDIDATE_STATUS_HIRED",
                 "CANDIDATE_STATUS_ONBOARDED", "CANDIDATE_STATUS_REJECTED",
                 # candidate notices through Thunder (app.services.thunder_mail.candidate_notices)
                 "CANDIDATE_INTERVIEW_CANCELLED", "CANDIDATE_OFFER_CANCELLED",
                 "CANDIDATE_INTERVIEW_NO_SHOW", "CANDIDATE_NO_SHOW_FOLLOWUP",
                 "CANDIDATE_ID_DOCUMENTS",  # Aadhaar and PAN before an L1 (#709)
                 "CANDIDATE_LOCATION_QUESTION",  # where they are, before a time is quoted (#734)
                 "CANDIDATE_DETAILS_MISSING",  # Flash's instruction: reply with the details still missing (#738)
                 # occasion emails (app.services.occasion_email_service)
                 "OCCASION_CANDIDATE_BIRTHDAY", "OCCASION_EMPLOYEE_BIRTHDAY", "OCCASION_WORK_ANNIVERSARY",
                 "OCCASION_MARRIAGE_ANNIVERSARY", "OCCASION_PROJECT_MILESTONE", "OCCASION_APPRECIATION")

logger = logging.getLogger(__name__)

class MessageTemplate(Base):
    __tablename__ = "message_templates"
    __table_args__ = (
        UniqueConstraint("tenant_id", "template_key", "version", "channel", name="uq_message_template_version"),
    )

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    tenant_id = Column(String(512), nullable=False, index=True)  # tenant key, not a user (was wrongly FK users.UserID)

    template_key = Column(
        Enum(*TEMPLATE_KEYS, name="message_template_key", native_enum=False, create_constraint=True),
        nullable=False, index=True,
    )
    template_name = Column(String(512), nullable=False)
    channel = Column(
        Enum(*TEMPLATE_CHANNELS, name="message_template_channel", native_enum=False, create_constraint=True),
        nullable=False,
    )
    language = Column(String(10), nullable=False, default="en", server_default="en")
    subject = Column(String(512), nullable=True)
    body = Column(Text, nullable=False)

    version = Column(Integer, nullable=False, default = 1)
    # BR-01: only one is_active=true per (tenant_id, template_key,
    # channel) -- enforced in application logic (activate_template()),
    # not a DB constraint (a partial/filtered unique index would need
    # per-dialect syntax; the same tradeoff this codebase already made
    # for users.whatsapp_number's own filtered-unique case is *not*
    # repeated here since is_active flips on EVERY row, not just
    # NULL-vs-not -- render_template()'s own ambiguity check is the
    # real safety net if this is ever violated).
    is_active = Column(Boolean, nullable=False, default=False, server_default="0")

    created_by = Column(String(512), nullable=True)
    approved_by = Column(String(512), nullable=True)
    approved_at = Column(DateTime(timezone=False), nullable=True)
    created_at = Column(DateTime(timezone=False), server_default=func.now())
    updated_at = Column(DateTime(timezone=False), server_default=func.now(), onupdate=func.now())

