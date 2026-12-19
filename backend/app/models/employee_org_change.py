"""Append-only history of an employee's reporting-line changes: permanent moves, loans and their ends.

Rows are never updated or deleted. The current state lives on the employee row. For the business unit and
location history see employee_org_history.py.
"""
from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, String, Text, func

from app.models.base import Base

ORG_CHANGE_KINDS = ("manager_permanent", "manager_loan", "loan_ended")


class EmployeeOrgChange(Base):
    __tablename__ = "employee_org_changes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    employee_id = Column(String(512), ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(32), nullable=False)
    from_manager_user_id = Column(String(512), nullable=True)
    to_manager_user_id = Column(String(512), nullable=True)
    loan_until = Column(Date, nullable=True)
    effective_from = Column(Date, nullable=False)
    changed_by = Column(String(512), nullable=True)
    changed_at = Column(DateTime, server_default=func.now(), nullable=False)
    note = Column(Text, nullable=True)
