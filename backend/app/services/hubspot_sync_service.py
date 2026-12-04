"""
HubSpot <-> WROS pipeline sync (two-way, deal-level).

Deals are shared: a change made in either system reaches the other on the next run.

  deal      <->  Opportunity    stage, amount, expected close date (two-way)
  company   ->   Client         the account a deal belongs to (inbound)
  contact   ->   ClientContact  contacts associated with a deal (inbound)
  call, email, meeting, note, task on the deal -> ActivityTimeline (inbound, history)
  WROS open opportunity with no deal yet -> new HubSpot deal (outbound)

Conflict rule, per field: a field changed on one side since the last agreed value is that side's
change and is applied to the other side. A field changed on both sides is a conflict: the most
recent change wins, and the conflict is reported on the run.

Rules that do not change:
* Open deals only are synced. Closed deals are reported, not imported (WROS holds the active pipeline).
* A closed-lost deal closes the WROS opportunity. A closed-won deal is never applied to WROS
  automatically: signing in WROS creates a project and starts recruiting, so a person does that.
  A WROS contract signature closes the deal as Closed Won in HubSpot.
* Every WROS stage move goes through transition_stage, so WROS business rules still apply.
* Every unresolved item is recorded on the run. One bad deal never stops the rest.
* A side's baseline only moves once that side actually agrees. A blocked or failed write is
  retried on the next run and reported until resolved.
"""
import json
import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.core.tenant_context import get_current_tenant_id
from app.models.activity_timeline import ActivityTimeline
from app.models.client import Client, ClientContact
from app.models.hubspot_link import HubSpotDealState, HubSpotLink, HubSpotSyncRun
from app.models.opportunity import CLOSED_STAGES, OPEN_STAGES, Opportunity
from app.services.hubspot_client import HubSpotError
from app.services.opportunity_service import InvalidStageTransition, create_opportunity, transition_stage

logger = logging.getLogger(__name__)

# HubSpot's default Sales Pipeline stage id -> WROS opportunity stage, by nearest win-probability band
# (QUALIFICATION 10, PROSPECT 25, PROPOSAL 50, NEGOTIATION 75, CONTRACT 100), from the portal's stage
# probabilities: Prospect 0.1, Appointment Scheduled 0.2, Interested 0.4, Presentation Scheduled 0.6,
# Decision Maker Bought-In 0.8, Contract Sent 0.9 (kept at NEGOTIATION: not signed).
STAGE_MAP: Dict[str, str] = {
    "165513340": "QUALIFICATION",
    "appointmentscheduled": "PROSPECT",
    "qualifiedtobuy": "PROPOSAL",            # Interested
    "presentationscheduled": "PROPOSAL",
    "decisionmakerboughtin": "NEGOTIATION",
    "contractsent": "NEGOTIATION",
}
# WROS stage -> HubSpot stage id, for writing WROS changes back. PROPOSAL writes Presentation Scheduled
# because WROS PROPOSAL is shared by two HubSpot stages; that loss is accepted and reported on the run.
REVERSE_STAGE_MAP: Dict[str, str] = {
    "QUALIFICATION": "165513340",
    "PROSPECT": "appointmentscheduled",
    "PROPOSAL": "presentationscheduled",
    "NEGOTIATION": "decisionmakerboughtin",
    "CONTRACT": "closedwon",
    "ACTIVE": "closedwon",
    "LOST": "closedlost",
}
HS_CLOSED_WON, HS_CLOSED_LOST = "closedwon", "closedlost"
CLOSED_HUBSPOT_STAGES = frozenset({HS_CLOSED_WON, HS_CLOSED_LOST})

# A synced contact has no WROS role in HubSpot. PRIMARY is the neutral default until the business
# maps HubSpot job titles or contact types to WROS roles.
DEFAULT_CONTACT_ROLE = "PRIMARY"
ACTIVITY_TEXT_LIMIT = 500

TO_WROS, TO_HUBSPOT, NOOP = "TO_WROS", "TO_HUBSPOT", "NOOP"


