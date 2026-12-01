"""Invoice PDF (S-226): the same invoice the client is emailed, as a PDF to download or attach.

Built from the invoice's own stored figures (lines in the invoice currency when present, else USD), the issuing
company and the client's billing address. Pure rendering: reads, never writes. Raises ValueError for an invoice that
cannot be shown to a client yet (no number: still a draft without one).
"""
import io
from datetime import timedelta
from typing import Dict

from sqlalchemy.orm import Session

from app.models.client import Client
from app.models.employee import Employee
from app.models.invoice import Invoice, InvoiceLineItem


def _money(cents: int, currency: str) -> str:
    return f"{currency} {cents / 100:,.2f}"


def invoice_pdf(db: Session, invoice: Invoice) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    from app.services.invoice_service import invoice_total_cents
    from app.services.message_handlers.send_invoice_email_handler import _issuer

    if not invoice.invoice_number:
        raise ValueError("This invoice has no number yet (approve it first)")
    client = db.get(Client, invoice.client_id)
    if client is None:
        raise ValueError(f"Invoice {invoice.id} has no client")
    issuer = _issuer(db, invoice)
    currency = invoice.currency or "USD"
    items = db.query(InvoiceLineItem).filter(InvoiceLineItem.invoice_id == invoice.id).all()
    names: Dict[str, str] = {e.id: f"{e.first_name} {e.last_name or ''}".strip()
                             for e in db.query(Employee).filter(Employee.id.in_({i.employee_id for i in items})).all()}
    with_po = any(i.po_number for i in items)

    styles = getSampleStyleSheet()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm, title=f"Invoice {invoice.invoice_number}")
    story = [Paragraph(f"<b>{escape(issuer)}</b>", styles["Title"]),
             Paragraph(f"Invoice <b>{escape(invoice.invoice_number)}</b>", styles["Heading2"])]
    due = invoice.due_date or (invoice.sent_at.date() + timedelta(days=client.payment_terms_days or 0)
                               if invoice.sent_at else None)
    facts = [f"Period: {invoice.billing_period_start:%d %b %Y} – {invoice.billing_period_end:%d %b %Y}"]
    if invoice.sent_at:
        facts.append(f"Issued: {invoice.sent_at:%d %b %Y}")
    if due:
        facts.append(f"Due: {due:%d %b %Y} ({client.payment_terms_days or 0}-day terms)")
    if invoice.po_numbers:
        facts.append(f"PO: {escape(invoice.po_numbers)}")
    story.append(Paragraph("<br/>".join(facts), styles["Normal"]))
    story.append(Spacer(1, 6 * mm))
    bill_to = escape(client.company_name) + ("<br/>" + escape(client.billing_address).replace("\n", "<br/>")
                                             if client.billing_address else "")
    story.append(Paragraph(f"<b>Bill to</b><br/>{bill_to}", styles["Normal"]))
    story.append(Spacer(1, 6 * mm))

    header = ["Consultant"] + (["PO"] if with_po else []) + ["Hours", "Rate", "Amount"]
    rows = [header]
    for i in items:
        rate = i.rate_cents if i.rate_cents is not None else i.rate_usd_cents
        amount = i.amount_cents if i.amount_cents is not None else i.amount_usd_cents
        rows.append([names.get(i.employee_id, i.employee_id)] + ([i.po_number or ""] if with_po else [])
                    + [f"{float(i.hours):,.2f}", _money(rate, currency), _money(amount, currency)])
    rows.append([""] * (len(header) - 2) + ["Total", _money(invoice_total_cents(invoice), currency)])
    table = Table(rows, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")),
        ("GRID", (0, 0), (-1, -2), 0.25, colors.HexColor("#d1d5db")),
        ("ALIGN", (-3, 1), (-1, -1), "RIGHT"),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (-2, -1), (-1, -1), "Helvetica-Bold"),
    ]))
    story.append(table)
    story.append(Spacer(1, 8 * mm))
    story.append(Paragraph("Please quote the invoice number with your payment.", styles["Normal"]))
    doc.build(story)
    return buffer.getvalue()
