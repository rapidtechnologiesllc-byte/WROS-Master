"""The candidate's identity check (#709, CEO 2026-12-10): Aadhaar and PAN read, the name and date of birth matched to
the profile, and a 0-100 genuineness score. It must pass before an L1 interview is booked (candidates added from the
rule's start date; app.services.identity_check_service). One row per candidate, rewritten on every check.

No identity number is stored here: the numbers live where the candidate typed them (candidate_aadhar_forms,
candidate_pan_forms); this row keeps only the outcome, the reasons and the masked card reads."""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, func

from app.models.base import Base


class CandidateIdentityCheck(Base):
    __tablename__ = "candidate_identity_checks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(String(512), ForeignKey("candidates.candidateID", ondelete="CASCADE"), nullable=False,
                          unique=True, index=True)
    status = Column(String(20), nullable=False)  # PASS, FAIL, INCOMPLETE
    score = Column(Integer, nullable=False, default=0)
    reasons = Column(JSON, nullable=False, default=list)  # what is wrong or missing, in plain words
    checks = Column(JSON, nullable=False, default=dict)  # each scored check: {name: {"points", "of", "result"}}
    card_reads = Column(JSON, nullable=False, default=dict)  # per document id: masked number, name, date of birth
    fingerprint = Column(String(64), nullable=True)  # the inputs it was computed from; a change re-runs it
    checked_at = Column(DateTime(timezone=False), server_default=func.now(), onupdate=func.now())