def decide(hs_now, wros_now, hs_base, wros_base, hs_modified, wros_updated) -> Tuple[str, bool]:
    """Which side's value to apply, and whether both sides changed (a conflict).

    The most recent change wins a conflict. A tie, or a missing timestamp, goes to WROS.
    """
    hs_changed = hs_now != hs_base
    wros_changed = wros_now != wros_base
    if not hs_changed and not wros_changed:
        return NOOP, False
    if hs_changed and not wros_changed:
        return TO_WROS, False
    if wros_changed and not hs_changed:
        return TO_HUBSPOT, False
    newer_in_hubspot = bool(hs_modified and wros_updated and hs_modified > wros_updated)
    return (TO_WROS if newer_in_hubspot else TO_HUBSPOT), True


def _issue(deal_id: str, deal_name: str, category: str, message: str) -> Dict[str, str]:
    return {"deal_id": deal_id, "deal_name": deal_name, "category": category, "message": message}


def _link(db: Session, hubspot_type: str, hubspot_id: str) -> Optional[HubSpotLink]:
    return (db.query(HubSpotLink)
            .filter(HubSpotLink.hubspot_object_type == hubspot_type, HubSpotLink.hubspot_id == hubspot_id)
            .first())


def _remember(db: Session, hubspot_type: str, hubspot_id: str, local_type: str, local_id: str) -> None:
    db.add(HubSpotLink(
        hubspot_object_type=hubspot_type, hubspot_id=hubspot_id,
        local_type=local_type, local_id=str(local_id), last_synced_at=datetime.utcnow(),
    ))


def _to_cents(amount: Any) -> Optional[int]:
    """HubSpot amounts are dollar strings. Returns USD cents, or None when missing or not positive."""
    if amount in (None, ""):
        return None
    try:
        value = round(float(amount) * 100)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _parse_when(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _hs_date(value: Any) -> Optional[date]:
    """HubSpot date properties come back as epoch milliseconds or as ISO timestamps."""
    if value in (None, ""):
        return None
    text = str(value)
    if text.isdigit():
        return datetime.fromtimestamp(int(text) / 1000, tz=timezone.utc).date()
    parsed = _parse_when(text)
    return parsed.date() if parsed else None


def _date_to_hs(day: date) -> str:
    """HubSpot takes a date property as epoch milliseconds at midnight UTC."""
    return str(int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000))


def _cents_to_hs(cents: int) -> str:
    return f"{cents / 100:.2f}"


def _wros_stage_for_hs(raw_stage: str) -> Optional[str]:
    if raw_stage == HS_CLOSED_LOST:
        return "LOST"
    if raw_stage == HS_CLOSED_WON:
        return "CONTRACT"
    return STAGE_MAP.get(raw_stage)


def _upsert_client(db: Session, company: Dict[str, Any], hubspot_id: str) -> Client:
    props = company.get("properties") or {}
    name = (props.get("name") or "").strip()
    link = _link(db, "companies", hubspot_id)
    client = db.get(Client, link.local_id) if link else None
    if client is None:
        client = Client(company_name=name, created_by="hubspot-sync")
        db.add(client)
        db.flush()
        _remember(db, "companies", hubspot_id, "clients", client.id)
    client.company_name = name
    client.website = props.get("domain") or client.website
    client.industry = props.get("industry") or client.industry
    client.country = props.get("country") or client.country
    return client


def _upsert_contact(db: Session, client: Client, contact: Dict[str, Any], hubspot_id: str) -> Optional[str]:
    """Returns None when synced, or a reason string when the contact cannot be stored."""
    props = contact.get("properties") or {}
    email = (props.get("email") or "").strip()
    if not email:
        return f"contact {hubspot_id} has no email in HubSpot, so it cannot be stored in WROS"
    name = " ".join(p for p in [props.get("firstname"), props.get("lastname")] if p) or email
    link = _link(db, "contacts", hubspot_id)
    row = db.get(ClientContact, link.local_id) if link else None
    if row is None:
        row = ClientContact(client_id=client.id, role_type=DEFAULT_CONTACT_ROLE, email=email, name=name)
        db.add(row)
        db.flush()
        _remember(db, "contacts", hubspot_id, "client_contacts", row.id)
    row.client_id = client.id
    row.name = name
    row.email = email
    row.title = props.get("jobtitle") or row.title
    row.phone = props.get("phone") or row.phone
    return None


