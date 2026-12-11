"""job_creation_service.submit_job is the one job-creation path: the Create Job endpoint is a thin
wrapper around it, and Flash calls it directly with the requester as the user."""
import inspect
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.api.v1.endpoints import create_job as create_job_endpoint
from app.models.tenant import Tenant
from app.schemas.user import JobCreateRequest
from app.services.job_creation_service import submit_job
from tests.hiring_fixtures import full_access_role
from tests.scope_fixtures import person

ENQUEUE = "app.services.message_queue_service.MessageQueueService.enqueue"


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
def queued():
    calls = []

    def enqueue(task_name, task_id=None, data=None, **kw):
        calls.append(SimpleNamespace(task_name=task_name, task_id=task_id, data=data, kw=kw))
        return {"status": "queued", "task_id": task_id}

    with patch(ENQUEUE, side_effect=enqueue):
        yield calls


@pytest.fixture
def creator(db):
    if db.query(Tenant).filter_by(id=1).first() is None:
        db.add(Tenant(id=1, name="tenant-1"))
        db.flush()
    user = person(db, full_access_role(db), "Creator")
    db.flush()
    return user


def _request(**extra):
    body = {"job_title": "Rails Developer", "job_description": "Build things", "job_skills": "Ruby on Rails",
            "structured_skills": [{"name": "Ruby on Rails", "is_primary": True}], "min_experience_years": 5, "job_experience": "5+ years",
            "job_location": "Remote", "company_type": "Full time", "company_name": "", "job_status": "active"}
    body.update(extra)
    return JobCreateRequest(**body)


def test_submit_job_queues_the_job_in_the_callers_tenant_and_returns_its_id(db, creator, queued):
    job_id = submit_job(db, creator, _request(contact_person="string"))
    call = next(c for c in queued if c.task_name == "job_created_flash")
    assert call.task_id == f"job_created:{job_id}"
    assert call.data["job_id"] == job_id and call.data["tenant_id"] == creator.tenant_id
    assert call.data["created_by_user_id"] == creator.UserID and call.data["job_status"] == "active"
    assert call.data["contact_person"] is None  # swagger's "string" means not given
    assert call.data["structured_skills"][0]["name"] == "Ruby on Rails"


def test_submit_job_rejects_an_unknown_user_and_queues_nothing(db, creator, queued):
    with pytest.raises(HTTPException) as exc:
        submit_job(db, creator, _request(hiring_manager_id="U-nobody"))
    assert exc.value.status_code == 400 and "hiring_manager_id" in exc.value.detail
    assert queued == []


def test_the_endpoint_is_a_thin_wrapper_around_submit_job():
    source = inspect.getsource(create_job_endpoint.create_job)
    assert "submit_job(db, user, request)" in source
    assert "MessageQueueService" not in source


# #665 (CEO 2026-12-10): "When we open a job it has to be internal or external ... if internal client field shouldn't
# be there it has to be BlitzenX, if external then we ask for the client".

def _client(db, name):
    from app.models.client import Client

    client = Client(tenant_id=1, company_name=name)
    db.add(client)
    db.flush()
    return client


def _queued_job(queued):
    return next(c for c in queued if c.task_name == "job_created_flash").data


def test_an_internal_job_never_takes_a_client_and_is_our_company(db, creator, queued):
    acme = _client(db, f"Acme {creator.UserID[-4:]}")
    submit_job(db, creator, _request(hiring_for="INTERNAL", client_id=acme.id, company_name=acme.company_name))
    data = _queued_job(queued)
    assert data["client_id"] is None and data["company_name"] == db.get(Tenant, 1).name


def test_an_external_job_needs_a_real_client(db, creator, queued):
    with pytest.raises(HTTPException) as exc:
        submit_job(db, creator, _request(hiring_for="CLIENT"))
    assert exc.value.status_code == 400 and "client" in exc.value.detail
    ourselves = _client(db, db.get(Tenant, 1).name)  # our own company kept as a "client" record
    with pytest.raises(HTTPException):
        submit_job(db, creator, _request(hiring_for="CLIENT", client_id=ourselves.id))
    assert queued == []
    acme = _client(db, f"Acme {creator.UserID[-4:]}")
    submit_job(db, creator, _request(hiring_for="CLIENT", client_id=acme.id))
    data = _queued_job(queued)
    assert data["client_id"] == acme.id and data["company_name"] == acme.company_name


def test_our_own_company_as_a_client_record_is_an_internal_hire(db, creator, queued):
    ourselves = _client(db, db.get(Tenant, 1).name)
    submit_job(db, creator, _request(client_id=ourselves.id, company_name=ourselves.company_name))
    assert _queued_job(queued)["client_id"] is None


def test_the_recorded_kind_follows_a_client_change_on_edit(db, creator):
    from app.models.job_kind import CLIENT_DEMAND, REQUISITION, JobKind
    from app.schemas.user import JobUpdateRequest
    from tests import factories as f

    job = f.job(db)
    assert db.get(JobKind, job.jobID).kind == REQUISITION
    acme = _client(db, f"Acme {creator.UserID[-4:]}")
    create_job_endpoint.update_job(job.jobID, JobUpdateRequest(client_id=acme.id), db, creator)
    assert db.get(JobKind, job.jobID).kind == CLIENT_DEMAND
    create_job_endpoint.update_job(job.jobID, JobUpdateRequest(client_id=""), db, creator)
    assert db.get(JobKind, job.jobID).kind == REQUISITION


def test_the_fallback_description_fits_any_role():
    from app.tools.job_description_generator import generate_description_node

    with patch("app.tools.job_description_generator.get_llm", return_value=(None, None)):
        state = generate_description_node({"job_title": "Guidewire Recruiter", "job_description_oneliner": "",
                                           "experience": "3 years", "location": "Chennai",
                                           "generated_description": "", "skills_needed": [], "ai_generated": False})
    text = state["generated_description"]
    assert "Guidewire Recruiter" in text and not state["ai_generated"]
    for engineering in ("code review", "scalable", "technical initiatives"):
        assert engineering not in text
