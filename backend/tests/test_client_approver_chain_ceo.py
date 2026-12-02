"""CEO rule (2026-12-02): a CEO-owned client with no account manager goes to the BU partner first; the CEO is the
next step if the partner does not act. Other clients keep account manager, owner, partner, then CEO."""
from unittest.mock import patch

from app.models.client import Client
from app.services.client_contact_guard import approver_chain
from tests.test_core_certification import _uid, db  # noqa: F401 -- fixtures
from tests.test_employee_import import world  # noqa: F401 -- fixtures


def test_a_ceo_owned_client_with_no_account_manager_goes_to_the_partner_then_the_ceo(db, world):  # noqa: F811
    partner = world.head  # the BU partner in this fixture
    owner = world.manager
    client = Client(tenant_id=1, company_name=f"Owned {_uid()}", business_unit_id=world.unit.id,
                    client_owner_user_id=owner.UserID, account_manager_user_id=None)
    db.add(client)
    db.flush()
    world.unit.partner_user_id = partner.UserID
    db.flush()
    with patch("app.core.authority.is_ceo", side_effect=lambda _db, u: u.UserID == owner.UserID):
        chain = approver_chain(db, client.id, 1)
    assert chain[0] == partner.UserID
    assert chain.index(owner.UserID) > chain.index(partner.UserID)


def test_a_client_with_an_account_manager_keeps_the_account_manager_first(db, world):  # noqa: F811
    manager = world.manager
    client = Client(tenant_id=1, company_name=f"Managed {_uid()}", business_unit_id=world.unit.id,
                    client_owner_user_id=world.head.UserID, account_manager_user_id=manager.UserID)
    db.add(client)
    db.flush()
    chain = approver_chain(db, client.id, 1)
    assert chain[0] == manager.UserID
