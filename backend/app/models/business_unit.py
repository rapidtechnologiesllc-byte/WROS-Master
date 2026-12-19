import logging
"""Business Unit Model"""

from datetime import datetime
from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, Text, Boolean, UniqueConstraint
from sqlalchemy.orm import relationship
from app.models.base import Base

logger = logging.getLogger(__name__)

class BusinessUnit(Base):
    """
    Business Unit (BU) - Geographic or organizational division
    Examples: NA (North America), EU (Europe), APAC (Asia-Pacific)
    """
    __tablename__ = "business_units"

    id = Column(Integer, primary_key=True, autoincrement=True, index=True)
    # PRODUCTION SAFETY: tenant_id MUST be set, never allow None. Default to 1
    # All new business units get tenant_id from creator's tenant (fallback to 1)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)

    # Basic info
    name = Column(String(512), nullable=False, index=True)
    display_name = Column(String(150), nullable=False)
    description = Column(Text, nullable=True)
    bu_code = Column(String(20), nullable=True, unique=True)  # e.g., "NA", "EU", "APAC"

    # Leadership: the Partner owns the BU in every company it operates in (one partner
    # can own several BUs). BU heads are per company: BusinessUnitLocationHead.
    # manager_id is the old single head -- copied once into a head for each of the BU's
    # companies by db_contract and never read again (production has no migrations).
    manager_id = Column(String(512), ForeignKey("users.UserID"), nullable=True)
    partner_user_id = Column(String(512), ForeignKey("users.UserID", ondelete="SET NULL"), nullable=True, index=True)
    # Superseded by business_unit_companies (a BU can operate in several
    # companies); kept so existing values can be carried over, not read.
    location_id = Column(String(512), ForeignKey("locations.id", ondelete="SET NULL"), nullable=True, index=True)

    # Status
    active = Column(Boolean, nullable=False, default=True)
    # Earns no income (admin, HR, finance, recruitment, resource management): its cost is shared across
    # the other BUs by employee headcount (CEO 2026-11-05, revenue_chain_service.headcount_weights)
    is_corporate = Column(Boolean, nullable=False, default=False, server_default="false")

    # Audit
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    manager = relationship("Users", foreign_keys=[manager_id], lazy="select")
    partner = relationship("Users", foreign_keys=[partner_user_id], lazy="select")


class BusinessUnitCompany(Base):
    """A company (legal entity, e.g. BX-US, BX-IN) a business unit operates in."""
    __tablename__ = "business_unit_companies"
    __table_args__ = (UniqueConstraint("business_unit_id", "company_id", name="uq_business_unit_company"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="CASCADE"), nullable=False, index=True)
    company_id = Column(String(512), ForeignKey("locations.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class BusinessUnitLocationHead(Base):
    """Who runs a business unit in one location (a company or a delivery center) (CEO 2026-10-12, #804).
    A location can hold several heads for one BU when the work splits by technology (AXION: a Guidewire
    head and an SAP head in one delivery center). technology "" is the location's head for the whole BU.
    One person may head the same BU in several locations, several BUs, and may also be a partner.
    A head sees and approves for their BU in that location only."""
    __tablename__ = "business_unit_location_heads"
    __table_args__ = (UniqueConstraint("business_unit_id", "company_id", "technology",
                                       name="uq_bu_location_head"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="CASCADE"), nullable=False, index=True)
    company_id = Column(String(512), ForeignKey("locations.id", ondelete="CASCADE"), nullable=False, index=True)
    technology = Column(String(100), nullable=False, default="", server_default="")
    head_user_id = Column(String(512), ForeignKey("users.UserID", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    head = relationship("Users", foreign_keys=[head_user_id], lazy="select")
