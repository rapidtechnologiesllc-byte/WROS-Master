"""A client saved without a tenant (legacy rows) must get one, so its contacts and edit screen stop answering
"not found" while its projects still list it (browser test 2026-12-02)."""
from sqlalchemy import text

from app.core.db_contract import _client_tenant_backfill
from app.models.client import Client


def _default_tenant(db):
    db.execute(text("INSERT INTO app_schema.tenants (id, name, is_active) VALUES (1, 'Default Tenant', true) ON CONFLICT (id) DO NOTHING"))


def test_a_client_with_no_tenant_takes_the_default_tenant(db):
    _default_tenant(db)
    client = Client(company_name="Legacy Tenantless Client Ltd", tenant_id=None)
    db.add(client)
    db.flush()

    assert _client_tenant_backfill(db) >= 1
    db.refresh(client)
    assert client.tenant_id == 1


def test_a_tenanted_client_is_left_alone(db):
    _default_tenant(db)
    client = Client(company_name="Already Tenanted Client Ltd", tenant_id=1)
    db.add(client)
    db.flush()

    _client_tenant_backfill(db)
    db.refresh(client)
    assert client.tenant_id == 1
