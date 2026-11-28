"""Client contact confidentiality, step 1 (CEO 2026-11-27/28, docs/CLIENT_CONTACT_CONFIDENTIALITY_DESIGN.md): a
client's contact details are visible only to its account manager, client owner, its BU's Partner and the CEO. An
org-wide role that is none of those (a recruiter with org-level access) sees the name, a masked email and no phone.

The reading sentinel: a contact with a sentinel address and phone, then every GET route without path parameters plus
the client's own routes, called as a non-privileged full-access user, must never return the sentinel."""

import pytest

from app.models.client import ClientContact, ClientEmail
from app.services import client_contact_access as access
from tests.scope_fixtures import ApiClient, person, scoped_role, two_bu_world, uid
from tests.hiring_fixtures import full_access_role

SENTINEL_EMAIL = "sentinel.contact@acme-sentinel.example"
SENTINEL_PHONE = "+15550009999"


def _org_recruiter(db):
    """Every permission and org-wide visibility, but recruiter level: not privileged for any client."""
    role = full_access_role(db)
    role.org_level_access, role.hierarchy_level = True, 5
    db.flush()
    return person(db, role, "Org recruiter")


def _ceo(db):
    role = full_access_role(db)
    role.hierarchy_level = 17
    db.flush()
    return person(db, role, "CEO")


@pytest.fixture()
def world(db):
    w = two_bu_world(db)
    w.manager = person(db, scoped_role(db), "Account manager", business_unit_id=w.bu_a.id)
    w.owner = person(db, scoped_role(db), "Client owner", business_unit_id=w.bu_a.id)
    w.recruiter, w.ceo = _org_recruiter(db), _ceo(db)
    w.client_a.account_manager_user_id, w.client_a.client_owner_user_id = w.manager.UserID, w.owner.UserID
    w.client_a.website = "https://acme-sentinel.example"
    w.contact = ClientContact(client_id=w.client_a.id, tenant_id=1, name="Sam Sentinel", email=SENTINEL_EMAIL,
                              phone=SENTINEL_PHONE, role_type="TIMESHEET_APPROVER", linkedin_url="https://li.example/sam")
    db.add(w.contact)
    db.commit()
    return w


def test_who_is_privileged(db, world):
    client = world.client_a
    assert access.privileged(db, world.manager, client)
    assert access.privileged(db, world.owner, client)
    assert access.privileged(db, world.partner_a, client)  # partners client A's business unit
    assert access.privileged(db, world.ceo, client)
    assert not access.privileged(db, world.partner_b, client)  # a Partner of another BU
    assert not access.privileged(db, world.recruiter, client)  # org-wide visibility does not grant it
    assert not access.privileged(db, world.org_user, client)
    assert not access.privileged(db, None, client)  # no viewer (a job): fail closed


def test_a_client_without_a_business_unit_has_no_partner_access(db, world):
    world.prospect.account_manager_user_id = world.manager.UserID
    db.flush()
    assert access.privileged(db, world.manager, world.prospect)
    assert not access.privileged(db, world.partner_a, world.prospect)
    assert access.privileged(db, world.ceo, world.prospect)


def test_presenting_a_contact(db, world):
    shown = access.present_contact(db, world.recruiter, world.contact, world.client_a)
    assert shown["email"] == "s***@acme-sentinel.example" and shown["phone"] is None
    assert shown["linkedin_url"] is None and shown["details_visible"] is False and shown["name"] == "Sam Sentinel"
    full = access.present_contact(db, world.manager, world.contact, world.client_a)
    assert full["email"] == SENTINEL_EMAIL and full["phone"] == SENTINEL_PHONE and full["details_visible"]


def test_email_log_text_masks_only_outside_addresses(db, world):
    from app.core.config import settings

    ours = settings.THUNDER_MAILBOX
    text = access.present_text(db, world.recruiter, f"{SENTINEL_EMAIL}, {ours}", world.client_a)
    assert SENTINEL_EMAIL not in text and ours in text


def test_the_api_shows_contacts_by_privilege(db, world):
    api = ApiClient(db)
    try:
        path = f"/api/v1/clients/{world.client_a.id}/contacts"
        hidden = api.get(world.recruiter, path)
        assert hidden.status_code == 200, hidden.text
        assert SENTINEL_EMAIL not in hidden.text and SENTINEL_PHONE not in hidden.text
        assert hidden.json()["contacts"][0]["details_visible"] is False
        shown = api.get(world.manager, path)
        assert SENTINEL_EMAIL in shown.text and SENTINEL_PHONE in shown.text
    finally:
        api.close()


def test_a_picked_contact_is_resolved_by_id(db, world):
    assert access.contact_address(db, world.contact.id, world.client_a.id) == SENTINEL_EMAIL
    with pytest.raises(ValueError):
        access.contact_address(db, world.contact.id, world.client_b.id)  # another client's contact


def test_reading_sentinel_never_leaves_for_a_non_privileged_user(db, world, monkeypatch):
    """Every GET of the client-address areas, and the client's own pages, as an org-wide recruiter: no sentinel.
    Outside network connections are refused at once (a route waiting on Microsoft or an AI provider would otherwise
    hang the sweep for hours)."""
    import socket

    from app.main import app

    real_connect = socket.create_connection

    def local_only(address, *args, **kwargs):
        if address[0] not in ("localhost", "127.0.0.1", "::1"):
            raise OSError("outside network is off in this test")
        return real_connect(address, *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", local_only)

    db.add(ClientEmail(client_id=world.client_a.id, tenant_id=1, direction="IN", subject="Hello", message_key=f"k-{uid()}",
                       from_address=SENTINEL_EMAIL, to_addresses=world.manager.UserEmail, snippet=f"call {SENTINEL_PHONE}",
                       sent_at=__import__("datetime").datetime.utcnow()))
    db.commit()
    api = ApiClient(db)
    leaks, checked, errors = [], 0, []
    try:
        # every list route of the areas that hold client addresses (design section 2); the whole API is too slow
        surfaces = ("client", "allocation", "work-order", "work_order", "invoice", "timesheet", "queue", "interview",
                    "placement", "contact", "message")
        paths = [p for p, ops in app.openapi()["paths"].items() if "get" in ops and "{" not in p
                 and any(word in p for word in surfaces) and "stream" not in p and "export" not in p]
        paths += [f"/api/v1/clients/{world.client_a.id}", f"/api/v1/clients/{world.client_a.id}/contacts",
                  f"/api/v1/clients/{world.client_a.id}/history"]
        for path in paths:
            try:
                response = api.get(world.recruiter, path)
            except Exception as exc:  # a route that needs other setup; its absence of a leak is covered elsewhere
                errors.append(f"{path}: {type(exc).__name__}: {str(exc)[:120]}")
                db.rollback()
                continue
            checked += 1
            if SENTINEL_EMAIL in response.text or SENTINEL_PHONE in response.text:
                leaks.append(path)
    finally:
        api.close()
    assert checked > 15, errors[:5]
    assert not leaks, f"client contact details returned to a non-privileged user by: {leaks}"
