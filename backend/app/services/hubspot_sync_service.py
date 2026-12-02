"""
HubSpot -> WROS pipeline sync (inbound only).

HubSpot is the sales system of record. This service makes the WROS sales pipeline match it for
the deals in the "Sales Pipeline":

  deal      -> Opportunity   (stage, amount, expected close date)
  company   -> Client        (the account the deal belongs to)
  contact   -> ClientContact (people associated with the deal)
  call, email, meeting, note, task on the deal -> ActivityTimeline on the opportunity

Rules (each one is a decision, see the comments on the constants):

* Only deal-linked records are synced. The portal holds thousands of contacts and companies that
  are in no sale; mirroring them would import noise.
* Open stages are mirrored automatically, through transition_stage, so every WROS business rule
  still applies (a stage move past QUALIFICATION needs a job, the same as in WROS).
* Closed Lost is mirrored automatically: it is terminal and starts no work.
* Closed Won is never applied automatically. Signing a contract in WROS creates a project and
  starts recruiting, and the HubSpot amounts cannot yet be trusted to start that. A won deal is
  reported as an issue until someone confirms it in WROS.
* Nothing is silently dropped. Every deal that cannot sync cleanly is listed on the run with its
  reason. Each deal runs in its own savepoint, so one bad deal never blocks the rest.
* Re-running is safe: HubSpotLink remembers which WROS row each HubSpot object became.
"""
import json
import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.core.tenant_context import get_current_tenant_id
from app.models.activity_timeline import ActivityTimeline
from app.models.client import Client, ClientContact
from app.models.hubspot_link import HubSpotLink, HubSpotSyncRun
from app.models.opportunity import CLOSED_STAGES, OPEN_STAGES, Opportunity
from app.services.hubspot_client import HubSpotError
from app.services.opportunity_service import InvalidStageTransition, create_opportunity, transition_stage

logger = logging.getLogger(__name__)

# HubSpot's default Sales Pipeline stage id -> WROS opportunity stage.
# Mapped to the nearest WROS win-probability band (QUALIFICATION 10, PROSPECT 25, PROPOSAL 50,
# NEGOTIATION 75, CONTRACT 100) using the HubSpot stage probabilities read from the portal:
#   Prospect 0.1 -> QUALIFICATION      Appointment Scheduled 0.2 -> PROSPECT
#   Interested 0.4 -> PROPOSAL          Presentation Scheduled 0.6 -> PROPOSAL
#   Decision Maker Bought-In 0.8 -> NEGOTIATION
# Contract Sent is 0.9, which is nearest CONTRACT, but it is not signed: it stays NEGOTIATION.
STAGE_MAP: Dict[str, str] = {
    "165513340": "QUALIFICATION",          # Prospect
    "appointmentscheduled": "PROSPECT",    # Appointment Scheduled
    "qualifiedtobuy": "PROPOSAL",          # Interested
    "presentationscheduled": "PROPOSAL",   # Presentation Scheduled
    "decisionmakerboughtin": "NEGOTIATION",  # Decision Maker Bought-In
    "contractsent": "NEGOTIATION",         # Contract Sent (not yet signed)
}
# Closed deals are not synced (CEO 2026-12-02: WROS holds the active pipeline, not the sales
# system's history). Won and lost deals are only reported when a WROS opportunity is still open.
CLOSED_HUBSPOT_STAGES = frozenset({"closedwon", "closedlost"})
# Stages the sync may apply on its own. CONTRACT and ACTIVE are never applied from HubSpot.
AUTO_APPLY_STAGES = frozenset(OPEN_STAGES)

# A synced contact has no WROS role in HubSpot. PRIMARY is the neutral default until the business
# maps HubSpot job titles or contact types to WROS roles.
DEFAULT_CONTACT_ROLE = "PRIMARY"
ACTIVITY_TEXT_LIMIT = 500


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


def _sync_stage(db: Session, opportunity: Opportunity, deal_id: str, deal_name: str,
                hubspot_stage: str, counts: Dict[str, int]) -> Optional[Dict[str, str]]:
    target = STAGE_MAP.get(hubspot_stage)
    if target is None:
        return _issue(deal_id, deal_name, "UNMAPPED_STAGE",
                      f"HubSpot stage '{hubspot_stage}' has no WROS stage; add it to STAGE_MAP.")
    if target == opportunity.stage:
        return None
    if opportunity.stage in CLOSED_STAGES:
        return _issue(deal_id, deal_name, "CONFLICT",
                      f"WROS has this opportunity as {opportunity.stage}; HubSpot shows "
                      f"'{hubspot_stage}'. Not reopened automatically.")
    try:
        transition_stage(db, opportunity, target, changed_by=None)
    except InvalidStageTransition as exc:
        return _issue(deal_id, deal_name, "STAGE_BLOCKED", str(exc))
    counts["stages_moved"] += 1
    return None


def _sync_activities(db: Session, opportunity: Opportunity, activities: List[Dict[str, Any]],
                     counts: Dict[str, int]) -> None:
    for activity in activities:
        kind, hubspot_id = activity["object_type"], activity["hubspot_id"]
        if _link(db, kind, hubspot_id):
            continue  # already in the timeline; activities are history and are never rewritten
        props = activity["properties"]
        text = " ".join(
            str(props[k]).strip() for k in props
            if k not in ("hs_timestamp",) and props[k]
        )[:ACTIVITY_TEXT_LIMIT]
        when = _parse_when(props.get("hs_timestamp")) or datetime.utcnow()
        entry = ActivityTimeline(
            tenant_id=get_current_tenant_id(), entity_type="opportunity", entity_id=opportunity.id,
            actor_type="SYSTEM", action=f"hubspot_{kind[:-1]}", description=text or None, created_at=when,
        )
        db.add(entry)
        db.flush()
        _remember(db, kind, hubspot_id, "activity_timeline", entry.id)
        counts["activities_created"] += 1


