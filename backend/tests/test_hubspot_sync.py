"""HubSpot <-> WROS pipeline sync. HubSpot is replaced by a fake that stores writes and returns them on
the next read, so each test can check a full round trip without network access."""
import json
from datetime import date, datetime
from unittest import mock

import pytest
from sqlalchemy.orm import Session

from app.models.activity_timeline import ActivityTimeline
from app.models.client import Client, ClientContact
from app.models.hubspot_link import HubSpotDealState, HubSpotLink
from app.models.opportunity import Opportunity
from app.models.project import Project
from app.services import hubspot_sync_service as sync
from app.services.hubspot_client import HubSpotClient, HubSpotError
from app.services.hubspot_sync_service import REVERSE_STAGE_MAP, STAGE_MAP, decide, run_pipeline_sync
from app.services.opportunity_service import create_opportunity

DEFAULT_MODIFIED = "2026-12-01T00:00:00.000Z"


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
    """Stores deals; writes change the stored deal, so the next read shows them, like HubSpot."""

    def __init__(self, deals=(), companies=(), contacts=(), activities=(), fail_with=None, write_error=None):
        self._deals = {d["id"]: d for d in deals}
        self._companies = {c["id"]: c for c in companies}
        self._contacts = {c["id"]: c for c in contacts}
        self._activities = list(activities)
        self._fail_with = fail_with
        self.write_error = write_error
        self.updates = []
        self.created = []

    def pipeline_deals(self):
        if self._fail_with:
            raise self._fail_with
        return list(self._deals.values())

    def companies(self, ids):
        return {i: self._companies[i] for i in ids if i in self._companies}

    def contacts(self, ids):
        return {i: self._contacts[i] for i in ids if i in self._contacts}

    def deal_activities(self, deal_ids):
        return self._activities

    def update_deal(self, deal_id, properties):
        if self.write_error:
            raise self.write_error
        self.updates.append((deal_id, dict(properties)))
        self._deals[deal_id]["properties"].update(properties)
        self._deals[deal_id]["properties"]["hs_lastmodifieddate"] = DEFAULT_MODIFIED

    def create_deal(self, properties, company_id):
        if self.write_error:
            raise self.write_error
        new_id = f"new{len(self.created) + 1}"
        self.created.append((new_id, dict(properties), company_id))
        self._deals[new_id] = {
            "id": new_id,
            "properties": dict(properties, hs_lastmodifieddate=DEFAULT_MODIFIED),
            "associations": {"companies": {"results": [{"id": company_id}]}, "contacts": {"results": []}},
        }
        return new_id

    def set_hubspot_change(self, deal_id, **props):
        """Simulates a person editing the deal in HubSpot."""
        self._deals[deal_id]["properties"].update(props)
        self._deals[deal_id]["properties"]["hs_lastmodifieddate"] = props.pop("_modified", DEFAULT_MODIFIED)


