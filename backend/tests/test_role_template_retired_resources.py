"""#810: a retired resource (disabled by the contract, no longer on the Role Templates screen) must not break the
editor. The read does not return its row, and a save drops any row for it instead of failing the whole save."""
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.api.v1.endpoints.role_templates import (
    PermissionInput,
    RoleTemplateUpdate,
    get_role_template,
    update_role_template,
)
from app.models.role_template import Module, Resource, RoleTemplate, RoleTemplatePermission
from app.models.tenant import Tenant


def uid():
    return uuid.uuid4().hex[:8]


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture
def actor():
    return SimpleNamespace(tenant_id=1, UserID=1, UserEmail="admin@test.local")


def _setup(db):
    if db.query(Tenant).filter_by(id=1).first() is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    module = Module(name=f"mod-{uid()}", display_name="M", tenant_id=1)
    db.add(module)
    db.flush()
    live = Resource(module_id=module.id, name=f"live-{uid()}", display_name="Live", enabled=True, tenant_id=1)
    retired = Resource(module_id=module.id, name=f"retired-{uid()}", display_name="Retired", enabled=False, tenant_id=1)
    db.add_all([live, retired])
    db.flush()
    template = RoleTemplate(tenant_id=1, name=f"T-{uid()}", display_name="T", hierarchy_level=4, is_system=False)
    db.add(template)
    db.flush()
    db.add_all([
        RoleTemplatePermission(role_template_id=template.id, resource_id=live.id, tenant_id=1, can_view=True),
        RoleTemplatePermission(role_template_id=template.id, resource_id=retired.id, tenant_id=1, can_view=True),
    ])
    db.flush()
    return template, live, retired


def test_read_does_not_return_a_retired_resource_row(db, actor):
    template, live, retired = _setup(db)
    detail = get_role_template(template.id, db=db, current_user=actor)
    assert [p["resource_id"] for p in detail["permissions"]] == [live.id]


def test_save_drops_a_retired_resource_row_and_keeps_the_rest(db, actor):
    template, live, retired = _setup(db)
    data = RoleTemplateUpdate(permissions=[
        PermissionInput(resource_id=live.id, can_view=True, can_edit=True),
        PermissionInput(resource_id=retired.id, can_view=True),
    ])
    result = update_role_template(template.id, data, db=db, current_user=actor)
    assert result is not None
    rows = db.query(RoleTemplatePermission).filter(RoleTemplatePermission.role_template_id == template.id).all()
    assert [(r.resource_id, r.can_edit) for r in rows] == [(live.id, True)]


def test_save_drops_a_resource_id_that_does_not_exist(db, actor):
    template, live, _ = _setup(db)
    data = RoleTemplateUpdate(permissions=[
        PermissionInput(resource_id=live.id, can_view=True),
        PermissionInput(resource_id=999_999_999, can_view=True),
    ])
    update_role_template(template.id, data, db=db, current_user=actor)
    rows = db.query(RoleTemplatePermission).filter(RoleTemplatePermission.role_template_id == template.id).all()
    assert [r.resource_id for r in rows] == [live.id]
