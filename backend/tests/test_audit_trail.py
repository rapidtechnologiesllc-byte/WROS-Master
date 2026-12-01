"""S-208 / gate criterion 21: every write to a business record leaves an audit row (who, what, when), in the same
transaction, with the changed fields and never a secret."""
import json
from uuid import uuid4

from app.models.audit_log import AuditLog
from app.models.client import Client
from app.models.tenant import Tenant
from app.models.user import Users


def _rows(db, entity_id):
    return db.query(AuditLog).filter(AuditLog.entity_id == entity_id).order_by(AuditLog.id).all()


def test_insert_update_delete_are_audited_with_who(db):
    if db.query(Tenant).filter_by(id=1).first() is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    db.info["viewer"] = type("Viewer", (), {"UserID": "U-auditor"})()
    client = Client(tenant_id=1, company_name=f"Audit Co {uuid4().hex[:6]}")
    db.add(client)
    db.commit()
    client.company_name = "Audit Co renamed"
    db.commit()
    db.delete(client)
    db.commit()
    rows = _rows(db, client.id)
    assert [r.action for r in rows] == ["insert", "update", "delete"]
    assert all(r.user_id == "U-auditor" and r.entity_type == "clients" for r in rows)
    assert json.loads(rows[1].new_value)["company_name"][1] == "Audit Co renamed"
    db.info.pop("viewer", None)


def test_a_secret_is_never_written(db):
    from tests import factories as f

    user = f.user(db, UserPassword="hash-of-secret")
    db.commit()
    row = _rows(db, user.UserID)[0]
    assert "hash-of-secret" not in row.new_value and json.loads(row.new_value)["UserPassword"] == [None, "***"]
    assert row.user_id == "system"


def test_an_unchanged_save_writes_nothing(db):
    if db.query(Tenant).filter_by(id=1).first() is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    client = Client(tenant_id=1, company_name=f"Quiet Co {uuid4().hex[:6]}")
    db.add(client)
    db.commit()
    client.company_name = client.company_name  # same value
    db.commit()
    assert [r.action for r in _rows(db, client.id)] == ["insert"]