def _state_for(db: Session, opportunity_id: str) -> Optional[HubSpotDealState]:
    return db.get(HubSpotDealState, opportunity_id)


def _baseline(db: Session, opportunity: Opportunity, deal_id: str, hs_props: Dict[str, Any]) -> None:
    """Records the current values on both sides as the agreed baseline."""
    state = _state_for(db, opportunity.id) or HubSpotDealState(opportunity_id=opportunity.id)
    state.hubspot_deal_id = deal_id
    state.hs_stage = hs_props.get("dealstage") or None
    state.hs_amount_cents = _to_cents(hs_props.get("amount"))
    close = _hs_date(hs_props.get("closedate"))
    state.hs_close_date = close.isoformat() if close else None
    state.wros_stage = opportunity.stage
    state.wros_amount_cents = opportunity.revenue_value_usd_cents
    state.wros_close_date = opportunity.expected_close_date.isoformat() if opportunity.expected_close_date else None
    db.add(state)


def _apply_inbound_stage(db: Session, opportunity: Opportunity, deal_id: str, deal_name: str,
                         hubspot_stage: str, counts: Dict[str, int]) -> Optional[Dict[str, str]]:
    """Stage for a deal seen for the first time: WROS takes HubSpot's stage through the normal rules."""
    target = STAGE_MAP.get(hubspot_stage)
    if target is None:
        return _issue(deal_id, deal_name, "UNMAPPED_STAGE",
                      f"HubSpot stage '{hubspot_stage}' has no WROS stage; add it to STAGE_MAP.")
    if target == opportunity.stage:
        return None
    try:
        transition_stage(db, opportunity, target, changed_by=None)
    except InvalidStageTransition as exc:
        return _issue(deal_id, deal_name, "STAGE_BLOCKED", str(exc))
    counts["stages_moved"] += 1
    return None


def _apply_stage_to_wros(db: Session, opportunity: Opportunity, deal_id: str, deal_name: str,
                         hs_stage: str, counts: Dict[str, int]) -> Tuple[bool, Optional[Dict[str, str]]]:
    """HubSpot changed the stage. Returns (applied, issue)."""
    if hs_stage == HS_CLOSED_WON:
        return False, _issue(deal_id, deal_name, "NEEDS_CONFIRMATION",
                             "Closed Won in HubSpot. WROS does not sign contracts from HubSpot: confirm it in "
                             "WROS (business unit and job required), then it becomes a project.")
    target = _wros_stage_for_hs(hs_stage)
    if target is None:
        return False, _issue(deal_id, deal_name, "UNMAPPED_STAGE",
                             f"HubSpot stage '{hs_stage}' has no WROS stage; add it to STAGE_MAP.")
    if opportunity.stage in CLOSED_STAGES:
        return False, _issue(deal_id, deal_name, "CONFLICT",
                             f"HubSpot moved to '{hs_stage}' but WROS already closed this as {opportunity.stage}. "
                             "Not reopened automatically.")
    if target == opportunity.stage:
        return True, None
    try:
        transition_stage(db, opportunity, target, changed_by=None)
    except InvalidStageTransition as exc:
        return False, _issue(deal_id, deal_name, "STAGE_BLOCKED", str(exc))
    counts["stages_moved"] += 1
    return True, None


