import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.database import get_db, check_user
from app.core.security import get_password_hash, create_access_token, verify_password
from app.core.dependencies import get_current_internal_user, require_resource_permission
from app.models import Users, Candidate, CandidateAssignment, Interview, InterviewPanel, PanelMember, BusinessUnit, Department

# Alias for backward compatibility
get_current_user = get_current_internal_user
from app.models.role_template import RoleTemplate
from app.schemas.auth import SignupRequest
from app.schemas.user import (
    AllUsersResponse, UserResponse, UserDirectoryEntry, UserDirectoryResponse,
    CandidateAssignmentCreate, CandidateAssignmentResponse,
    AssignedCandidateResponse, AssignedInterviewResponse, DeleteResponse,
    ChangePasswordRequest, SingleUserResponse,
    AdminResetPasswordRequest, CreateUserWithRolesRequest,
    UpdateUserWithRolesRequest,
)
from app.services.org_hierarchy_validator import validate_before_employee_creation
from app.models.location import Location
from app.core.tenant_context import tenant_id_of

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/hr", tags=["hr"])

@router.get(
    "/me",
    dependencies=[Depends(get_current_internal_user)],
    summary="Get current HR/Admin user's profile with a fresh access token",
)
def get_me(
    db: Session = Depends(get_db),
    current_user: Users = Depends(get_current_internal_user),
):
    """
    The signed-in internal user's profile with a fresh access token, role, permissions and
    authority (incl. home_dashboard), in the login response's format. Called on every app
    load, so a role or permission change takes effect without logging out. Failures raise
    (500) -- an empty permission list would silently show a blank app.
    """
    from app.core import authority
    from app.services.role_template_permission_service import RoleTemplatePermissionService

    tenant_id = tenant_id_of(current_user)
    role = db.query(RoleTemplate).filter(RoleTemplate.id == current_user.role_template_id).first() \
        if current_user.role_template_id else None
    permissions = RoleTemplatePermissionService.get_user_permissions(db, current_user.UserID, tenant_id) or {}
    access_token = create_access_token(
        data={
            "sub": current_user.UserID,
            "email": current_user.UserEmail,
            "type": "user",
            "name": current_user.UserName,
            "tenant_id": tenant_id,
            "role_template_id": current_user.role_template_id,
        }
    )
    return {
        "user_id": current_user.UserID,
        "user_name": current_user.UserName,
        "user_email": current_user.UserEmail,
        "user_role": current_user.UserRole,
        "job_title": getattr(current_user, "job_title", None),
        "permission_role": role.name if role else None,
        "role_template_id": current_user.role_template_id,
        "business_unit_id": getattr(current_user, "business_unit_id", None),
        "whatsapp_number": getattr(current_user, "whatsapp_number", None),
        "permissions": permissions,
        "authority": authority.summary(db, current_user),
        "created_at": current_user.CreatedAt,
        "access_token": access_token,
        "token_type": "bearer",
        "digest_enabled": getattr(current_user, "digest_enabled", True),
        "roles": [role.name] if role else [],
    }


@router.get(
    "/users/all",
    dependencies=[Depends(get_current_internal_user), Depends(require_resource_permission("users-access-control", "view"))],
    response_model=AllUsersResponse,
)
def get_all_users(
    db: Session = Depends(get_db),
    user = Depends(get_current_internal_user)
):
    """Every user of the caller's tenant (HR, Admin, etc.)."""
    users = db.query(Users).filter(Users.tenant_id == user.tenant_id).all()
    templates = {t.id: t.name for t in db.query(RoleTemplate).filter(
        RoleTemplate.id.in_({u.role_template_id for u in users if u.role_template_id})).all()}
    from app.models.org_structure import OrgRole
    from app.services.org_roles_service import answers_for_all_functions

    all_function_titles = {r.name.strip().lower() for r in db.query(OrgRole).filter(
        OrgRole.tenant_id == user.tenant_id, OrgRole.active.is_(True)).all() if answers_for_all_functions(r)}
    users_data = [
        UserResponse(
            user_id=u.UserID,
            user_name=u.UserName or "",
            user_email=u.UserEmail,
            user_role=u.UserRole,
            job_title=u.job_title,
            role_template_id=u.role_template_id,
            created_at=u.CreatedAt,
            permission_role=templates.get(u.role_template_id),
            all_functions=(u.job_title or "").strip().lower() in all_function_titles,
            department_id=u.department_id,
            department_name=u.department.name if u.department else None,
            business_unit_id=u.business_unit_id,
            business_unit_name=u.business_unit.name if u.business_unit else None,
            org_node_id=u.org_node_id,
            active=u.terminated_at is None,
        )
        for u in users
    ]
    return AllUsersResponse(total_users=len(users_data), users=users_data)

# Pickers and names on working screens (interview panels, recruiters, hiring managers). Users & Access
# Control stays with /users/all. my-referrals: everyone employed here holds it, a sub-vendor contractor doesn't.
@router.get(
    "/users/directory",
    dependencies=[Depends(require_resource_permission("my-referrals", "view"))],
    response_model=UserDirectoryResponse,
)
def get_user_directory(
    db: Session = Depends(get_db),
    user=Depends(get_current_internal_user),
):
    """Every colleague in the caller's tenant, without their roles or access."""
    users = db.query(Users).filter(Users.tenant_id == user.tenant_id).all()
    entries = [
        UserDirectoryEntry(
            user_id=u.UserID,
            user_name=u.UserName or "",
            user_email=u.UserEmail,
            job_title=u.job_title,
            department_id=u.department_id,
            department_name=u.department.name if u.department else None,
            business_unit_id=u.business_unit_id,
            business_unit_name=u.business_unit.name if u.business_unit else None,
            active=u.terminated_at is None,
            recruits=bool(u.recruits),
        )
        for u in users
    ]
    return UserDirectoryResponse(total_users=len(entries), users=entries)


