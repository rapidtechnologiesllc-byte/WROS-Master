"""
S-434 -- Org-wide Task Dashboard.
==================================================================
Prefix: /tasks
Tag:    tasks

Internal-employees-only surface (any authenticated Users row, not
candidate-restricted, not HR-restricted -- Task serves every
department/function, confirmed 2026-08-04).

GET  /tasks/my-day            -- today's must-do list (Layer 1+2 ranking)
GET  /tasks/my-day/upcoming    -- not-due-today Urgent tasks, heads-up only
POST /tasks                    -- create (Thunder challenges Urgent claims)
POST /tasks/{id}/confirm-urgent
POST /tasks/{id}/complete      -- a repeating task opens its next occurrence
POST /tasks/{id}/stop-repeating
GET  /tasks/options            -- priorities and repeat choices for the New task form
GET  /tasks/candidate/{id}     -- every task about a candidate (Tasks tab on the candidate)
GET  /tasks/my-day/scheduled  -- open follow-ups due in the next 30 days
GET  /tasks/update-options     -- choices for the Log update form
GET  /tasks/{id}/updates       -- updates on this task (and the tasks it follows up)
POST /tasks/{id}/updates       -- log what was done + next action (creates the follow-up task)
GET  /tasks/{id}/comments      -- the task's comment thread (approval notes land here too)
POST /tasks/{id}/comments      -- add a comment (assignee, creator, or anyone who may see the task)
GET  /tasks/{id}               -- one task (the link in a task email opens it)
POST /tasks/{id}/assign        -- hand the task or ticket to someone else
GET  /tasks/{id}/email         -- the forwarded email behind the task and the choices for it
GET  /tasks/{id}/email/targets -- candidates / jobs / employees to file it on
POST /tasks/{id}/email/resolve -- do the chosen action and close the task
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_internal_user, require_resource_permission
from app.core.visibility import is_org_level_user
from app.models.task import TASK_PRIORITIES, TASK_RECURRENCES, Task
from app.models.user import Users
from app.schemas.task import CandidateTaskResponse, TaskCreateRequest, TaskResponse, TaskUpdateRequest
from app.services.task_activity_service import activity_to_dict, list_task_updates, log_task_update, update_options
from app.services.task_service import (
    complete_task, confirm_urgent_task, create_task, get_daily_task_list, get_scheduled_tasks, get_upcoming_urgent_tasks,
    list_candidate_tasks, stop_repeating,
)

from app.schemas.task import TaskReplyApproveRequest  # noqa: E402
from app.services.task_related_service import annotate_related  # noqa: E402

router = APIRouter(prefix="/tasks", tags=["tasks"])

def _get_task_or_404(db: Session, task_id: int, user: Users) -> Task:
    """A task the caller may act on: one assigned to or created by them; an org-level role
    template (RoleTemplate.org_level_access) may act on any task of the tenant. Anyone else's
    task is 404, the same answer as a task that does not exist."""
    query = db.query(Task).filter(Task.id == task_id, or_(Task.tenant_id.is_(None), Task.tenant_id == user.tenant_id))
    if not is_org_level_user(user):
        query = query.filter(or_(Task.assigned_to_user_id == user.UserID, Task.created_by_user_id == user.UserID))
    task = query.first()
    if not task:
        raise HTTPException(status_code=404, detail=f"Task #{task_id} not found.")
    return task

@router.get(
    "/my-day",
    response_model=list[TaskResponse],
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def my_day(current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    return annotate_related(db, get_daily_task_list(db, assigned_to_user_id=current_user.UserID))

@router.get(
    "/my-day/upcoming",
    response_model=list[TaskResponse],
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def my_day_upcoming(current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    return annotate_related(db, get_upcoming_urgent_tasks(db, assigned_to_user_id=current_user.UserID))

@router.get(
    "/my-day/scheduled",
    response_model=list[TaskResponse],
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def my_day_scheduled(current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    return annotate_related(db, get_scheduled_tasks(db, assigned_to_user_id=current_user.UserID))

def _open_draft(db: Session, task):
    from app.models.reply_draft import ReplyDraft
    return (db.query(ReplyDraft).filter(ReplyDraft.task_id == task.id, ReplyDraft.status == "DRAFT")
            .order_by(ReplyDraft.id.desc()).first())


def _draft_response(db: Session, draft):
    from app.models.thunder_email import ThunderEmailMessage
    from app.schemas.task import TaskReplyDraftResponse
    from app.services.reply_draft_service import draft_text
    from app.services.thunder_mail.reply_classifier import candidate_words

    their = db.query(ThunderEmailMessage).filter(ThunderEmailMessage.id == draft.in_message_id).first()
    return TaskReplyDraftResponse(id=draft.id, status=draft.status, subject=draft.subject, text=draft_text(draft),
                                  composed_by=draft.composed_by, intent=draft.intent, candidate_id=draft.candidate_id,
                                  their_email=candidate_words(their.body_text or "") if their else None)


@router.get(
    "/{task_id}/reply-draft",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def get_task_reply_draft(task_id: int, current_user: Users = Depends(get_current_internal_user),
                         db: Session = Depends(get_db)):
    """The drafted answer waiting for approval on this task, or null."""
    task = _get_task_or_404(db, task_id, current_user)
    draft = _open_draft(db, task)
    return _draft_response(db, draft) if draft is not None else None


@router.post(
    "/{task_id}/reply-draft/approve",
    dependencies=[Depends(require_resource_permission("candidates", "edit"))]
)
def approve_task_reply_draft(task_id: int, body: TaskReplyApproveRequest,
                             current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    """Send the drafted (or edited) reply through Thunder; the task closes when it is sent."""
    from app.services.reply_draft_service import ReplyDraftError, approve_draft

    task = _get_task_or_404(db, task_id, current_user)
    draft = _open_draft(db, task)
    if draft is None:
        raise HTTPException(status_code=404, detail="There is no drafted reply waiting on this task.")
    try:
        approve_draft(db, draft, current_user, body.text)
    except ReplyDraftError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    return _draft_response(db, draft)


@router.post(
    "/{task_id}/reply-draft/discard",
    dependencies=[Depends(require_resource_permission("my-tasks", "edit"))]
)
def discard_task_reply_draft(task_id: int, current_user: Users = Depends(get_current_internal_user),
                             db: Session = Depends(get_db)):
    from app.services.reply_draft_service import ReplyDraftError, discard_draft

    task = _get_task_or_404(db, task_id, current_user)
    draft = _open_draft(db, task)
    if draft is None:
        raise HTTPException(status_code=404, detail="There is no drafted reply waiting on this task.")
    try:
        discard_draft(db, draft, current_user)
    except ReplyDraftError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _draft_response(db, draft)


@router.get(
    "/update-options",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def task_update_options():
    return update_options()

@router.get(
    "/{task_id}/updates",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def get_task_updates(task_id: int, current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    task = _get_task_or_404(db, task_id, current_user)
    return {"task_id": task.id, "updates": [activity_to_dict(a) for a in list_task_updates(db, task)]}

@router.post(
    "/{task_id}/updates",
    status_code=201,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def post_task_update(
    task_id: int, body: TaskUpdateRequest,
    current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db),
):
    task = _get_task_or_404(db, task_id, current_user)
    try:
        activity = log_task_update(
            db, task, current_user,
            activity_type=body.activity_type, notes=body.notes, outcome=body.outcome,
            next_action_type=body.next_action_type, next_action_due=body.next_action_due,
            next_action_note=body.next_action_note, complete_task=body.complete_task,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return activity_to_dict(activity)

def _visible_candidate_or_404(db: Session, user: Users, candidate_id: str) -> None:
    """A candidate's tasks are as visible as the candidate (business-unit scope)."""
    from app.core.bu_scope import get_candidate_by_id_with_bu_scope

    if get_candidate_by_id_with_bu_scope(db, candidate_id, user) is None:
        raise HTTPException(status_code=404, detail="Candidate not found")