def deal(deal_id, name, stage, amount="24000", company=None, contacts=(), closedate=None):
    return {
        "id": deal_id,
        "properties": {"dealname": name, "dealstage": stage, "amount": amount, "pipeline": "default",
                       "closedate": closedate, "hs_lastmodifieddate": DEFAULT_MODIFIED},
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
    items = json.loads(run.issues_json)
    return [i for i in items if category is None or i["category"] == category]


def counts_of(run):
    return json.loads(run.counts_json)


# --- conflict rule, pure ------------------------------------------------------------------------

def test_a_change_on_one_side_is_applied_to_the_other():
    assert decide("b", "A", "a", "A", DEFAULT_MODIFIED, datetime(2026, 1, 1)) == ("TO_WROS", False)
    assert decide("a", "B", "a", "A", DEFAULT_MODIFIED, datetime(2026, 1, 1)) == ("TO_HUBSPOT", False)


def test_no_change_on_either_side_is_a_no_op():
    assert decide("a", "A", "a", "A", DEFAULT_MODIFIED, datetime(2026, 1, 1)) == ("NOOP", False)


def test_a_change_on_both_sides_is_a_conflict_won_by_the_most_recent_change():
    newer_hubspot = datetime(2026, 12, 2)
    assert decide("b", "B", "a", "A", newer_hubspot, datetime(2026, 12, 1)) == ("TO_WROS", True)
    assert decide("b", "B", "a", "A", datetime(2026, 11, 1), datetime(2026, 12, 1)) == ("TO_HUBSPOT", True)
    assert decide("b", "B", "a", "A", None, datetime(2026, 12, 1)) == ("TO_HUBSPOT", True)


# --- inbound -------------------------------------------------------------------------------------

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
    assert opp.revenue_value_usd_cents == 2_400_000


def test_rerunning_with_no_changes_writes_nothing_and_duplicates_nothing(db):
    fake = FakeHubSpot(deals=[deal("d1", "X", "165513340", "1000", company="c1")], companies=[company("c1", "Acme")])
    run_pipeline_sync(db, fake)
    run = run_pipeline_sync(db, fake)

    assert db.query(Client).count() == 1
    assert db.query(Opportunity).filter(Opportunity.client_id == opp_for(db, "d1").client_id).count() == 1
    assert fake.updates == [] and fake.created == []
    assert run.status == "SUCCEEDED", run.issues_json


def test_an_open_stage_move_past_qualification_needs_a_job_and_is_reported(db):
    fake = FakeHubSpot(deals=[deal("d2", "Beta", "qualifiedtobuy", company="c2")],
                       companies=[company("c2", "Beta Corp")])
    run = run_pipeline_sync(db, fake)

    assert run.status == "PARTIAL"
    blocked = issues_of(run, "STAGE_BLOCKED")
    assert len(blocked) == 1 and "Add the role" in blocked[0]["message"]
    assert opp_for(db, "d2").stage == "QUALIFICATION"


def test_a_blocked_stage_is_still_reported_on_the_next_run(db):
    fake = FakeHubSpot(deals=[deal("d2b", "Beta", "qualifiedtobuy", company="c2b")],
                       companies=[company("c2b", "Beta Two")])
    run_pipeline_sync(db, fake)
    run = run_pipeline_sync(db, fake)

    assert issues_of(run, "STAGE_BLOCKED"), run.issues_json


def test_an_open_stage_move_is_applied_once_the_opportunity_has_a_job(db):
    fake = FakeHubSpot(deals=[deal("d3", "Gamma", "presentationscheduled", company="c3")],
                       companies=[company("c3", "Gamma Ltd")])
    with mock.patch("app.services.opportunity_service.job_count", return_value=1):
        run = run_pipeline_sync(db, fake)

    assert run.status == "SUCCEEDED", run.issues_json
    opp = opp_for(db, "d3")
    assert opp.stage == "PROPOSAL" and opp.probability_pct == 50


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
                       companies=[company("c9", "Nine Co")], contacts=[contact("k9", "")])
    run = run_pipeline_sync(db, fake)

    assert issues_of(run, "CONTACT_NO_EMAIL")
    assert db.query(ClientContact).count() == 0
    assert opp_for(db, "d9").stage == "QUALIFICATION"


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


# --- two-way: HubSpot -> WROS -------------------------------------------------------------------

def test_an_amount_changed_in_hubspot_reaches_wros(db):
    fake = FakeHubSpot(deals=[deal("h1", "X", "165513340", "1000", company="hc1")], companies=[company("hc1", "Acme")])
    run_pipeline_sync(db, fake)
    fake.set_hubspot_change("h1", amount="5000")
    run = run_pipeline_sync(db, fake)

    assert opp_for(db, "h1").revenue_value_usd_cents == 500_000
    assert counts_of(run)["fields_pulled"] == 1
    assert fake.updates == []  # nothing is written back


def test_a_stage_changed_in_hubspot_reaches_wros(db):
    fake = FakeHubSpot(deals=[deal("h2", "Y", "165513340", company="hc2")], companies=[company("hc2", "Beta")])
    run_pipeline_sync(db, fake)
    fake.set_hubspot_change("h2", dealstage="presentationscheduled")
    with mock.patch("app.services.opportunity_service.job_count", return_value=1):
        run = run_pipeline_sync(db, fake)

    assert opp_for(db, "h2").stage == "PROPOSAL"
    assert run.status == "SUCCEEDED", run.issues_json


def test_hubspot_closed_lost_closes_the_open_wros_opportunity(db):
    fake = FakeHubSpot(deals=[deal("h3", "Z", "165513340", company="hc3")], companies=[company("hc3", "Gamma")])
    run_pipeline_sync(db, fake)
    fake.set_hubspot_change("h3", dealstage="closedlost")
    run = run_pipeline_sync(db, fake)

    assert opp_for(db, "h3").stage == "LOST"
    assert run.status == "SUCCEEDED", run.issues_json


def test_hubspot_closed_won_is_reported_and_never_applied_automatically(db):
    fake = FakeHubSpot(deals=[deal("h4", "W", "165513340", company="hc4")], companies=[company("hc4", "Delta")])
    run_pipeline_sync(db, fake)
    fake.set_hubspot_change("h4", dealstage="closedwon")
    with mock.patch("app.services.opportunity_service.job_count", return_value=1):
        run = run_pipeline_sync(db, fake)
        again = run_pipeline_sync(db, fake)

    opp = opp_for(db, "h4")
    assert opp.stage == "QUALIFICATION"
    assert db.query(Project).filter(Project.opportunity_id == opp.id).count() == 0
    assert issues_of(run, "NEEDS_CONFIRMATION")
    assert issues_of(again, "NEEDS_CONFIRMATION")  # still visible until someone decides in WROS