@router.get(
    "/users/search",
    dependencies=[Depends(get_current_internal_user), Depends(require_resource_permission("users-access-control", "view"))],
    response_model=AllUsersResponse,
    summary="Search / filter users by name, permission role, or user role",
)
def search_users(
    db: Session = Depends(get_db),
    user=Depends(get_current_internal_user),
    name: Optional[str] = Query(
        default=None,
        description="Partial, case-insensitive search on user name or email",
    ),
    authority: Optional[str] = Query(
        default=None,
        description="Role-template authority: partner | bu_leader | director | finance_leader | org_level",
    ),
    user_role: Optional[str] = Query(
        default=None,
        description="Role template name (a list filter for display, never an authority check)",
    ),
    department: Optional[str] = Query(
        default=None,
        description="Partial, case-insensitive match on department name",
    ),
    business_unit: Optional[str] = Query(
        default=None,
        description="Partial, case-insensitive match on business unit name",
    ),
    skip: int = Query(default=0, ge=0, description="Records to skip"),
    limit: int = Query(default=50, ge=1, le=200, description="Max records to return (1-200)"),
):
    """
    Search users with any combination of filters.  All filters are optional â€"
    omit all of them to get a paginated list of every user.

    **Filters:**
    - `name` â€" partial, case-insensitive match on `UserName` **or** `UserEmail`
    - `permission_role` â€" exact match on the RBAC `Role.name`
      (e.g. `'HR Manager'`, `'Recruiter'`, `'Admin'`)
    - `user_role` â€" exact match on the legacy `UserRole` column
      (e.g. `'HR'`, `'Admin'`)
    - `department` â€" partial, case-insensitive match on `Department.name`
    - `business_unit` â€" partial, case-insensitive match on `BusinessUnit.name`

    **Pagination:** use `skip` / `limit`.
    """
    from sqlalchemy import or_, func as sql_func

    # HRMS-0109 -- scope to the caller's tenant before any of the
    # optional filters below narrow it further.
    query = db.query(Users).filter(Users.tenant_id == user.tenant_id)

    # â"€â"€ name filter â€" partial match on UserName OR UserEmail â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€
    if name:
        pattern = f"%{name.lower()}%"
        query = query.filter(
            or_(
                sql_func.lower(Users.UserName).like(pattern),
                sql_func.lower(Users.UserEmail).like(pattern),
            )
        )

    # â"€â"€ role template filter (via role_template_id) â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€
    if user_role:
        query = query.join(RoleTemplate, RoleTemplate.id == Users.role_template_id).filter(
            RoleTemplate.name == user_role
        )

    # role-template authority (app.core.authority thresholds), never a role name
    if authority:
        from app.core.config import settings

        levels = {"partner": settings.PARTNER_MIN_LEVEL, "bu_leader": settings.BU_LEADER_MIN_LEVEL,
                  "director": settings.DIRECTOR_MIN_LEVEL, "finance_leader": settings.SENIOR_MANAGER_MIN_LEVEL}
        if authority not in levels and authority != "org_level":
            raise HTTPException(status_code=422, detail=f"authority must be one of {sorted(levels) + ['org_level']}")
        # Decided by app.core.authority (Manage Role level, either template's flags) -- the
        # same rules the checks use, so a picker never offers someone the check refuses
        from app.core import authority as auth

        if authority == "org_level":
            rule = auth.is_org_level
        elif authority == "finance_leader":
            rule = auth.is_finance_leader
        else:
            rule = lambda d, u: auth.level(d, u) >= levels[authority]  # noqa: E731
        matching = {u.UserID for u in query.all() if rule(db, u)}
        query = query.filter(Users.UserID.in_(matching or {""}))

    # â"€â"€ Department filter â€" join through Department â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€
    if department:
        dept_pattern = f"%{department.lower()}%"
        query = query.join(Department, Department.id == Users.department_id).filter(
            sql_func.lower(Department.name).like(dept_pattern)
        )

    # â"€â"€ Business unit filter â€" join through BusinessUnit â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€
    if business_unit:
        bu_pattern = f"%{business_unit.lower()}%"
        # Users carry their business unit directly
        query = query.join(BusinessUnit, BusinessUnit.id == Users.business_unit_id).filter(
            sql_func.lower(BusinessUnit.name).like(bu_pattern)
        )

    total = query.count()
    matched_users = query.order_by(Users.UserID).offset(skip).limit(limit).all()

    users_data = []
    for u in matched_users:
        role_template = db.query(RoleTemplate).filter(RoleTemplate.id == u.role_template_id).first()
        users_data.append(UserResponse(
            user_id=u.UserID,
            user_name=u.UserName or "",
            user_email=u.UserEmail,
            user_role=u.UserRole,
            job_title=u.job_title,
            created_at=u.CreatedAt,
            permission_role=(role_template.name if role_template else None),
            department_id=u.department_id,
            department_name=(u.department.name if (u.department and hasattr(u.department, 'name')) else None),
            business_unit_id=u.business_unit_id,
            business_unit_name=(u.business_unit.name if (u.business_unit and hasattr(u.business_unit, 'name')) else None),
        ))

    return AllUsersResponse(
        total_users=total,
        users=users_data,
    )