def _sync_activities(db: Session, opportunity: Opportunity, activities: List[Dict[str, Any]],
                     counts: Dict[str, int]) -> None:
    for activity in activities:
        kind, hubspot_id = activity["object_type"], activity["hubspot_id"]
        if _link(db, kind, hubspot_id):
            continue  # already in the timeline; activities are history and are never rewritten
        props = activity["properties"]
        text = " ".join(str(props[k]).strip() for k in props if k != "hs_timestamp" and props[k])[:ACTIVITY_TEXT_LIMIT]
        when = _parse_when(props.get("hs_timestamp")) or datetime.utcnow()
        entry = ActivityTimeline(
            tenant_id=get_current_tenant_id(), entity_type="opportunity", entity_id=opportunity.id,
            actor_type="SYSTEM", action=f"hubspot_{kind[:-1]}", description=text or None, created_at=when,
        )
        db.add(entry)
        db.flush()
        _remember(db, kind, hubspot_id, "activity_timeline", entry.id)
        counts["activities_created"] += 1


def _reconcile(db: Session, writer, opportunity: Opportunity, deal: Dict[str, Any], counts: Dict[str, int],
                issues: List[Dict[str, str]]) -> None:
    """Two-way reconcile of stage, amount and expected close date for one linked deal."""
    deal_id = str(deal["id"])
    props = deal.get("properties") or {}
    deal_name = props.get("dealname") or f"HubSpot deal {deal_id}"
    state = _state_for(db, opportunity.id)
    if state is None:  # linked before baselines existed: adopt the current values, change nothing
        _baseline(db, opportunity, deal_id, props)
        return

    hs_modified = _parse_when(props.get("hs_lastmodifieddate"))
    wros_updated = opportunity.updated_at
    hs_stage = props.get("dealstage") or ""
    hs_cents = _to_cents(props.get("amount"))
    hs_close = _hs_date(props.get("closedate"))

    # Stage. Closed deals in HubSpot participate only in the stage field.
    decision, conflict = decide(hs_stage, opportunity.stage, state.hs_stage, state.wros_stage,
                                hs_modified, wros_updated)
    if conflict:
        counts["conflicts_resolved"] += 1
        issues.append(_issue(deal_id, deal_name, "CONFLICT_RESOLVED",
                             f"Stage changed on both sides; {'HubSpot' if decision == TO_WROS else 'WROS'} won "
                             "(most recent change)."))
    if decision == TO_WROS:
        applied, issue = _apply_stage_to_wros(db, opportunity, deal_id, deal_name, hs_stage, counts)
        if issue:
            issues.append(issue)
        if applied:
            state.hs_stage = hs_stage
            state.wros_stage = opportunity.stage
            counts["fields_pulled"] += 1
    elif decision == TO_HUBSPOT:
        target_raw = REVERSE_STAGE_MAP[opportunity.stage]
        if target_raw == hs_stage:
            state.hs_stage, state.wros_stage = hs_stage, opportunity.stage
        else:
            try:
                writer.update_deal(deal_id, {"dealstage": target_raw})
            except HubSpotError as exc:
                issues.append(_issue(deal_id, deal_name, "HUBSPOT_WRITE_FAILED", str(exc)))
            else:
                state.hs_stage, state.wros_stage = target_raw, opportunity.stage
                counts["fields_pushed"] += 1
    if deal_is_closed(hs_stage) or opportunity.stage in CLOSED_STAGES:
        return  # amount and date are fixed once either side has closed the deal

    # Amount (USD cents).
    if hs_cents is None:
        issues.append(_issue(deal_id, deal_name, "NO_AMOUNT",
                             "No positive amount on this deal in HubSpot; the WROS value is kept."))
    else:
        decision, conflict = decide(hs_cents, opportunity.revenue_value_usd_cents, state.hs_amount_cents,
                                    state.wros_amount_cents, hs_modified, wros_updated)
        if conflict:
            counts["conflicts_resolved"] += 1
        if decision == TO_WROS:
            opportunity.revenue_value_usd_cents = hs_cents
            state.hs_amount_cents = hs_cents
            state.wros_amount_cents = hs_cents
            counts["fields_pulled"] += 1
        elif decision == TO_HUBSPOT:
            try:
                writer.update_deal(deal_id, {"amount": _cents_to_hs(opportunity.revenue_value_usd_cents)})
            except HubSpotError as exc:
                issues.append(_issue(deal_id, deal_name, "HUBSPOT_WRITE_FAILED", str(exc)))
            else:
                state.hs_amount_cents = opportunity.revenue_value_usd_cents
                state.wros_amount_cents = opportunity.revenue_value_usd_cents
                counts["fields_pushed"] += 1

    # Expected close date.
    decision, conflict = decide(hs_close.isoformat() if hs_close else None,
                                opportunity.expected_close_date.isoformat() if opportunity.expected_close_date else None,
                                state.hs_close_date, state.wros_close_date, hs_modified, wros_updated)
    if conflict:
        counts["conflicts_resolved"] += 1
    if decision == TO_WROS and hs_close:
        opportunity.expected_close_date = hs_close
        state.hs_close_date = hs_close.isoformat()
        state.wros_close_date = hs_close.isoformat()
        counts["fields_pulled"] += 1
    elif decision == TO_HUBSPOT and opportunity.expected_close_date:
        try:
            writer.update_deal(deal_id, {"closedate": _date_to_hs(opportunity.expected_close_date)})
        except HubSpotError as exc:
            issues.append(_issue(deal_id, deal_name, "HUBSPOT_WRITE_FAILED", str(exc)))
        else:
            state.hs_close_date = opportunity.expected_close_date.isoformat()
            state.wros_close_date = opportunity.expected_close_date.isoformat()
            counts["fields_pushed"] += 1
    state.updated_at = datetime.utcnow()
    db.add(state)


