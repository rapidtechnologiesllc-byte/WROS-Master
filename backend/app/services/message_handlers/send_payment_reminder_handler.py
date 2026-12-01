"""Message Handler: send_payment_reminder (AR follow-up, S-390: 15 / 30 / 45 days past due).

Queued once per (invoice, step) by ar_followup_service.queue_payment_reminders. Emails the address the invoice was
sent to, from whoever is responsible for the client (its account manager's own Outlook when connected, else the
Finance mailbox), with the helpdesk copied. The wording is rules-based (production has no AI provider), firmer at each
step. A payment reminder is a financial message to a client contact: it is held for the account manager's approval
every time before it goes (outbound_transport, purpose PAYMENT_REMINDER), which is the "queued for review" the story asks
for.

Validation before sending (and again when an approval releases it): the invoice still exists, is still SENT (not
PAID), still overdue, and has the address it was sent to. Draft-then-send: the draft id is committed before sending,
so a retry never sends twice. Timeout 45 s; ValueError = a data problem (not retried), RuntimeError / Graph errors =
retried by the queue.
"""
import html
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.client import Client
from app.models.invoice import Invoice
from app.models.invoice_delivery import InvoiceDelivery
from app.models.invoice_reminder import InvoiceReminder
from app.services.message_handlers.base_message_handler import time_bound

logger = logging.getLogger(__name__)

TASK_NAME = "send_payment_reminder"
TIMEOUT_SECONDS = 45


def render_reminder(db: Session, invoice: Invoice, days_past_due: int, step: int) -> Dict[str, str]:
    from app.services.message_handlers.send_invoice_email_handler import _issuer, _money
    from app.services.invoice_service import invoice_total_cents

    client = db.get(Client, invoice.client_id)
    if client is None:
        raise ValueError(f"Invoice {invoice.id} has no client")
    issuer = _issuer(db, invoice)
    number = invoice.invoice_number or invoice.id
    amount = _money(invoice_total_cents(invoice), invoice.currency or "USD")
    opening = [
        "This is a friendly reminder that the invoice below is now past due.",
        "We have not yet received payment for the invoice below, which is now 30 days past due.",
        "The invoice below remains unpaid 45 days after its due date. Please arrange payment or let us know of "
        "any issue holding it up.",
    ][min(step, 2)]
    body = (
        f"<p>Hello,</p><p>{opening}</p>"
        f"<p><b>Invoice</b>: {html.escape(number)}<br><b>Amount</b>: {amount}<br>"
        f"<b>Due date</b>: {invoice.due_date:%d %b %Y} ({days_past_due} days ago)</p>"
        "<p>If you have already paid, please reply with the payment reference so we can match it.</p>"
        f"<p>Regards,<br>Accounts, {html.escape(issuer)}</p>"
    )
    subject = f"Payment reminder: invoice {number} from {issuer} is {days_past_due} days past due"
    return {"subject": subject, "html": body}


class SendPaymentReminderHandler:
    TIMEOUT_SECONDS = TIMEOUT_SECONDS
    MAX_RETRIES = 6

    @staticmethod
    @time_bound(timeout_seconds=TIMEOUT_SECONDS)
    def process(message: Any, db: Session, mailbox=None) -> Dict[str, Any]:
        from app.services.mail_sender import mailbox_for_address, record_sent, sender_for

        payload = message.payload or {}
        invoice_id, days = payload.get("invoice_id"), payload.get("days_past_due")
        if not invoice_id or days is None:
            raise ValueError(f"Message {message.id} needs invoice_id and days_past_due")
        logger.info(f"[PaymentReminder] handler_start invoice={invoice_id} step={days} message={message.id}")

        # validation 1-2: the reminder and its invoice exist
        reminder = db.query(InvoiceReminder).filter(InvoiceReminder.invoice_id == invoice_id,
                                                    InvoiceReminder.days_past_due == int(days)).with_for_update().first()
        invoice = db.get(Invoice, invoice_id)
        if reminder is None or invoice is None:
            raise ValueError(f"No reminder or invoice for {invoice_id} at {days} days")
        if reminder.status == "SENT":
            return {"status": "already_sent", "invoice_id": invoice_id}
        # validation 3: still owed (paid, or no longer overdue, in the meantime: nothing to remind)
        if invoice.status != "SENT" or invoice.due_date is None or invoice.due_date >= datetime.utcnow().date():
            reminder.status, reminder.note = "SKIPPED", f"invoice is {invoice.status}"
            db.commit()
            logger.info(f"[PaymentReminder] invoice={invoice_id} is {invoice.status}; not sent")
            return {"status": "skipped", "invoice_id": invoice_id}
        # validation 4: the address the invoice went to
        delivery = db.get(InvoiceDelivery, invoice_id)
        to = (delivery.to_address if delivery is not None else None) or reminder.to_address
        if not to:
            raise ValueError(f"Invoice {invoice_id} has no address it was sent to")

        client = db.get(Client, invoice.client_id)
        key = f"payment-reminder:{invoice_id}:{days}"
        if mailbox is None:
            mailbox = mailbox_for_address(db, reminder.mailbox) if reminder.graph_message_id else sender_for(
                db, key, [client.account_manager_user_id if client is not None else None, invoice.approved_by],
                fallback=settings.FINANCE_MAILBOX, tenant_id=invoice.tenant_id)
        if reminder.graph_message_id is None:
            steps = [int(d) for d in settings.AR_REMINDER_DAYS.split(",") if d.strip()]
            content = render_reminder(db, invoice, (datetime.utcnow().date() - invoice.due_date).days,
                                      steps.index(int(days)) if int(days) in steps else len(steps) - 1)
            graph_id, _, internet_id = mailbox.create_draft(to, content["subject"], content["html"], key)
            reminder.graph_message_id, reminder.status, reminder.to_address = graph_id, "DRAFTED", to
            reminder.mailbox = getattr(mailbox, "mailbox", None)
            record_sent(db, key, internet_id)
            db.commit()
        if mailbox.is_draft(reminder.graph_message_id):
            mailbox.send(reminder.graph_message_id)
        reminder.status, reminder.sent_at = "SENT", datetime.utcnow()
        db.commit()
        logger.info(f"[PaymentReminder] handler_complete invoice={invoice_id} step={days}")
        return {"status": "sent", "invoice_id": invoice_id, "days_past_due": int(days), "message_sent": True}
