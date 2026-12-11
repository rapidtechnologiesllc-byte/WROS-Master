"""
Admin endpoints for certification and KPI management.
Prefix: /admin/certifications
"""
from app.core.dependencies import get_current_internal_user
from app.core.tenant_context import tenant_id_of
from datetime import datetime
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session
import logging
from pydantic import BaseModel

from app.core.database import get_db
from app.core.dependencies import require_resource_permission
from app.models.certification import CERTIFICATION_LEVELS, GUIDEWIRE_CERT_LEVELS, Certification
from app.models.kpi import EmployeeKPITarget, EmployeeKPIScore
from app.models.employee import Employee

router = APIRouter(prefix="/admin/certifications", tags=["admin-certifications"])

logger = logging.getLogger(__name__)

class CertificationRequest(BaseModel):
    cert_name: str
    cert_code: str
    description: Optional[str] = None
    level: str = "Foundation"
    validity_months: int = 24
    is_core_certification: bool = False
    # One of GUIDEWIRE_CERT_LEVELS when holding this certificate gives that Guidewire level
    guidewire_level: Optional[str] = None
    issuer: Optional[str] = None
    # other ways people write it, comma-separated: the candidate type-ahead finds them (#667)
    aliases: Optional[str] = None

class CertificationResponse(BaseModel):
    id: str
    cert_name: str
    cert_code: str
    level: str
    is_core_certification: bool
    validity_months: Optional[int] = None
    guidewire_level: Optional[str] = None
    issuer: Optional[str] = None
    aliases: Optional[str] = None
    # how many hold it (#667: "we want to know how much in our DB we have with the same")
    candidates: int = 0
    employees: int = 0

    class Config:
        from_attributes = True

class KPITargetRequest(BaseModel):
    employee_id: str
    certification_id: str
    target_date: datetime
    weight: float = 0.1

class KPITargetResponse(BaseModel):
    id: str
    employee_id: str
    certification_id: str
    target_date: datetime
    status: str
    is_achieved: bool

    class Config:
        from_attributes = True

def _visible_to(current_user):
    """The caller's tenant's certifications, plus legacy rows created before tenant_id existed."""
    return or_(Certification.tenant_id == tenant_id_of(current_user), Certification.tenant_id.is_(None))


@router.post(
    "/create",
    response_model=CertificationResponse,
    dependencies=[Depends(require_resource_permission("certifications", "create"))],
)
def create_certification(
    request: CertificationRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_internal_user),
):
    """Create a new certification template."""
    # Check if cert_code already exists
    existing = db.query(Certification).filter(
        Certification.cert_code == request.cert_code,
        Certification.tenant_id == tenant_id_of(current_user),
    ).first()

    if existing:
        raise HTTPException(status_code=400, detail=f"Certification code {request.cert_code} already exists")
    if request.level not in CERTIFICATION_LEVELS:
        raise HTTPException(status_code=400, detail=f"level must be one of {list(CERTIFICATION_LEVELS)}")
    if request.guidewire_level is not None and request.guidewire_level not in GUIDEWIRE_CERT_LEVELS:
        raise HTTPException(status_code=400, detail=f"guidewire_level must be one of {list(GUIDEWIRE_CERT_LEVELS)}")

    cert = Certification(
        cert_name=request.cert_name,
        cert_code=request.cert_code,
        description=request.description,
        level=request.level,
        validity_months=request.validity_months,
        is_core_certification=request.is_core_certification,
        guidewire_level=request.guidewire_level,
        issuer=request.issuer,
        aliases=request.aliases,
        tenant_id=tenant_id_of(current_user),
    )
    db.add(cert)
    db.commit()
    db.refresh(cert)

    logger.info(f"[CERT] Created certification: {cert.cert_code}")
    return cert

