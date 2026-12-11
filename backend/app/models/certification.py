"""Certification and skill tracking for employees."""
import uuid
from sqlalchemy import Column, String, Integer, DateTime, Boolean, ForeignKey, Enum, UniqueConstraint, func
from sqlalchemy.orm import relationship
import logging
from app.models.base import Base

def _new_uuid() -> str:
    return str(uuid.uuid4())

CERTIFICATION_LEVELS = ("Foundation", "Intermediate", "Advanced", "Expert")
CERT_STATUS = ("Active", "Expired", "Pending", "Revoked")
# Guidewire certification ladder, lowest first. A catalog certificate may carry one of these
# (Certification.guidewire_level); an employee's current Guidewire level is the highest one among
# the certificates they hold (app.services.employee_certification_service).
GUIDEWIRE_CERT_LEVELS = ("ACE", "Associate", "Specialist")

logger = logging.getLogger(__name__)

class Certification(Base):
    """Certification template (e.g., "Guidewire Core", "Java Advanced")."""
    __tablename__ = "certifications"

    id = Column(String(512), primary_key=True, default=_new_uuid)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)

    cert_name = Column(String(512), nullable=False)  # e.g., "Guidewire Core Certification"
    cert_code = Column(String(512), unique=True, nullable=False)  # e.g., "GW-CORE"
    description = Column(String(512), nullable=True)
    issuer = Column(String(255), nullable=True)  # "Guidewire", "AWS"
    # other ways people write it, comma-separated ("GW ACE PolicyCenter"): found by the type-ahead, never stored (#667)
    aliases = Column(String(1024), nullable=True)
    level = Column(Enum(*CERTIFICATION_LEVELS, name="cert_level", native_enum=False), default="Foundation")

    # Validity period (in months)
    validity_months = Column(Integer, default=24)

    # Whether this is required for core certifications tracking
    is_core_certification = Column(Boolean, default=False)
    # The Guidewire level holding this certificate gives (one of GUIDEWIRE_CERT_LEVELS), if any
    guidewire_level = Column(String(20), nullable=True)

    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    employee_certs = relationship("EmployeeCertification", back_populates="certification", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Certification {self.cert_code}: {self.cert_name}>"

class EmployeeCertification(Base):
    """Track certifications earned by employees."""
    __tablename__ = "employee_certifications"

    id = Column(String(512), primary_key=True, default=_new_uuid)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)

    employee_id = Column(String(512), ForeignKey("employees.id"), nullable=False, index=True)
    certification_id = Column(String(512), ForeignKey("certifications.id"), nullable=False, index=True)
    bu_context_id = Column(Integer, ForeignKey("business_unit_context.id"), nullable=True, index=True)

    # Status tracking
    status = Column(Enum(*CERT_STATUS, name="emp_cert_status", native_enum=False), default="Active")

    # Date achieved
    earned_date = Column(DateTime, nullable=False)

    # Expiry tracking
    expires_date = Column(DateTime, nullable=True)

    # Certification details
    cert_number = Column(String(512), nullable=True)  # Certificate ID from issuer
    issuer = Column(String(512), nullable=True)  # e.g., "Guidewire University"

    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    employee = relationship("Employee", foreign_keys=[employee_id])
    certification = relationship("Certification", back_populates="employee_certs")

    def __repr__(self) -> str:
        return f"<EmployeeCertification emp={self.employee_id} cert={self.certification_id}>"


class CertificationExpiryAlert(Base):
    """One expiry alert per employee certificate, expiry date and threshold (days before expiry,
    settings.CERT_EXPIRY_ALERT_DAYS; 0 = on expiry): the daily monitor never raises the same alert
    twice. A renewed certificate (new expiry date) gets its own alerts."""
    __tablename__ = "certification_expiry_alerts"
    __table_args__ = (UniqueConstraint("employee_certification_id", "expires_date", "threshold_days",
                                       name="uq_certification_expiry_alert"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    employee_certification_id = Column(String(512), ForeignKey("employee_certifications.id", ondelete="CASCADE"),
                                       nullable=False, index=True)
    expires_date = Column(DateTime, nullable=False)
    threshold_days = Column(Integer, nullable=False)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
