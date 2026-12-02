"""HubSpot -> WROS pipeline sync. HubSpot is replaced by a fake client, so these tests cover the
sync rules without network access. Each rule the sync promises has a test here."""
import json
from datetime import datetime
from unittest import mock

import pytest
from sqlalchemy.orm import Session

from app.models.activity_timeline import ActivityTimeline
from app.models.client import Client, ClientContact
from app.models.hubspot_link import HubSpotLink
from app.models.opportunity import Opportunity
from app.models.project import Project
from app.services import hubspot_sync_service as sync
from app.services.hubspot_client import HubSpotClient, HubSpotError
from app.services.hubspot_sync_service import STAGE_MAP, run_pipeline_sync


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


class FakeHubSpot:
    def __init__(self, deals=(), companies=(), contacts=(), activities=(), fail_with=None):
        self._deals = list(deals)
        self._companies = {c["id"]: c for c in companies}
        self._contacts = {c["id"]: c for c in contacts}
        self._activities = list(activities)
        self._fail_with = fail_with

    def pipeline_deals(self):
        if self._fail_with:
            raise self._fail_with
        return self._deals

    def companies(self, ids):
        return {i: self._companies[i] for i in ids if i in self._companies}

    def contacts(self, ids):
        return {i: self._contacts[i] for i in ids if i in self._contacts}

    def deal_activities(self, deal_ids):
        return self._activities


def deal(deal_id, name, stage, amount="24000", company=None, contacts=(), closedate=None):
    return {
        "id": deal_id,
        "properties": {"dealname": name, "dealstage": stage, "amount": amount, "pipeline": "default",
                       "closedate": closedate},
        "associations": {
            "companies": {"results": [{"id": company}] if company else []},
            "contacts": {"results": [{"id": c} for c in contacts]},
        },
    }


def company(company_id, name, domain=None):
    return {"id": company_id, "properties": {"name": name, "domain": domain}}


def contact(contact_id, email, first="Ada", last="Lovelace"):
    return {"id": contact_id, "properties": {"email": email, "firstname": first, "lastname": last}}


def opp_for(db: Session, hubspot_deal_id: str) -> Opportunity:
    link = db.query(HubSpotLink).filter_by(hubspot_object_type="deals", hubspot_id=hubspot_deal_id).one()
    return db.get(Opportunity, link.local_id)


def issues_of(run, category=None):
    import json
    items = json.loads(run.issues_json)
    return [i for i in items if category is None or i["category"] == category]


def test_a_prospect_deal_becomes_a_client_contact_and_opportunity(db):
    fake = FakeHubSpot(
        deals=[deal("d1", "Acme GW rollout", "165513340", "24000", company="c1", contacts=["k1"])],
        companies=[company("c1", "Acme Insurance", "acme.example")],
        contacts=[contact("k1", "ada@acme.example")],
    )
    run = run_pipeline_sync(db, fake)

    assert run.status == "SUCCEEDED", run.issues_json
    client = db.query(Client).filter(Client.company_name == "Acme Insurance").one()
    assert client.website == "acme.example"
    assert db.query(ClientContact).filter_by(client_id=client.id, email="ada@acme.example").count() == 1
    opp = opp_for(db, "d1")
    assert opp.client_id == client.id
    assert opp.stage == "QUALIFICATION"
    assert opp.revenue_value_usd_cents == 2_400_000  # $24,000 in cents


def test_rerunning_updates_the_same_rows_and_never_duplicates(db):
    first = FakeHubSpot(deals=[deal("d1", "X", "165513340", "1000", company="c1")],
                        companies=[company("c1", "Acme")])
    run_pipeline_sync(db, first)
    second = FakeHubSpot(deals=[deal("d1", "X", "165513340", "5000", company="c1")],
                         companies=[company("c1", "Acme Renamed")])
    run = run_pipeline_sync(db, second)

    assert db.query(Client).count() == 1
    assert db.query(Opportunity).filter(Opportunity.client_id == opp_for(db, "d1").client_id).count() == 1
    opp = opp_for(db, "d1")
    assert opp.revenue_value_usd_cents == 500_000
    assert db.query(Client).one().company_name == "Acme Renamed"
    assert run.status == "SUCCEEDED"


