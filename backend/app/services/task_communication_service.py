"""The communication trail of a task: what was sent, what came back, and what people logged (calls, texts,
chats, meetings), merged with the task's own notes and the candidate's email thread."""
import logging
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.task import Task
from app.models.task_communication import CHANNELS, DIRECTIONS, STATUSES, TaskCommunication

logger = logging.getLogger(__name__)
PREVIEW_CHARS = 600


def record(db: Session, task: Task, *, direction: str, channel: str, counterpart: Optional[str] = None,
           subject: Optional[str] = None, summary: Optional[str] = None, status: str = "DONE",
           actor_user_id: Optional[str] = None, occurred_at: Optional[datetime] = None) -> TaskCommunication:
    if direction not in DIRECTIONS:
        raise ValueError(f"Direction must be one of {DIRECTIONS}")
    if channel not in CHANNELS:
        raise ValueError(f"Channel must be one of {CHANNELS}")
    if status not in STATUSES:
        raise ValueError(f"Status must be one of {STATUSES}")
    row = TaskCommunication(
        tenant_id=task.tenant_id, task_id=task.id, direction=direction, channel=channel,
        counterpart=(counterpart or None), subject=(subject or None)[:998] if subject else None,
        summary=(summary or "")[:PREVIEW_CHARS * 4] or None, status=status, actor_user_id=actor_user_id,
        occurred_at=occurred_at or datetime.utcnow())
    db.add(row)
    return row


def _entry(kind: str, when, **fields) -> Dict:
    return {"kind": kind, "at": when.isoformat() if when else None, **fields}


def timeline(db: Session, task: Task) -> List[Dict]:
    """Everything said or sent about the task, oldest first."""
    from app.models.mailbox_intake import MailboxIntakeMessage
    from app.models.task import TaskActivity
    from app.models.task_comment import TaskComment
    from app.models.thunder_email import ThunderEmailMessage

    items: List[Dict] = []
    for row in db.query(TaskCommunication).filter(TaskCommunication.task_id == task.id).all():
        items.append(_entry("communication", row.occurred_at, id=f"c{row.id}", direction=row.direction,
                            channel=row.channel, counterpart=row.counterpart, subject=row.subject,
                            summary=row.summary, status=row.status, actor_user_id=row.actor_user_id))
    for note in db.query(TaskComment).filter(TaskComment.task_id == task.id).all():
        items.append(_entry("note", note.created_at, id=f"n{note.id}", direction="NOTE", channel="NOTE",
                            summary=note.body, actor_user_id=note.author_user_id))
    for update in db.query(TaskActivity).filter(TaskActivity.task_id == task.id).all():
        items.append(_entry("update", getattr(update, "created_at", None), id=f"u{update.id}", direction="NOTE",
                            channel="NOTE", summary=getattr(update, "notes", None) or getattr(update, "activity_type", ""),
                            actor_user_id=getattr(update, "actor_user_id", None)))
    for mail in db.query(MailboxIntakeMessage).filter(MailboxIntakeMessage.task_id == task.id).all():
        items.append(_entry("email", mail.received_at or mail.created_at, id=f"m{mail.id}", direction="IN",
                            channel="EMAIL", counterpart=mail.from_address, subject=mail.subject,
                            summary=(mail.review_reason or "")[:PREVIEW_CHARS], status=mail.status))
    if task.candidate_id:
        for mail in db.query(ThunderEmailMessage).filter(ThunderEmailMessage.candidate_id == task.candidate_id).all():
            when = mail.sent_at if mail.direction == "OUT" else (mail.received_at or mail.sent_at)
            items.append(_entry("email", when, id=f"t{mail.id}", direction=mail.direction, channel="EMAIL",
                                counterpart=mail.from_address if mail.direction == "IN" else None,
                                subject=mail.subject, summary=(mail.body_text or "")[:PREVIEW_CHARS],
                                status=mail.status))
    from app.models.user import Users
    actors = {i.get("actor_user_id") for i in items if i.get("actor_user_id")}
    names = {u.UserID: (u.UserName or u.UserEmail) for u in db.query(Users).filter(
        Users.UserID.in_(actors or {"-"})).all()}
    for item in items:
        item["actor_name"] = names.get(item.get("actor_user_id")) or ("System" if not item.get("actor_user_id") else item["actor_user_id"])
    items.sort(key=lambda item: item["at"] or "")
    return items
