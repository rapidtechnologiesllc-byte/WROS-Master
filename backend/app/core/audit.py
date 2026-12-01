"""
HRMS-0110 — the one sanctioned way to write an audit row.

Critical usage rule: call write_audit_log() and let the CALLER commit,
in the same db.commit() that saves the actual change being audited.
This function itself never calls db.commit() or db.flush() -- if it
did, a hard-rule override could succeed while its audit row silently
rolled back on a later failure in the same request, which is exactly
the "best-effort logging call that can silently fail" gap the
Development & Review Standard calls out.

Usage:
    write_audit_log(
        db, tenant_id=user.tenant_id, entity_type="candidate",
        entity_id=candidate.candidateID, action="hard_rule_override",
        user_id=user.UserID, old_value="experience=2yrs",
        new_value="R-01 override approved by BU Head",
    )
    db.add(candidate)  # the actual change
    db.commit()        # both land together, or neither does
"""
from typing import Optional

from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog

def write_audit_log(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    action: str,
    tenant_id: Optional[int] = None,
    user_id: Optional[str] = None,
    old_value: Optional[str] = None,
    new_value: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> AuditLog:
    row = AuditLog(
        tenant_id=tenant_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        user_id=user_id,
        old_value=old_value,
        new_value=new_value,
        ip_address=ip_address,
    )
    db.add(row)
    return row


# ---------------------------------------------------------------------------- every write to a business record
# Gate criterion 21 / S-208: who changed what and when, for every write to the records the business runs on, without
# each endpoint remembering to call write_audit_log. One row per inserted, changed or deleted record, in the same
# transaction as the change (inserted on the flush's own connection, so it lands or rolls back with it). The value is
# {field: [old, new]} for the fields that changed; secrets are never written ("***"), long values are cut.
import json as _json
import re as _re
from datetime import date as _date, datetime as _datetime
from decimal import Decimal as _Decimal

AUDITED_TABLES = frozenset({
    "candidates", "employees", "clients", "client_contacts", "client_domains", "client_contact_standing_approvals",
    "jobs", "submissions", "offers", "offer_letters", "employee_allocations", "timesheets", "projects", "work_orders",
    "invoices", "invoice_line_items", "expense_records", "cost_rate_configs", "margin_policies", "users",
    "role_templates", "role_template_permissions", "user_custom_permissions", "business_units", "locations",
})
_SECRET = _re.compile(r"password|token|secret|api_?key|otp|totp|mfa|hash|credential", _re.I)
_SKIP = {"updated_at", "modified_at", "last_login", "last_login_at", "last_seen_at", "last_activity_at"}
_MAX = 300


def _plain(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value if not isinstance(value, str) else value[:_MAX]
    if isinstance(value, (_datetime, _date)):
        return value.isoformat()
    if isinstance(value, _Decimal):
        return str(value)
    return str(value)[:_MAX]


def _changes(obj, action: str) -> dict:
    from sqlalchemy import inspect

    state = inspect(obj)
    found = {}
    for attr in state.mapper.column_attrs:
        name = attr.key
        if name in _SKIP:
            continue
        hist = state.attrs[name].history
        if action == "update" and not hist.has_changes():
            continue
        old = hist.deleted[0] if hist.deleted else (hist.unchanged[0] if action == "delete" and hist.unchanged else None)
        new = None if action == "delete" else (hist.added[0] if hist.added else getattr(obj, name, None))
        if action == "insert" and new is None:
            continue
        if _SECRET.search(name):
            old, new = ("***" if old is not None else None), ("***" if new is not None else None)
        found[name] = [_plain(old), _plain(new)]
    return found


def _entity_id(obj) -> str:
    from sqlalchemy import inspect

    key = inspect(obj).mapper.primary_key_from_instance(obj)  # set by this flush for a new row
    return ",".join(str(v) for v in key) if key and all(v is not None for v in key) else "?"


def _audit_flush(session, flush_context) -> None:
    from sqlalchemy.orm.attributes import instance_state  # noqa: F401  (the objects still carry this flush's history)

    rows = []
    viewer = session.info.get("viewer")
    user_id = getattr(viewer, "UserID", None) or "system"
    for action, objects in (("insert", session.new), ("update", session.dirty), ("delete", session.deleted)):
        for obj in objects:
            table = getattr(obj, "__tablename__", None)
            if table not in AUDITED_TABLES:
                continue
            if action == "update" and not session.is_modified(obj, include_collections=False):
                continue
            changes = _changes(obj, action)
            if action == "update" and not changes:
                continue
            rows.append({"tenant_id": getattr(obj, "tenant_id", None), "entity_type": table,
                         "entity_id": _entity_id(obj)[:512], "action": action, "user_id": user_id,
                         "new_value": _json.dumps(changes, default=str)[:8000]})
    if rows:
        session.connection().execute(AuditLog.__table__.insert(), rows)


def _register_audit() -> None:
    from sqlalchemy import event
    from sqlalchemy.orm import Session as _Session

    if not event.contains(_Session, "after_flush", _audit_flush):
        event.listen(_Session, "after_flush", _audit_flush)


_register_audit()