@router.get(
    "/users/details/{user_id}",
    dependencies=[Depends(get_current_internal_user), Depends(require_resource_permission("users-access-control", "view"))],
    response_model=UserResponse,
    summary="Get user details by user ID",
)
def get_user_details_by_id(
    user_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_internal_user),
):
    """
    Retrieve user details by their User ID, including department and business unit.
    """
    u = db.query(Users).filter(Users.UserID == user_id, Users.tenant_id == current_user.tenant_id).first()
    if not u:
        raise HTTPException(
            status_code=404,
            detail=f"User with ID '{user_id}' not found"
        )

    role_template = db.query(RoleTemplate).filter(RoleTemplate.id == u.role_template_id).first()

    return UserResponse(
        user_id=u.UserID,
        user_name=u.UserName or "",
        user_email=u.UserEmail,
        user_role=u.UserRole,
        job_title=u.job_title,
        created_at=u.CreatedAt,
        permission_role=(role_template.name if role_template else None),
        department_id=u.department_id,
        department_name=(u.department.name if (u.department and hasattr(u.department, 'name')) else None),
        business_unit_id=u.business_unit_id,
        business_unit_name=(u.business_unit.name if (u.business_unit and hasattr(u.business_unit, 'name')) else None),
    )

@router.post(
    "/assignments/create",
    response_model=CandidateAssignmentResponse,
    status_code=201,
    dependencies=[Depends(require_resource_permission("candidates", "edit"))],
)
def create_candidate_assignment(
    request: CandidateAssignmentCreate,
    db: Session = Depends(get_db),
    user = Depends(get_current_internal_user)
):
    """
    Create a candidate assignment with hiring and reporting managers.

    Args:
        request: CandidateAssignmentCreate containing candidate_id and manager IDs
        db: Database session
        user: Authenticated HR/Admin user

    Returns:
        CandidateAssignmentResponse with assignment details

    Raises:
        HTTPException: If candidate or managers not found
    """
    if not request.candidate_id:
        raise ValueError("candidate_id is required")

    try:
        candidate = db.query(Candidate).filter(Candidate.candidateID == request.candidate_id).first()
    except Exception as query_error:
        logger.error(f"Failed to query candidate {request.candidate_id}: {query_error}", exc_info=True)
        raise

    if not candidate:
        raise HTTPException(
            status_code=404,
            detail=f"Candidate with ID {request.candidate_id} not found"
        )

    if request.hiring_manager_id:
        try:
            hiring_manager = db.query(Users).filter(Users.UserID == request.hiring_manager_id, Users.tenant_id == user.tenant_id).first()
        except Exception as query_error:
            logger.error(f"Failed to query hiring manager {request.hiring_manager_id}: {query_error}", exc_info=True)
            raise

        if not hiring_manager:
            raise HTTPException(
                status_code=404,
                detail=f"Hiring manager with ID {request.hiring_manager_id} not found"
            )

    if request.reporting_manager_id:
        try:
            reporting_manager = db.query(Users).filter(Users.UserID == request.reporting_manager_id, Users.tenant_id == user.tenant_id).first()
        except Exception as query_error:
            logger.error(f"Failed to query reporting manager {request.reporting_manager_id}: {query_error}", exc_info=True)
            raise

        if not reporting_manager:
            raise HTTPException(
                status_code=404,
                detail=f"Reporting manager with ID {request.reporting_manager_id} not found"
            )

    try:
        assignment = CandidateAssignment(
            candidate_id=request.candidate_id,
            hiring_manager_id=request.hiring_manager_id,
            reporting_manager_id=request.reporting_manager_id
        )
    except Exception as creation_error:
        logger.error(f"Failed to create CandidateAssignment: {creation_error}", exc_info=True)
        raise

    try:
        db.add(assignment)
    except Exception as add_error:
        logger.error(f"Failed to add assignment to session: {add_error}", exc_info=True)
        raise

    try:
        db.commit()
    except Exception as commit_error:
        logger.error(f"Failed to commit assignment: {commit_error}", exc_info=True)
        db.rollback()
        raise

    try:
        db.refresh(assignment)
    except Exception as refresh_error:
        logger.error(f"Failed to refresh assignment: {refresh_error}", exc_info=True)
        raise

    return CandidateAssignmentResponse(
        id=assignment.id,
        candidate_id=assignment.candidate_id,
        hiring_manager_id=assignment.hiring_manager_id,
        reporting_manager_id=assignment.reporting_manager_id,
        created_at=assignment.created_at
    )

@router.get(
    "/assignments/candidates",
    response_model=list[AssignedCandidateResponse],
    dependencies=[Depends(require_resource_permission("candidates", "view"))],
)
def get_assigned_candidates(
    db: Session = Depends(get_db),
    user = Depends(get_current_internal_user)
):
    """
    Get all candidates assigned to the logged-in user (as hiring or reporting manager).
    
    Args:
        db: Database session
        user: Authenticated user
        
    Returns:
        List of AssignedCandidateResponse with candidate details
    """
    # Get user ID from Users object (user is a Users object, not a dict)
    user_id = user.UserID  # Using UserID to match foreign key in CandidateAssignment
    
    # Query assignments where user is hiring or reporting manager
    assignments = db.query(CandidateAssignment).filter(
        or_(
            CandidateAssignment.hiring_manager_id == user_id,
            CandidateAssignment.reporting_manager_id == user_id
        )
    ).all()
    
    results = []
    for assignment in assignments:
        # Get candidate details
        candidate = db.query(Candidate).filter(
            Candidate.candidateID == assignment.candidate_id
        ).first()
        
        if candidate:
            # Construct candidate name
            name_parts = [
                candidate.candidateFirstName or "",
                candidate.candidateMiddleName or "",
                candidate.candidateLastName or ""
            ]
            candidate_name = " ".join(filter(None, name_parts)).strip() or "N/A"
            
            # Determine assignment type
            assignment_type = "hiring_manager" if assignment.hiring_manager_id == user_id else "reporting_manager"
            
            results.append(AssignedCandidateResponse(
                candidate_id=candidate.candidateID,
                candidate_name=candidate_name,
                candidate_email=candidate.candidateEmail,
                candidate_mobile=candidate.candidateMobile,
                assignment_type=assignment_type,
                assigned_at=assignment.created_at
            ))
    
    return results

