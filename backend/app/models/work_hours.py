"""When people in each country work, for booking meetings between staff (#755, CEO 2026-12-12): "we are a global team
and based on employee location we need to drive this". Held as data per tenant and country; a person's country comes
from the company they work for (employees.company_id -> locations.country)."""
from sqlalchemy import Boolean, Column, Index, Integer, String

from app.models.base import Base


class WorkHoursRule(Base):
    __tablename__ = "work_hours_rules"
    __table_args__ = (Index("uq_work_hours_rule", "tenant_id", "country_code", unique=True),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    country_code = Column(String(3), nullable=False)  # ISO 3166-1 alpha-2
    timezone = Column(String(64), nullable=False)  # IANA zone of the working day, e.g. "Asia/Kolkata"
    start_time = Column(String(5), nullable=False)  # "13:00", local
    end_time = Column(String(5), nullable=False)  # "22:00", local
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