def _assignee_or_422(db: Session, user: Users, assigned_to_user_id: str) -> str:
    assignee = db.query(Users.UserID).filter(Users.UserID == assigned_to_user_id, Users.tenant_id == user.tenant_id,
                                             Users.terminated_at.is_(None)).first()
    if assignee is None:
        raise HTTPException(status_code=422, detail="Assign the task to an active user of your organization")
    return assigned_to_user_id


@router.get(
    "/options",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def task_options(current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    """Choices for the New task / ticket forms (single source: the model, and the tenant's active
    functions, which round-robin the work to one of their people)."""
    from app.models.org_structure import Department

    label = lambda value: value.replace("_", " ").capitalize()  # noqa: E731
    functions = db.query(Department).filter(Department.tenant_id == current_user.tenant_id,
                                            Department.active.is_(True)).order_by(Department.name).all()
    return {"priorities": [{"value": v, "label": label(v)} for v in TASK_PRIORITIES],
            "recurrences": [{"value": v, "label": label(v)} for v in TASK_RECURRENCES],
            "functions": [{"value": d.id, "label": d.name} for d in functions]}


def function_or_422(db: Session, user: Users, department_id: str) -> str:
    """A function of the caller's own organisation that is still active."""
    from app.models.org_structure import Department

    if db.query(Department.id).filter(Department.id == department_id, Department.tenant_id == user.tenant_id,
                                      Department.active.is_(True)).first() is None:
        raise HTTPException(status_code=422, detail="Pick an active function of your organization")
    return department_id


@router.get(
    "/candidate/{candidate_id}",
    response_model=list[CandidateTaskResponse],
    dependencies=[Depends(require_resource_permission("candidates", "view"))]
)
def candidate_tasks(candidate_id: str, current_user: Users = Depends(get_current_internal_user),
                    db: Session = Depends(get_db)):
    _visible_candidate_or_404(db, current_user, candidate_id)
    tasks = list_candidate_tasks(db, candidate_id, current_user.tenant_id)
    people = {u.UserID: u.UserName or u.UserEmail for u in db.query(Users).filter(
        Users.UserID.in_({t.assigned_to_user_id for t in tasks if t.assigned_to_user_id})).all()}
    return [CandidateTaskResponse.model_validate(t).model_copy(
        update={"assigned_to_name": people.get(t.assigned_to_user_id)}) for t in tasks]


@router.post(
    "",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def create_task_endpoint(
    body: TaskCreateRequest, current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db),
):
    if body.candidate_id:
        _visible_candidate_or_404(db, current_user, body.candidate_id)
    if body.department_id:
        function_or_422(db, current_user, body.department_id)
    assignee = _assignee_or_422(db, current_user, body.assigned_to_user_id) if body.assigned_to_user_id else (
        None if body.department_id else current_user.UserID)  # a department routes it; otherwise the creator
    try:
        return create_task(
            db, title=body.title, description=body.description, priority=body.priority,
            created_by_user_id=current_user.UserID, department_id=body.department_id,
            due_date=body.due_date, is_external=body.is_external, visibility_scope=body.visibility_scope,
            task_type=body.task_type, category=body.category, subcategory=body.subcategory,
            parent_task_id=body.parent_task_id, tenant_id=current_user.tenant_id,
            assigned_to_user_id=assignee, candidate_id=body.candidate_id, recurrence=body.recurrence or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post(
    "/{task_id}/stop-repeating",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def stop_repeating_endpoint(task_id: int, current_user: Users = Depends(get_current_internal_user),
                            db: Session = Depends(get_db)):
    return stop_repeating(db, _get_task_or_404(db, task_id, current_user))

@router.post(
    "/{task_id}/confirm-urgent",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def confirm_urgent(task_id: int, current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    task = _get_task_or_404(db, task_id, current_user)
    return confirm_urgent_task(db, task)

@router.post(
    "/{task_id}/complete",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def complete(task_id: int, current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    task = _get_task_or_404(db, task_id, current_user)
    if task.system_action:
        raise HTTPException(status_code=409, detail="This task closes itself when the work it asks for is done.")
    if task.task_type == "TICKET" and db.query(Task.id).filter(
            Task.parent_task_id == task.id, Task.status.notin_(("COMPLETED", "CANCELLED"))).first():
        raise HTTPException(status_code=409, detail="This ticket closes itself when every task under it is done.")
    from app.services.task_service import add_lifecycle_note
    done = complete_task(db, task)
    add_lifecycle_note(db, done, current_user.UserID,
                       f"Completed by {current_user.UserName or current_user.UserEmail}")
    db.commit()
    return done



class TaskCommentRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=5000)


def _comment_dict(db: Session, comment) -> dict:
    author = db.query(Users).filter(Users.UserID == comment.author_user_id).first() if comment.author_user_id else None
    return {"id": comment.id, "task_id": comment.task_id, "body": comment.body,
            "author_user_id": comment.author_user_id,
            "author_name": (author.UserName or author.UserEmail) if author else "System",
            "created_at": comment.created_at.isoformat() if comment.created_at else None}


@router.get(
    "/{task_id}/comments",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def get_task_comments(task_id: int, current_user: Users = Depends(get_current_internal_user),
                      db: Session = Depends(get_db)):
    from app.models.task_comment import TaskComment

    task = _get_task_or_404(db, task_id, current_user)
    rows = db.query(TaskComment).filter(TaskComment.task_id == task.id).order_by(TaskComment.created_at, TaskComment.id).all()
    return {"task_id": task.id, "comments": [_comment_dict(db, c) for c in rows]}


@router.post(
    "/{task_id}/comments",
    status_code=201,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def add_task_comment(task_id: int, body: TaskCommentRequest, current_user: Users = Depends(get_current_internal_user),
                     db: Session = Depends(get_db)):
    from app.models.task_comment import TaskComment

    task = _get_task_or_404(db, task_id, current_user)
    text = body.body.strip()
    if not text:
        raise HTTPException(status_code=422, detail="A comment cannot be empty.")
    comment = TaskComment(tenant_id=current_user.tenant_id, task_id=task.id, author_user_id=current_user.UserID, body=text)
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return _comment_dict(db, comment)


@router.get(
    "/assignees",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def assignable_people(q: str = "", current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    """Who a task can be given to: active people of the organisation, by name and email only. Its own
    permission (My Tasks), so a role without user administration can still assign work."""
    from sqlalchemy import or_ as _or

    query = db.query(Users).filter(Users.tenant_id == current_user.tenant_id, Users.terminated_at.is_(None))
    text = (q or "").strip()
    if text:
        like = f"%{text}%"
        query = query.filter(_or(Users.UserName.ilike(like), Users.UserEmail.ilike(like)))
    rows = query.order_by(Users.UserName, Users.UserEmail).limit(300).all()
    return [{"user_id": u.UserID, "user_name": u.UserName, "user_email": u.UserEmail} for u in rows]


@router.get(
    "/{task_id:int}",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def get_task(task_id: int, current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    """One task, for the link in a task email: it opens even when the task is not on today's list
    (a ticket due later, a completed one)."""
    return annotate_related(db, [_get_task_or_404(db, task_id, current_user)])[0]


class CommunicationRequest(BaseModel):
    direction: str = Field(..., pattern="^(OUT|IN|NOTE)$")
    channel: str = Field(..., pattern="^(EMAIL|CHAT|TEAMS|SMS|WHATSAPP|CALL|IN_PERSON)$")
    counterpart: Optional[str] = Field(None, max_length=512)
    subject: Optional[str] = Field(None, max_length=998)
    summary: str = Field(..., min_length=1, max_length=4000)
    occurred_at: Optional[datetime] = None


@router.get(
    "/{task_id}/communications",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def task_communications(task_id: int, current_user: Users = Depends(get_current_internal_user),
                        db: Session = Depends(get_db)):
    """Every email, chat, text, call and note about this task, oldest first (who sent or logged each)."""
    from app.services.task_communication_service import timeline

    return {"task_id": task_id, "items": timeline(db, _get_task_or_404(db, task_id, current_user))}


@router.post(
    "/{task_id}/communications",
    status_code=201,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def log_communication(task_id: int, body: CommunicationRequest, current_user: Users = Depends(get_current_internal_user),
                      db: Session = Depends(get_db)):
    """Log a call, text, chat, Teams message or meeting that happened outside the system."""
    from app.services.task_communication_service import record

    task = _get_task_or_404(db, task_id, current_user)
    try:
        row = record(db, task, direction=body.direction, channel=body.channel, counterpart=body.counterpart,
                     subject=body.subject, summary=body.summary, status="DONE", actor_user_id=current_user.UserID,
                     occurred_at=body.occurred_at)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    db.commit()
    return {"id": row.id, "status": "logged"}


class TaskAssignRequest(BaseModel):
    # A person, or a function (department_id): the function's round-robin picks one of its people
    assigned_to_user_id: Optional[str] = Field(None, min_length=1)
    department_id: Optional[str] = Field(None, min_length=1)
    reason: Optional[str] = Field(None, max_length=2000)


class TaskReasonRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=2000)


@router.post(
    "/{task_id}/assign",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def assign_task(task_id: int, body: TaskAssignRequest, current_user: Users = Depends(get_current_internal_user),
                db: Session = Depends(get_db)):
    """Hand a task or ticket to someone else (its assignee, its creator or an org-level role may)."""
    from app.services.task_notification_service import notify_task_assigned

    from app.services.task_assignment_service import assign_task_round_robin
    from app.services.task_service import add_lifecycle_note

    task = _get_task_or_404(db, task_id, current_user)
    if task.status in ("COMPLETED", "CANCELLED"):
        raise HTTPException(status_code=409, detail="A finished or withdrawn task cannot be reassigned.")
    if bool(body.assigned_to_user_id) == bool(body.department_id):
        raise HTTPException(status_code=422, detail="Assign to one person or one function, not both or neither.")
    previous = task.assigned_to_user_id or (f"the {task.department_id} function" if task.department_id else "nobody")
    who = current_user.UserName or current_user.UserEmail
    reason = f": {body.reason.strip()}" if body.reason and body.reason.strip() else ""

    if body.department_id:
        function_or_422(db, current_user, body.department_id)
        task.department_id = body.department_id
        task.assigned_to_user_id = None
        db.add(task)
        db.flush()
        # Round-robin among the function's people, not back to the one who had it
        assign_task_round_robin(db, task, exclude_user_id=previous if previous in ids_of_function(db, body.department_id) else None)
        if task.assigned_to_user_id is None:
            db.rollback()
            raise HTTPException(status_code=422, detail="That function has no active people to take it.")
        target = task.assigned_to_user_id
        add_lifecycle_note(db, task, current_user.UserID,
                           f"Reassigned from {previous} to the function, round-robin gave it to {target} by {who}{reason}")
    else:
        assignee = _assignee_or_422(db, current_user, body.assigned_to_user_id)
        if assignee == task.assigned_to_user_id:
            return annotate_related(db, [task])[0]
        task.assigned_to_user_id = assignee
        target = assignee
        add_lifecycle_note(db, task, current_user.UserID, f"Reassigned from {previous} to {assignee} by {who}{reason}")
    db.commit()
    db.refresh(task)
    if target != current_user.UserID:
        notify_task_assigned(db, task, kind="reassigned")
    return annotate_related(db, [task])[0]


def ids_of_function(db: Session, department_id: str) -> set:
    return {u.UserID for u in db.query(Users.UserID).filter(Users.department_id == department_id,
                                                            Users.terminated_at.is_(None)).all()}


@router.post(
    "/{task_id}/withdraw",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def withdraw(task_id: int, body: TaskReasonRequest, current_user: Users = Depends(get_current_internal_user),
             db: Session = Depends(get_db)):
    """Take back a task or ticket raised in error or no longer needed; the reason is kept on it."""
    from app.services.task_service import withdraw_task

    task = _get_task_or_404(db, task_id, current_user)
    try:
        return annotate_related(db, [withdraw_task(db, task, actor_user_id=current_user.UserID,
                                                   reason=body.reason.strip())])[0]
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post(
    "/{task_id}/reopen",
    response_model=TaskResponse,
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def reopen(task_id: int, body: TaskReasonRequest, current_user: Users = Depends(get_current_internal_user),
           db: Session = Depends(get_db)):
    from app.services.task_service import reopen_task

    task = _get_task_or_404(db, task_id, current_user)
    try:
        return annotate_related(db, [reopen_task(db, task, actor_user_id=current_user.UserID,
                                                 reason=body.reason.strip())])[0]
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


class EmailResolveRequest(BaseModel):
    action: str
    target_id: Optional[str] = None
    candidate: Optional[dict] = None  # corrected first_name / last_name / email / phone
    ticket: Optional[dict] = None  # category, impact, urgency, title, description, assigned_to_user_id


@router.get(
    "/{task_id}/email",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def task_email(task_id: int, current_user: Users = Depends(get_current_internal_user), db: Session = Depends(get_db)):
    """The forwarded email behind a task and what can be done with it (null when there is none)."""
    from app.services.thunder_mail.forward_intake_actions import email_choices

    return email_choices(db, _get_task_or_404(db, task_id, current_user), current_user)


@router.get(
    "/{task_id}/email/targets",
    dependencies=[Depends(require_resource_permission("my-tasks", "view"))]
)
def task_email_targets(task_id: int, kind: str, q: str = "", current_user: Users = Depends(get_current_internal_user),
                       db: Session = Depends(get_db)):
    """Candidates, jobs or employees the caller can see, to file the email on."""
    from app.services.thunder_mail.forward_intake_actions import search_targets

    _get_task_or_404(db, task_id, current_user)
    try:
        return {"results": search_targets(db, current_user, kind, q)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post(
    "/{task_id}/email/resolve",
    dependencies=[Depends(require_resource_permission("my-tasks", "create"))]
)
def task_email_resolve(task_id: int, body: EmailResolveRequest, current_user: Users = Depends(get_current_internal_user),
                       db: Session = Depends(get_db)):
    """Do what the person chose for the email: create or file the record, open a ticket, or set it aside."""
    from app.services.thunder_mail.forward_intake_actions import resolve

    task = _get_task_or_404(db, task_id, current_user)
    try:
        return resolve(db, task, current_user, body.action, target_id=body.target_id, candidate=body.candidate,
                       ticket=body.ticket)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
