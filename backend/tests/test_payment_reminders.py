"""AR follow-up (S-390): overdue invoices get a payment reminder at 15 / 30 / 45 days past due, once per step. Each is
a financial message to a client contact, so it waits for the account manager's approval before it goes."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.models.business_unit import BusinessUnit
from app.models.client import Client
from app.models.invoice import Invoice
from app.models.invoice_delivery import InvoiceDelivery
from app.models.invoice_reminder import InvoiceReminder
from app.models.tenant import Tenant
from app.services import ar_followup_service as ar
from app.services.message_handlers.send_payment_reminder_handler import SendPaymentReminderHandler


def _uid():
    return uuid4().hex[:8]


@pytest.fixture
def invoice(db):
    if db.query(Tenant).filter_by(id=1).first() is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    unit = BusinessUnit(tenant_id=1, name=f"bu-{_uid()}", display_name="BU")
    db.add(unit)
    db.flush()
    client = Client(tenant_id=1, company_name=f"Client {_uid()}", business_unit_id=unit.id, payment_terms_days=30)
    db.add(client)
    db.flush()
    row = Invoice(tenant_id=1, client_id=client.id, status="SENT", invoice_number=f"INV-{_uid()}",
                  billing_period_start=date(2026, 9, 1), billing_period_end=date(2026, 9, 30), total_usd_cents=500000,
                  sent_at=datetime(2026, 10, 1), due_date=date.today() - timedelta(days=20))
    db.add(row)
    db.flush()
    db.add(InvoiceDelivery(invoice_id=row.id, tenant_id=1, to_address="ap@client-ar.example", status="SENT"))
    db.commit()
    return row


@pytest.fixture
def queued(monkeypatch):
    calls = []
    monkeypatch.setattr("app.services.thunder_mail.cadence_service.enqueue_once",
                        lambda task, task_id, data, tenant_id, delay_seconds=0: calls.append((task, task_id, data)) or True)
    return calls


def test_the_step_reached(monkeypatch):
    assert ar.due_reminder_step(10) is None
    assert ar.due_reminder_step(15) == 15 and ar.due_reminder_step(44) == 30 and ar.due_reminder_step(90) == 45


def test_one_reminder_per_step(db, invoice, queued):
    assert ar.queue_payment_reminder(db, invoice) == 15
    assert ar.queue_payment_reminder(db, invoice) is None  # the same step again: nothing
    invoice.due_date = date.today() - timedelta(days=50)
    assert ar.queue_payment_reminder(db, invoice) == 45  # first seen late: only the latest step, not three
    db.commit()
    assert [c[2]["days_past_due"] for c in queued] == [15, 45]
    assert queued[0][0] == "send_payment_reminder"


class FakeMailbox:
    mailbox = "finance@blitzenx.com"

    def __init__(self):
        self.drafts, self.sent = [], []

    def create_draft(self, to, subject, html, ref, attachments=None):
        self.drafts.append((to, subject, html))
        return "draft-1", None, None

    def is_draft(self, message_id):
        return message_id not in self.sent

    def send(self, message_id):
        self.sent.append(message_id)


def _message(invoice, days=15):
    return SimpleNamespace(id=f"m-{_uid()}", payload={"invoice_id": invoice.id, "days_past_due": days}, tenant_id=1)


def test_the_reminder_is_sent_once_and_names_the_invoice(db, invoice, queued, monkeypatch):
    monkeypatch.setattr("app.services.message_handlers.send_invoice_email_handler._issuer", lambda db, inv: "BlitzenX")
    ar.queue_payment_reminder(db, invoice)
    db.commit()
    mailbox = FakeMailbox()
    result = SendPaymentReminderHandler.process(_message(invoice), db, mailbox=mailbox)
    assert result["status"] == "sent" and mailbox.sent == ["draft-1"]
    to, subject, _ = mailbox.drafts[0]
    assert to == "ap@client-ar.example" and invoice.invoice_number in subject and "past due" in subject
    again = SendPaymentReminderHandler.process(_message(invoice), db, mailbox=mailbox)
    assert again["status"] == "already_sent" and len(mailbox.sent) == 1


def test_a_paid_invoice_gets_no_reminder(db, invoice, queued):
    ar.queue_payment_reminder(db, invoice)
    invoice.status = "PAID"
    db.commit()
    mailbox = FakeMailbox()
    assert SendPaymentReminderHandler.process(_message(invoice), db, mailbox=mailbox)["status"] == "skipped"
    assert not mailbox.drafts
    assert db.get(InvoiceReminder, (invoice.id, 15)).status == "SKIPPED"


def test_a_payment_reminder_always_needs_approval():
    from app.services import client_contact_guard as guard
    from app.services.outbound_transport import TASK_PURPOSES

    assert TASK_PURPOSES["send_payment_reminder"] == "PAYMENT_REMINDER"
    assert guard.is_financial("PAYMENT_REMINDER") and not guard.standing_allowed("PAYMENT_REMINDER")


def test_the_invoice_pdf(db, invoice, monkeypatch):
    """S-226: the invoice as a PDF; an invoice without a number (not approved) has none."""
    from app.services.invoice_pdf_service import invoice_pdf

    monkeypatch.setattr("app.services.message_handlers.send_invoice_email_handler._issuer", lambda db, inv: "BlitzenX")
    content = invoice_pdf(db, invoice)
    assert content.startswith(b"%PDF") and len(content) > 1000
    invoice.invoice_number = None
    with pytest.raises(ValueError):
        invoice_pdf(db, invoice)
