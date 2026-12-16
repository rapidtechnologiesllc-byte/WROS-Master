"""One row per resume file a candidate has uploaded or been sent: the dated version history.

CandidateResumeParsed keeps only the latest profile read (one row per candidate); this table keeps every version,
so a second resume can be compared with the first (same resume, or what changed) and dated on the profile.
"""
import logging

from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, Text, func

from app.models.base import Base

logger = logging.getLogger(__name__)


class CandidateResumeVersion(Base):
    __tablename__ = "candidate_resume_versions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String(512), nullable=False, index=True)
    candidate_id = Column(String(512), ForeignKey("candidates.candidateID", ondelete="CASCADE"),
                          nullable=False, index=True)
    # the candidate_documents row of the file; one version per file
    document_id = Column(Integer, ForeignKey("candidate_documents.id", ondelete="SET NULL"),
                         nullable=True, unique=True, index=True)
    file_name = Column(String(512), nullable=True)
    uploaded_at = Column(DateTime, nullable=True, index=True)  # when the file reached us
    text_hash = Column(String(64), nullable=False, index=True)  # of the normalised text: equal = the same resume
    raw_text = Column(Text, nullable=True)
    snapshot = Column(JSON, nullable=True)  # the parsed career details of this version
    created_at = Column(DateTime, server_default=func.now())
