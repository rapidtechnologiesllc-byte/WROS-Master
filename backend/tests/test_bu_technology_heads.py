"""#804: a business unit's head can split by technology inside one location. AXION in BX-IN: Troy is the
location head, Ankur heads Guidewire and Gautam heads SAP. The partner runs the BU's P&L; the location is
shared; technology is optional (blank = the location's head for the whole BU)."""
import uuid

import pytest
from sqlalchemy.orm import Session

from app.models.business_unit import BusinessUnit, BusinessUnitCompany, BusinessUnitLocationHead
from app.models.client import Client
from app.models.location import Location
from app.models.role_template import RoleTemplate
from app.models.tenant import Tenant
from app.models.user import Users
from app.services import bu_leadership


def _uid():
    return uuid.uuid4().hex[:8]


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


def _user(db, name):
    role = RoleTemplate(tenant_id=1, name=f"r-{_uid()}", display_name="BU Head", hierarchy_level=14, enabled=True)
    db.add(role)
    db.flush()
    user = Users(UserID=f"U-{_uid()}", UserName=name, UserEmail=f"{_uid()}@x.com", UserPassword="x",
                 UserRole="x", tenant_id=1, role_template_id=role.id)
    db.add(user)
    db.flush()
    return user


def _validate(db):
    return lambda user_id: db.query(Users).filter(Users.UserID == user_id).one()


@pytest.fixture
def axion_in_india(db):
    if db.query(Tenant).filter_by(id=1).first() is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    india = Location(tenant_id=1, name=f"BX-IN-{_uid()}")
    db.add(india)
    db.flush()
    axion = BusinessUnit(tenant_id=1, name=f"AXION-{_uid()}", display_name="AXION")
    db.add(axion)
    db.flush()
    db.add(BusinessUnitCompany(tenant_id=1, business_unit_id=axion.id, company_id=india.id))
    db.flush()
    return axion, india


def _heads(db, axion, india):
    troy, ankur, gautam = _user(db, "Troy"), _user(db, "Ankur"), _user(db, "Gautam")
    bu_leadership.set_location_heads(db, axion, 1, {india.id: troy.UserID}, _validate(db))
    bu_leadership.set_technology_heads(db, axion, 1, [
        {"company_id": india.id, "technology": "Guidewire", "user_id": ankur.UserID},
        {"company_id": india.id, "technology": "SAP", "user_id": gautam.UserID},
    ], _validate(db))
    return troy, ankur, gautam


def test_one_location_holds_a_head_per_technology_and_the_location_head(db, axion_in_india):
    axion, india = axion_in_india
    troy, ankur, gautam = _heads(db, axion, india)
    assert bu_leadership.head_user_id(db, axion.id, india.id) == troy.UserID
    assert bu_leadership.head_user_id(db, axion.id, india.id, "Guidewire") == ankur.UserID
    assert bu_leadership.head_user_id(db, axion.id, india.id, "SAP") == gautam.UserID
    assert set(bu_leadership.location_heads(db, axion.id)) == {india.id}  # the whole-BU head only
    assert len(bu_leadership.location_heads(db, axion.id, "SAP")) == 1


def test_a_client_is_owned_by_its_technology_head_else_by_the_location_head(db, axion_in_india):
    axion, india = axion_in_india
    troy, ankur, _ = _heads(db, axion, india)

    def client(technology):
        row = Client(tenant_id=1, company_name=f"Client-{_uid()}", line_type="SPECIALITY",
                     business_unit_id=axion.id, contracting_company_id=india.id, technology=technology)
        db.add(row)
        db.flush()
        return row.id

    assert bu_leadership.head_for_client(db, axion.id, client("Guidewire")) == ankur.UserID
    assert bu_leadership.head_for_client(db, axion.id, client("")) == troy.UserID
    assert bu_leadership.head_for_client(db, axion.id, client("Oracle")) == troy.UserID  # no Oracle head


def test_clearing_a_technology_head_leaves_the_location_head(db, axion_in_india):
    axion, india = axion_in_india
    troy, _, _ = _heads(db, axion, india)
    bu_leadership.set_technology_heads(db, axion, 1, [
        {"company_id": india.id, "technology": "SAP", "user_id": ""}], _validate(db))
    assert bu_leadership.head_user_id(db, axion.id, india.id, "SAP") is None
    assert bu_leadership.head_user_id(db, axion.id, india.id) == troy.UserID


def test_dropping_a_location_drops_its_technology_heads(db, axion_in_india):
    axion, india = axion_in_india
    _heads(db, axion, india)
    removed = bu_leadership.drop_heads_outside(db, axion.id, [])
    assert removed == 3
    assert db.query(BusinessUnitLocationHead).filter(BusinessUnitLocationHead.business_unit_id == axion.id).count() == 0


def test_a_technology_head_is_refused_for_a_location_the_bu_does_not_run_in(db, axion_in_india):
    axion, _ = axion_in_india
    other = Location(tenant_id=1, name=f"BX-US-{_uid()}")
    db.add(other)
    db.flush()
    with pytest.raises(ValueError, match="does not operate in"):
        bu_leadership.set_technology_heads(db, axion, 1, [
            {"company_id": other.id, "technology": "SAP", "user_id": _user(db, "Gautam").UserID}], _validate(db))