def test_an_open_stage_move_past_qualification_needs_a_job_and_is_reported(db):
    fake = FakeHubSpot(deals=[deal("d2", "Beta", "qualifiedtobuy", company="c2")],
                       companies=[company("c2", "Beta Corp")])
    run = run_pipeline_sync(db, fake)

    assert run.status == "PARTIAL"
    blocked = issues_of(run, "STAGE_BLOCKED")
    assert len(blocked) == 1
    assert "Add the role" in blocked[0]["message"]
    assert opp_for(db, "d2").stage == "QUALIFICATION"  # not moved, not faked


def test_an_open_stage_move_is_applied_once_the_opportunity_has_a_job(db):
    fake = FakeHubSpot(deals=[deal("d3", "Gamma", "presentationscheduled", company="c3")],
                       companies=[company("c3", "Gamma Ltd")])
    with mock.patch("app.services.opportunity_service.job_count", return_value=1):
        run = run_pipeline_sync(db, fake)

    assert run.status == "SUCCEEDED", run.issues_json
    opp = opp_for(db, "d3")
    assert opp.stage == "PROPOSAL"
    assert opp.probability_pct == 50


def test_closed_deals_are_not_synced_at_all(db):
    fake = FakeHubSpot(
        deals=[deal("d4", "Delta", "closedwon", amount="50000", company="c4"),
               deal("d5", "Epsilon", "closedlost", amount="9000", company="c5")],
        companies=[company("c4", "Delta Co"), company("c5", "Epsilon Inc")],
    )
    run = run_pipeline_sync(db, fake)

    assert run.status == "SUCCEEDED", run.issues_json
    assert json.loads(run.counts_json)["deals_closed_skipped"] == 2
    assert db.query(Opportunity).count() == 0
    assert db.query(Client).count() == 0


def test_a_deal_closed_in_hubspot_while_open_in_wros_is_reported_not_changed(db):
    run_pipeline_sync(db, FakeHubSpot(deals=[deal("d11", "Eta", "165513340", company="c11")],
                                      companies=[company("c11", "Eta Co")]))
    run = run_pipeline_sync(db, FakeHubSpot(deals=[deal("d11", "Eta", "closedwon", company="c11")],
                                            companies=[company("c11", "Eta Co")]))

    assert issues_of(run, "CLOSED_IN_HUBSPOT"), run.issues_json
    assert opp_for(db, "d11").stage == "QUALIFICATION"  # WROS decides; the sync does not close it


def test_a_deal_without_a_positive_amount_is_reported_and_the_others_still_sync(db):
    fake = FakeHubSpot(
        deals=[deal("d6", "No value", "165513340", amount=None, company="c6"),
               deal("d7", "Has value", "165513340", amount="12000", company="c7")],
        companies=[company("c6", "Six Co"), company("c7", "Seven Co")],
    )
    run = run_pipeline_sync(db, fake)

    assert [i["deal_id"] for i in issues_of(run, "NO_AMOUNT")] == ["d6"]
    assert opp_for(db, "d7").revenue_value_usd_cents == 1_200_000
    assert db.query(HubSpotLink).filter_by(hubspot_object_type="deals", hubspot_id="d6").count() == 0


def test_a_deal_without_a_company_is_reported_not_guessed(db):
    run = run_pipeline_sync(db, FakeHubSpot(deals=[deal("d8", "Orphan", "165513340")]))

    assert issues_of(run, "NO_COMPANY")
    assert db.query(Opportunity).count() == 0


def test_a_contact_without_email_is_reported_and_not_stored(db):
    fake = FakeHubSpot(deals=[deal("d9", "Nameless", "165513340", company="c9", contacts=["k9"])],
                       companies=[company("c9", "Nine Co")],
                       contacts=[contact("k9", "")])
    run = run_pipeline_sync(db, fake)

    assert issues_of(run, "CONTACT_NO_EMAIL")
    assert db.query(ClientContact).count() == 0
    assert opp_for(db, "d9").stage == "QUALIFICATION"  # the deal itself still synced


