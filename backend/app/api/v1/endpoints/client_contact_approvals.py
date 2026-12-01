"""Client contact approvals (client contact confidentiality, step 2: docs/CLIENT_CONTACT_CONFIDENTIALITY_DESIGN.md 3.3).

  GET    /client-contact-approvals                       held messages I can decide, and my own held messages
  POST   /client-contact-approvals/{id}/approve          {standing, reason}: release it (all clients approved)
  POST   /client-contact-approvals/{id}/reject           {reason}
  GET    /client-contact-approvals/standing?client_id=   a client's standing approvals (privileged only)
  DELETE /client-contact-approvals/standing/{id}         revoke one
  GET    /client-contact-approvals/clients/{id}/domains  a client's extra mail domains (privileged only)
  POST   /client-contact-approvals/clients/{id}/domains  {domain}
  DELETE /client-contact-approvals/clients/{id}/domains/{domain_id}

Who may decide is checked per client in the service (account manager, client owner, the BU's Partner, the CEO), from
the role template and the client record, never a role name.
"""
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_internal_user, require_resource_permission
from app.models.client import Client, ClientHistory
from app.models.client_contact_hold import ClientContactStandingApproval, ClientDomain
from app.services import client_contact_guard as guard
from app.services import client_contact_holds as holds

router = APIRouter(prefix="/client-contact-approvals", tags=["client-contact-approvals"])
VIEW = [Depends(require_resource_permission("clients", "view"))]
_DOMAIN = re.compile(r"^(?=.{3,253}$)([a-z0-9-]+\.)+[a-z]{2,}$")


class ApproveRequest(BaseModel):
    standing: bool = False
    reason: Optional[str] = Field(None, max_length=1000)


class RejectRequest(BaseModel):
    reason: Optional[str] = Field(None, max_length=1000)


class DomainRequest(BaseModel):
    domain: str = Field(..., min_length=3, max_length=253)


def _decide_error(exc: holds.HoldDecisionError) -> HTTPException:
    return HTTPException(status_code=403 if "Only" in str(exc) else 409, detail=str(exc))


@router.get("", dependencies=VIEW)
def list_held(status: Optional[str] = None, db: Session = Depends(get_db),
              current_user=Depends(get_current_internal_user)):
    rows = holds.visible_to(db, current_user, status.upper() if status else None)
    return {"held_messages": [holds.present(db, current_user, h) for h in rows]}


@router.post("/{held_id}/approve", dependencies=VIEW)
def approve(held_id: str, body: ApproveRequest, db: Session = Depends(get_db),
            current_user=Depends(get_current_internal_user)):
    try:
        return holds.approve(db, held_id, current_user, standing=body.standing, reason=body.reason)
    except holds.HoldDecisionError as exc:
        db.rollback()
        raise _decide_error(exc) from exc


@router.post("/{held_id}/reject", dependencies=VIEW)
def reject(held_id: str, body: RejectRequest, db: Session = Depends(get_db),
           current_user=Depends(get_current_internal_user)):
    try:
        return holds.reject(db, held_id, current_user, body.reason)
    except holds.HoldDecisionError as exc:
        db.rollback()
        raise _decide_error(exc) from exc


def _privileged_client(db: Session, client_id: str, user) -> Client:
    client = db.get(Client, client_id)
    if client is None or (user.tenant_id is not None and client.tenant_id != user.tenant_id):
        raise HTTPException(status_code=404, detail="Client not found")
    if not guard.privileged_for(db, user, client.id):
        raise HTTPException(status_code=403, detail="Only the client's account manager, client owner, its Partner or "
                                                    "the CEO can see or change this.")
    return client


@router.get("/standing", dependencies=VIEW)
def standing(client_id: str, db: Session = Depends(get_db), current_user=Depends(get_current_internal_user)):
    _privileged_client(db, client_id, current_user)
    rows = (db.query(ClientContactStandingApproval).filter(ClientContactStandingApproval.client_id == client_id,
                                                           ClientContactStandingApproval.revoked_at.is_(None))
            .order_by(ClientContactStandingApproval.approved_at.desc()).all())
    return {"standing_approvals": [{"id": r.id, "address": r.address, "purpose": r.purpose, "approved_by": r.approved_by,
                                    "approved_at": r.approved_at} for r in rows]}


@router.delete("/standing/{approval_id}", dependencies=VIEW)
def revoke(approval_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_internal_user)):
    try:
        holds.revoke_standing(db, approval_id, current_user)
    except holds.HoldDecisionError as exc:
        db.rollback()
        raise _decide_error(exc) from exc
    return {"revoked": approval_id}


@router.get("/clients/{client_id}/domains", dependencies=VIEW)
def domains(client_id: str, db: Session = Depends(get_db), current_user=Depends(get_current_internal_user)):
    client = _privileged_client(db, client_id, current_user)
    rows = db.query(ClientDomain).filter(ClientDomain.client_id == client.id).order_by(ClientDomain.domain).all()
    return {"website_domain": guard.client_domain(client.website),
            "domains": [{"id": r.id, "domain": r.domain, "created_at": r.created_at} for r in rows]}


@router.post("/clients/{client_id}/domains", dependencies=VIEW)
def add_domain(client_id: str, body: DomainRequest, db: Session = Depends(get_db),
               current_user=Depends(get_current_internal_user)):
    from app.core.mail_domains import GENERIC_DOMAINS, own_domains

    client = _privileged_client(db, client_id, current_user)
    domain = body.domain.strip().lower().lstrip("@")
    if not _DOMAIN.match(domain):
        raise HTTPException(status_code=422, detail="Enter a mail domain such as acme.com")
    if domain in GENERIC_DOMAINS or domain in own_domains(db, client.tenant_id):
        raise HTTPException(status_code=422, detail="A public mail provider or one of our own domains can't be a "
                                                    "client's domain")
    if db.query(ClientDomain).filter(ClientDomain.client_id == client.id, ClientDomain.domain == domain).first():
        raise HTTPException(status_code=409, detail="That domain is already on this client")
    row = ClientDomain(tenant_id=client.tenant_id, client_id=client.id, domain=domain, added_by=current_user.UserID)
    db.add(row)
    db.add(ClientHistory(tenant_id=client.tenant_id, client_id=client.id, change_type="CONTACT_MESSAGE",
                         new_value=f"Mail domain {domain} added (its addresses count as this client's contacts).",
                         changed_by=current_user.UserID))
    db.commit()
    return {"id": row.id, "domain": row.domain}


@router.delete("/clients/{client_id}/domains/{domain_id}", dependencies=VIEW)
def remove_domain(client_id: str, domain_id: int, db: Session = Depends(get_db),
                  current_user=Depends(get_current_internal_user)):
    client = _privileged_client(db, client_id, current_user)
    row = db.query(ClientDomain).filter(ClientDomain.id == domain_id, ClientDomain.client_id == client.id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Domain not found")
    db.delete(row)
    db.add(ClientHistory(tenant_id=client.tenant_id, client_id=client.id, change_type="CONTACT_MESSAGE",
                         new_value=f"Mail domain {row.domain} removed.", changed_by=current_user.UserID))
    db.commit()
    return {"removed": domain_id}
