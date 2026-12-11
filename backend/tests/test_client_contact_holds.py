"""Client contact confidentiality, step 2 (CEO 2026-11-27/28; docs/CLIENT_CONTACT_CONFIDENTIALITY_DESIGN.md 3.2-3.3, 5).

Reaching a client contact, sent by someone not privileged for the client, is held until a privileged person approves.
Financial messages need an approval every time; other purposes can have a standing approval per contact and purpose.
The sending sentinel: a contact with a sentinel address and phone, then every send path driven as a non-privileged
user; the sentinel never reaches a provider without a decision."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.channel_queue import ChannelQueueItem
from app.models.client import ClientContact, ClientHistory
from app.models.client_contact_hold import (ClientContactHeldMessage, ClientContactStandingApproval, ClientDomain)
from app.models.task import Task
from app.services import client_contact_guard as guard
from app.services import client_contact_holds as holds
from app.services import outbound_transport as transport
from tests.hiring_fixtures import full_access_role
from tests.scope_fixtures import person, scoped_role, two_bu_world, uid

SENTINEL_EMAIL = "sentinel.contact@acme-sentinel.example"
SENTINEL_PHONE = "+15550009999"
GRAPH = "https://graph.microsoft.com/v1.0"


class _Shared:
    """The test session, handed to outbound_transport as its own session (close is a no-op)."""

    def __init__(self, db):
        self._db = db

    def __getattr__(self, name):
        return getattr(self._db, name)

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _transport_on_test_session(db, monkeypatch):
    monkeypatch.setattr(transport, "_session", lambda: _Shared(db))
    monkeypatch.setattr("app.services.client_contact_holds._tell_requester", lambda *a, **k: None)


class FakeHttp:
    """Records every call; a Graph event read returns the attendees given."""

    def __init__(self, attendees=()):
        self.calls, self.attendees = [], list(attendees)

    def _ok(self, status=202, body=None):
        return SimpleNamespace(status_code=status, json=lambda: body or {}, text="", content=b"{}", headers={})

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append(("GET", url, None))
        return self._ok(200, {"attendees": [{"emailAddress": {"address": a}} for a in self.attendees]})

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append(("POST", url, json))
        return self._ok(201, {"id": "evt-1"})

    def patch(self, url, headers=None, json=None, timeout=None):
        self.calls.append(("PATCH", url, json))
        return self._ok(200)

    def delete(self, url, headers=None, timeout=None):
        self.calls.append(("DELETE", url, None))
        return self._ok(204)

    def sent(self):
        return [c for c in self.calls if c[0] != "GET"]


def _ceo(db):
    role = full_access_role(db)
    role.hierarchy_level = 17
    db.flush()
    return person(db, role, "CEO")


@pytest.fixture()
def world(db):
    w = two_bu_world(db)
    w.manager = person(db, scoped_role(db), "Account manager", business_unit_id=w.bu_a.id)
    w.manager_b = person(db, scoped_role(db), "Account manager B", business_unit_id=w.bu_b.id)
    role = full_access_role(db)
    role.org_level_access, role.hierarchy_level = True, 5
    db.flush()
    w.recruiter, w.ceo = person(db, role, "Org recruiter"), _ceo(db)
    w.client_a.account_manager_user_id = w.manager.UserID
    w.client_b.account_manager_user_id = w.manager_b.UserID
    w.client_a.website, w.client_a.country = "https://acme-sentinel.example", "United States"
    w.client_b.website = "https://beta-client.example"
    w.contact = ClientContact(client_id=w.client_a.id, tenant_id=1, name="Sam Sentinel", email=SENTINEL_EMAIL,
                              phone=SENTINEL_PHONE, role_type="TIMESHEET_APPROVER")
    db.add(w.contact)
    db.commit()
    return w


def _send_mail(to, http, actor, purpose="CLIENT_UPDATE", **ctx):
    with transport.context(actor=actor, purpose=purpose, tenant_id=1, **ctx):
        return transport.graph("POST", f"{GRAPH}/users/hr@blitzenx.com/sendMail", token="t", http=http,
                               json={"message": {"toRecipients": [{"emailAddress": {"address": to}}]}})


# ---------------------------------------------------------------- who is a client contact

def test_matching_saved_contacts_domains_and_phones(db, world):
    from app.core.config import settings

    assert set(guard.match(db, [SENTINEL_EMAIL], 1)) == {world.client_a.id}
    assert set(guard.match(db, ["unsaved@acme-sentinel.example"], 1)) == {world.client_a.id}  # CEO Q4: the domain
    db.add(ClientDomain(tenant_id=1, client_id=world.client_b.id, domain="beta-mail.example"))
    db.commit()
    db.info.pop("_client_domain_map", None)
    assert set(guard.match(db, ["x@beta-mail.example"], 1)) == {world.client_b.id}
    assert guard.match(db, ["someone@gmail.com", settings.THUNDER_MAILBOX], 1) == {}  # public and our own
    assert set(guard.match(db, ["whatsapp:+1 555 000 9999"], 1)) == {world.client_a.id}  # E.164 at match time
    assert set(guard.match(db, ["not a number"], 1)) == {guard.UNMATCHED}  # unreadable: treated as a client contact


def test_who_may_send_now(db, world):
    matched = guard.match(db, [SENTINEL_EMAIL], 1)
    assert guard.decide(db, world.manager, matched, "TIMESHEET_APPROVAL")[0]
    assert guard.decide(db, world.ceo, matched, "INVOICE")[0]
    assert not guard.decide(db, world.recruiter, matched, "TIMESHEET_APPROVAL")[0]
    assert not guard.decide(db, None, matched, "TIMESHEET_APPROVAL")[0]  # a job, Flash, Thunder
    db.add(ClientContactStandingApproval(tenant_id=1, client_id=world.client_a.id, address=SENTINEL_EMAIL,
                                         purpose="TIMESHEET_APPROVAL", approved_by=world.manager.UserID))
    db.add(ClientContactStandingApproval(tenant_id=1, client_id=world.client_a.id, address=SENTINEL_EMAIL,
                                         purpose="INVOICE", approved_by=world.manager.UserID))
    db.commit()
    assert guard.decide(db, None, matched, "TIMESHEET_APPROVAL")[0]
    assert not guard.decide(db, world.recruiter, matched, "INVOICE")[0]  # never standing for money
    assert guard.is_financial("PAYMENT_REMINDER") and guard.is_financial("ar_follow_up_email".upper())


# ---------------------------------------------------------------- holding and approving

def test_a_non_privileged_send_is_held_and_the_account_manager_is_asked(db, world):
    http = FakeHttp()
    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, http, world.recruiter.UserID)
    assert held.value.status_code == 409 and not http.sent()
    row = db.get(ClientContactHeldMessage, held.value.held_message_id)
    assert row.status == "PENDING" and row.approver_user_id == world.manager.UserID
    assert db.query(Task).filter(Task.id.in_(row.task_ids)).one().assigned_to_user_id == world.manager.UserID
    assert row.replay["kind"] == "graph"


def test_a_privileged_send_goes_and_is_recorded(db, world):
    http = FakeHttp()
    _send_mail(SENTINEL_EMAIL, http, world.manager.UserID)
    assert len(http.sent()) == 1
    assert db.query(ClientContactHeldMessage).filter(ClientContactHeldMessage.status == "CLEARED",
                                                     ClientContactHeldMessage.requested_by == world.manager.UserID).count() == 1


def test_approval_releases_and_sends_once(db, world, monkeypatch):
    http = FakeHttp()
    monkeypatch.setattr(transport, "_token_for", lambda db, auth: "t")
    monkeypatch.setattr(transport.requests, "post", http.post)
    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID)
    with pytest.raises(holds.HoldDecisionError):
        holds.approve(db, held.value.held_message_id, world.recruiter)  # not privileged
    assert holds.approve(db, held.value.held_message_id, world.manager)["status"] == "RELEASED"
    assert len(http.sent()) == 1
    assert db.query(ClientHistory).filter(ClientHistory.client_id == world.client_a.id,
                                          ClientHistory.change_type == "CONTACT_MESSAGE").count() == 1
    with pytest.raises(holds.HoldDecisionError):
        holds.approve(db, held.value.held_message_id, world.manager)  # already decided


def test_standing_approval_covers_the_next_message_but_never_money(db, world, monkeypatch):
    monkeypatch.setattr(transport, "_token_for", lambda db, auth: "t")
    monkeypatch.setattr(transport.requests, "post", FakeHttp().post)
    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID)
    holds.reject(db, held.value.held_message_id, world.manager, "not this one")
    assert db.get(ClientContactHeldMessage, held.value.held_message_id).status == "REJECTED"
    with pytest.raises(transport.ClientContactHeld) as again:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID)
    with pytest.raises(transport.ClientContactHeld) as money:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID, purpose="INVOICE")
    with pytest.raises(holds.HoldDecisionError):
        holds.approve(db, money.value.held_message_id, world.manager, standing=True)
    holds.approve(db, again.value.held_message_id, world.manager, standing=True)
    http = FakeHttp()
    _send_mail(SENTINEL_EMAIL, http, world.recruiter.UserID)  # covered now
    assert len(http.sent()) == 1
    with pytest.raises(transport.ClientContactHeld):
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID, purpose="INVOICE")  # money: every time


def test_all_or_nothing_across_clients(db, world, monkeypatch):
    monkeypatch.setattr(transport, "_token_for", lambda db, auth: "t")
    http = FakeHttp()
    monkeypatch.setattr(transport.requests, "post", http.post)
    with transport.context(actor=world.recruiter.UserID, purpose="CLIENT_UPDATE", tenant_id=1):
        with pytest.raises(transport.ClientContactHeld) as held:
            transport.graph("POST", f"{GRAPH}/users/hr@blitzenx.com/sendMail", token="t", http=FakeHttp(), json={
                "message": {"toRecipients": [{"emailAddress": {"address": SENTINEL_EMAIL}}],
                            "ccRecipients": [{"emailAddress": {"address": "boss@beta-client.example"}}]}})
    held_id = held.value.held_message_id
    assert holds.approve(db, held_id, world.manager)["status"] == "PENDING"
    assert not http.sent()
    assert holds.approve(db, held_id, world.manager_b)["status"] == "RELEASED"
    assert len(http.sent()) == 1


def test_a_released_invoice_is_checked_again(db, world):
    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID, purpose="INVOICE",
                   entity_type="invoice", entity_id="no-such-invoice")
    result = holds.approve(db, held.value.held_message_id, world.manager)
    assert result["status"] == "REJECTED" and "no longer exists" in result["reason"]


def test_queued_work_waits_and_is_queued_again_on_release(db, world):
    from app.services.thunder_mail.graph_mailbox import GraphMailbox

    item = ChannelQueueItem(id=f"q-{uid()}", message_id=f"q-{uid()}", tenant_id=1, type="send_client_timesheet_approval",
                            channel_type="FLASH", status="PROCESSING", payload={}, retry_count=0,
                            created_at=datetime.utcnow(), idempotency_key=f"k-{uid()}")
    db.add(item)
    db.commit()
    calls = []

    class Http:
        def request(self, method, url, json=None, params=None, headers=None, timeout=None):
            calls.append((method, url))
            return SimpleNamespace(status_code=201, content=b"{}", json=lambda: {"id": "draft-1"}, headers={})

    mailbox = GraphMailbox("timesheets@blitzenx.com", http=Http(), token_provider=lambda: "t")
    with transport.queue_context(item):
        with pytest.raises(transport.ClientContactHeld) as held:
            mailbox.create_draft(SENTINEL_EMAIL, "Approve", "<p>link</p>", "ref")
    assert not calls  # nothing drafted: no live link waits in Drafts
    row = db.get(ClientContactHeldMessage, held.value.held_message_id)
    assert row.replay["kind"] == "queue" and row.replay["message_id"] == item.id
    item.status, item.error = "PENDING", "NOT_SENT: held"  # what the queue processor records for a DeliveryDeferred
    db.commit()
    holds.approve(db, row.id, world.manager)
    db.refresh(item)
    assert item.status == "PENDING" and item.payload[transport.DECISION_KEY] == row.id
    with transport.queue_context(item):
        mailbox.create_draft(SENTINEL_EMAIL, "Approve", "<p>link</p>", "ref")  # the decision covers it now
    assert calls


def test_a_failed_send_after_approval_is_recorded(db, world, monkeypatch):
    def no_token(db, auth):
        raise RuntimeError("Microsoft refused the token")

    monkeypatch.setattr(transport, "_token_for", no_token)
    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID)
    result = holds.approve(db, held.value.held_message_id, world.manager)
    assert "sending failed" in result["outcome"]
    assert "sending failed" in db.get(ClientContactHeldMessage, held.value.held_message_id).reason


def test_a_timesheet_link_is_never_stored_to_replay(db, world):
    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID, purpose="TIMESHEET_APPROVAL")
    assert db.get(ClientContactHeldMessage, held.value.held_message_id).replay == {"kind": "none"}


def test_the_sweep_escalates_then_expires(db, world):
    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID)
    row = db.get(ClientContactHeldMessage, held.value.held_message_id)
    row.created_at = datetime.utcnow() - timedelta(days=4)
    db.commit()
    assert holds.run_hold_sweep(db)["escalated"] == 1
    assert row.approver_user_id != world.manager.UserID  # the next in the chain
    row.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    assert holds.run_hold_sweep(db)["expired"] == 1 and row.status == "EXPIRED"


def test_changing_a_contacts_email_ends_its_standing_approvals(db, world):
    approval = ClientContactStandingApproval(tenant_id=1, client_id=world.client_a.id, contact_id=world.contact.id,
                                             address=SENTINEL_EMAIL, purpose="INTERVIEW", approved_by=world.manager.UserID)
    db.add(approval)
    db.commit()
    world.contact.email = "new.address@acme-sentinel.example"
    db.commit()
    assert approval.revoked_at is not None


def test_the_approval_screen_api(db, world):
    from tests.scope_fixtures import ApiClient

    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID)
    api = ApiClient(db)
    try:
        mine = api.get(world.recruiter, "/api/v1/client-contact-approvals")
        assert mine.status_code == 200, mine.text
        shown = mine.json()["held_messages"][0]
        assert shown["can_decide"] is False and SENTINEL_EMAIL not in mine.text  # the requester sees it masked
        theirs = api.get(world.manager, "/api/v1/client-contact-approvals").json()["held_messages"]
        assert theirs[0]["can_decide"] and SENTINEL_EMAIL in theirs[0]["recipients"]
        domain = api.post(world.manager, f"/api/v1/client-contact-approvals/clients/{world.client_a.id}/domains",
                          json={"domain": "gmail.com"})
        assert domain.status_code == 422
        refused = api.post(world.recruiter, f"/api/v1/client-contact-approvals/{held.value.held_message_id}/reject",
                           json={"reason": "x"})  # last: a refusal rolls back (the test's own transaction too)
        assert refused.status_code == 403
    finally:
        api.app.dependency_overrides.clear()


# ---------------------------------------------------------------- the sending sentinel

def test_sending_sentinel_never_leaves_without_a_decision(db, world, monkeypatch):
    """Every send path, as an org-wide recruiter (not privileged for the client): Graph mail and events (create, move,
    cancel), a mailbox draft, Twilio, SendGrid, Azure, the newsletter. Nothing carrying the sentinel reaches a provider."""
    from app.services.email_service import EmailService
    from app.services.thunder_mail.graph_mailbox import GraphMailbox

    seen = []

    def record(*args, **kwargs):
        seen.append(repr((args, kwargs)))
        return SimpleNamespace(status_code=202, json=lambda: {"id": "x"}, text="", content=b"{}", headers={},
                               raise_for_status=lambda: None)

    import requests

    for name in ("post", "patch", "put", "delete"):
        monkeypatch.setattr(requests, name, record)
    monkeypatch.setattr(requests, "get", lambda url, **kw: SimpleNamespace(
        status_code=200, json=lambda: {"attendees": [{"emailAddress": {"address": SENTINEL_EMAIL}}]}))
    provider = SimpleNamespace(messages=SimpleNamespace(create=record), send=record, begin_send=record)

    def attempt(fn):
        try:
            fn()
        except transport.ClientContactHeld:
            pass
        except Exception as exc:  # a path that fails for another reason still must not have sent the sentinel
            if isinstance(exc, AssertionError):
                raise

    event = f"{GRAPH}/users/hr@blitzenx.com/events/evt-1"
    with transport.context(actor=world.recruiter.UserID, tenant_id=1, purpose="INTERVIEW"):
        attempt(lambda: EmailService._graph_post(f"{GRAPH}/users/hr@blitzenx.com/sendMail", {"message": {
            "toRecipients": [{"emailAddress": {"address": SENTINEL_EMAIL}}]}}, "t"))
        attempt(lambda: transport.graph("POST", f"{GRAPH}/users/hr@blitzenx.com/events", token="t", json={
            "attendees": [{"emailAddress": {"address": SENTINEL_EMAIL}}]}))
        attempt(lambda: transport.graph("PATCH", event, token="t", json={
            "attendees": [{"emailAddress": {"address": SENTINEL_EMAIL}}]}))
        attempt(lambda: transport.graph("DELETE", event, token="t"))
        attempt(lambda: transport.graph("POST", f"{event}/cancel", token="t", json={"comment": "x"}))
        attempt(lambda: transport.twilio_send(provider, to=f"whatsapp:{SENTINEL_PHONE}", from_="whatsapp:+1", body="hi"))
        attempt(lambda: transport.twilio_send(provider, to=SENTINEL_PHONE, from_="+1", body="hi", channel="SMS"))
        attempt(lambda: transport.sendgrid_send(provider, {"to": SENTINEL_EMAIL}, SENTINEL_EMAIL))
        attempt(lambda: transport.acs_send(provider, {"to": SENTINEL_EMAIL}, SENTINEL_EMAIL))

        class DraftHttp:
            def request(self, method, url, **kw):
                seen.append(repr((method, url, kw)))
                return SimpleNamespace(status_code=200, content=b"{}", headers={}, json=lambda: {
                    "id": "d1", "toRecipients": [{"emailAddress": {"address": SENTINEL_EMAIL}}]})

        mailbox = GraphMailbox("hr@blitzenx.com", http=DraftHttp(), token_provider=lambda: "t")
        attempt(lambda: mailbox.create_draft(SENTINEL_EMAIL, "s", "b", "r"))
        seen_before_send = len(seen)
        attempt(lambda: mailbox.send("d1"))  # a draft already holding the sentinel: read back, not sent
        assert not any("/send" in s for s in seen[seen_before_send:])

    leaks = [s for s in seen if SENTINEL_EMAIL in s or SENTINEL_PHONE in s]
    assert not leaks, f"the sentinel left without a decision: {leaks[:3]}"
    pending = db.query(ClientContactHeldMessage).filter(ClientContactHeldMessage.status == "PENDING").count()
    assert pending >= 9


def test_newsletter_leaves_client_contacts_out(db, world):
    allowed, skipped = guard.allowed_recipients(db, None, [SENTINEL_EMAIL, "fan@gmail.com"], "NEWSLETTER", None)
    assert allowed == ["fan@gmail.com"] and skipped == [SENTINEL_EMAIL]


def test_parity_privileged_people_still_send(db, world):
    """Account manager, client owner, the BU's Partner and the CEO send to the client's contacts at once."""
    world.client_a.client_owner_user_id = world.org_user.UserID
    db.commit()
    db.info.pop("_client_contact_privilege", None)
    for sender in (world.manager, world.org_user, world.partner_a, world.ceo):
        http = FakeHttp()
        _send_mail(SENTINEL_EMAIL, http, sender.UserID, purpose="INVOICE")
        assert len(http.sent()) == 1, sender.UserName


def test_a_client_interviewer_waits_then_is_invited(db, world, monkeypatch):
    """The candidate's meeting is made at once; the client interviewer is held, and added once approved."""
    from tests.test_interview_meeting import FakeGraph, _interview
    from app.services import interview_meeting_service as meetings

    queued = []
    monkeypatch.setattr("app.services.thunder_mail.cadence_service.enqueue_once",
                        lambda task, task_id, data, tenant_id, delay_seconds=0: queued.append(data) or True)
    interview = _interview(db, interviewer_email=f"judge-{uid()}@acme-sentinel.example")
    graph = FakeGraph()
    meetings.ensure_online_meeting(db, interview.id, http=graph, token="t")
    assert not any("acme-sentinel" in a for _tx, people in graph.invites() for a in people)
    held = transport.pending_for_entity(db, "interview", interview.id)
    assert len(held) == 1 and held[0].replay["kind"] == "interview_attendees"
    holds.approve(db, held[0].id, world.manager)
    assert queued and queued[-1]["action"] == "attendees" and queued[-1][transport.DECISION_KEY] == held[0].id
    with transport.context(decision_id=held[0].id, tenant_id=1):
        meetings.change_meeting(db, interview.id, "attendees", http=graph, token="t")
    assert [people for _tx, people in graph.invites() if any("acme-sentinel" in a for a in people)] == [
        [f"{held[0].recipients[0]}".lower()]]  # their own invitation, to them alone (#718)


