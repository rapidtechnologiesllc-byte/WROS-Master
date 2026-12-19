"""#821: the offer carries the Job Title (an org role) and the function add-on onboarding starts
from. The Job Title must be a real role, the function must be an add-on (never a role's own
permission set), the position follows the Job Title, and the latest offer's role is what
onboarding reads."""
import uuid
import pytest
from datetime import date, timedelta

from app.models.org_structure import OrgRole
from app.models.role_template import RoleTemplate
from tests.hiring_fixtures import org_role
from tests.test_offer_gates import _headers, _pass, client, db, world  # noqa: F401  (shared fixtures)


def _role_offer_body(candidate, **extra):
    body = {"candidate_id": candidate.candidateID, "position": "ignored by the server", "org_role": "Engineer",
            "salary": "1800000", "hiring_manager_id": None,
            "joining_date": (date.today() + timedelta(days=20)).isoformat(),
            "offer_expire_date": (date.today() + timedelta(days=7)).isoformat()}
    body.update(extra)
    return body


def _add_hiring_manager(body, hr):
    body["hiring_manager_id"] = hr.UserID  # an offer always has someone to approve it
    return body


def _role_fixture_template(db, display_name, owner=None):
    template = RoleTemplate(tenant_id=1, name=f"t-{uuid.uuid4().hex[:8]}", display_name=display_name, enabled=True)
    db.add(template)
    db.flush()
    if owner is not None:
        db.add(OrgRole(tenant_id=1, name=owner, hierarchy_level=14, active=True, role_template_id=template.id))
    db.commit()
    return template


def _create_role_offer(client, hr, body):
    return client.post("/api/v1/offer-letter/create",
                       headers=_headers(hr.UserID, role_template_id=hr.role_template_id),
                       json=_add_hiring_manager(body, hr))


def test_the_position_follows_the_job_title_the_offer_carries(client, db, world):
    hr, candidate = world
    _pass(db, candidate, "L1", "L2")
    org_role(db)
    created = _create_role_offer(client, hr, _role_offer_body(candidate, org_role="Engineer", position="Senior Software Engineer"))
    assert created.status_code == 200, created.text
    assert created.json()["org_role"] == "Engineer"
    assert created.json()["position"] == "Engineer"  # one source: the letter says the Job Title


def test_a_job_title_that_is_not_a_role_is_refused(client, db, world):
    hr, candidate = world
    _pass(db, candidate, "L1", "L2")
    response = _create_role_offer(client, hr, _role_offer_body(candidate, org_role="Wizard of Sorts"))
    assert response.status_code == 400
    assert "is not a role" in response.json()["detail"]


def test_a_manage_role_permission_set_cannot_be_the_function_add_on(client, db, world):
    hr, candidate = world
    _pass(db, candidate, "L1", "L2")
    org_role(db)
    own_set = _role_fixture_template(db, "Partner permission set", owner=f"Partner-{uuid.uuid4().hex[:6]}")
    response = _create_role_offer(client, hr, _role_offer_body(candidate, role_template_id=own_set.id))
    assert response.status_code == 400, response.text


def test_role_choices_and_the_latest_offer_role_for_onboarding(client, db, world):
    hr, candidate = world
    _pass(db, candidate, "L1", "L2")
    org_role(db)
    function = _role_fixture_template(db, "Finance function")
    own_set = _role_fixture_template(db, "Lead permission set", owner=f"Lead-{uuid.uuid4().hex[:6]}")
    headers = _headers(hr.UserID, role_template_id=hr.role_template_id)

    choices = client.get("/api/v1/offer-letter/role-choices", headers=headers).json()
    assert "Engineer" in [r["name"] for r in choices["org_roles"]]
    addon_ids = [t["id"] for t in choices["function_addons"]]
    assert function.id in addon_ids and own_set.id not in addon_ids

    created = _create_role_offer(client, hr, _role_offer_body(candidate, org_role="Engineer", role_template_id=function.id))
    assert created.status_code == 200, created.text

    latest = client.get(f"/api/v1/offer-letter/latest-for-candidate/{candidate.candidateID}", headers=headers).json()
    assert latest["org_role"] == "Engineer"
    assert latest["role_template_id"] == function.id


def test_updating_the_job_title_moves_the_position_too(client, db, world):
    hr, candidate = world
    _pass(db, candidate, "L1", "L2")
    org_role(db)
    org_role(db, name="Senior Engineer", hierarchy_level=6)
    created = _create_role_offer(client, hr, _role_offer_body(candidate, org_role="Engineer")).json()
    headers = _headers(hr.UserID, role_template_id=hr.role_template_id)
    updated = client.put(f"/api/v1/offer-letter/update/{created['id']}", headers=headers,
                         json={"org_role": "Senior Engineer"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["org_role"] == "Senior Engineer"
    assert updated.json()["position"] == "Senior Engineer"


def test_conversion_refuses_a_posting_title_as_the_job_title(db, world):
    """#821: the Job Title is the internal org role. A client posting title never sets the level."""
    from app.services.employee_conversion_service import EmployeeConversionService

    _hr, candidate = world
    with pytest.raises(ValueError, match="Job Title"):
        EmployeeConversionService.convert_candidate_to_employee(
            db, candidate, joining_date=date.today(), business_unit_id=1, tenant_id=1,
            job_title="Guidewire BillingCenter Architect")


def test_conversion_refuses_a_job_title_that_is_not_an_org_role(db, world):
    from app.services.employee_conversion_service import EmployeeConversionService

    _hr, candidate = world
    with pytest.raises(ValueError, match="is not a role"):
        EmployeeConversionService.convert_candidate_to_employee(
            db, candidate, joining_date=date.today(), business_unit_id=1, tenant_id=1,
            org_role="Guidewire BillingCenter Architect")
