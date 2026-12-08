"""Reactivating a deactivated user, and the top bar's global search (candidates, jobs, employees).

Reactivation: a person deactivated because they have history can sign in again, with their existing password.
Search: one call returns candidates, jobs and employees the caller may see, inside their scope; no financial data.
"""
from datetime import datetime

import pytest
from sqlalchemy.orm import Session

from app.models.employee import Employee
from tests import factories
from tests.hiring_fixtures import full_access_role
from tests.scope_fixtures import ApiClient, person, two_bu_world, uid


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
def api(db):
    client = ApiClient(db)
    yield client
    client.close()


@pytest.fixture
def world(db):
    w = two_bu_world(db)
    db.commit()
    return w


# --- reactivation -------------------------------------------------------------------------

def test_a_deactivated_user_can_be_reactivated(db, api, world):
    worker = person(db, world.partner_role, "Deactivated person")
    worker.terminated_at = datetime(2026, 11, 1)
    db.commit()

    response = api.post(world.org_user, f"/api/v1/hr/users/{worker.UserID}/reactivate")

    assert response.status_code == 200, response.text
    db.refresh(worker)
    assert worker.terminated_at is None
    assert worker.terminated_by_user_id is None


def test_reactivating_an_active_user_is_refused(db, api, world):
    worker = person(db, world.partner_role, "Active person")
    db.commit()

    response = api.post(world.org_user, f"/api/v1/hr/users/{worker.UserID}/reactivate")

    assert response.status_code == 400
    assert "already active" in response.json()["detail"]


def test_reactivation_needs_the_users_edit_permission(db, api, world):
    worker = person(db, world.partner_role, "Stays deactivated")
    worker.terminated_at = datetime(2026, 11, 1)
    db.commit()

    # the partner's role has the full matrix in the test world, so use a role with no users-access-control rights
    from app.models.role_template import Resource, RoleTemplatePermission
    from app.services.role_template_permission_service import invalidate_permissions

    limited = person(db, full_access_role(db), "Limited")
    resource = db.query(Resource).filter_by(tenant_id=1, name="users-access-control").first()
    db.query(RoleTemplatePermission).filter_by(role_template_id=limited.role_template_id,
                                               resource_id=resource.id).delete()
    db.commit()
    invalidate_permissions()

    response = api.post(limited, f"/api/v1/hr/users/{worker.UserID}/reactivate")

    assert response.status_code == 403
    db.refresh(worker)
    assert worker.terminated_at is not None


# --- global search ------------------------------------------------------------------------

def test_search_finds_candidates_jobs_and_employees_by_name(db, api, world):
    factories.candidate(db, candidateFirstName="Zelda", candidateLastName=f"Quux{uid()}")
    factories.employee(db, first_name="Zelda", last_name=f"Employee{uid()}")
    db.commit()

    body = api.get(world.org_user, "/api/v1/search", params={"q": "Zelda"}).json()

    assert len(body["candidates"]) >= 1
    assert len(body["employees"]) >= 1
    assert all(c["title"].startswith("Zelda") for c in body["candidates"])


def test_search_matches_jobs_by_title(db, api, world):
    body = api.get(world.org_user, "/api/v1/search", params={"q": "Job A"}).json()

    assert [j["title"] for j in body["jobs"]] == ["Job A"]
    assert body["jobs"][0]["url"].endswith("/workspace")


def test_search_stays_inside_the_callers_business_unit(db, api, world):
    # partner A runs a BU A only: Job B belongs to BU B and must not appear
    visible = api.get(world.partner_a, "/api/v1/search", params={"q": "Job B"}).json()
    assert visible["jobs"] == []

    org_wide = api.get(world.org_user, "/api/v1/search", params={"q": "Job B"}).json()
    assert [j["title"] for j in org_wide["jobs"]] == ["Job B"]


def test_search_returns_no_financial_fields(db, api, world):
    body = api.get(world.org_user, "/api/v1/search", params={"q": "Job A"}).json()

    for kind in ("candidates", "jobs", "employees"):
        for item in body[kind]:
            assert set(item) == {"id", "title", "subtitle", "url"}


def test_short_or_blank_queries_return_nothing(db, api, world):
    for q in ("", " ", "a"):
        body = api.get(world.org_user, "/api/v1/search", params={"q": q}).json()
        assert body["candidates"] == body["jobs"] == body["employees"] == []


def test_search_treats_wildcards_as_plain_text(db, api, world):
    body = api.get(world.org_user, "/api/v1/search", params={"q": "%"}).json()
    assert body["jobs"] == [] and body["candidates"] == [] and body["employees"] == []


def test_a_kind_is_omitted_without_its_view_permission(db, api, world):
    from app.models.role_template import Resource, RoleTemplatePermission
    from app.services.role_template_permission_service import invalidate_permissions

    no_jobs = person(db, full_access_role(db), "No jobs")
    resource = db.query(Resource).filter_by(tenant_id=1, name="jobs").first()
    db.query(RoleTemplatePermission).filter_by(role_template_id=no_jobs.role_template_id,
                                               resource_id=resource.id).delete()
    db.commit()
    invalidate_permissions()

    body = api.get(no_jobs, "/api/v1/search", params={"q": "Job A"}).json()

    assert body["jobs"] == []
