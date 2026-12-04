"""
S-215/HRMS-0117 -- Error Logging Framework.

Additive to the existing file-based structured logging
(app.core.logging + log_redaction.py's RedactingFilter, already real
and CI-lint-enforced -- BR-0117-02's "no raw console logging" is
already satisfied there). What was actually missing: a DB-queryable
error_log table (Step 1/AC-3, needed for HRMS-1108's filtered reads --
files aren't queryable by integration_name/time_window) and CRITICAL
paging (Step 3/AC-1). This table is the real, additive DB sink; not a
replacement for the file logger.
"""
import logging
import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import relationship

from app.models.base import Base

ERROR_SEVERITIES = ("INFO", "WARN", "ERROR", "CRITICAL")

def _new_uuid() -> str:
    return str(uuid.uuid4())

logger = logging.getLogger(__name__)

class ErrorLog(Base):
    __tablename__ = "error_log"

    id = Column(String(512), primary_key=True, default=_new_uuid)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)  # nullable -- some errors are pre-auth

    error_type = Column(String(512), nullable=False, index=True)
    severity = Column(String(10), nullable=False, index=True)  # one of ERROR_SEVERITIES
    message = Column(Text, nullable=False)
    stack_trace = Column(Text, nullable=True)
    request_context = Column(Text, nullable=True)  # JSON-encoded: method/path/user_id, redacted before storage
    # HRMS-1108 Integration Health Agent's own filter dimension -- not
    # built yet, this table is Step 4's real read surface for it once
    # it exists. Nullable: most errors aren't integration-specific.
    integration_name = Column(String(512), nullable=True, index=True)
    # a failed request (RequestLoggingMiddleware, 2026-12-04): who made it, where, and the status it got, so a reported
    # issue is checked against what actually failed for its reporter
    user_id = Column(String(512), nullable=True, index=True)
    request_method = Column(String(10), nullable=True)
    request_path = Column(String(512), nullable=True)
    status_code = Column(Integer, nullable=True, index=True)

    created_at = Column(DateTime, server_default=func.now(), index=True)