def deal_is_closed(raw_stage: str) -> bool:
    return raw_stage in CLOSED_HUBSPOT_STAGES


def _sync_open_deal(db: Session, writer, deal: Dict[str, Any], companies: Dict[str, Dict], contacts: Dict[str, Dict],
                    activities: List[Dict[str, Any]], counts: Dict[str, int],
                    issues: List[Dict[str, str]]) -> None:
    """Syncs one open deal: its company, contacts and activities, then the opportunity."""
    deal_id = str(deal["id"])
    props = deal.get("properties") or {}
    deal_name = props.get("dealname") or f"HubSpot deal {deal_id}"

    company_ids = [str(c["id"]) for c in (deal.get("associations") or {}).get("companies", {}).get("results", [])]
    if not company_ids:
        issues.append(_issue(deal_id, deal_name, "NO_COMPANY", "No company is associated with this deal in HubSpot."))
        return
    company = companies.get(company_ids[0])
    if company is None:
        issues.append(_issue(deal_id, deal_name, "NO_COMPANY",
                             f"Associated company {company_ids[0]} could not be read from HubSpot."))
        return
    if not ((company.get("properties") or {}).get("name") or "").strip():
        issues.append(_issue(deal_id, deal_name, "NO_COMPANY", "The associated company has no name in HubSpot."))
        return

    client = _upsert_client(db, company, company_ids[0])
    counts["clients_upserted"] += 1
    for contact_ref in (deal.get("associations") or {}).get("contacts", {}).get("results", []):
        contact_id = str(contact_ref["id"])
        contact = contacts.get(contact_id)
        if contact is None:
            issues.append(_issue(deal_id, deal_name, "CONTACT_NOT_READ",
                                 f"Associated contact {contact_id} could not be read from HubSpot."))
            continue
        reason = _upsert_contact(db, client, contact, contact_id)
        if reason:
            issues.append(_issue(deal_id, deal_name, "CONTACT_NO_EMAIL", reason))
        else:
            counts["contacts_upserted"] += 1

    link = _link(db, "deals", deal_id)
    opportunity = db.get(Opportunity, link.local_id) if link else None
    if opportunity is None:
        amount_cents = _to_cents(props.get("amount"))
        if amount_cents is None:
            issues.append(_issue(deal_id, deal_name, "NO_AMOUNT",
                                 "No positive amount on this deal in HubSpot; WROS needs a value to hold an opportunity."))
            return
        close = _hs_date(props.get("closedate"))
        opportunity = create_opportunity(
            db, tenant_id=get_current_tenant_id(), client_id=client.id,
            revenue_value_usd_cents=amount_cents, currency="USD", stage="QUALIFICATION",
            expected_close_date=close,
        )
        _remember(db, "deals", deal_id, "opportunities", opportunity.id)
        counts["opportunities_created"] += 1
        stage_issue = _apply_inbound_stage(db, opportunity, deal_id, deal_name, props.get("dealstage") or "", counts)
        if stage_issue:
            issues.append(stage_issue)
        db.flush()
        _baseline(db, opportunity, deal_id, props)
        if stage_issue:
            # The stage did not agree, so HubSpot's side is not the agreed baseline: the mismatch is
            # retried and reported on every run until it is resolved.
            _state_for(db, opportunity.id).hs_stage = None
    else:
        if opportunity.client_id != client.id and opportunity.stage in OPEN_STAGES:
            opportunity.client_id = client.id
        counts["opportunities_refreshed"] += 1
        _reconcile(db, writer, opportunity, deal, counts, issues)

    _sync_activities(db, opportunity, activities, counts)


