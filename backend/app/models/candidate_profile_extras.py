"""Candidate skills and certifications entered on the HR profile.

Structured rows (the profile's Skills / Certifications modals). Kept apart
from CandidateSkillTag, which holds resume-extracted canonical skills.
Candidate.candidateSkills (comma list) is kept in sync with skill names
by the save endpoint, since matching and list views read it.
"""
from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Integer, String, func

from app.models.base import Base


class CandidateProfileSkill(Base):
    __tablename__ = "candidate_profile_skills"

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(String(512), ForeignKey("candidates.candidateID", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    years_of_experience = Column(String(20), nullable=True)
    last_used_date = Column(Date, nullable=True)
    is_primary = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, server_default=func.now())


class CandidateCertification(Base):
    __tablename__ = "candidate_certifications"

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(String(512), ForeignKey("candidates.candidateID", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    # the catalogue entry (certifications): one record per certificate, so holders can be counted (#667). NULL only
    # for rows read from a resume that matched nothing yet (listed for review)
    certification_id = Column(String(512), ForeignKey("certifications.id"), nullable=True, index=True)
    organization = Column(String(255), nullable=True)
    issue_date = Column(Date, nullable=True)
    expiry_date = Column(Date, nullable=True)
    credential_id = Column(String(255), nullable=True)
    created_at = Column(DateTime, server_default=func.now())


LICENSE_KINDS = ("LICENSE", "DESIGNATION")
LICENSE_STATUSES = ("ACTIVE", "IN_PROGRESS", "PREVIOUSLY_HELD")


class CandidateLicense(Base):
    """A professional license (Surplus Lines Broker, Property & Casualty) or designation (CPCU, AINS) (#668)."""
    __tablename__ = "candidate_licenses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(String(512), ForeignKey("candidates.candidateID", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(20), nullable=False, default="LICENSE")
    name = Column(String(255), nullable=False)
    issuer = Column(String(255), nullable=True)
    regions = Column(String(255), nullable=True)  # "20 states", "California, Texas"
    status = Column(String(20), nullable=False, default="ACTIVE")
    license_number = Column(String(255), nullable=True)
    issue_date = Column(Date, nullable=True)
    expiry_date = Column(Date, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