def test_a_queued_handler_thread_keeps_who_is_sending(db, world):
    """Handlers run on their own thread (time_bound): the queue's context (actor, purpose, decision) goes with them."""
    from app.services.message_handlers.base_message_handler import time_bound

    seen = {}

    @time_bound(timeout_seconds=5)
    def handler(message, session):
        seen.update(transport.current())
        return {}

    item = SimpleNamespace(id="q-1", type="send_invoice_email", tenant_id=1,
                           payload={transport.ACTOR_KEY: world.manager.UserID, "invoice_id": "inv-1"})
    with transport.queue_context(item):
        handler(item, db)
    assert seen["actor"] == world.manager.UserID and seen["purpose"] == "INVOICE"
    assert seen["queue_message_id"] == "q-1" and seen["entity_type"] == "invoice"


def test_an_unknown_purpose_never_gets_a_standing_approval(db, world):
    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID, purpose=None)
    assert db.get(ClientContactHeldMessage, held.value.held_message_id).purpose == "UNSPECIFIED"
    with pytest.raises(holds.HoldDecisionError):
        holds.approve(db, held.value.held_message_id, world.manager, standing=True)


def test_the_same_send_asked_again_is_one_hold(db, world):
    ids = set()
    for _ in range(3):
        with pytest.raises(transport.ClientContactHeld) as held:
            _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID, purpose="CLIENT_UPDATE")
        ids.add(held.value.held_message_id)
    assert len(ids) == 1


def test_an_expired_hold_is_closed_when_asked_again(db, world):
    with pytest.raises(transport.ClientContactHeld) as held:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID, purpose="CLIENT_UPDATE")
    first = db.get(ClientContactHeldMessage, held.value.held_message_id)
    first.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    with pytest.raises(transport.ClientContactHeld) as again:
        _send_mail(SENTINEL_EMAIL, FakeHttp(), world.recruiter.UserID, purpose="CLIENT_UPDATE")
    assert again.value.held_message_id != first.id and first.status == "EXPIRED"
    assert again.value.retry_at > datetime.utcnow() + timedelta(days=4)
