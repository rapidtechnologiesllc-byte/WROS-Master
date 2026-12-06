"""
S-215/HRMS-0117 -- Error Logging Framework.

log_error() is the one function that writes a real, DB-queryable
error_log row -- additive to the existing file-based structured
logger (app.core.logging), never a replacement for it. BR-0117-01:
CRITICAL severity pages on-call synchronously, as part of the same
call, not batched. No dedicated on-call role/config exists in this
codebase yet (same real gap already flagged for HR/Buddy/RM roles
elsewhere this session) -- pages the first Super User, same
resolve_default_tenant_id(db)-style convention already established.
"""
from app.core.tenant_context import tenant_id_of
import json
import logging
import traceback
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.error_log import ERROR_SEVERITIES, ErrorLog
from app.services.permission_helper import PermissionHelper

MAX_STACK_TRACE_CHARS = 8000

logger = logging.getLogger(__name__)

class UnknownSeverity(Exception):
    pass

def _page_on_call(db: Session, error: ErrorLog) -> None:
    from app.core.logging import logger
    from app.models.user import Users
    from app.services.notification_service import send_notification

    # Zero-hardcoding: Find admin via permission check, not hardcoded role name
    all_users = db.query(Users).order_by(Users.UserID.asc()).all()
    on_call = None
    for user in all_users:
        tenant_id = tenant_id_of(user)
        if PermissionHelper.has_permission(user.UserID, "admin-settings.edit", db, tenant_id):
            on_call = user
            break

    if not on_call:
        logger.warning(f"[ErrorLog] CRITICAL error {error.id} could not page on-call -- no admin found.")
        return

    send_notification(
        db, calling_context_tenant_id=on_call.tenant_id, recipient=on_call,
        priority_tier="P0",
        message=f"CRITICAL error: {error.error_type} -- {error.message[:200]}",
    )

def log_error(
    db: Session,
    *,
    error_type: str,
    severity: str,
    message: str,
    exc: Optional[BaseException] = None,
    request_context: Optional[dict] = None,
    tenant_id: Optional[int] = None,
    integration_name: Optional[str] = None,
) -> ErrorLog:
    if severity not in ERROR_SEVERITIES:
        raise UnknownSeverity(f"severity must be one of {ERROR_SEVERITIES}, got {severity!r}.")

    stack_trace = None
    if exc is not None:
        stack_trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[:MAX_STACK_TRACE_CHARS]

    row = ErrorLog(
        tenant_id=tenant_id, error_type=error_type, severity=severity, message=message,
        stack_trace=stack_trace,
        request_context=json.dumps(request_context) if request_context else None,
        integration_name=integration_name,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    if severity == "CRITICAL":
        _page_on_call(db, row)

    return row

def query_error_log(
    db: Session, *, integration_name: Optional[str] = None, severity: Optional[str] = None,
    since=None, until=None, limit: int = 200,
) -> List[ErrorLog]:
    query = db.query(ErrorLog)
    if integration_name:
        query = query.filter(ErrorLog.integration_name == integration_name)
    if severity:
        query = query.filter(ErrorLog.severity == severity)
    if since:
        query = query.filter(ErrorLog.created_at >= since)
    if until:
        query = query.filter(ErrorLog.created_at <= until)
    return query.order_by(ErrorLog.created_at.desc()).limit(limit).all()


# the refusals worth checking a reported issue against; 401 is a sign-in, everything else 4xx is routine
RECORDED_CLIENT_STATUSES = (403, 404, 409, 422)


def should_record_request(status_code: int, user_id: Optional[str]) -> bool:
    """Every server error; a refusal only for a signed-in person (anonymous 404s are scanners, not users)."""
    return status_code >= 500 or (bool(user_id) and status_code in RECORDED_CLIENT_STATUSES)


def record_request_failure(*, method: str, path: str, status_code: int, user_id: Optional[str],
                           message: str, exc: Optional[BaseException] = None) -> None:
    """A failed request, in its own session (the request's own may be broken). Never raises: the request already
    failed and this is its evidence trail, so a failure here is logged with the stack and dropped."""
    from app.core.database import SessionLocal
    from app.models.user import Users

    db = SessionLocal()
    try:
        tenant_id = None
        if user_id:
            user = db.query(Users).filter(Users.UserID == user_id).first()
            tenant_id = user.tenant_id if user is not None else None
        stack = ("".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[:MAX_STACK_TRACE_CHARS]
                 if exc is not None else None)
        db.add(ErrorLog(
            tenant_id=tenant_id, error_type=type(exc).__name__ if exc is not None else f"HTTP {status_code}",
            severity="ERROR" if status_code >= 500 else "INFO", message=(message or "")[:4000], stack_trace=stack,
            request_context=json.dumps({"method": method, "path": path, "status": status_code, "user_id": user_id}),
            user_id=user_id, request_method=method[:10], request_path=path[:512], status_code=status_code))
        db.commit()
    except Exception as err:
        db.rollback()
        logger.error(f"[ErrorLog] could not record {status_code} {method} {path}: {err}", exc_info=True)
    finally:
        db.close()


def failures_for_user(db: Session, user_id: str, since, until, limit: int = 50) -> List[ErrorLog]:
    """The failed requests recorded for one person in a time window, newest first."""
    return (db.query(ErrorLog).filter(ErrorLog.user_id == user_id, ErrorLog.created_at >= since,
                                      ErrorLog.created_at <= until)
            .order_by(ErrorLog.created_at.desc()).limit(limit).all())
