"""One email HRMS drafted and sent through Microsoft Graph, and what became of it (#684 step 1).

Recorded by GraphMailbox (create_draft / create_reply_draft -> DRAFTED, send -> SENT) for every sender; a bounce
(non-delivery report) read from the mailbox marks it BOUNCED. The draft id is Graph's immutable id, so it is the
same once the message is sent."""
from sqlalchemy import Column, DateTime, Integer, String, Text, func

from app.models.base import Base


class EmailDelivery(Base):
    __tablename__ = "email_deliveries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    graph_message_id = Column(String(512), nullable=False, unique=True)
    mailbox = Column(String(320), nullable=False)
    recipient = Column(String(512), nullable=True)
    subject = Column(String(998), nullable=True)
    internet_message_id = Column(String(998), nullable=True, index=True)
    conversation_id = Column(String(512), nullable=True, index=True)
    queue_message_id = Column(String(512), nullable=True, index=True)  # ChannelQueueItem.id that sent it
    candidate_id = Column(String(512), nullable=True, index=True)
    tenant_id = Column(Integer, nullable=True)
    status = Column(String(16), nullable=False, default="DRAFTED")  # DRAFTED, SENT, BOUNCED
    sent_at = Column(DateTime, nullable=True)
    bounced_at = Column(DateTime, nullable=True)
    bounce_reason = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