@router.get(
    "/interviews/assigned",
    response_model=list[AssignedInterviewResponse],
    dependencies=[Depends(require_resource_permission("interviews", "view"))],
)
def get_assigned_interviews(
    db: Session = Depends(get_db),
    user = Depends(get_current_internal_user)
):
    """
    Get all interviews where the logged-in user is a panel member.
    
    Args:
        db: Database session
        user: Authenticated user
        
    Returns:
        List of AssignedInterviewResponse with interview details
    """
    # Get user ID from Users object (user is a Users object, not a dict)
    user_id = user.UserID  # Using UserID to match foreign key in PanelMember
    
    # Query panel memberships for this user
    panel_memberships = db.query(PanelMember).filter(
        PanelMember.interviewer_id == user_id
    ).all()
    
    results = []
    for membership in panel_memberships:
        # Get interviews for this panel
        interviews = db.query(Interview).filter(
            Interview.panel_id == membership.panel_id
        ).all()
        
        for interview in interviews:
            # Get panel details
            panel = db.query(InterviewPanel).filter(
                InterviewPanel.id == interview.panel_id
            ).first()
            
            # Get candidate details
            candidate = db.query(Candidate).filter(
                Candidate.candidateID == interview.candidate_id
            ).first()
            
            if candidate and panel:
                # Construct candidate name
                name_parts = [
                    candidate.candidateFirstName or "",
                    candidate.candidateMiddleName or "",
                    candidate.candidateLastName or ""
                ]
                candidate_name = " ".join(filter(None, name_parts)).strip() or "N/A"
                
                results.append(AssignedInterviewResponse(
                    interview_id=interview.id,
                    candidate_id=candidate.candidateID,
                    candidate_name=candidate_name,
                    panel_id=panel.id,
                    round_name=panel.round_name,
                    start_time=interview.start_time,
                    end_time=interview.end_time,
                    meeting_link=interview.meeting_link,
                    status=interview.status
                ))
    
    return results

# ============================================
# HR User Management Endpoints
# ============================================

