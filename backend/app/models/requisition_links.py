"""Recruitment vs Workforce, delivery PR 2 (docs/RECRUITMENT_VS_WORKFORCE_DESIGN.md 2.4-2.5): the stored links that
carry a hire end to end without the two kinds of job sharing one record.

requisition_demands     a hiring requisition (Recruitment) hiring for a client demand (Workforce), with how many of
                        the requisition's heads go to that demand (they add up to at most the requisition's own)
employee_earmarks       a hire from a demand-backed requisition, proposed first for that demand once on the bench
                        (a suggestion, not a reservation: CEO D3)
allocation_submissions  the PLACED submission an allocation onto a client demand came from
submission_client_rounds a client's interview of a submitted employee: kept out of the hiring pipeline, so a
                        client's "no" never changes a hiring stage or blocks a rehire
"""
from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func

from app.models.base import Base

EARMARK_STATUSES = ("ACTIVE", "RELEASED", "USED")


class RequisitionDemand(Base):
    __tablename__ = "requisition_demands"
    __table_args__ = (UniqueConstraint("requisition_job_id", "demand_job_id", name="uq_requisition_demand"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    requisition_job_id = Column(String(512), ForeignKey("jobs.jobID"), nullable=False, index=True)
    demand_job_id = Column(String(512), ForeignKey("jobs.jobID"), nullable=False, index=True)
    headcount = Column(Integer, nullable=False, default=1)
    linked_by = Column(String(512), nullable=True)
    linked_at = Column(DateTime, server_default=func.now())


class EmployeeEarmark(Base):
    __tablename__ = "employee_earmarks"
    __table_args__ = (UniqueConstraint("employee_id", "demand_job_id", name="uq_employee_earmark"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    employee_id = Column(String(512), ForeignKey("employees.id"), nullable=False, index=True)
    demand_job_id = Column(String(512), ForeignKey("jobs.jobID"), nullable=False, index=True)
    requisition_job_id = Column(String(512), ForeignKey("jobs.jobID"), nullable=True, index=True)
    status = Column(String(16), nullable=False, default="ACTIVE", index=True)
    created_at = Column(DateTime, server_default=func.now())
    closed_at = Column(DateTime, nullable=True)


class AllocationSubmission(Base):
    __tablename__ = "allocation_submissions"

    allocation_id = Column(String(512), ForeignKey("employee_allocations.id"), primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    submission_id = Column(String(512), ForeignKey("submissions.id"), nullable=True, index=True)
    # an import of a placement made before HRMS: no submission exists (listed in the migration report)
    existing_placement = Column(String(5), nullable=False, default="no")
    created_at = Column(DateTime, server_default=func.now())


class SubmissionClientRound(Base):
    __tablename__ = "submission_client_rounds"

    panel_id = Column(Integer, ForeignKey("interview_panels.id"), primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    submission_id = Column(String(512), ForeignKey("submissions.id"), nullable=False, index=True)
    created_at = Column(DateTime, server_default=func.now())


# the Recruitment vs Workforce migration's ledger (app.services.requisition_migration): every change, reversible
class MigrationMove(Base):
    __tablename__ = "migration_moves"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(String(36), nullable=False, index=True)
    seq = Column(Integer, nullable=False)
    tenant_id = Column(Integer, nullable=True)
    op = Column(String(8), nullable=False)  # UPDATE | INSERT | DELETE
    table_name = Column(String(80), nullable=False)
    pk = Column(Text, nullable=False)  # JSON {column: value}
    column_name = Column(String(80), nullable=True)
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)
    row_before = Column(JSON, nullable=True)
    row_after = Column(JSON, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
