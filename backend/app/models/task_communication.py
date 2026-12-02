"""Every communication about a task, in one place (CEO 2026-12-01: "track the sent, received and all
communication about this task -- email, chat, text").

Direction OUT = we sent it, IN = it came to us, NOTE = an internal note. Channel EMAIL / CHAT / TEAMS /
SMS / WHATSAPP / CALL / IN_PERSON. Automatic records are written when the system sends a task email
(status QUEUED, then SENT when the mail service confirms) and when a forwarded email is linked to the
task; people log calls, texts, chats and meetings by hand on the task.
"""
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, func

from app.models.base import Base

DIRECTIONS = ("OUT", "IN", "NOTE")
CHANNELS = ("EMAIL", "CHAT", "TEAMS", "SMS", "WHATSAPP", "CALL", "IN_PERSON")
STATUSES = ("QUEUED", "SENT", "RECEIVED", "DONE")


class TaskCommunication(Base):
    __tablename__ = "task_communications"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, nullable=True, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    direction = Column(String(8), nullable=False)
    channel = Column(String(16), nullable=False)
    counterpart = Column(String(512), nullable=True)  # who: name and address, or phone
    subject = Column(String(998), nullable=True)
    summary = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default="DONE")
    actor_user_id = Column(String(512), nullable=True)  # who recorded or sent it
    occurred_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