@router.post(
    "/users/{user_id}/resend-welcome",
    dependencies=[Depends(require_resource_permission("users-access-control", "edit"))],
    summary="Send the welcome email again with a fresh link",
)
def resend_welcome(user_id: str, db: Session = Depends(get_db), current_user=Depends(get_current_internal_user)):
    from app.services.account_activation_service import queue_account_email

    user = db.query(Users).filter(Users.UserID == user_id, Users.tenant_id == current_user.tenant_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    queue_account_email(user, "ACTIVATE" if user.password_reset_required else "RESET")
    return {"status": "queued", "email": user.UserEmail, "purpose": "welcome" if user.password_reset_required else "password reset"}


@router.post(
    "/users/create",
    response_model=dict,
    status_code=202,
    summary="Queue new HR/Admin user creation",
    dependencies=[Depends(require_resource_permission("users-access-control", "edit"))],
)
def create_user(
    request: SignupRequest,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_internal_user)
):
    """
    Queue user creation for async background processing.

    This endpoint:
    1. Validates request
    2. Queues 'create_user_with_roles' task
    3. Returns message_id for polling

    Background processing handles:
    1. User record creation
    2. Role template assignment
    3. Permission setup
    4. Welcome email notification
    5. Audit logging

    Args:
        request: SignupRequest with user_name, user_email, user_password, user_role, role_template_id

    Returns:
        dict with:
        - status: 'queued'
        - message_id: UUID for polling task status
        - polling_endpoint: URL to check status

    Raises:
        HTTPException 400: Validation error
        HTTPException 409: User email already exists
        HTTPException 500: Failed to queue
    """
    from app.services.message_queue_service import MessageQueueService

    # Validate inputs
    if not request.user_name or not request.user_name.strip():
        raise HTTPException(status_code=400, detail="User name is required")
    if not request.user_email or not request.user_email.strip():
        raise HTTPException(status_code=400, detail="User email is required")
    if not request.user_role or not request.user_role.strip():
        raise HTTPException(status_code=400, detail="User role is required")
    if not request.role_template_id:
        raise HTTPException(status_code=400, detail="Role template ID is required")
    from app.services.role_template_permission_service import validate_addon_template
    try:
        validate_addon_template(db, request.role_template_id, current_user.tenant_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    # Check if user already exists
    from app.core.database import check_user

    try:
        existing = check_user(db, request.user_email)
        if existing:
            raise HTTPException(
                status_code=409,
                detail=f"User with email {request.user_email} already exists"
            )
    except HTTPException:
        raise
    except Exception as check_error:
        logger.error(f"Failed to check existing user: {check_error}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to validate email")

    # tenant_id is MANDATORY
    if not current_user.tenant_id:
        raise ValueError("tenant_id is REQUIRED - cannot proceed without it")
    tenant_id = current_user.tenant_id

    try:
        # Queue user creation for background processing
        result = MessageQueueService.enqueue(
            task_name='create_user_with_roles',
            tenant_id=tenant_id,
            data={
                'user_email': request.user_email,
                'user_name': request.user_name,
                'business_unit_id': None,  # Not provided in basic create
                'role_ids': [request.role_template_id],
                'created_by_user_id': current_user.UserID,
                'tenant_id': tenant_id
            }
        )

        if not result or result.get('status') != 'queued':
            logger.error(f"Failed to queue user creation: {result}")
            raise HTTPException(status_code=500, detail="Failed to queue user creation")

        message_id = result.get('message_id')
        logger.info(f"User creation queued: {message_id} for {request.user_email}")

        return {
            "status": "queued",
            "message_id": message_id,
            "user_email": request.user_email,
            "polling_endpoint": f"/api/v1/message-queue/tasks/{message_id}/status",
            "polling_interval_seconds": 3
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to queue user creation: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to queue user creation")

@router.post(
    "/users/create-with-roles",
    response_model=dict,
    status_code=202,
    summary="Queue new user with roles and org hierarchy",
    dependencies=[Depends(require_resource_permission("users-access-control", "edit"))],
)
def create_user_with_roles(
    request: CreateUserWithRolesRequest,
    db: Session = Depends(get_db),
    current_user: Users = Depends(get_current_internal_user)
):
    """
    Queue user creation with roles and org hierarchy for async processing.

    This endpoint:
    1. Validates request and org hierarchy
    2. Queues 'create_user_with_roles' task
    3. Returns message_id for polling

    Background processing handles:
    1. User record creation
    2. OrgNode creation with hierarchy
    3. Role assignment
    4. Permission setup
    5. Welcome email and onboarding

    REQUIRED FIELDS (from request):
    - user_name, user_email, user_password, role_template_id
    - hierarchy_level (1-17): defines org position
    - specialization: Recruitment, Development, HR, Finance, etc.

    Args:
        request: CreateUserWithRolesRequest with all user details

    Returns:
        dict with:
        - status: 'queued'
        - message_id: UUID for polling task status
        - polling_endpoint: URL to check status

    Raises:
        HTTPException 400: Validation error
        HTTPException 409: User email already exists or invalid hierarchy
        HTTPException 500: Failed to queue
    """
    from app.services.message_queue_service import MessageQueueService

    # Validate all required fields
    if not request.user_name or not request.user_name.strip():
        raise HTTPException(status_code=400, detail="User name is required")
    if not request.user_email or not request.user_email.strip():
        raise HTTPException(status_code=400, detail="User email is required")
    if not request.role_template_id:
        raise HTTPException(status_code=400, detail="Role template is required")
    # The Job Title names a managed role, and the role sets the org level
    from app.services.org_roles_service import ensure_single_holder, require_role
    try:
        org_role = require_role(db, current_user.tenant_id, request.job_title)
        ensure_single_holder(db, org_role)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    seat_level = org_role.hierarchy_level

    # Check if user email already exists
    try:
        existing = check_user(db, request.user_email)
        if existing:
            raise HTTPException(
                status_code=409,
                detail=f"User with email {request.user_email} already exists"
            )
    except HTTPException:
        raise
    except Exception as check_error:
        logger.error(f"Failed to check existing user: {check_error}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to validate email")

    # A role that answers for all functions (CEO 2026-11-05: L15+) has no function: the no-function add-on,
    # whatever the form sent
    from app.services.org_roles_service import answers_for_all_functions, no_function_addon
    if answers_for_all_functions(org_role):
        addon = no_function_addon(db, current_user.tenant_id)
        if addon is None:
            raise HTTPException(status_code=422, detail="This tenant has no Employee role template for people "
                                                        "who answer for all functions")
        request.role_template_id = addon.id
        request.department_id = None

    # Validate the function add-on template
    from app.services.role_template_permission_service import validate_addon_template
    try:
        validate_addon_template(db, request.role_template_id, current_user.tenant_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    # The role template grants permissions; the org-chart seat (level,
    # specialization, reporting line) is chosen on the form and checked by
    # the reporting rules below. Level 17 is the CEO: one per organization,
    # reports to no one.
    if seat_level == 17:
        from app.models.org_structure import OrgNode
        existing_ceo = db.query(OrgNode).filter(
            OrgNode.tenant_id == current_user.tenant_id, OrgNode.hierarchy_level == 17, OrgNode.active.is_(True),
        ).first()
        if existing_ceo:
            raise HTTPException(
                status_code=409,
                detail=f"The organization already has a CEO seat ({existing_ceo.name}) in the org chart",
            )
        if request.parent_node_id:
            raise HTTPException(status_code=400, detail="The CEO reports to no one")
    if request.department_id:
        from app.services.function_service import active_function_or_error
        try:
            active_function_or_error(db, current_user.tenant_id, request.department_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    if request.location_id:
        location = db.query(Location).filter(
            Location.id == request.location_id,
            Location.tenant_id == current_user.tenant_id,
        ).first()
        if not location:
            raise HTTPException(status_code=400, detail="Delivery center not found")

    # Validate org hierarchy with 17-level system + specialization
    try:
        is_valid, error_msg = validate_before_employee_creation(
            db,
            hierarchy_level=seat_level,
            specialization=None,
            parent_node_id=request.parent_node_id,
            business_unit_id=request.business_unit_id,
            tenant_id=current_user.tenant_id,
        )

        if not is_valid:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid reporting structure: {error_msg}"
            )
    except HTTPException:
        raise
    except Exception as hierarchy_error:
        logger.error(f"Failed to validate org hierarchy: {hierarchy_error}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to validate hierarchy")

    # tenant_id is MANDATORY
    if not current_user.tenant_id:
        raise ValueError("tenant_id is REQUIRED - cannot proceed without it")
    tenant_id = current_user.tenant_id

    try:
        # Queue user creation for background processing
        result = MessageQueueService.enqueue(
            task_name='create_user_with_roles',
            tenant_id=tenant_id,
            data={
                'user_email': request.user_email,
                'user_name': request.user_name,
                'business_unit_id': request.business_unit_id,
                'department_id': request.department_id,
                'location_id': request.location_id,
                'role_ids': [request.role_template_id],
                'partner_id': request.partner_id,
                'job_title': org_role.name,
                'hierarchy_level': seat_level,
                'parent_node_id': request.parent_node_id,
                'created_by_user_id': current_user.UserID,
                'tenant_id': tenant_id
            }
        )

        if not result or result.get('status') != 'queued':
            logger.error(f"Failed to queue user creation: {result}")
            raise HTTPException(status_code=500, detail="Failed to queue user creation")

        message_id = result.get('message_id')
        logger.info(f"User with roles queued: {message_id} for {request.user_email}")

        return {
            "status": "queued",
            "message_id": message_id,
            "user_email": request.user_email,
            "user_name": request.user_name,
            "polling_endpoint": f"/api/v1/message-queue/tasks/{message_id}/status",
            "polling_interval_seconds": 3
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to queue user creation: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to queue user creation")


@router.put(
    "/users/{user_id}",
    response_model=UserResponse,
    summary="Update an HR/Admin user's profile, role, job title, and role template",
    dependencies=[Depends(require_resource_permission("users-access-control", "edit"))],
)
def update_user(
    user_id: str,
    request: UpdateUserWithRolesRequest,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_internal_user)
):
    """
    Update a user's name, role, job title, role template, and business unit.
    If user has NULL tenant_id, assigns current user's tenant_id.
    Requires permission: user.manage
    """
    if not user_id or not user_id.strip():
        raise ValueError("user_id is required")

    try:
        target = db.query(Users).filter(Users.UserID == user_id, Users.tenant_id == current_user.tenant_id).first()
    except Exception as query_error:
        logger.error(f"Failed to query user {user_id}: {query_error}", exc_info=True)
        raise

    if not target:
        raise HTTPException(status_code=404, detail=f"User {user_id} not found")

    # tenant_id is MANDATORY - validate existing value
    if not target.tenant_id:
        if not current_user.tenant_id:
            raise ValueError("tenant_id is REQUIRED - cannot proceed without it")
        target.tenant_id = current_user.tenant_id

    from app.core.data_scope import ensure_assignable
    from app.models.business_unit import BusinessUnit
    from app.models.org_structure import OrgNode
    from app.services.org_roles_service import ensure_single_holder, require_role, role_for_title
    from app.services.org_structure_service import place_user_in_org

    if request.user_name is not None:
        target.UserName = request.user_name
    title_changed = request.job_title is not None and \
        (request.job_title or "").strip().lower() != (target.job_title or "").strip().lower()
    addon_changed = request.role_template_id is not None and request.role_template_id != target.role_template_id
    if (title_changed or addon_changed) and target.UserID == current_user.UserID:
        # Job Title and add-on decide what a person may do: nobody grants themselves access
        raise HTTPException(status_code=403, detail="You can't change your own role or access; ask another administrator")
    if title_changed:
        # A new Job Title must be a managed role (it sets the person's org level)
        try:
            new_role = require_role(db, current_user.tenant_id, request.job_title)
            ensure_single_holder(db, new_role, target.UserID)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        target.job_title = new_role.name
        from app.services.org_roles_service import sync_employee_title

        sync_employee_title(db, target)  # their employee record shows the same title (2026-11-09)
    if addon_changed:
        from app.services.role_template_permission_service import validate_addon_template
        try:
            validate_addon_template(db, request.role_template_id, target.tenant_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        target.role_template_id = request.role_template_id
    if request.business_unit_id is not None:
        if not db.query(BusinessUnit).filter(BusinessUnit.id == request.business_unit_id,
                                             BusinessUnit.tenant_id == current_user.tenant_id).first():
            raise HTTPException(status_code=422, detail="Business unit not found")
        ensure_assignable(db, current_user, request.business_unit_id, "user")
        target.business_unit_id = request.business_unit_id
    if request.department_id is not None:
        from app.services.function_service import active_function_or_error
        try:
            active_function_or_error(db, target.tenant_id, request.department_id or None)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        target.department_id = request.department_id or None
    if title_changed or addon_changed:
        # a role that answers for all functions (L15+) has no function, whatever the form sent
        from app.services.org_roles_service import (
            align_all_functions_addon, answers_for_all_functions, no_function_addon,
        )

        if answers_for_all_functions(role_for_title(db, target.tenant_id, target.job_title)) \
                and no_function_addon(db, target.tenant_id) is None:
            raise HTTPException(status_code=422, detail="This tenant has no Employee role template for people "
                                                        "who answer for all functions")
        align_all_functions_addon(db, target)

    # Org-chart seat: created when the user has none, moved when they do. Only the seat
    # fields (level, boss, company) or a new Job Title place the seat; a department change
    # alone just follows onto an existing seat. An existing seat is re-leveled only by a new
    # Job Title. Fields not sent keep the seat's current value; an unchanged seat is not
    # re-validated, so editing a name never trips over legacy org data.
    seat = db.query(OrgNode).filter(OrgNode.id == target.org_node_id).first() if target.org_node_id else None
    sent = request.model_fields_set

    def pick(field, current):
        return getattr(request, field) if field in sent else current

    if {"hierarchy_level", "parent_node_id", "location_id"} & sent or (title_changed and seat is not None):
        title_role = role_for_title(db, current_user.tenant_id, target.job_title)
        if seat is not None and not title_changed:
            level = seat.hierarchy_level
        elif title_role:
            level = title_role.hierarchy_level
        else:
            level = pick("hierarchy_level", seat.hierarchy_level if seat else None)
        if not level:
            raise HTTPException(status_code=422, detail="Give the user a Job Title (role) to place them in the org chart")
        parent_id = pick("parent_node_id", seat.parent_id if seat else None) or None
        company_id = pick("location_id", seat.company_id if seat else None) or None
        unchanged = seat is not None and (seat.hierarchy_level, seat.parent_id, seat.company_id,
                                          seat.department_id) == (int(level), parent_id, company_id,
                                                                  target.department_id)
        if not unchanged:
            try:
                place_user_in_org(db, target, hierarchy_level=int(level), specialization=None,
                                  parent_id=parent_id, company_id=company_id,
                                  department_id=target.department_id)
            except ValueError as exc:
                db.rollback()
                raise HTTPException(status_code=422, detail=str(exc))
    elif seat is not None and "department_id" in sent and seat.department_id != target.department_id:
        from app.services.org_hierarchy_validator import specialization_for_department
        seat.department_id = target.department_id
        seat.specialization = specialization_for_department(db, target.department_id)

    try:
        db.commit()
    except Exception as commit_error:
        logger.error(f"Failed to commit user update for {user_id}: {commit_error}", exc_info=True)
        db.rollback()
        raise
    if title_changed or addon_changed:
        from app.services.role_template_permission_service import invalidate_permissions
        invalidate_permissions()

    try:
        db.refresh(target)
    except Exception as refresh_error:
        logger.error(f"Failed to refresh user {user_id}: {refresh_error}", exc_info=True)
        raise

    # role_template_id is MANDATORY - always query it
    role_template = None
    try:
        role_template = db.query(RoleTemplate).filter(RoleTemplate.id == target.role_template_id).first()
    except Exception as query_error:
        logger.error(f"Failed to query role template {target.role_template_id}: {query_error}", exc_info=True)
        raise

    return UserResponse(
        user_id=target.UserID,
        user_name=target.UserName or "",
        user_email=target.UserEmail,
        user_role=target.UserRole,
        job_title=target.job_title,
        role_template_id=target.role_template_id,
        permission_role=(role_template.name if role_template else None),
        department_id=target.department_id,
        department_name=(target.department.name if (target.department and hasattr(target.department, 'name')) else None),
        business_unit_id=target.business_unit_id,
        business_unit_name=(target.business_unit.name if (target.business_unit and hasattr(target.business_unit, 'name')) else None),
        org_node_id=target.org_node_id,
        created_at=target.CreatedAt
    )

@router.delete(
    "/users/{user_id}",
    response_model=DeleteResponse,
    summary="Delete (or, with history, deactivate) a user account",
    dependencies=[Depends(require_resource_permission("users-access-control", "delete"))],
)
def delete_user(
    user_id: str,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_internal_user)
):
    """Delete an internal user who has no history; deactivate one who does (see below)."""
    if not user_id or not user_id.strip():
        raise ValueError("user_id is required")
    if current_user.UserID == user_id:
        raise HTTPException(status_code=400, detail="Cannot delete your own account")

    try:
        target = db.query(Users).filter(Users.UserID == user_id, Users.tenant_id == current_user.tenant_id).first()
    except Exception as query_error:
        logger.error(f"Failed to query user {user_id}: {query_error}", exc_info=True)
        raise

    if not target:
        raise HTTPException(status_code=404, detail=f"User {user_id} not found")

    # A person with history (jobs, interviews, offers, audit rows, an employee record ...) is
    # deactivated, never erased: their records stay attributed to them and they can no longer
    # sign in. Someone with no history at all is removed.
    from datetime import datetime

    from app.core.references import blocking_references, describe
    from app.services.role_template_permission_service import invalidate_permissions

    references = blocking_references(db, target)
    name = target.UserName or target.UserEmail
    if references:
        if target.terminated_at is None:
            target.terminated_at = datetime.utcnow()
            target.terminated_by_user_id = current_user.UserID
        db.commit()
        invalidate_permissions()
        logger.info(f"[Users] {user_id} deactivated by {current_user.UserID} (history: {describe(references)})")
        return DeleteResponse(status="Deactivated",
                              message=f"{name} has history ({describe(references)}), so they were deactivated "
                                      "instead of deleted: they can no longer sign in and their records are kept.")
    db.delete(target)
    db.commit()
    invalidate_permissions()
    logger.info(f"[Users] {user_id} deleted by {current_user.UserID}")
    return DeleteResponse(status="Success", message=f"{name} deleted")


@router.post(
    "/users/{user_id}/reactivate",
    response_model=DeleteResponse,
    summary="Reactivate a deactivated user account",
    dependencies=[Depends(require_resource_permission("users-access-control", "edit"))],
)
def reactivate_user(
    user_id: str,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_internal_user),
):
    """Clear the deactivation of a user: they can sign in again with their existing password."""
    from app.services.role_template_permission_service import invalidate_permissions

    target = db.query(Users).filter(Users.UserID == user_id, Users.tenant_id == current_user.tenant_id).first()
    if not target:
        raise HTTPException(status_code=404, detail=f"User {user_id} not found")
    name = target.UserName or target.UserEmail
    if target.terminated_at is None:
        raise HTTPException(status_code=400, detail=f"{name} is already active")
    target.terminated_at = None
    target.terminated_by_user_id = None
    db.commit()
    invalidate_permissions()
    logger.info(f"[Users] {user_id} reactivated by {current_user.UserID}")
    return DeleteResponse(status="Success", message=f"{name} reactivated: they can sign in again.")

@router.put(
    "/users/me/change-password",
    response_model=DeleteResponse,
    summary="Change current user's password",
    dependencies=[Depends(require_resource_permission("users-access-control", "edit"))],
)
def change_password(
    request: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: Users = Depends(get_current_internal_user),
):
    """
    Change the password of the currently logged-in user.
    Requires the correct current password for verification.

    Raises:
        400 if current password is wrong
        400 if new password is same as current
    """
    from app.core.security import verify_password

    # Verify current password
    if not verify_password(request.current_password, current_user.UserPassword):
        raise HTTPException(
            status_code=400,
            detail="Current password is incorrect"
        )

    # Prevent setting the same password
    if verify_password(request.new_password, current_user.UserPassword):
        raise HTTPException(
            status_code=400,
            detail="New password must be different from the current password"
        )

    current_user.UserPassword = get_password_hash(request.new_password)
    db.commit()

    return DeleteResponse(
        status="Success",
        message="Password changed successfully"
    )

@router.put(
    "/users/me/whatsapp",
    response_model=DeleteResponse,
    summary="Update current user's WhatsApp number",
)
def update_whatsapp_number(
    request: dict,
    db: Session = Depends(get_db),
    current_user: Users = Depends(get_current_internal_user),
):
    """
    Update the WhatsApp number for the currently logged-in user.
    Used by Thunder for candidate outreach when no shared number is available.

    Request body:
        {
            "whatsapp_number": "+1 (555) 123-4567" or null
        }
    """
    whatsapp_number = request.get("whatsapp_number")

    # Validate format if provided
    if whatsapp_number:
        # Basic validation: only allow +, digits, spaces, hyphens, parentheses
        import re
        if not re.match(r'^\+?[0-9\s\-()]+$', str(whatsapp_number)):
            raise HTTPException(
                status_code=400,
                detail="Invalid WhatsApp number format. Use format like +1 (555) 123-4567"
            )

    current_user.whatsapp_number = whatsapp_number
    db.commit()

    return DeleteResponse(
        status="Success",
        message="WhatsApp number updated successfully"
    )

@router.put(
    "/admin/users/{user_id}/reset-password",
    response_model=DeleteResponse,
    summary="Admin force reset user password",
    dependencies=[Depends(require_resource_permission("users-access-control", "edit"))],
)
def admin_reset_password(
    user_id: str,
    request: AdminResetPasswordRequest,
    db: Session = Depends(get_db),
    current_user: Users = Depends(get_current_internal_user),
):
    """
    Admin-only password reset endpoint. No current password required.

    This endpoint allows admins to reset any user's password without
    knowing their current password - fixing the logical flaw that admins
    shouldn't need to know user passwords to reset them.

    Args:
        user_id: The user whose password to reset
        request: AdminResetPasswordRequest with new_password

    Raises:
        404 if user not found
        400 if new password is invalid
    """

    # Find target user
    target_user = db.query(Users).filter(Users.UserID == user_id, Users.tenant_id == current_user.tenant_id).first()
    if not target_user:
        raise HTTPException(
            status_code=404,
            detail=f"User with ID '{user_id}' not found"
        )

    # Prevent setting the same password
    if verify_password(request.new_password, target_user.UserPassword):
        raise HTTPException(
            status_code=400,
            detail="New password must be different from the current password"
        )

    # Force reset the password
    target_user.UserPassword = get_password_hash(request.new_password)
    db.commit()

    return DeleteResponse(
        status="Success",
        message=f"Password reset successfully for user {user_id}"
    )

# ============================================================
# User Section
# ============================================================

@router.get(
    "/users/{user_id}",
    response_model=SingleUserResponse,
    summary="Get a single user by ID",
    dependencies=[Depends(require_resource_permission("users-access-control", "edit"))],
)
def get_user_by_id(
    user_id: str,
    db: Session = Depends(get_db),
    current_user: Users = Depends(get_current_internal_user),
):
    """
    Retrieve the full profile of a single internal user (HR, Admin, etc.)
    by their User ID.

    Args:
        user_id: The unique ID of the user to retrieve.
        db: Database session.
        current_user: Authenticated HR/Admin user (requires user.manage permission).

    Returns:
        SingleUserResponse with all user details.

    Raises:
        HTTPException 404: If the user is not found.
    """

    target = db.query(Users).filter(Users.UserID == user_id, Users.tenant_id == current_user.tenant_id).first()
    if not target:
        raise HTTPException(
            status_code=404,
            detail=f"User with ID '{user_id}' not found",
        )

    from app.models.org_structure import OrgNode

    role = db.query(RoleTemplate).filter(RoleTemplate.id == target.role_template_id).first()
    seat = db.query(OrgNode).filter(OrgNode.id == target.org_node_id).first() if target.org_node_id else None
    boss = db.query(OrgNode).filter(OrgNode.id == seat.parent_id).first() if seat and seat.parent_id else None

    return SingleUserResponse(
        user_id=target.UserID,
        user_name=target.UserName,
        user_email=target.UserEmail,
        user_role=target.UserRole,
        job_title=target.job_title,
        permission_role=role.name if role else None,
        role_template_id=target.role_template_id,
        business_unit_id=target.business_unit_id,
        department_id=target.department_id,
        location_id=target.location_id,
        org_node_id=target.org_node_id,
        hierarchy_level=seat.hierarchy_level if seat else None,
        specialization=seat.specialization if seat else None,
        parent_node_id=seat.parent_id if seat else None,
        reports_to=boss.name if boss else None,
        created_at=target.CreatedAt,
    )

# ============================================================
# Hiring Manager Section
# ============================================================