def test_a_closed_deal_never_seen_before_is_not_imported(db):
    fake = FakeHubSpot(deals=[deal("h5", "V", "closedlost", company="hc5")], companies=[company("hc5", "Epsilon")])
    run = run_pipeline_sync(db, fake)

    assert counts_of(run)["deals_closed_skipped"] == 1
    assert db.query(Opportunity).count() == 0


def test_a_stage_changed_on_both_sides_is_a_conflict_and_hubspot_wins_when_newer(db):
    fake = FakeHubSpot(deals=[deal("h6", "C", "165513340", company="hc6")], companies=[company("hc6", "Eta")])
    run_pipeline_sync(db, fake)
    opp = opp_for(db, "h6")
    opp.stage = "NEGOTIATION"  # WROS change since the agreed baseline (QUALIFICATION)
    opp.updated_at = datetime(2026, 11, 1)
    db.flush()
    fake.set_hubspot_change("h6", dealstage="presentationscheduled", _modified="2026-12-02T00:00:00.000Z")
    with mock.patch("app.services.opportunity_service.job_count", return_value=1):
        run = run_pipeline_sync(db, fake)

    assert counts_of(run)["conflicts_resolved"] == 1
    assert issues_of(run, "CONFLICT_RESOLVED")
    assert opp_for(db, "h6").stage == "PROPOSAL"  # HubSpot changed more recently, so it wins
    assert fake.updates == []  # the winner is already in place; nothing is written back


def test_a_stage_changed_on_both_sides_is_a_conflict_and_wros_wins_when_newer(db):
    fake = FakeHubSpot(deals=[deal("h7", "C2", "165513340", company="hc7")], companies=[company("hc7", "Theta")])
    run_pipeline_sync(db, fake)
    opp = opp_for(db, "h7")
    opp.stage = "NEGOTIATION"
    opp.updated_at = datetime(2026, 12, 3)
    db.flush()
    fake.set_hubspot_change("h7", dealstage="presentationscheduled", _modified="2026-12-02T00:00:00.000Z")
    run = run_pipeline_sync(db, fake)

    assert counts_of(run)["conflicts_resolved"] == 1
    assert opp_for(db, "h7").stage == "NEGOTIATION"
    assert ("h7", {"dealstage": REVERSE_STAGE_MAP["NEGOTIATION"]}) in fake.updates


# --- two-way: WROS -> HubSpot --------------------------------------------------------------------

def test_a_stage_changed_in_wros_is_pushed_to_hubspot(db):
    fake = FakeHubSpot(deals=[deal("w1", "P", "165513340", company="wc1")], companies=[company("wc1", "Acme")])
    run_pipeline_sync(db, fake)
    opp = opp_for(db, "w1")
    with mock.patch("app.services.opportunity_service.job_count", return_value=1):
        from app.services.opportunity_service import transition_stage
        transition_stage(db, opp, "PROPOSAL", changed_by=None)
        db.flush()
        run = run_pipeline_sync(db, fake)

    assert ("w1", {"dealstage": REVERSE_STAGE_MAP["PROPOSAL"]}) in fake.updates
    assert fake._deals["w1"]["properties"]["dealstage"] == REVERSE_STAGE_MAP["PROPOSAL"]
    assert counts_of(run)["fields_pushed"] >= 1
    assert run.status == "SUCCEEDED", run.issues_json


def test_an_amount_changed_in_wros_is_pushed_to_hubspot(db):
    fake = FakeHubSpot(deals=[deal("w2", "Q", "165513340", "1000", company="wc2")], companies=[company("wc2", "Beta")])
    run_pipeline_sync(db, fake)
    opp = opp_for(db, "w2")
    opp.revenue_value_usd_cents = 750_000
    db.flush()
    run_pipeline_sync(db, fake)

    assert ("w2", {"amount": "7500.00"}) in fake.updates
    assert fake._deals["w2"]["properties"]["amount"] == "7500.00"


def test_a_failed_write_is_reported_and_retried_on_the_next_run(db):
    fake = FakeHubSpot(deals=[deal("w3", "R", "165513340", "1000", company="wc3")], companies=[company("wc3", "Gamma")])
    run_pipeline_sync(db, fake)
    opp = opp_for(db, "w3")
    opp.revenue_value_usd_cents = 900_000
    db.flush()
    fake.write_error = HubSpotError("HubSpot 429 on deals: rate limited")
    failed = run_pipeline_sync(db, fake)

    assert issues_of(failed, "HUBSPOT_WRITE_FAILED")
    fake.write_error = None
    retried = run_pipeline_sync(db, fake)

    assert ("w3", {"amount": "9000.00"}) in fake.updates
    assert issues_of(retried, "HUBSPOT_WRITE_FAILED") == []


