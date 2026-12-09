"""A bulk candidate import (CEO 2026-12-10: the All Candidates Report, 38k rows, could not be imported).

The upload is stored (compressed) and a background worker creates the candidates in batches, so a large file
never runs inside one web request; next_row lets a restarted server carry on where it stopped. The stored file
is cleared when the import ends: it holds personal data and has served its purpose.
"""
from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, LargeBinary, String, func

from app.models.base import Base

IMPORT_STATUSES = ("QUEUED", "PROCESSING", "COMPLETED", "CANCELLED", "FAILED")


class CandidateImportJob(Base):
    __tablename__ = "candidate_import_jobs"

    id = Column(String(36), primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    file_name = Column(String(512), nullable=False)
    file_blob = Column(LargeBinary, nullable=True)  # gzip of the upload; cleared at the end
    status = Column(String(16), nullable=False, default="QUEUED", index=True)
    total_rows = Column(Integer, nullable=True)
    next_row = Column(Integer, nullable=False, default=0)
    imported = Column(Integer, nullable=False, default=0)
    duplicates = Column(Integer, nullable=False, default=0)
    errors_count = Column(Integer, nullable=False, default=0)
    error_rows = Column(JSON, nullable=True)  # the first ERROR_ROWS_KEPT: [{row, reason}]
    candidate_ids = Column(JSON, nullable=True)  # created candidates, for the Launch step
    failure = Column(String(1024), nullable=True)  # why the whole file failed
    created_by_user_id = Column(String(512), nullable=True)
    created_by_name = Column(String(512), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    heartbeat_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
