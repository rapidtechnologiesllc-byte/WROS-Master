"""One payment reminder per overdue invoice and step (15 / 30 / 45 days past due, settings.AR_REMINDER_DAYS).

The row is the idempotency record: the reminder is queued once per (invoice, step), drafted once (graph_message_id is
committed before sending) and sent once. A reminder to a client contact is financial, so it waits for the account
manager's approval every time (client contact confidentiality) before it goes.
"""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, func

from app.models.base import Base

REMINDER_STATUSES = ("QUEUED", "DRAFTED", "SENT", "SKIPPED")


class InvoiceReminder(Base):
    __tablename__ = "invoice_reminders"

    invoice_id = Column(String(512), ForeignKey("invoices.id"), primary_key=True)
    days_past_due = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    status = Column(String(16), nullable=False, default="QUEUED")
    to_address = Column(String(300), nullable=True)
    mailbox = Column(String(300), nullable=True)
    graph_message_id = Column(String(512), nullable=True)
    note = Column(String(500), nullable=True)
    queued_at = Column(DateTime, server_default=func.now())
    sent_at = Column(DateTime, nullable=True)