def test_a_wros_contract_closes_the_deal_as_won_in_hubspot(db):
    fake = FakeHubSpot(deals=[deal("w4", "S", "165513340", company="wc4")], companies=[company("wc4", "Delta")])
    run_pipeline_sync(db, fake)
    opp = opp_for(db, "w4")
    opp.stage = "CONTRACT"  # set directly: the contract-signing path is tested in test_opportunity_win.py
    db.flush()
    run_pipeline_sync(db, fake)

    assert fake._deals["w4"]["properties"]["dealstage"] == "closedwon"


def test_a_new_open_wros_opportunity_becomes_a_hubspot_deal_once(db):
    fake = FakeHubSpot(deals=[deal("seed", "Seed", "165513340", company="nc1")], companies=[company("nc1", "Nu Co")])
    run_pipeline_sync(db, fake)
    client = db.query(Client).filter(Client.company_name == "Nu Co").one()
    opp = create_opportunity(db, tenant_id=None, client_id=client.id, revenue_value_usd_cents=500_000,
                             stage="QUALIFICATION")
    db.flush()

    run = run_pipeline_sync(db, fake)
    again = run_pipeline_sync(db, fake)

    created = [c for c in fake.created]
    assert len(created) == 1
    _, props, company_id = created[0]
    assert company_id == "nc1" and props["amount"] == "5000.00" and props["dealstage"] == "165513340"
    assert counts_of(run)["deals_created_in_hubspot"] == 1
    assert counts_of(again)["deals_created_in_hubspot"] == 0
    link = db.query(HubSpotLink).filter_by(local_type="opportunities", local_id=opp.id).one()
    assert link.hubspot_object_type == "deals"


def test_a_wros_opportunity_for_a_client_with_no_hubspot_company_is_reported_not_created(db):
    client = Client(company_name="Unlinked Co", created_by="test")
    db.add(client)
    db.flush()
    create_opportunity(db, tenant_id=None, client_id=client.id, revenue_value_usd_cents=100_000,
                       stage="QUALIFICATION")
    db.flush()
    fake = FakeHubSpot()
    run = run_pipeline_sync(db, fake)

    assert issues_of(run, "NO_HUBSPOT_COMPANY")
    assert fake.created == []


def test_closed_wros_opportunities_are_not_pushed_as_new_deals(db):
    fake = FakeHubSpot(deals=[deal("seed2", "Seed", "165513340", company="nc2")], companies=[company("nc2", "Lost Co")])
    run_pipeline_sync(db, fake)
    client = db.query(Client).filter(Client.company_name == "Lost Co").one()
    create_opportunity(db, tenant_id=None, client_id=client.id, revenue_value_usd_cents=100_000, stage="QUALIFICATION")
    closed = create_opportunity(db, tenant_id=None, client_id=client.id, revenue_value_usd_cents=100_000,
                                stage="QUALIFICATION")
    closed.stage = "LOST"
    db.flush()
    run_pipeline_sync(db, fake)

    assert len(fake.created) == 1  # only the open one


# --- the rules themselves ------------------------------------------------------------------------

def test_the_client_refuses_to_run_without_a_token():
    with pytest.raises(HubSpotError, match="HUBSPOT_ACCESS_TOKEN"):
        HubSpotClient(token="")


def test_every_open_stage_maps_to_the_nearest_wros_probability_band():
    """Each HubSpot open stage goes to the WROS stage whose win probability is closest to HubSpot's own
    probability for it. Contract Sent is the deliberate exception: 0.9 is nearest CONTRACT, but unsigned."""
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


def test_every_wros_open_stage_has_a_hubspot_stage_to_write():
    for stage in ("QUALIFICATION", "PROSPECT", "PROPOSAL", "NEGOTIATION", "CONTRACT", "ACTIVE", "LOST"):
        assert stage in REVERSE_STAGE_MAP
    assert REVERSE_STAGE_MAP["CONTRACT"] == REVERSE_STAGE_MAP["ACTIVE"] == "closedwon"
    assert REVERSE_STAGE_MAP["LOST"] == "closedlost"


def test_hubspot_date_formats_are_read_and_written_consistently():
    assert sync._hs_date("2026-12-31T00:00:00.000Z") == date(2026, 12, 31)
    assert sync._hs_date(sync._date_to_hs(date(2026, 12, 31))) == date(2026, 12, 31)
