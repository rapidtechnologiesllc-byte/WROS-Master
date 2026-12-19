"""Who leads which business unit, and where (CEO 2026-10-12).

- Partner: one per business unit (BusinessUnit.partner_user_id), for every company the
  BU operates in, e.g. one partner for AXION in both BX-US and BX-IN.
- BU head: one per business unit per company (BusinessUnitLocationHead), e.g. AXION has
  one head in BX-US and another in BX-IN. A person may head several BUs, the same BU
  in several companies, and may also be a partner.

Visibility is per business unit, never per location (CEO 2026-10-12): whoever partners a
BU, or heads it in any company, sees all of that BU. Per-company heads decide approval
routing (head_for_client) and who is shown as running each location.
"""
import logging
from typing import Dict, Iterable, List, Optional, Set

from sqlalchemy.orm import Session

from app.models.business_unit import BusinessUnit, BusinessUnitCompany, BusinessUnitLocationHead
from app.models.user import Users

logger = logging.getLogger(__name__)

def location_heads(db: Session, business_unit_id: int, technology: str = "") -> Dict[str, BusinessUnitLocationHead]:
    """company_id -> head row, for one business unit, for one technology ("" = the whole BU at that location)."""
    rows = db.query(BusinessUnitLocationHead).filter(
        BusinessUnitLocationHead.business_unit_id == business_unit_id,
        BusinessUnitLocationHead.technology == (technology or "")).all()
    return {row.company_id: row for row in rows}


def head_user_id(db: Session, business_unit_id: Optional[int], company_id: Optional[str],
                 technology: str = "") -> Optional[str]:
    """The head of a BU in one location, for one technology, or None when either is unknown or nobody is set."""
    if business_unit_id is None or company_id is None:
        return None
    row = db.query(BusinessUnitLocationHead.head_user_id).filter(
        BusinessUnitLocationHead.business_unit_id == business_unit_id,
        BusinessUnitLocationHead.company_id == company_id,
        BusinessUnitLocationHead.technology == (technology or "")).first()
    return row[0] if row else None


def partnered_business_units(db: Session, partner_user_id: str, tenant_id: Optional[int] = None) -> List[BusinessUnit]:
    """The business units this person is the Partner of (BusinessUnit.partner_user_id), by name;
    within one tenant when tenant_id is given."""
    query = db.query(BusinessUnit).filter(BusinessUnit.partner_user_id == partner_user_id)
    if tenant_id is not None:
        query = query.filter(BusinessUnit.tenant_id == tenant_id)
    return query.order_by(BusinessUnit.name).all()


def led_business_units(db: Session, user: Users) -> Set[int]:
    """BUs this user leads: those they partner, and those they head in any company."""
    partnered = {bu.id for bu in partnered_business_units(db, user.UserID)}
    headed = {bu_id for (bu_id,) in db.query(BusinessUnitLocationHead.business_unit_id)
              .filter(BusinessUnitLocationHead.head_user_id == user.UserID)}
    return partnered | headed


def set_location_heads(db: Session, bu: BusinessUnit, tenant_id: int, heads: Dict[str, str],
                       validate_head, technology: str = "") -> None:
    """Apply {company_id: user_id or ""} for one BU and one technology ("" = the whole BU at that location):
    "" removes that location's head. A head can only be set for a location the BU operates in.
    validate_head(user_id) returns the Users row or raises (the role-level rule lives with the caller's API)."""
    operates_in = {c for (c,) in db.query(BusinessUnitCompany.company_id)
                   .filter(BusinessUnitCompany.business_unit_id == bu.id)}
    unknown = set(heads) - operates_in
    if unknown:
        raise ValueError(f"{bu.display_name or bu.name} does not operate in company {sorted(unknown)}; "
                         "add the company to the business unit first")
    current = location_heads(db, bu.id, technology)
    for company_id, user_id in heads.items():
        row = current.get(company_id)
        if not user_id:
            if row is not None:
                db.delete(row)
            continue
        head = validate_head(user_id)
        if row is None:
            db.add(BusinessUnitLocationHead(tenant_id=tenant_id, business_unit_id=bu.id, company_id=company_id,
                                            technology=technology or "", head_user_id=head.UserID))
        else:
            row.head_user_id = head.UserID
    db.flush()


def set_technology_heads(db: Session, bu: BusinessUnit, tenant_id: int, technology_heads: List[dict],
                         validate_head) -> None:
    """Apply [{"company_id", "technology", "user_id"}] (user_id "" removes it). Each technology is set with
    set_location_heads, so the same rules apply: the location must be one the BU operates in."""
    by_technology: Dict[str, Dict[str, str]] = {}
    for entry in technology_heads:
        technology = (entry.get("technology") or "").strip()
        if not technology:
            raise ValueError("a technology head needs a technology name")
        by_technology.setdefault(technology, {})[entry["company_id"]] = entry.get("user_id") or ""
    for technology, heads in by_technology.items():
        set_location_heads(db, bu, tenant_id, heads, validate_head, technology=technology)


def drop_heads_outside(db: Session, business_unit_id: int, company_ids: Iterable[str]) -> int:
    """A BU that stops operating in a location has no head there any more, for any technology."""
    keep = set(company_ids)
    removed = 0
    for row in db.query(BusinessUnitLocationHead).filter(
            BusinessUnitLocationHead.business_unit_id == business_unit_id).all():
        if row.company_id not in keep:
            db.delete(row)
            removed += 1
    return removed


def carry_over_single_heads(db: Session) -> int:
    """One-time move from the old single BusinessUnit.manager_id: that person becomes the
    head in each company the BU operates in where no head is set yet, and manager_id is
    cleared so it is never read again. A BU with no companies keeps manager_id (there is
    no company to put the head in) and is logged so it can be fixed on the BU screen."""
    moved = 0
    for bu in db.query(BusinessUnit).filter(BusinessUnit.manager_id.isnot(None)).all():
        companies = [c for (c,) in db.query(BusinessUnitCompany.company_id)
                     .filter(BusinessUnitCompany.business_unit_id == bu.id)]
        if not companies:
            logger.warning(f"[BU heads] BU {bu.id} ({bu.name}) has a head but no company; "
                           "set its companies and per-company heads on the Business Units screen")
            continue
        existing = location_heads(db, bu.id)
        for company_id in companies:
            if company_id not in existing:
                db.add(BusinessUnitLocationHead(tenant_id=bu.tenant_id, business_unit_id=bu.id,
                                                company_id=company_id, head_user_id=bu.manager_id))
                moved += 1
        bu.manager_id = None
    db.commit()
    return moved


def head_for_client(db: Session, business_unit_id: Optional[int], client_id: Optional[str]) -> Optional[str]:
    """The BU head who owns work for a client: the head of the BU in the client's contracting company.
    #804: when the client has a technology and that technology has its own head there, that head owns it;
    otherwise the location's BU head does. Without a client company, a BU that operates in exactly one
    company uses that company's head; otherwise None (never a guess between locations)."""
    from app.models.client import Client

    if business_unit_id is None:
        return None
    company_id, technology = None, ""
    if client_id:
        client = db.query(Client).filter(Client.id == client_id).first()
        company_id = client.contracting_company_id if client else None
        technology = (client.technology or "") if client else ""
    if company_id is None:
        companies = [c for (c,) in db.query(BusinessUnitCompany.company_id)
                     .filter(BusinessUnitCompany.business_unit_id == business_unit_id)]
        company_id = companies[0] if len(companies) == 1 else None
    if technology:
        head = head_user_id(db, business_unit_id, company_id, technology)
        if head is not None:
            return head
    return head_user_id(db, business_unit_id, company_id)
