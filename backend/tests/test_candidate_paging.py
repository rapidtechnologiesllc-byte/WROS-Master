"""#650: at 38K candidates the list is paged, searched and counted on the server, over the same scope as before."""
import datetime as dt
import uuid

import pytest
from sqlalchemy.orm import Session

from app.models.candidate import Candidate, CandidateStatus
from app.models.hiring_pipeline import HiringPipeline
from app.models.candidate_ownership import POOL_BU, CandidateOwnership
from app.models.tenant import Tenant
from app.services import candidate_list_service as listing
from tests.scope_fixtures import ApiClient, two_bu_world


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
def w(db):
    if not db.get(Tenant, 1):
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    return two_bu_world(db)


@pytest.fixture
def api(db):
    client = ApiClient(db)
    yield client
    client.close()


def _candidate(db, first, *, days_ago=0, status=None, pipeline=None, title="Engineer", location="Pune"):
    tag = uuid.uuid4().hex[:8]
    c = Candidate(candidateID=f"C-{tag}", candidateFirstName=first, candidateLastName="Rao",
                  candidateEmail=f"{first.lower()}.{tag}@example.com", candidatePassword="x", tenant_id=1,
                  candidateJobTitle=title, candidateCurrentLocation=location,
                  candidateCreatedAt=dt.datetime(2030, 1, 1) - dt.timedelta(days=days_ago))
    db.add(c)
    db.flush()
    if status or pipeline:
        db.add(CandidateStatus(candidateID=c.candidateID, status=status or "Active", piplineStatus=pipeline or "Applied"))
        # a later row does not change the status: the first row is the candidate's status
        db.add(CandidateStatus(candidateID=c.candidateID, status="Active", piplineStatus="Applied"))
    db.commit()
    return c


def test_pages_newest_first_with_totals_and_archived_apart(db, w):
    made = [_candidate(db, f"Asha{i}", days_ago=i) for i in range(5)]
    gone = _candidate(db, "Ravi", days_ago=1, status="Inactive")
    first = listing.candidate_page(db, w.org_user, page=1, page_size=2)
    ids = [r["candidate_id"] for r in first["candidates"]]
    assert ids == [made[0].candidateID, made[1].candidateID]
    assert first["active_total"] >= 5 and first["archived_total"] >= 1
    second = listing.candidate_page(db, w.org_user, page=2, page_size=2)
    assert [r["candidate_id"] for r in second["candidates"]] == [made[2].candidateID, made[3].candidateID]
    archived = listing.candidate_page(db, w.org_user, archived=True, page_size=200)
    assert gone.candidateID in {r["candidate_id"] for r in archived["candidates"]}
    assert gone.candidateID not in {r["candidate_id"] for r in
                                    listing.candidate_page(db, w.org_user, page_size=200)["candidates"]}
    row = first["candidates"][0]
    assert row["candidateCurrentLocation"] == "Pune" and row["candidate_name"] == "Asha0 Rao"
    with pytest.raises(ValueError):
        listing.candidate_page(db, w.org_user, page=0)
    with pytest.raises(ValueError):
        listing.candidate_page(db, w.org_user, page_size=500)


def test_search_matches_every_word_across_name_email_and_title(db, w):
    hit = _candidate(db, "Meenakshi", title="Guidewire Developer")
    _candidate(db, "Meenakshi", title="Tester")
    found = listing.candidate_page(db, w.org_user, q="meenakshi guidewire")
    assert [r["candidate_id"] for r in found["candidates"]] == [hit.candidateID] and found["total"] == 1
    assert listing.candidate_page(db, w.org_user, q=hit.candidateEmail.upper())["total"] == 1


def test_summary_counts_the_pipeline_without_archived_or_rejected(db, w):
    before = listing.candidate_summary(db, w.org_user)
    _candidate(db, "Kiran")
    _candidate(db, "Lata", pipeline="Rejected")
    _candidate(db, "Mohan", status="Inactive")
    after = listing.candidate_summary(db, w.org_user)
    assert after["total"] - before["total"] == 3
    assert after["archived"] - before["archived"] == 1
    assert after["in_pipeline"] - before["in_pipeline"] == 1