def test_one_broken_deal_does_not_stop_the_rest(db):
    real_upsert = sync._upsert_client

    def boom_for_bad(db_, company_, hubspot_id):
        if company_["properties"]["name"] == "Broken Co":
            raise RuntimeError("simulated defect")
        return real_upsert(db_, company_, hubspot_id)

    fake = FakeHubSpot(
        deals=[deal("bad", "Bad", "165513340", company="cb"), deal("good", "Good", "165513340", company="cg")],
        companies=[company("cb", "Broken Co"), company("cg", "Good Co")],
    )
    with mock.patch.object(sync, "_upsert_client", side_effect=boom_for_bad):
        run = run_pipeline_sync(db, fake)

    errors = issues_of(run, "ERROR")
    assert [e["deal_id"] for e in errors] == ["bad"]
    assert "simulated defect" in errors[0]["message"]
    assert run.status == "PARTIAL"
    assert opp_for(db, "good").stage == "QUALIFICATION"


def test_activities_land_on_the_opportunity_once(db):
    activity = {"object_type": "calls", "hubspot_id": "a1",
                "properties": {"hs_call_title": "Discovery call", "hs_call_body": "Wants Guidewire",
                               "hs_timestamp": "2026-11-20T15:00:00Z"},
                "deal_ids": ["d10"]}
    fake = FakeHubSpot(deals=[deal("d10", "Zeta", "165513340", company="c10")],
                       companies=[company("c10", "Zeta Co")], activities=[activity])
    run_pipeline_sync(db, fake)
    run_pipeline_sync(db, fake)

    entries = db.query(ActivityTimeline).filter(ActivityTimeline.entity_type == "opportunity",
                                                ActivityTimeline.entity_id == opp_for(db, "d10").id).all()
    assert len(entries) == 1
    assert entries[0].action == "hubspot_call"
    assert "Discovery call" in entries[0].description
    assert entries[0].created_at == datetime(2026, 11, 20, 15, 0, 0)


def test_hubspot_unreachable_fails_the_run_and_writes_nothing(db):
    run = run_pipeline_sync(db, FakeHubSpot(fail_with=HubSpotError("HubSpot unreachable: ConnectionError")))

    assert run.status == "FAILED"
    assert "unreachable" in run.error
    assert db.query(Client).count() == 0


def test_the_client_refuses_to_run_without_a_token():
    with pytest.raises(HubSpotError, match="HUBSPOT_ACCESS_TOKEN"):
        HubSpotClient(token="")


def test_every_stage_maps_to_the_nearest_wros_probability_band():
    """The mapping is not a guess: each HubSpot stage goes to the WROS stage whose win probability
    is closest to HubSpot's own probability for that stage (read from the portal). Contract Sent is
    the one deliberate exception: 0.9 is nearest CONTRACT, but it is not signed."""
    hubspot_probability = {
        "165513340": 0.1, "appointmentscheduled": 0.2, "qualifiedtobuy": 0.4,
        "presentationscheduled": 0.6, "decisionmakerboughtin": 0.8, "contractsent": 0.9,
    }
    wros_band = {"QUALIFICATION": 10, "PROSPECT": 25, "PROPOSAL": 50, "NEGOTIATION": 75, "CONTRACT": 100}
    for stage, probability in hubspot_probability.items():
        nearest = min(wros_band, key=lambda s: abs(wros_band[s] - probability * 100))
        if stage == "contractsent":
            assert STAGE_MAP[stage] == "NEGOTIATION" and nearest == "CONTRACT"
        else:
            assert STAGE_MAP[stage] == nearest, stage


def test_the_sync_never_applies_contract_or_active_on_its_own():
    assert not (sync.AUTO_APPLY_STAGES & {"CONTRACT", "ACTIVE", "LOST"})
    assert sync.CLOSED_HUBSPOT_STAGES == {"closedwon", "closedlost"}
    assert not (set(STAGE_MAP.values()) & {"CONTRACT", "ACTIVE", "LOST"})
