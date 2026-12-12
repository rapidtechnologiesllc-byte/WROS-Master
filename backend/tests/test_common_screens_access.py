"""#742 (CEO 2026-12-11, "list down all of them that should be open and not restricted"): the everyday screens
every employee uses check the right every employee holds (my-tasks view), never an admin one."""
import pytest

from app.models.location import Location
from app.models.role_template import Module, Resource, RoleTemplate, RoleTemplatePermission
from tests import factories
from tests.scope_fixtures import ApiClient


def _role(db, grants):
    """A role with exactly these rights: {"resource": ("view", "edit", ...)}."""
    from app.contracts.api_contract import MODULES_AND_RESOURCES

    role = RoleTemplate(tenant_id=1, name=f"common-{factories.uid()}", display_name="Common", hierarchy_level=5,
                        enabled=True, org_level_access=False, specialization="General")
    db.add(role)
    db.flush()
    for name, actions in grants.items():
        module_name = next(m for m, names in MODULES_AND_RESOURCES.items() if name in names)
        module = db.query(Module).filter_by(name=module_name).first()
        if module is None:
            module = Module(tenant_id=1, name=module_name, display_name=module_name, enabled=True)
            db.add(module)
            db.flush()
        resource = db.query(Resource).filter_by(module_id=module.id, name=name).first()
        if resource is None:
            resource = Resource(tenant_id=1, module_id=module.id, name=name, display_name=name, enabled=True)
            db.add(resource)
            db.flush()
        db.add(RoleTemplatePermission(role_template_id=role.id, resource_id=resource.id, tenant_id=1,
                                      **{f"can_{a}": True for a in actions}))
    db.flush()
    return role


def _person(db, grants):
    return factories.user(db, UserName="Staff Member", role_template_id=_role(db, grants).id)


@pytest.fixture
def api(db):
    from app.models.tenant import Tenant

    if db.get(Tenant, 1) is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    client = ApiClient(db)
    yield client
    client.close()


def test_any_employee_can_open_the_help_desk(db, api):
    staff = _person(db, {"my-tasks": ("view",)})
    db.commit()
    for path in ("/api/v1/tickets/categories", "/api/v1/tickets/templates", "/api/v1/tickets/people?q=a",
                 "/api/v1/tasks/assignees"):
        assert api.get(staff, path).status_code == 200, path
    assert api.post(staff, "/api/v1/tickets", json={}).status_code != 403  # refused only for a bad form


def test_routing_administration_stays_restricted(db, api):
    staff = _person(db, {"my-tasks": ("view",)})
    db.commit()
    assert api.get(staff, "/api/v1/tickets/admin/sla-policies").status_code == 403


def test_anyone_reads_the_thunder_switch_but_only_an_editor_flips_it(db, api):
    staff = _person(db, {"my-tasks": ("view",)})
    viewer = _person(db, {"my-tasks": ("view",), "ai-config": ("view",)})
    editor = _person(db, {"my-tasks": ("view",), "ai-config": ("view", "edit")})
    db.commit()
    assert api.get(staff, "/api/v1/admin/tenant/thunder-enabled").status_code == 200
    assert api.patch(viewer, "/api/v1/admin/tenant/thunder-enabled", json={"enabled": True}).status_code == 403
    assert api.patch(editor, "/api/v1/admin/tenant/thunder-enabled", json={"enabled": True}).status_code == 200


def test_employee_editors_get_the_company_choices_without_user_admin(db, api):
    company = Location(tenant_id=1, name=f"co-{factories.uid()}")
    db.add(company)
    staff = _person(db, {"my-tasks": ("view",)})
    editor = _person(db, {"my-tasks": ("view",), "employees": ("view", "edit")})
    db.commit()
    assert api.get(staff, "/api/v1/employees/company-options").status_code == 403
    response = api.get(editor, "/api/v1/employees/company-options")
    assert response.status_code == 200
    assert {"id": company.id, "name": company.name} in response.json()["companies"]