def _sync_closed_linked_deal(db: Session, writer, deal: Dict[str, Any], counts: Dict[str, int],
                             issues: List[Dict[str, str]]) -> None:
    """A deal closed in HubSpot that WROS already holds: only its stage is reconciled."""
    deal_id = str(deal["id"])
    link = _link(db, "deals", deal_id)
    opportunity = db.get(Opportunity, link.local_id) if link else None
    if opportunity is None:
        return
    _reconcile(db, writer, opportunity, deal, counts, issues)


def _push_new_opportunities(db: Session, writer, counts: Dict[str, int], issues: List[Dict[str, str]]) -> None:
    """WROS opportunities that are open and have no HubSpot deal yet become HubSpot deals.

    Closed WROS opportunities are not pushed: history stays in WROS. A client with no HubSpot company
    is reported rather than creating a company in HubSpot.
    """
    linked = {row.local_id for row in db.query(HubSpotLink).filter(HubSpotLink.local_type == "opportunities").all()}
    for opportunity in db.query(Opportunity).filter(Opportunity.stage.in_(OPEN_STAGES)).all():
        if opportunity.id in linked:
            continue
        company_link = db.query(HubSpotLink).filter(
            HubSpotLink.local_type == "clients", HubSpotLink.local_id == opportunity.client_id,
            HubSpotLink.hubspot_object_type == "companies").first()
        client = db.get(Client, opportunity.client_id)
        name = client.company_name if client else "WROS client"
        if company_link is None:
            issues.append(_issue(f"wros:{opportunity.id}", name, "NO_HUBSPOT_COMPANY",
                                 "This client has no HubSpot company, so the opportunity was not pushed. "
                                 "Add the company in HubSpot and the next run links it."))
            continue
        properties = {
            "dealname": f"{name} - WROS {opportunity.id[:8]}",
            "dealstage": REVERSE_STAGE_MAP[opportunity.stage],
            "pipeline": "default",
            "amount": _cents_to_hs(opportunity.revenue_value_usd_cents),
        }
        if opportunity.expected_close_date:
            properties["closedate"] = _date_to_hs(opportunity.expected_close_date)
        try:
            hubspot_id = writer.create_deal(properties, company_link.hubspot_id)
        except HubSpotError as exc:
            issues.append(_issue(f"wros:{opportunity.id}", name, "HUBSPOT_WRITE_FAILED", str(exc)))
            continue
        _remember(db, "deals", hubspot_id, "opportunities", opportunity.id)
        _baseline(db, opportunity, hubspot_id, {
            "dealstage": properties["dealstage"],
            "amount": properties["amount"],
            "closedate": properties.get("closedate"),
        })
        counts["deals_created_in_hubspot"] += 1