def _sync_deal(db: Session, deal: Dict[str, Any], companies: Dict[str, Dict], contacts: Dict[str, Dict],
               activities: List[Dict[str, Any]], counts: Dict[str, int]) -> List[Dict[str, str]]:
    """Syncs one deal. Returns the issues it could not resolve; raises only on unexpected errors."""
    deal_id = str(deal["id"])
    props = deal.get("properties") or {}
    deal_name = props.get("dealname") or f"HubSpot deal {deal_id}"
    issues: List[Dict[str, str]] = []

    company_ids = [str(c["id"]) for c in (deal.get("associations") or {}).get("companies", {}).get("results", [])]
    if not company_ids:
        return [_issue(deal_id, deal_name, "NO_COMPANY", "No company is associated with this deal in HubSpot.")]
    company = companies.get(company_ids[0])
    if company is None:
        return [_issue(deal_id, deal_name, "NO_COMPANY",
                       f"Associated company {company_ids[0]} could not be read from HubSpot.")]
    if not ((company.get("properties") or {}).get("name") or "").strip():
        return [_issue(deal_id, deal_name, "NO_COMPANY", "The associated company has no name in HubSpot.")]

    amount_cents = _to_cents(props.get("amount"))
    if amount_cents is None:
        return [_issue(deal_id, deal_name, "NO_AMOUNT",
                       "No positive amount on this deal in HubSpot; WROS needs a value to hold an opportunity.")]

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
        close_when = _parse_when(props.get("closedate"))
        opportunity = create_opportunity(
            db, tenant_id=get_current_tenant_id(), client_id=client.id,
            revenue_value_usd_cents=amount_cents, currency="USD", stage="QUALIFICATION",
            expected_close_date=close_when.date() if close_when else None,
        )
        _remember(db, "deals", deal_id, "opportunities", opportunity.id)
        counts["opportunities_created"] += 1
    else:
        if opportunity.stage in OPEN_STAGES:
            opportunity.revenue_value_usd_cents = amount_cents
            opportunity.client_id = client.id
        counts["opportunities_refreshed"] += 1

    stage_issue = _sync_stage(db, opportunity, deal_id, deal_name, props.get("dealstage") or "", counts)
    if stage_issue:
        issues.append(stage_issue)
    _sync_activities(db, opportunity, activities, counts)
    return issues


def run_pipeline_sync(db: Session, client) -> HubSpotSyncRun:
    """Runs one full pipeline sync and records it. `client` is a HubSpotClient (or a stand-in)."""
    run = HubSpotSyncRun(status="RUNNING", started_at=datetime.utcnow())
    db.add(run)
    db.flush()
    counts = {
        "deals_seen": 0, "clients_upserted": 0, "contacts_upserted": 0, "opportunities_created": 0,
        "opportunities_refreshed": 0, "stages_moved": 0, "activities_created": 0,
    }
    issues: List[Dict[str, str]] = []

    try:
        every_deal = client.pipeline_deals()
        def _is_closed(d):
            return (d.get("properties") or {}).get("dealstage") in CLOSED_HUBSPOT_STAGES
        closed = [d for d in every_deal if _is_closed(d)]
        deals = [d for d in every_deal if not _is_closed(d)]
        company_ids = sorted({str(c["id"]) for d in deals
                              for c in (d.get("associations") or {}).get("companies", {}).get("results", [])})
        contact_ids = sorted({str(c["id"]) for d in deals
                              for c in (d.get("associations") or {}).get("contacts", {}).get("results", [])})
        companies = client.companies(company_ids) if company_ids else {}
        contacts = client.contacts(contact_ids) if contact_ids else {}
        activities = client.deal_activities([str(d["id"]) for d in deals]) if deals else []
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

    counts["deals_seen"] = len(deals)
    counts["deals_closed_skipped"] = len(closed)
    for deal in deals:
        deal_id = str(deal["id"])
        try:
            with db.begin_nested():
                issues.extend(_sync_deal(db, deal, companies, contacts, by_deal.get(deal_id, []), counts))
        except Exception as exc:  # per-deal isolation: one broken deal must not stop the rest
            logger.exception("HubSpot deal %s failed to sync", deal_id)
            name = (deal.get("properties") or {}).get("dealname") or f"HubSpot deal {deal_id}"
            issues.append(_issue(deal_id, name, "ERROR", f"{type(exc).__name__}: {exc}"))

    # A deal that closed in HubSpot after WROS already held it open is not changed automatically:
    # the sales team decides in WROS. It is reported so it cannot go stale unnoticed.
    for deal in closed:
        deal_id = str(deal["id"])
        link = _link(db, "deals", deal_id)
        opportunity = db.get(Opportunity, link.local_id) if link else None
        if opportunity is not None and opportunity.stage in OPEN_STAGES:
            name = (deal.get("properties") or {}).get("dealname") or f"HubSpot deal {deal_id}"
            issues.append(_issue(deal_id, name, "CLOSED_IN_HUBSPOT",
                                 f"Closed in HubSpot but still {opportunity.stage} in WROS: close it in WROS."))

    run.counts_json = json.dumps(counts)
    run.issues_json = json.dumps(issues)
    run.status = "PARTIAL" if issues else "SUCCEEDED"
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