@router.get(
    "/options",
    dependencies=[Depends(require_resource_permission("certifications", "view"))],
)
def certification_catalog_options():
    """The catalog form's choices, from the backend's own lists."""
    return {"levels": list(CERTIFICATION_LEVELS), "guidewire_levels": list(GUIDEWIRE_CERT_LEVELS)}

@router.get(
    "/list",
    response_model=List[CertificationResponse],
    dependencies=[Depends(require_resource_permission("certifications", "view"))],
)
def list_certifications(db: Session = Depends(get_db), current_user=Depends(get_current_internal_user)):
    """The tenant's certification templates, with how many candidates and employees hold each."""
    from app.services.certification_catalog import holders

    certs = db.query(Certification).filter(_visible_to(current_user)).order_by(Certification.cert_name).all()
    counts = holders(db, [c.id for c in certs])
    return [CertificationResponse.model_validate(c).model_copy(update=counts[c.id]) for c in certs]

@router.post(
    "/assign-target",
    response_model=KPITargetResponse,
    dependencies=[Depends(require_resource_permission("certifications", "edit"))],
)
def assign_kpi_target(
    request: KPITargetRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_internal_user),
):
    """Assign a certification target to an employee."""
    # Verify employee exists
    employee = db.query(Employee).filter(Employee.id == request.employee_id,
                                         Employee.tenant_id == tenant_id_of(current_user)).first()
    if not employee:
        raise HTTPException(status_code=404, detail=f"Employee {request.employee_id} not found")

    # Verify certification exists
    cert = db.query(Certification).filter(Certification.id == request.certification_id,
                                          _visible_to(current_user)).first()
    if not cert:
        raise HTTPException(status_code=404, detail=f"Certification {request.certification_id} not found")

    # Check if target already exists
    existing = db.query(EmployeeKPITarget).filter(
        EmployeeKPITarget.employee_id == request.employee_id,
        EmployeeKPITarget.certification_id == request.certification_id,
    ).first()

    if existing:
        raise HTTPException(status_code=400, detail="Target already exists for this employee-certification pair")

    target = EmployeeKPITarget(
        employee_id=request.employee_id,
        certification_id=request.certification_id,
        target_date=request.target_date,
        weight=request.weight,
        status="PENDING",
        tenant_id=tenant_id_of(current_user),
    )
    db.add(target)
    db.commit()
    db.refresh(target)

    logger.info(f"[KPI] Assigned target: emp={request.employee_id} cert={request.certification_id}")
    return target


def recalculate_employee_kpi_score(db: Session, employee_id: str, business_unit_id: Optional[int] = None):
    """Recalculate KPI score for an employee based on targets."""
    # Get all targets for employee
    targets = db.query(EmployeeKPITarget).filter(
        EmployeeKPITarget.employee_id == employee_id
    ).all()

    if not targets:
        return
    employee = db.query(Employee).filter(Employee.id == employee_id).first()
    if employee is None or employee.tenant_id is None:
        raise ValueError(f"Employee {employee_id} has no tenant")
    employee_tenant_id = employee.tenant_id

    # Calculate certification score
    total_weight = sum(t.weight for t in targets)
    achieved_weight = sum(t.weight for t in targets if t.is_achieved)

    certification_score = (achieved_weight / total_weight * 100) if total_weight > 0 else 0.0

    # Get or create KPI score record
    score = db.query(EmployeeKPIScore).filter(
        EmployeeKPIScore.employee_id == employee_id
    ).first()

    if not score:
        score = EmployeeKPIScore(
            employee_id=employee_id,
            business_unit_id=business_unit_id,
            tenant_id=employee_tenant_id,
        )
        db.add(score)

    score.certification_score = certification_score
    # Overall score = weighted average of components (for now just certification)
    score.overall_score = certification_score
    score.last_calculated_at = datetime.utcnow()

    db.commit()
    logger.info(f"[KPI] Recalculated score: emp={employee_id} cert_score={certification_score}")

# ==== Form Dropdown Data Endpoints ====

