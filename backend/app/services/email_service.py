import base64
import requests
import os
from typing import List, Optional, Dict, Any
from urllib.parse import quote
from fastapi import HTTPException
from app.core.config import settings
from app.core.graph_auth import get_graph_token
import logging

logger = logging.getLogger(__name__)

class EmailService:
    """
    Production email service for HRMS.
    Sends all system emails from the helpdesk_hrms@blitzenx.com service mailbox
    using Microsoft Graph API (Application permissions — no user sign-in required).
    """

    SERVICE_EMAIL = settings.THUNDER_MAILBOX
    SERVICE_NAME = "BlitzenX HRMS"

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _get_token() -> str:
        return get_graph_token()

    @staticmethod
    def _graph_post(endpoint: str, payload: Dict, access_token: str) -> requests.Response:
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        try:
            from app.services import outbound_transport  # the one way out (client contact confidentiality)
            response = outbound_transport.graph("POST", endpoint, token=access_token, json=payload, timeout=15)
            response.raise_for_status()
        except requests.exceptions.HTTPError as e:
            detail = "Unknown error"
            status_code = 502
            try:
                error_response = e.response.json()
                detail = error_response.get("error", {}).get("message", str(e))
                status_code = e.response.status_code
                logger.error(
                    f"[EmailService] Graph API error (HTTP {status_code}): {detail}. "
                    f"Full response: {error_response}"
                )
            except Exception:
                detail = f"{str(e)} (response: {e.response.text if hasattr(e, 'response') else 'unknown'})"
                logger.error(f"[EmailService] Graph API error (HTTP {status_code}): {detail}")
            raise HTTPException(status_code=status_code, detail=f"Microsoft Graph error: {detail}")
        except Exception as e:
            logger.error(f"[EmailService] Unexpected error calling Graph API: {str(e)}", exc_info=True)
            raise
        return response

    # ------------------------------------------------------------------
    # HTML templates
    # ------------------------------------------------------------------

    @staticmethod
    def _base_html(title: str, body_inner: str) -> str:
        return f"""
        <html><body style="margin:0;padding:0;background:#f4f6f9;font-family:Arial,sans-serif;">
        <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f6f9;padding:30px 0;">
          <tr><td align="center">
            <table width="600" cellpadding="0" cellspacing="0"
                   style="background:#ffffff;border-radius:8px;overflow:hidden;
                          box-shadow:0 2px 8px rgba(0,0,0,0.08);">
              <!-- Header -->
              <tr><td style="background:#1a56db;padding:28px 32px;">
                <p style="margin:0;color:#ffffff;font-size:22px;font-weight:700;">
                  {EmailService.SERVICE_NAME}
                </p>
                <p style="margin:6px 0 0;color:#bfdbfe;font-size:13px;">{title}</p>
              </td></tr>
              <!-- Body -->
              <tr><td style="padding:32px;">
                {body_inner}
              </td></tr>
              <!-- Footer -->
              <tr><td style="background:#f9fafb;padding:16px 32px;border-top:1px solid #e5e7eb;">
                <p style="margin:0;color:#9ca3af;font-size:12px;">
                  This is an automated message from BlitzenX HRMS.
                  Please do not reply to this email.
                </p>
              </td></tr>
            </table>
          </td></tr>
        </table>
        </body></html>
        """

    @staticmethod
    def _interview_invite_html(
        candidate_name: str,
        round_name: str,
        start_time: str,
        end_time: str,
        join_url: Optional[str],
        extra_notes: str = "",
    ) -> str:
        # ── Format ISO times into human-readable strings ─────────────────────
        from datetime import datetime as _dt
        try:
            _start_dt = _dt.fromisoformat(start_time)
            _end_dt   = _dt.fromisoformat(end_time)
            _date_label   = _start_dt.strftime("%d/%m/%Y")
            _start_label  = _start_dt.strftime("%I:%M %p").lstrip("0")
            _end_label    = _end_dt.strftime("%I:%M %p").lstrip("0")
            _timing_label = f"{_start_label} to {_end_label}"
        except Exception:
            _date_label   = start_time
            _timing_label = end_time

        join_section = ""
        if join_url:
            join_section = f"""
            <tr><td style="padding:8px 0;">
              <p style="margin:0;font-size:14px;color:#374151;"><strong>Teams Link:</strong>
                <a href="{join_url}" style="color:#1a56db;">Join Interview</a>
              </p>
            </td></tr>"""

        notes_section = ""
        if extra_notes:
            notes_section = f"""
            <tr><td style="padding:16px 0 0;">
              <p style="margin:0;font-size:14px;color:#374151;"><strong>Notes:</strong></p>
              <p style="margin:6px 0 0;font-size:14px;color:#6b7280;">{extra_notes}</p>
            </td></tr>"""

        body = f"""
        <p style="font-size:16px;color:#111827;margin:0 0 16px;">
          Dear <strong>{candidate_name}</strong>,
        </p>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          You have been scheduled for an interview. Please find the details below:
        </p>
        <table width="100%" cellpadding="0" cellspacing="0"
               style="background:#f0f4ff;border-radius:6px;padding:16px;margin:16px 0;">
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Round:</strong> {round_name}
            </p>
          </td></tr>
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Date:</strong> {_date_label}
            </p>
          </td></tr>
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Timing:</strong> {_timing_label}
            </p>
          </td></tr>
          {join_section}
          {notes_section}
        </table>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          Please ensure you are available at the scheduled time. If you have any
          questions, contact our HR team.
        </p>
        <p style="font-size:14px;color:#374151;margin-top:24px;">
          Best regards,<br/><strong>BlitzenX HR Team</strong>
        </p>
        """
        return EmailService._base_html("Interview Invitation", body)

    @staticmethod
    def _generic_notification_html(heading: str, message: str) -> str:
        body = f"""
        <p style="font-size:16px;color:#111827;margin:0 0 12px;">
          <strong>{heading}</strong>
        </p>
        <p style="font-size:14px;color:#374151;line-height:1.8;">{message}</p>
        <p style="font-size:14px;color:#374151;margin-top:24px;">
          Best regards,<br/><strong>BlitzenX HR Team</strong>
        </p>
        """
        return EmailService._base_html(heading, body)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @classmethod
    def send_email(
        cls,
        to_email: str,
        subject: str,
        body_content: str,
        is_html: bool = True,
        sender_email: str = None,
        cc_emails: Optional[List[str]] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Send a plain or HTML email from the HRMS service mailbox.

        attachments: optional list of dicts with keys —
            name         (str)   filename shown to recipient
            content      (bytes) raw file bytes
            content_type (str)   MIME type, e.g. "application/pdf"
        """
        sender = sender_email or cls.SERVICE_EMAIL
        # Never to a distribution list (app.core.email_policy): it would reach the whole company
        from app.core.email_policy import is_non_person_email, person_recipients
        if is_non_person_email(to_email):
            logger.warning(f"[EmailService] Not sent: {to_email} is a distribution list | Subject: {subject}")
            return {"status": "skipped", "reason": f"{to_email} is a distribution list, not a person"}
        cc_emails = person_recipients(cc_emails or [])
        try:
            try:
                token = cls._get_token()
            except Exception:
                # Azure credentials not configured - gracefully skip email
                logger.warning(
                    f"[EmailService] Skipping email to {to_email}: Azure credentials not configured. "
                    f"Set AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET to enable emails."
                )
                return {"status": "skipped", "reason": "Azure credentials not configured"}

            to_recipients = [{"emailAddress": {"address": to_email}}]
            cc_recipients = [{"emailAddress": {"address": e}} for e in (cc_emails or [])]

            # Build message object first so attachments can be injected into it
            message: Dict[str, Any] = {
                "subject": subject,
                "body": {
                    "contentType": "HTML" if is_html else "Text",
                    "content": body_content,
                },
                "toRecipients": to_recipients,
            }

            if cc_recipients:
                message["ccRecipients"] = cc_recipients

            # ── Attachments ─────────────────────────────────────────────────
            # Files are base64-encoded and embedded inline in the message payload.
            # Microsoft Graph limit for inline attachments is ~3 MB total.
            if attachments:
                message["attachments"] = [
                    {
                        "@odata.type": "#microsoft.graph.fileAttachment",
                        "name": att["name"],
                        "contentType": att.get("content_type", "application/octet-stream"),
                        "contentBytes": base64.b64encode(att["content"]).decode("utf-8"),
                    }
                    for att in attachments
                ]
                logger.info(
                    f"[EmailService] Attaching {len(attachments)} file(s): "
                    f"{[a['name'] for a in attachments]}"
                )

            payload: Dict[str, Any] = {
                "message": message,       # message now contains attachments if any
                "saveToSentItems": "true",
            }

            cls._graph_post(
                f"https://graph.microsoft.com/v1.0/users/{sender}/sendMail",
                payload,
                token,
            )

            att_count = len(attachments) if attachments else 0
            logger.info(
                f"[EmailService] Sent -> {to_email} | Subject: {subject} | Attachments: {att_count}"
            )
            return {
                "status": "success",
                "message": f"Email sent to {to_email}",
                "attachments_sent": att_count,
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error: {str(e)}", exc_info=True)
            logger.error(f"[EmailService] Unexpected error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @classmethod
    def send_notification(
        cls,
        to_email: str,
        heading: str,
        message: str,
        cc_emails: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Send a styled HTML notification email (general purpose).
        """
        html = cls._generic_notification_html(heading, message)
        return cls.send_email(
            to_email=to_email,
            subject=heading,
            body_content=html,
            is_html=True,
            cc_emails=cc_emails,
        )

    @staticmethod
    def _invite_request_html(
        candidate_name: str,
        round_name: str,
        start_time: str,
        end_time: str,
        accept_url: str,
        decline_url: str,
        extra_notes: str = "",
    ) -> str:
        """
        Branded invitation email with Accept / Decline action buttons.
        No calendar event is created — the candidate decides first.
        """
        try:
            from datetime import datetime as _dt
            _start_dt = _dt.fromisoformat(start_time)
            _end_dt   = _dt.fromisoformat(end_time)
            _date_label   = _start_dt.strftime("%d/%m/%Y")
            _start_label  = _start_dt.strftime("%I:%M %p").lstrip("0")
            _end_label    = _end_dt.strftime("%I:%M %p").lstrip("0")
            _timing_label = f"{_start_label} to {_end_label}"
        except Exception:
            _date_label   = start_time
            _timing_label = end_time

        notes_section = ""
        if extra_notes:
            notes_section = f"""
            <tr><td style="padding:12px 0 0;">
              <p style="margin:0;font-size:14px;color:#374151;"><strong>Additional Notes:</strong></p>
              <p style="margin:6px 0 0;font-size:14px;color:#6b7280;">{extra_notes}</p>
            </td></tr>"""

        body = f"""
        <p style="font-size:16px;color:#111827;margin:0 0 16px;">
          Dear <strong>{candidate_name}</strong>,
        </p>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          We would like to invite you for an interview at <strong>BlitzenX</strong>.
          Please review the details below and confirm your availability.
        </p>
        <table width="100%" cellpadding="0" cellspacing="0"
               style="background:#f0f4ff;border-radius:6px;padding:16px;margin:16px 0;">
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Round:</strong> {round_name}
            </p>
          </td></tr>
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Date:</strong> {_date_label}
            </p>
          </td></tr>
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Timing:</strong> {_timing_label}
            </p>
          </td></tr>
          {notes_section}
        </table>

        <!-- Action buttons -->
        <table cellpadding="0" cellspacing="0" style="margin:24px 0;">
          <tr>
            <td style="padding-right:12px;">
              <a href="{accept_url}"
                 style="display:inline-block;padding:12px 28px;background:#16a34a;
                        color:#ffffff;text-decoration:none;border-radius:6px;
                        font-size:15px;font-weight:600;">
                &#10003; Accept Invitation
              </a>
            </td>
            <td>
              <a href="{decline_url}"
                 style="display:inline-block;padding:12px 28px;background:#dc2626;
                        color:#ffffff;text-decoration:none;border-radius:6px;
                        font-size:15px;font-weight:600;">
                &#10007; Decline Invitation
              </a>
            </td>
          </tr>
        </table>

        <p style="font-size:13px;color:#6b7280;line-height:1.6;margin-top:8px;">
          These links are unique to you. No login is required — simply click a button above.
          If you have any questions, please contact our HR team.
        </p>
        <p style="font-size:14px;color:#374151;margin-top:24px;">
          Best regards,<br/><strong>BlitzenX HR Team</strong>
        </p>
        """
        return EmailService._base_html("Interview Invitation", body)

    @classmethod
    def send_interview_invite_request(
        cls,
        candidate_email: str,
        candidate_name: str,
        round_name: str,
        start_time_iso: str,
        end_time_iso: str,
        interviewer_emails: List[str],
        accept_url: str,
        decline_url: str,
        extra_notes: str = "",
    ) -> Dict[str, Any]:
        """
        Send an interview *invitation request* to the candidate.

        Does NOT create a Teams calendar event — that happens only after
        the candidate clicks Accept.
        """
        try:
            html = cls._invite_request_html(
                candidate_name=candidate_name,
                round_name=round_name,
                start_time=start_time_iso,
                end_time=end_time_iso,
                accept_url=accept_url,
                decline_url=decline_url,
                extra_notes=extra_notes,
            )
            cls.send_email(
                to_email=candidate_email,
                subject=f"Interview Invitation — {round_name} | {candidate_name}",
                body_content=html,
                is_html=True,
                cc_emails=interviewer_emails,
            )
            logger.info(
                f"[EmailService] Invite request sent to {candidate_email} | Round: {round_name}"
            )
            return {
                "status": "success",
                "message": "Interview invitation sent. Awaiting candidate response.",
                "emailSentTo": candidate_email,
                "ccRecipients": interviewer_emails,
            }
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error: {str(e)}", exc_info=True)
            logger.error(f"[EmailService] send_interview_invite_request error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @classmethod
    def send_invite_response_notification(
        cls,
        hr_emails: List[str],
        candidate_name: str,
        candidate_email: str,
        round_name: str,
        action: str,          # "accepted" | "declined"
        start_time_iso: str,
    ) -> None:
        """Notify HR when a candidate accepts or declines an interview invitation."""
        try:
            from datetime import datetime as _dt
            _start_dt = _dt.fromisoformat(start_time_iso)
            _date_label   = _start_dt.strftime("%d/%m/%Y")
            _time_label   = _start_dt.strftime("%I:%M %p").lstrip("0")
            _when = f"{_date_label} at {_time_label}"
        except Exception:
            _when = start_time_iso

        colour = "#16a34a" if action == "accepted" else "#dc2626"
        label  = "Accepted &#10003;" if action == "accepted" else "Declined &#10007;"
        verb   = "accepted" if action == "accepted" else "declined"
        body = f"""
        <p style="font-size:16px;color:#111827;margin:0 0 16px;">
          Interview Invitation Response
        </p>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          <strong>{candidate_name}</strong> ({candidate_email}) has
          <span style="color:{colour};font-weight:700;">{verb}</span>
          the interview invitation for <strong>{round_name}</strong>.
        </p>
        <table width="100%" cellpadding="0" cellspacing="0"
               style="background:#f0f4ff;border-radius:6px;padding:16px;margin:16px 0;">
          <tr><td style="padding:6px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Round:</strong> {round_name}
            </p>
          </td></tr>
          <tr><td style="padding:6px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Scheduled:</strong> {_when}
            </p>
          </td></tr>
          <tr><td style="padding:6px 0;">
            <p style="margin:0;font-size:14px;">
              <strong>Response:</strong>
              <span style="color:{colour};font-weight:700;"> {label}</span>
            </p>
          </td></tr>
        </table>
        <p style="font-size:14px;color:#374151;margin-top:24px;">
          Best regards,<br/><strong>BlitzenX HR Team</strong>
        </p>
        """
        html = cls._base_html("Interview Response Notification", body)
        for hr_email in hr_emails:
            try:
                cls.send_email(
                    to_email=hr_email,
                    subject=f"[Interview Response] {candidate_name} — {label} — {round_name}",
                    body_content=html,
                    is_html=True,
                )
            except Exception as exc:
                logger.error(f"[EmailService] HR notification to {hr_email} failed: {exc}", exc_info=True)

    @classmethod
    def send_interview_invite(
        cls,
        candidate_email: str,
        candidate_name: str,
        round_name: str,
        start_time_iso: str,
        end_time_iso: str,
        interviewer_emails: List[str],
        extra_notes: str = "",
        timezone: str = "Asia/Kolkata",
        create_teams_event: bool = True,
        existing_join_url: Optional[str] = None,
        existing_event_id: Optional[str] = None,
        subject: Optional[str] = None,
        html_body: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        subject / html_body: the candidate's own wording (interview_wording: a screening call is a conversation),
        used for the event and the email instead of the generic interview invitation.
        existing_join_url: the interview already has its recorded Teams meeting (interview_meeting_service), so no
        second event is created; the email carries that link.

        Full interview invitation flow:
        1. Create a Teams calendar event via Graph (organiser = service mailbox).
        2. Send a styled HTML email invitation to the candidate (+ interviewers as CC).

        Returns event details including the Teams join URL.
        """
        try:
            token = cls._get_token()

            # Step 1: Create calendar event
            all_attendees = [candidate_email] + interviewer_emails
            attendees_payload = [
                {"emailAddress": {"address": e}, "type": "required"}
                for e in all_attendees
            ]

            event_payload: Dict[str, Any] = {
                "subject": subject or f"Interview - {round_name} | {candidate_name}",
                "body": {
                    "contentType": "HTML",
                    "content": html_body or cls._interview_invite_html(
                        candidate_name, round_name,
                        start_time_iso, end_time_iso,
                        join_url=None,
                        extra_notes=extra_notes,
                    ),
                },
                "start": {"dateTime": start_time_iso, "timeZone": timezone},
                "end":   {"dateTime": end_time_iso,   "timeZone": timezone},
                "attendees": attendees_payload,
            }

            join_url = existing_join_url
            event_id = existing_event_id
            web_link = None

            if create_teams_event and not existing_join_url:
                event_payload["isOnlineMeeting"] = True
                event_payload["onlineMeetingProvider"] = "teamsForBusiness"

                resp = cls._graph_post(
                    f"https://graph.microsoft.com/v1.0/users/{cls.SERVICE_EMAIL}/events?sendUpdates=all",
                    event_payload,
                    token,
                )
                event_data = resp.json()
                event_id = event_data.get("id")
                web_link = event_data.get("webLink")
                if event_data.get("onlineMeeting"):
                    join_url = event_data["onlineMeeting"].get("joinUrl")

                logger.info(
                    f"[EmailService] Calendar event created. ID={event_id} | Teams={join_url is not None}"
                )

            # Step 2: Send styled email to candidate
            email_html = cls._base_html(subject or "Your call", html_body) if html_body else cls._interview_invite_html(
                candidate_name, round_name,
                start_time_iso, end_time_iso,
                join_url=join_url,
                extra_notes=extra_notes,
            )
            cls.send_email(
                to_email=candidate_email,
                subject=subject or f"Interview Invitation - {round_name} | {candidate_name}",
                body_content=email_html,
                is_html=True,
                cc_emails=interviewer_emails,
            )

            logger.info(
                f"[EmailService] Interview invite sent to {candidate_email} | Round: {round_name}"
            )
            return {
                "status": "success",
                "message": "Interview invite sent and calendar event created.",
                "eventId": event_id,
                "joinUrl": join_url,
                "webLink": web_link,
                "emailSentTo": candidate_email,
                "ccRecipients": interviewer_emails,
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error: {str(e)}", exc_info=True)
            logger.error(f"[EmailService] send_interview_invite error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    # ------------------------------------------------------------------
    # Cancel Interview (Teams event + notification email)
    # ------------------------------------------------------------------

    @staticmethod
    def _interview_cancellation_html(
        candidate_name: str,
        round_name: str,
        start_time: str,
        reason: str,
    ) -> str:
        reason_section = ""
        if reason:
            reason_section = f"""
            <tr><td style="padding:8px 0;">
              <p style="margin:0;font-size:14px;color:#374151;"><strong>Reason:</strong>
                {reason}
              </p>
            </td></tr>"""

        body = f"""
        <p style="font-size:16px;color:#111827;margin:0 0 16px;">
          Dear <strong>{candidate_name}</strong>,
        </p>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          We regret to inform you that the interview scheduled below has been
          <strong style="color:#dc2626;">cancelled</strong>.
          Our HR team will reach out shortly to reschedule at a convenient time.
        </p>
        <table width="100%" cellpadding="0" cellspacing="0"
               style="background:#fff1f2;border-left:4px solid #dc2626;border-radius:6px;
                      padding:16px;margin:16px 0;">
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Round:</strong> {round_name}
            </p>
          </td></tr>
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Scheduled Start:</strong> {start_time}
            </p>
          </td></tr>
          {reason_section}
        </table>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          We apologise for any inconvenience caused. Please do not attempt to join
          the Teams meeting — the event has been removed from your calendar.
        </p>
        <p style="font-size:14px;color:#374151;margin-top:24px;">
          Best regards,<br/><strong>BlitzenX HR Team</strong>
        </p>
        """
        return EmailService._base_html("Interview Cancellation", body)

    @classmethod
    def cancel_interview_event(
        cls,
        outlook_event_id: str,
        candidate_email: str,
        candidate_name: str,
        round_name: str,
        start_time_iso: str,
        interviewer_emails: List[str],
        reason: str = "",
    ) -> Dict[str, Any]:
        """
        Cancel an interview by:
        1. Deleting the Teams/Outlook calendar event from the service mailbox via
           Microsoft Graph (DELETE /users/{user}/events/{id}).
        2. Sending a branded cancellation email to the candidate (+ interviewers
           in CC) so they know the meeting is no longer active.

        Returns a dict with the operation status.
        """
        try:
            token = cls._get_token()
            event_deleted = False

            # ── Step 1: Delete the calendar event from the service mailbox ────
            if outlook_event_id:
                delete_url = (
                    f"https://graph.microsoft.com/v1.0/users/{cls.SERVICE_EMAIL}"
                    f"/events/{quote(outlook_event_id, safe='')}"  # Graph ids hold '/' and '=': encoded
                )
                from app.services import outbound_transport  # the attendees are told: checked first
                resp = outbound_transport.graph("DELETE", delete_url, token=token, timeout=15)
                if resp.status_code == 204:
                    event_deleted = True
                    logger.info(
                        f"[EmailService] Teams event deleted. ID={outlook_event_id}"
                    )
                elif resp.status_code == 404:
                    # Event already gone — treat as success
                    event_deleted = True
                    logger.warning(
                        f"[EmailService] Teams event {outlook_event_id} not found "
                        f"(already deleted or never created)."
                    )
                else:
                    # Non-fatal — log and continue so the email still goes out
                    try:
                        err_msg = resp.json().get("error", {}).get("message", resp.text)
                    except Exception:
                        err_msg = resp.text
                    logger.error(
                        f"[EmailService] Graph DELETE returned {resp.status_code}: {err_msg}"
                    )
            else:
                logger.info(
                    "[EmailService] No outlook_event_id stored — skipping Graph DELETE."
                )

            # ── Step 2: Send cancellation email to candidate + interviewers ──
            html = cls._interview_cancellation_html(
                candidate_name=candidate_name,
                round_name=round_name,
                start_time=start_time_iso,
                reason=reason,
            )
            cls.send_email(
                to_email=candidate_email,
                subject=f"Interview Cancelled — {round_name} | {candidate_name}",
                body_content=html,
                is_html=True,
                cc_emails=interviewer_emails if interviewer_emails else None,
            )

            logger.info(
                f"[EmailService] Cancellation email sent to {candidate_email} "
                f"| Round: {round_name} | CC: {interviewer_emails}"
            )
            return {
                "status": "success",
                "message": "Interview cancelled. Teams event deleted and cancellation email sent.",
                "teams_event_deleted": event_deleted,
                "cancellation_email_sent_to": candidate_email,
                "cc_recipients": interviewer_emails,
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error: {str(e)}", exc_info=True)
            logger.error(f"[EmailService] cancel_interview_event error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    # ------------------------------------------------------------------
    # Login Credentials Email
    # ------------------------------------------------------------------

    @staticmethod
    def _login_credentials_html(
        candidate_name: str,
        login_email: str,
        password: str,
        portal_link: str,
    ) -> str:
        body = f"""
        <p style="font-size:16px;color:#111827;margin:0 0 16px;">
          Dear <strong>{candidate_name}</strong>,
        </p>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          Welcome to <strong>BlitzenX HRMS</strong>! Your onboarding account has been created.
          Please use the credentials below to access the candidate portal.
        </p>
        <table width="100%" cellpadding="0" cellspacing="0"
               style="background:#f0f4ff;border-radius:6px;padding:16px;margin:16px 0;">
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Portal:</strong>
              <a href="{portal_link}" style="color:#1a56db;">{portal_link}</a>
            </p>
          </td></tr>
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Login Email:</strong> {login_email}
            </p>
          </td></tr>
          <tr><td style="padding:8px 0;">
            <p style="margin:0;font-size:14px;color:#374151;">
              <strong>Password:</strong>
              <span style="font-family:monospace;background:#e0e7ff;padding:2px 8px;
                           border-radius:4px;letter-spacing:0.05em;">{password}</span>
            </p>
          </td></tr>
        </table>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          For security reasons, we strongly recommend changing your password after your first login.
          If you have any issues accessing the portal, please contact the HR team.
        </p>
        <p style="font-size:14px;color:#374151;margin-top:24px;">
          Warm regards,<br/><strong>BlitzenX HR Team</strong>
        </p>
        """
        return EmailService._base_html("Your Portal Login Credentials", body)

    @classmethod
    def send_login_credentials(
        cls,
        candidate_email: str,
        candidate_name: str,
        login_email: str,
        password: str,
        portal_link: str = "https://hrms.blitzenx.com/",
    ) -> Dict[str, Any]:
        """
        Send a branded welcome email containing the candidate's login credentials
        (email + password) and a direct link to the HRMS portal.
        """
        try:
            html = cls._login_credentials_html(
                candidate_name=candidate_name,
                login_email=login_email,
                password=password,
                portal_link=portal_link,
            )
            result = cls.send_email(
                to_email=candidate_email,
                subject="Welcome to BlitzenX HRMS — Your Login Credentials",
                body_content=html,
                is_html=True,
            )
            logger.info(
                f"[EmailService] Login credentials email sent to {candidate_email}"
            )
            return result
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error: {str(e)}", exc_info=True)
            logger.error(f"[EmailService] send_login_credentials error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @classmethod
    def send_user_welcome(
        cls, *, to_email: str, user_name: str, temporary_password: str, role_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """New HRMS user (Users & Access Control): login link, email and the
        temporary password the admin set. The account requires a new
        password on first sign-in."""
        portal_link = os.getenv("PRODUCTION_FRONTEND_URL") or "https://hrms.blitzenx.com/"
        role_line = f" as <strong>{role_name}</strong>" if role_name else ""
        body = f"""
        <p style="font-size:16px;color:#111827;margin:0 0 16px;">Hi <strong>{user_name}</strong>,</p>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          Your BlitzenX HRMS account has been created{role_line}.
        </p>
        <table width="100%" cellpadding="0" cellspacing="0"
               style="background:#f0f4ff;border-radius:6px;padding:16px;margin:16px 0;">
          <tr><td style="padding:8px 0;font-size:14px;color:#374151;">
            <strong>Sign in:</strong> <a href="{portal_link}" style="color:#1a56db;">{portal_link}</a></td></tr>
          <tr><td style="padding:8px 0;font-size:14px;color:#374151;"><strong>Email:</strong> {to_email}</td></tr>
          <tr><td style="padding:8px 0;font-size:14px;color:#374151;"><strong>Temporary password:</strong>
            <span style="font-family:monospace;background:#e0e7ff;padding:2px 8px;border-radius:4px;">{temporary_password}</span></td></tr>
        </table>
        <p style="font-size:14px;color:#374151;line-height:1.6;">
          You'll be asked to set your own password the first time you sign in.
        </p>
        <p style="font-size:14px;color:#374151;margin-top:24px;">Regards,<br/><strong>BlitzenX HR Team</strong></p>
        """
        return cls.send_email(
            to_email=to_email,
            subject="Your BlitzenX HRMS account",
            body_content=cls._base_html("Welcome to BlitzenX HRMS", body),
            is_html=True,
        )

    # ------------------------------------------------------------------
    # Offer Letter Workflow Emails
    # ------------------------------------------------------------------

    @classmethod
    def notify_hm_approval_requested(
        cls,
        hm_email: str,
        hm_name: str,
        candidate_name: str,
        position: str,
        offer_id: int,
    ) -> None:
        """
        Email sent to the Hiring Manager when an offer letter is submitted for their approval.
        Sent as a best-effort fire-and-forget (errors are logged, not re-raised).
        """
        try:
            body = f"""
            <p style="font-size:16px;color:#111827;margin:0 0 16px;">
              Dear <strong>{hm_name}</strong>,
            </p>
            <p style="font-size:14px;color:#374151;line-height:1.6;">
              An offer letter has been submitted and is awaiting your approval.
              Please review the details below and take action.
            </p>
            <table width="100%" cellpadding="0" cellspacing="0"
                   style="background:#f0f4ff;border-radius:6px;padding:16px;margin:16px 0;">
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Candidate:</strong> {candidate_name}
                </p>
              </td></tr>
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Position:</strong> {position}
                </p>
              </td></tr>
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Offer ID:</strong> #{offer_id}
                </p>
              </td></tr>
            </table>
            <p style="font-size:14px;color:#374151;line-height:1.6;">
              Please log in to the HRMS portal and navigate to
              <strong>Offer Letters &rarr; Pending Approval</strong> to review and sign.
            </p>
            <p style="font-size:14px;color:#374151;margin-top:24px;">
              Best regards,<br/><strong>BlitzenX HR Team</strong>
            </p>
            """
            html = cls._base_html("Offer Letter Pending Your Approval", body)
            cls.send_email(
                to_email=hm_email,
                subject=f"[Action Required] Offer Letter Approval — {candidate_name} | #{offer_id}",
                body_content=html,
                is_html=True,
            )
            logger.info(f"[EmailService] HM approval-request email sent to {hm_email}")
        except Exception as exc:
            logger.error(f"Error: {str(exc)}", exc_info=True)
            logger.warning(f"[EmailService] notify_hm_approval_requested failed: {exc}")

    @classmethod
    def notify_hr_hm_decision(
        cls,
        hr_email: str,
        hm_name: str,
        candidate_name: str,
        position: str,
        offer_id: int,
        decision: str,          # "Approved" or "Rejected"
        approval_notes: str = "",
    ) -> None:
        """
        Email sent to HR when the Hiring Manager approves or rejects an offer.
        """
        try:
            colour = "#16a34a" if decision == "Approved" else "#dc2626"
            badge = f'<span style="color:{colour};font-weight:700;">{decision}</span>'
            notes_section = ""
            if approval_notes:
                notes_section = f"""
                <tr><td style="padding:6px 0;">
                  <p style="margin:0;font-size:14px;color:#374151;">
                    <strong>Notes:</strong> {approval_notes}
                  </p>
                </td></tr>"""

            body = f"""
            <p style="font-size:16px;color:#111827;margin:0 0 16px;">
              The hiring manager has reviewed an offer letter.
            </p>
            <table width="100%" cellpadding="0" cellspacing="0"
                   style="background:#f0f4ff;border-radius:6px;padding:16px;margin:16px 0;">
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Decision:</strong> {badge}
                </p>
              </td></tr>
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Hiring Manager:</strong> {hm_name}
                </p>
              </td></tr>
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Candidate:</strong> {candidate_name}
                </p>
              </td></tr>
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Position:</strong> {position}
                </p>
              </td></tr>
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Offer ID:</strong> #{offer_id}
                </p>
              </td></tr>
              {notes_section}
            </table>
            {"<p style='font-size:14px;color:#374151;'>The offer is ready to be released to the candidate.</p>" if decision == "Approved" else ""}
            <p style="font-size:14px;color:#374151;margin-top:24px;">
              Best regards,<br/><strong>BlitzenX HR Team</strong>
            </p>
            """
            html = cls._base_html(f"Offer Letter {decision} by Hiring Manager", body)
            cls.send_email(
                to_email=hr_email,
                subject=f"Offer #{offer_id} {decision} by {hm_name} — {candidate_name}",
                body_content=html,
                is_html=True,
            )
            logger.info(f"[EmailService] HR decision notification sent to {hr_email} — {decision}")
        except Exception as exc:
            logger.error(f"Error: {str(exc)}", exc_info=True)
            logger.warning(f"[EmailService] notify_hr_hm_decision failed: {exc}")

    @classmethod
    def notify_candidate_offer_released(
        cls,
        candidate_email: str,
        candidate_name: str,
        position: str,
        company_name: str = "BlitzenX",
        joining_date: str = "",
        offer_expire_date: str = "",
        salary: str = "",
        portal_link: str = "",
        offer_document_url: str = "",
    ) -> bool:
        """
        Email sent to the candidate when HR releases the approved offer letter.

        S-054/HRMS-0454 -- extended with salary (BR-03: already a
        human-readable display string on OfferLetter, e.g. "24 LPA",
        never a raw base-currency-unit value -- shown as-is, no
        conversion needed), portal_link (a real "View Your Offer"
        button, S-017's generate_portal_link_url()), and
        offer_document_url (a real link to the already-generated
        SharePoint document, not a re-fetched/re-attached binary).
        Returns True/False instead of always swallowing -- the caller
        (offer_release_notification_service, S-054) needs to know if
        this failed to log OFFER_EMAIL_FAILED per BR-02's own
        integrations note.
        """
        try:
            expire_row = ""
            if offer_expire_date:
                expire_row = f"""
                <tr><td style="padding:6px 0;">
                  <p style="margin:0;font-size:14px;color:#374151;">
                    <strong>Offer Valid Until:</strong> {offer_expire_date}
                  </p>
                </td></tr>"""
            joining_row = ""
            if joining_date:
                joining_row = f"""
                <tr><td style="padding:6px 0;">
                  <p style="margin:0;font-size:14px;color:#374151;">
                    <strong>Joining Date:</strong> {joining_date}
                  </p>
                </td></tr>"""
            salary_row = ""
            if salary:
                salary_row = f"""
                <tr><td style="padding:6px 0;">
                  <p style="margin:0;font-size:14px;color:#374151;">
                    <strong>Compensation:</strong> {salary}
                  </p>
                </td></tr>"""

            portal_button = ""
            if portal_link:
                portal_button = f"""
                <p style="text-align:center;margin:24px 0;">
                  <a href="{portal_link}" style="background:#4f46e5;color:#ffffff;padding:12px 28px;
                     border-radius:6px;text-decoration:none;font-size:14px;font-weight:600;">
                    View Your Offer
                  </a>
                </p>"""

            document_link_row = ""
            if offer_document_url:
                document_link_row = f"""
                <p style="font-size:14px;color:#374151;line-height:1.6;">
                  <a href="{offer_document_url}">Download your offer letter</a>
                </p>"""

            body = f"""
            <p style="font-size:16px;color:#111827;margin:0 0 16px;">
              Dear <strong>{candidate_name}</strong>,
            </p>
            <p style="font-size:14px;color:#374151;line-height:1.6;">
              We are delighted to extend an offer of employment to you from
              <strong>{company_name}</strong>. Please review your offer below and
              log in to the candidate portal to view the full letter, provide your
              signature, and formally accept.
            </p>
            <table width="100%" cellpadding="0" cellspacing="0"
                   style="background:#f0f4ff;border-radius:6px;padding:16px;margin:16px 0;">
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Position:</strong> {position}
                </p>
              </td></tr>
              {salary_row}
              {joining_row}
              {expire_row}
            </table>
            {portal_button}
            {document_link_row}
            <p style="font-size:14px;color:#374151;line-height:1.6;">
              Please review the offer carefully and respond before the expiry date.
            </p>
            <p style="font-size:14px;color:#374151;margin-top:24px;">
              Warm regards,<br/><strong>BlitzenX HR Team</strong>
            </p>
            """
            html = cls._base_html("Your Offer Letter is Ready", body)
            cls.send_email(
                to_email=candidate_email,
                subject=f"Congratulations! Your Offer Letter from {company_name}",
                body_content=html,
                is_html=True,
            )
            logger.info(f"[EmailService] Offer-released email sent to {candidate_email}")
            return True
        except Exception as exc:
            logger.error(f"Error: {str(exc)}", exc_info=True)
            logger.warning(f"[EmailService] notify_candidate_offer_released failed: {exc}")
            return False

    @classmethod
    def notify_hr_candidate_responded(
        cls,
        hr_email: str,
        candidate_name: str,
        position: str,
        offer_id: int,
        decision: str,          # "Accepted" or "Rejected"
        response_message: str = "",
    ) -> None:
        """
        Email sent to HR when the candidate accepts or rejects the offer.
        """
        try:
            colour = "#16a34a" if decision == "Accepted" else "#dc2626"
            badge = f'<span style="color:{colour};font-weight:700;">{decision}</span>'
            msg_section = ""
            if response_message:
                msg_section = f"""
                <tr><td style="padding:6px 0;">
                  <p style="margin:0;font-size:14px;color:#374151;">
                    <strong>Candidate Message:</strong> {response_message}
                  </p>
                </td></tr>"""

            body = f"""
            <p style="font-size:16px;color:#111827;margin:0 0 16px;">
              A candidate has responded to their offer letter.
            </p>
            <table width="100%" cellpadding="0" cellspacing="0"
                   style="background:#f0f4ff;border-radius:6px;padding:16px;margin:16px 0;">
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Decision:</strong> {badge}
                </p>
              </td></tr>
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Candidate:</strong> {candidate_name}
                </p>
              </td></tr>
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Position:</strong> {position}
                </p>
              </td></tr>
              <tr><td style="padding:6px 0;">
                <p style="margin:0;font-size:14px;color:#374151;">
                  <strong>Offer ID:</strong> #{offer_id}
                </p>
              </td></tr>
              {msg_section}
            </table>
            <p style="font-size:14px;color:#374151;margin-top:24px;">
              Best regards,<br/><strong>BlitzenX HRMS</strong>
            </p>
            """
            html = cls._base_html(f"Candidate {decision} the Offer", body)
            cls.send_email(
                to_email=hr_email,
                subject=f"Offer #{offer_id} {decision} by {candidate_name}",
                body_content=html,
                is_html=True,
            )
            logger.info(f"[EmailService] Candidate-response email sent to {hr_email} — {decision}")
        except Exception as exc:
            logger.error(f"Error: {str(exc)}", exc_info=True)
            logger.warning(f"[EmailService] notify_hr_candidate_responded failed: {exc}")

    # ------------------------------------------------------------------
    # Generic Event Notification Email
    # ------------------------------------------------------------------

    # Colour & icon map for each event type
    _EVENT_STYLES: Dict[str, Dict[str, str]] = {
        "document_uploaded": {
            "colour": "#1a56db",
            "badge_bg": "#dbeafe",
            "label": "📄 Document Uploaded",
        },
        "document_verified": {
            "colour": "#16a34a",
            "badge_bg": "#dcfce7",
            "label": "✅ Document Verified",
        },
        "document_rejected": {
            "colour": "#dc2626",
            "badge_bg": "#fee2e2",
            "label": "❌ Document Rejected",
        },
        "status_update": {
            "colour": "#7c3aed",
            "badge_bg": "#ede9fe",
            "label": "🔄 Status Update",
        },
        "action_required": {
            "colour": "#d97706",
            "badge_bg": "#fef3c7",
            "label": "⚠️ Action Required",
        },
        "general": {
            "colour": "#374151",
            "badge_bg": "#f3f4f6",
            "label": "ℹ️ Notification",
        },
    }

    @classmethod
    def _event_notification_html(
        cls,
        recipient_name: str,
        event_type: str,
        heading: str,
        message: str,
        metadata: Optional[Dict[str, str]] = None,
        action_url: Optional[str] = None,
        action_label: str = "View Details",
        triggered_by_name: Optional[str] = None,
    ) -> str:
        style = cls._EVENT_STYLES.get(event_type, cls._EVENT_STYLES["general"])
        colour = style["colour"]
        badge_bg = style["badge_bg"]
        event_label = style["label"]

        # ── Badge chip ───────────────────────────────────────────────────
        badge_html = f"""
        <p style="margin:0 0 20px;">
          <span style="display:inline-block;background:{badge_bg};color:{colour};
                       font-size:12px;font-weight:700;padding:4px 12px;
                       border-radius:999px;border:1px solid {colour}33;">
            {event_label}
          </span>
        </p>"""

        # ── Metadata rows (candidate name, document name, etc.) ──────────
        meta_rows = ""
        if metadata:
            rows = ""
            for key, val in metadata.items():
                rows += f"""
              <tr>
                <td style="padding:7px 0;border-bottom:1px solid #e5e7eb;">
                  <span style="font-size:13px;color:#6b7280;min-width:140px;display:inline-block;">
                    {key}
                  </span>
                  <span style="font-size:13px;color:#111827;font-weight:600;">{val}</span>
                </td>
              </tr>"""
            meta_rows = f"""
            <table width="100%" cellpadding="0" cellspacing="0"
                   style="margin:16px 0;border-top:1px solid #e5e7eb;">
              {rows}
            </table>"""

        # ── CTA button ───────────────────────────────────────────────────
        cta_html = ""
        if action_url:
            cta_html = f"""
            <p style="margin:24px 0 0;text-align:center;">
              <a href="{action_url}"
                 style="display:inline-block;background:{colour};color:#ffffff;
                        font-size:14px;font-weight:600;padding:11px 28px;
                        border-radius:6px;text-decoration:none;">
                {action_label}
              </a>
            </p>"""

        # ── Triggered-by footer note ─────────────────────────────────────
        triggered_html = ""
        if triggered_by_name:
            triggered_html = f"""
            <p style="font-size:12px;color:#9ca3af;margin-top:20px;">
              This notification was triggered by <strong>{triggered_by_name}</strong>.
            </p>"""

        body = f"""
        {badge_html}
        <p style="font-size:16px;color:#111827;font-weight:700;margin:0 0 8px;">{heading}</p>
        <p style="font-size:14px;color:#374151;line-height:1.7;margin:0 0 4px;">
          Dear <strong>{recipient_name}</strong>,
        </p>
        <p style="font-size:14px;color:#374151;line-height:1.7;">{message}</p>
        {meta_rows}
        {cta_html}
        {triggered_html}
        <p style="font-size:14px;color:#374151;margin-top:24px;">
          Best regards,<br/><strong>BlitzenX HR Team</strong>
        </p>
        """
        return cls._base_html(heading, body)

    @classmethod
    def send_event_notification(
        cls,
        to_email: str,
        recipient_name: str,
        event_type: str,
        heading: str,
        message: str,
        cc_emails: Optional[List[str]] = None,
        metadata: Optional[Dict[str, str]] = None,
        action_url: Optional[str] = None,
        action_label: str = "View Details",
        triggered_by_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Send a rich, branded event notification email to any recipient
        (HR user, admin, or candidate).

        Supported event_type values:
          - ``document_uploaded``  : Candidate uploaded a document → notify HR
          - ``document_verified``  : HR verified a document → notify candidate
          - ``document_rejected``  : HR rejected a document → notify candidate
          - ``status_update``      : Pipeline/status changed → notify either party
          - ``action_required``    : Something needs attention → notify either party
          - ``general``            : Generic notification (default fallback)

        Parameters
        ----------
        to_email         : Recipient email address.
        recipient_name   : Recipient's display name (used in salutation).
        event_type       : One of the event_type keys above.
        heading          : Short subject/heading for the notification.
        message          : Body paragraph explaining the event.
        cc_emails        : Optional list of CC recipients.
        metadata         : Optional key-value pairs shown as a detail table
                           (e.g. {"Candidate": "John Doe", "Document": "Aadhaar"}).
        action_url       : Optional deep-link URL for a CTA button.
        action_label     : Label for the CTA button (default "View Details").
        triggered_by_name: Optional name of the user who triggered the event,
                           shown as a footer note.
        """
        try:
            html = cls._event_notification_html(
                recipient_name=recipient_name,
                event_type=event_type,
                heading=heading,
                message=message,
                metadata=metadata,
                action_url=action_url,
                action_label=action_label,
                triggered_by_name=triggered_by_name,
            )
            result = cls.send_email(
                to_email=to_email,
                subject=heading,
                body_content=html,
                is_html=True,
                cc_emails=cc_emails,
            )
            logger.info(
                f"[EmailService] Event notification '{event_type}' sent to {to_email} | {heading}"
            )
            return result
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error: {str(e)}", exc_info=True)
            logger.error(f"[EmailService] send_event_notification error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @classmethod
    def notify_timesheet_approved(
        cls,
        employee_email: str,
        employee_name: str,
        approver_email: str,
        approver_name: str,
        week_starting_date: str,
        total_hours: float,
    ) -> Dict[str, Any]:
        """
        Send timesheet approval notifications to both the employee and the approver.
        HRMS-0902: When a timesheet is approved, notify the employee and the RM.
        """
        try:
            # Notify employee
            employee_html = cls._event_notification_html(
                recipient_name=employee_name,
                event_type="status_update",
                heading="Timesheet Approved",
                message=f"Your timesheet for week starting {week_starting_date} ({total_hours:.1f} hours) has been approved by {approver_name}.",
                metadata={
                    "Week Starting": week_starting_date,
                    "Total Hours": f"{total_hours:.1f}",
                    "Status": "APPROVED",
                },
            )
            cls.send_email(
                to_email=employee_email,
                subject="Timesheet Approved",
                body_content=employee_html,
                is_html=True,
            )
            logger.info(f"[EmailService] Timesheet approval notification sent to employee {employee_email}")

            # Notify approver (RM/Admin)
            approver_html = cls._event_notification_html(
                recipient_name=approver_name,
                event_type="status_update",
                heading="Timesheet Approval Completed",
                message=f"You approved the timesheet for {employee_name} (week starting {week_starting_date}, {total_hours:.1f} hours).",
                metadata={
                    "Employee": employee_name,
                    "Week Starting": week_starting_date,
                    "Total Hours": f"{total_hours:.1f}",
                    "Status": "APPROVED",
                },
            )
            if approver_email:
                cls.send_email(
                    to_email=approver_email,
                    subject="Timesheet Approval Completed",
                    body_content=approver_html,
                    is_html=True,
                )
                logger.info(f"[EmailService] Timesheet approval notification sent to approver {approver_email}")

            return {
                "status": "success",
                "message": "Timesheet approval notifications sent to employee and approver.",
                "employee_email": employee_email,
                "approver_email": approver_email,
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error: {str(e)}", exc_info=True)
            logger.error(f"[EmailService] notify_timesheet_approved error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    # ------------------------------------------------------------------
    # Interview Feedback Notifications (DEFECT-13 CRITICAL)
    # ------------------------------------------------------------------

    @staticmethod
    def send_interview_feedback_notification_individual(
        recipient_email: str,
        recipient_name: str,
        recipient_role: str,
        candidate_name: str,
        candidate_id: str,
        interview_date: str,
        interview_id: str,
        position_title: str,
        feedback_giver: str,
        all_panel_members: list,
        feedback_summary: str = None,
    ) -> bool:
        """
        Send INDIVIDUAL, ROLE-SPECIFIC notification when interview feedback is submitted.
        Each stakeholder gets a personalized email based on their hierarchy role.

        Roles handled:
        - Hiring Manager: Gets executive summary, can take action
        - BU Head: Gets strategic overview
        - Panel Member: Gets feedback confirmation
        - HR Manager: Gets administrative notification
        - Recruiting Manager: Gets recruitment workflow update
        """
        try:
            access_token = EmailService._get_token()

            # Generate role-specific subject and body
            subject, body_inner = EmailService._generate_feedback_notification(
                recipient_role=recipient_role,
                candidate_name=candidate_name,
                position_title=position_title,
                feedback_giver=feedback_giver,
                interview_date=interview_date,
                all_panel_members=all_panel_members,
                feedback_summary=feedback_summary,
            )

            # Build complete HTML email
            full_html = f"""
            <html>
            <head>
                <meta charset="UTF-8">
                <style>
                    body {{ font-family: Segoe UI, Arial, sans-serif; color: #333; }}
                    .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
                    .header {{ border-bottom: 3px solid #0078d4; padding-bottom: 15px; margin-bottom: 20px; }}
                    .logo {{ color: #0078d4; font-size: 24px; font-weight: bold; }}
                    .content {{ margin: 20px 0; line-height: 1.6; }}
                    .section {{ margin: 15px 0; padding: 15px; background: #f5f5f5; border-left: 4px solid #0078d4; }}
                    .button {{ display: inline-block; background: #0078d4; color: white; padding: 12px 24px; text-decoration: none; border-radius: 4px; margin: 15px 0; }}
                    .footer {{ color: #666; font-size: 12px; border-top: 1px solid #eee; padding-top: 15px; margin-top: 30px; }}
                    .badge {{ display: inline-block; background: #e7f3ff; color: #0078d4; padding: 4px 8px; border-radius: 3px; font-size: 12px; font-weight: bold; margin-right: 5px; }}
                </style>
            </head>
            <body>
                <div class="container">
                    <div class="header">
                        <div class="logo">BX BLITZENX</div>
                    </div>
                    <div class="content">
                        <p>Hello {recipient_name},</p>
                        {body_inner}
                    </div>
                    <div class="footer">
                        <p>This is an automated notification from BlitzenX HRMS.</p>
                        <p>Interview ID: {interview_id} | Candidate: {candidate_name}</p>
                    </div>
                </div>
            </body>
            </html>
            """

            from app.core.email_policy import is_non_person_email
            if is_non_person_email(recipient_email):
                logger.warning(f"[EmailService] Not sent: {recipient_email} is a distribution list")
                return False

            # Send via Microsoft Graph
            payload = {
                "message": {
                    "subject": subject,
                    "body": {
                        "contentType": "HTML",
                        "content": full_html,
                    },
                    "toRecipients": [{"emailAddress": {"address": recipient_email}}],
                    "ccRecipients": [{"emailAddress": {"address": "hr_desk@blitzenx.com"}}],
                },
                "saveToSentItems": "true",
            }

            EmailService._graph_post(
                f"https://graph.microsoft.com/v1.0/users/{EmailService.SERVICE_EMAIL}/sendMail",
                payload,
                access_token,
            )

            logger.info(f"Interview feedback notification sent to {recipient_role} ({recipient_email})")
            return True

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error: {str(e)}", exc_info=True)
            logger.error(f"[EmailService] send_interview_feedback_notification error: {e}")
            return False

    @staticmethod
    def _generate_feedback_notification(
        recipient_role: str,
        candidate_name: str,
        position_title: str,
        feedback_giver: str,
        interview_date: str,
        all_panel_members: list,
        feedback_summary: str = None,
    ) -> tuple:
        """Generate role-specific subject line and body for interview feedback notification."""

        panel_list = ", ".join(all_panel_members) if all_panel_members else "Interview Panel"

        if recipient_role == "Hiring Manager":
            subject = f"Interview Feedback Received: {candidate_name} for {position_title}"
            body = f"""
            <div class="section">
                <p><strong>Interview feedback has been submitted</strong> for your candidate:</p>
                <p><strong>Candidate:</strong> {candidate_name}<br>
                <strong>Position:</strong> {position_title}<br>
                <strong>Interview Date:</strong> {interview_date}<br>
                <strong>Feedback From:</strong> {feedback_giver}</p>
                <p>All Panel Members: <em>{panel_list}</em></p>
            </div>
            <p><a class="button" href="https://wros.blitzenx.com/interviews">View Interview Feedback</a></p>
            <p>This feedback is now available for review. You can make hiring decisions based on the panel's feedback.</p>
            """

        elif recipient_role == "BU Head":
            subject = f"Interview Feedback Submitted: {candidate_name} ({position_title})"
            body = f"""
            <div class="section">
                <p><strong>Candidate Interview Feedback Submitted</strong></p>
                <p><strong>Candidate:</strong> {candidate_name}<br>
                <strong>Position:</strong> {position_title}<br>
                <strong>Feedback Date:</strong> {interview_date}</p>
                <p><span class="badge">FEEDBACK RECEIVED</span></p>
            </div>
            <p><a class="button" href="https://wros.blitzenx.com/interviews">Review All Feedback</a></p>
            <p>Hiring managers have been notified and can proceed with next steps.</p>
            """

        elif recipient_role == "Panel Member":
            subject = f"Interview Feedback Confirmation: {candidate_name}"
            body = f"""
            <div class="section">
                <p><strong>Thank you for your interview feedback!</strong></p>
                <p>Your feedback for <strong>{candidate_name}</strong> (Position: {position_title}) has been recorded.</p>
                <p><strong>Interview Date:</strong> {interview_date}<br>
                <strong>Panel Members:</strong> {panel_list}</p>
            </div>
            <p>The hiring team will review all feedback and make a decision shortly.</p>
            """

        elif recipient_role == "HR Manager":
            subject = f"Interview Feedback Received: {candidate_name}"
            body = f"""
            <div class="section">
                <p><strong>New Interview Feedback Submitted</strong></p>
                <p><strong>Candidate:</strong> {candidate_name}<br>
                <strong>Position:</strong> {position_title}<br>
                <strong>Interviewer:</strong> {feedback_giver}<br>
                <strong>Interview Date:</strong> {interview_date}</p>
                <p><strong>Panel Members:</strong><br>{chr(10).join([f"• {member}" for member in all_panel_members])}</p>
            </div>
            <p><a class="button" href="https://wros.blitzenx.com/admin/interviews">Review in Admin Portal</a></p>
            <p>All feedback is now available for HR workflow processing.</p>
            """

        else:  # Default for Recruiting Manager or other roles
            subject = f"Interview Update: {candidate_name} - {position_title}"
            body = f"""
            <div class="section">
                <p><strong>Interview Process Update</strong></p>
                <p><strong>Candidate:</strong> {candidate_name}<br>
                <strong>Position:</strong> {position_title}<br>
                <strong>Last Update:</strong> Feedback received from {feedback_giver}</p>
                <p><strong>Interview Date:</strong> {interview_date}</p>
            </div>
            <p><a class="button" href="https://wros.blitzenx.com/interviews">View Interview Status</a></p>
            <p>Next steps are being determined by the hiring team.</p>
            """

        return subject, body