def run_pipeline_sync(db: Session, client) -> HubSpotSyncRun:
    """Runs one full two-way sync and records it. `client` is a HubSpotClient (or a stand-in)."""
    run = HubSpotSyncRun(status="RUNNING", started_at=datetime.utcnow())
    db.add(run)
    db.flush()
    counts = {
        "deals_seen": 0, "deals_closed_skipped": 0, "clients_upserted": 0, "contacts_upserted": 0,
        "opportunities_created": 0, "opportunities_refreshed": 0, "stages_moved": 0,
        "activities_created": 0, "fields_pushed": 0, "fields_pulled": 0, "conflicts_resolved": 0,
        "deals_created_in_hubspot": 0,
    }
    issues: List[Dict[str, str]] = []

    try:
        every_deal = client.pipeline_deals()
        open_deals = [d for d in every_deal if not deal_is_closed((d.get("properties") or {}).get("dealstage", ""))]
        closed_deals = [d for d in every_deal if deal_is_closed((d.get("properties") or {}).get("dealstage", ""))]
        company_ids = sorted({str(c["id"]) for d in open_deals
                              for c in (d.get("associations") or {}).get("companies", {}).get("results", [])})
        contact_ids = sorted({str(c["id"]) for d in open_deals
                              for c in (d.get("associations") or {}).get("contacts", {}).get("results", [])})
        companies = client.companies(company_ids) if company_ids else {}
        contacts = client.contacts(contact_ids) if contact_ids else {}
        activities = client.deal_activities([str(d["id"]) for d in open_deals]) if open_deals else []
    except HubSpotError as exc:
        run.status = "FAILED"
        run.error = str(exc)
        run.finished_at = datetime.utcnow()
        db.commit()
        logger.error("HubSpot sync failed before any deal was written: %s", exc)
        return run

    by_deal: Dict[str, List[Dict[str, Any]]] = {}
    for activity in activities:
        for deal_id in activity["deal_ids"]:
            by_deal.setdefault(deal_id, []).append(activity)

    counts["deals_seen"] = len(open_deals)
    counts["deals_closed_skipped"] = len(closed_deals)
    for deal in open_deals:
        deal_id = str(deal["id"])
        deal_issues: List[Dict[str, str]] = []
        try:
            with db.begin_nested():
                _sync_open_deal(db, client, deal, companies, contacts, by_deal.get(deal_id, []), counts, deal_issues)
            issues.extend(deal_issues)
        except Exception as exc:  # per-deal isolation: one broken deal must not stop the rest
            logger.exception("HubSpot deal %s failed to sync", deal_id)
            name = (deal.get("properties") or {}).get("dealname") or f"HubSpot deal {deal_id}"
            issues.append(_issue(deal_id, name, "ERROR", f"{type(exc).__name__}: {exc}"))

    for deal in closed_deals:
        deal_id = str(deal["id"])
        deal_issues = []
        try:
            with db.begin_nested():
                _sync_closed_linked_deal(db, client, deal, counts, deal_issues)
            issues.extend(deal_issues)
        except Exception as exc:
            logger.exception("HubSpot closed deal %s failed to sync", deal_id)
            name = (deal.get("properties") or {}).get("dealname") or f"HubSpot deal {deal_id}"
            issues.append(_issue(deal_id, name, "ERROR", f"{type(exc).__name__}: {exc}"))

    try:
        with db.begin_nested():
            _push_new_opportunities(db, client, counts, issues)
    except Exception as exc:
        logger.exception("Pushing new WROS opportunities to HubSpot failed")
        issues.append(_issue("wros:push", "WROS to HubSpot push", "ERROR", f"{type(exc).__name__}: {exc}"))

    run.counts_json = json.dumps(counts)
    run.issues_json = json.dumps(issues)
    run.status = "PARTIAL" if any(i["category"] not in ("CONFLICT_RESOLVED",) for i in issues) else "SUCCEEDED"
    run.finished_at = datetime.utcnow()
    db.commit()
    return run


def run_summary(run: HubSpotSyncRun) -> Dict[str, Any]:
    return {
        "id": run.id,
        "status": run.status,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "error": run.error,
        "counts": json.loads(run.counts_json or "{}"),
        "issues": json.loads(run.issues_json or "[]"),
    }