def test_stage_filter_and_the_funnel_read_the_open_hiring_pipelines(db, w):
    offered, accepted, screened, closed = (_candidate(db, n) for n in ("Om", "Pia", "Raj", "Sia"))
    for c, stage, done in ((offered, "OFFER", None), (accepted, "ACCEPTED", None), (screened, "SCREEN", None),
                           (closed, "OFFER", dt.datetime(2026, 1, 1))):
        db.add(HiringPipeline(tenant_id=1, candidate_id=c.candidateID, stage=stage, closed_at=done))
    db.commit()
    ready = listing.candidate_page(db, w.org_user, stages=["OFFER", "ACCEPTED"], page_size=200)
    assert {r["candidate_id"] for r in ready["candidates"]} >= {offered.candidateID, accepted.candidateID}
    assert not {screened.candidateID, closed.candidateID} & {r["candidate_id"] for r in ready["candidates"]}
    with pytest.raises(ValueError):
        listing.candidate_page(db, w.org_user, stages=["NOPE"])
    funnel = {s["stage"]: s["count"] for s in listing.candidate_summary(db, w.org_user)["stages"]}
    assert funnel["OFFER"] >= 1 and funnel["ACCEPTED"] >= 1 and funnel["SCREEN"] >= 1
    assert list(funnel)[0] == "SCREEN"  # pipeline order


def test_the_endpoints_follow_business_unit_scope(api, db, w):
    c = _candidate(db, "Zoya")
    page = api.get(w.org_user, "/api/v1/candidates/page?page_size=200&q=zoya")
    assert page.status_code == 200, page.text
    assert [r["candidate_id"] for r in page.json()["candidates"]] == [c.candidateID]
    assert api.get(w.org_user, "/api/v1/candidates/page?page=0").status_code == 400
    summary = api.get(w.org_user, "/api/v1/candidates/summary")
    assert summary.status_code == 200 and summary.json()["total"] >= 1
    # a business-unit user sees what the full list showed them: same scope rule, same rows
    full = {r["candidate_id"] for r in api.get(w.partner_a, "/api/v1/candidates/all").json()["candidates"]}
    paged = {r["candidate_id"] for r in api.get(w.partner_a, "/api/v1/candidates/page?page_size=200").json()["candidates"]}
    assert paged <= full and len(paged) == min(len(full), 200)


def test_status_all_is_scoped_to_tenant_and_business_unit(api, db, w):
    """It returned every tenant's candidates (names, emails), one query per candidate (20s at 38K)."""
    if not db.get(Tenant, 2):
        db.add(Tenant(id=2, name="other-tenant"))
        db.flush()
    mine = _candidate(db, "Neha", status="Active")
    other_bu = _candidate(db, "Omar")
    db.add(CandidateOwnership(candidateID=other_bu.candidateID, pool_status=POOL_BU, owned_by_bu_id=w.bu_b.id))
    other_tenant = _candidate(db, "Priya")
    other_tenant.tenant_id = 2
    db.commit()
    org = api.get(w.org_user, "/api/v1/status/all")
    assert org.status_code == 200, org.text
    seen = {r["candidate_id"] for r in org.json()["candidates"]}
    assert mine.candidateID in seen and other_bu.candidateID in seen and other_tenant.candidateID not in seen
    inactive = api.get(w.org_user, "/api/v1/status/all?status=Inactive").json()["candidates"]
    assert mine.candidateID not in {r["candidate_id"] for r in inactive}
    partner = api.get(w.partner_a, "/api/v1/status/all")
    if partner.status_code == 200:  # partners may lack the candidates view; when they have it, BU B stays out
        assert other_bu.candidateID not in {r["candidate_id"] for r in partner.json()["candidates"]}
    else:
        assert partner.status_code == 403
