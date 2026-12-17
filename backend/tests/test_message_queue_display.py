"""The message queue screen: each row carries its own id and the candidate it is about; search finds a candidate by ID."""
from app.models.channel_queue import ChannelQueueItem
from tests.factories import candidate
from tests.scope_fixtures import ApiClient, two_bu_world


def test_each_row_has_its_own_id_and_the_candidate_name_and_email(db):
    world = two_bu_world(db)
    candidate(db, candidateID="CAN-queue-test-1", candidateFirstName="Robert", candidateLastName="Uche",
              candidateEmail="robert@example.com")
    db.add_all([
        ChannelQueueItem(tenant_id=1, type="thunder_send_email", channel_type="EMAIL", status="PENDING", message_id="m-1",
                         payload={"candidate_id": "CAN-queue-test-1", "step": "1"}),
        ChannelQueueItem(tenant_id=1, type="thunder_send_email", channel_type="EMAIL", status="PENDING", message_id="m-2",
                         payload={"candidate_id": "CAN-missing", "step": "1"}),
    ])
    db.commit()

    body = ApiClient(db).get(world.org_user, "/api/v1/message-queue/display").json()
    rows = {m["message_id"]: m for m in body["messages"]}

    assert rows["m-1"]["id"] and rows["m-1"]["id"] != rows["m-2"]["id"]
    assert rows["m-1"]["candidate"] == {"id": "CAN-queue-test-1", "name": "Robert Uche", "email": "robert@example.com"}
    assert rows["m-2"]["candidate"] is None


def test_search_finds_a_candidate_by_candidate_id(db):
    world = two_bu_world(db)
    candidate(db, candidateID="CAN-search-test-9", candidateFirstName="Asha", candidateLastName="Rao",
              candidateEmail="asha@example.com")
    db.commit()

    body = ApiClient(db).get(world.org_user, "/api/v1/search", params={"q": "CAN-search-test-9"}).json()

    assert [c["id"] for c in body["candidates"]] == ["CAN-search-test-9"]


def test_a_queued_thunder_email_shows_on_the_candidates_thread_as_planned(db):
    world = two_bu_world(db)
    candidate(db, candidateID="CAN-plan-test-1", candidateFirstName="Robert", candidateLastName="Uche",
              candidateEmail="robert@example.com")
    db.add(ChannelQueueItem(tenant_id=1, type="thunder_send_email", channel_type="EMAIL", status="PENDING",
                            message_id="m-plan", payload={"candidate_id": "CAN-plan-test-1", "step": "1"},
                            error="NOT_SENT: outside candidate-local send window"))
    db.commit()

    body = ApiClient(db).get(world.org_user, "/api/v1/ai-agent/conversations/CAN-plan-test-1").json()

    assert [(p["step"], p["waiting_for"]) for p in body["thunder"]["planned"]] == [
        ("1", "outside candidate-local send window")]
