"""
S-028/HRMS-0428 -- Resume Parsing Engine.

candidate_resume_parsed: a genuinely new table (not reusable via
ConversationEvent, unlike most stories this round) -- structured
resume data (work history, education, skills, certifications) is
substantial, queryable, and needs its own JSON columns; there is no
existing structure this fits into.

Integer-autoincrement PK + String(50) UserID-as-tenant_id convention,
matching every other real table added this round, not the spec's UUID
assumption.
"""
import logging
from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, JSON, String, Text, func

from app.models.base import Base

PARSER_VERSION = "4.1"  # raise it when the parser improves: the resumes on file are read again (4.1: LinkedIn link, #734)

logger = logging.getLogger(__name__)

class CandidateResumeParsed(Base):
    __tablename__ = "candidate_resume_parsed"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    tenant_id = Column(String(512), nullable=False, index=True)  # tenant key, not a user (was wrongly FK users.UserID)
    candidate_id = Column(String(512), ForeignKey("candidates.candidateID", ondelete="CASCADE"), nullable=False, unique=True, index=True)

    raw_text = Column(Text, nullable=True)
    full_name = Column(String(512), nullable=True)
    email = Column(String(300), nullable=True)
    phone = Column(String(512), nullable=True)
    current_title = Column(String(512), nullable=True)
    current_employer = Column(String(512), nullable=True)

    work_history = Column(JSON, nullable=True)
    education = Column(JSON, nullable=True)
    skills = Column(JSON, nullable=True)
    certifications = Column(JSON, nullable=True)
    languages = Column(JSON, nullable=True)

    total_experience_months = Column(Integer, nullable=True)
    total_experience_years = Column(Float, nullable=True)

    parsed_at = Column(DateTime(timezone=False), server_default=func.now())
    parser_version = Column(String(20), nullable=False, server_default=PARSER_VERSION)

    # S-030/HRMS-0430 -- resume completeness score (0-100), distinct
    # from profile completeness (get_missing_fields()) per BR-01.
    resume_completeness_score = Column(Integer, nullable=True)
    score_calculated_at = Column(DateTime(timezone=False), nullable=True)
