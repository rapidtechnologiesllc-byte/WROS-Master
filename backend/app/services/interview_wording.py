"""What a candidate reads about a booked call (CEO 2026-12-09, #621).

A screening call is a first conversation, not an interview round: the candidate is told who they will talk with,
for how long, that there is nothing to prepare, the time in their own zone and how to move it. An interview names
its round and role. One place for the words, used by the Teams calendar invite, the queued invitation and reminder,
and the invite sent again from the Interviews tab, so they never disagree.
"""
import html
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.user import Interview, InterviewPanel, PanelMember, Users

DEFAULT_COMPANY = "BlitzenX"


def round_level(db: Session, panel: Optional[InterviewPanel]) -> str:
    """SCREEN / L1 / L2 / OTHER: the round's recorded level, else read from its name (read only)."""
    from app.models.interview_verdict import InterviewRoundVerdict
    from app.services.interview_verdict_service import infer_level

    if panel is None:
        return "OTHER"
    row = db.query(InterviewRoundVerdict.level).filter(InterviewRoundVerdict.panel_id == panel.id).first()
    return (row[0] if row and row[0] else None) or infer_level(panel.round_name)


def is_screening(db: Session, panel: Optional[InterviewPanel]) -> bool:
    return round_level(db, panel) == "SCREEN"


def company_name(db: Session, tenant_id) -> str:
    from app.models.tenant import Tenant

    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first() if tenant_id is not None else None
    return tenant.name if tenant is not None and tenant.name else DEFAULT_COMPANY


def panel_names(db: Session, panel_id) -> List[str]:
    rows = (db.query(Users.UserName, Users.UserEmail).join(PanelMember, PanelMember.interviewer_id == Users.UserID)
            .filter(PanelMember.panel_id == panel_id).all())
    return [name or email.split("@")[0] for name, email in rows if name or email]


def _people(names: List[str]) -> str:
    if not names:
        return "our recruiting team"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _minutes(interview: Interview) -> Optional[int]:
    if interview.start_time and interview.end_time:
        return int((interview.end_time - interview.start_time).total_seconds() // 60)
    return None


def local_time(candidate: Optional[Candidate], value: datetime) -> str:
    """A stored (naive UTC) time in the candidate's time zone, the zone named."""
    from zoneinfo import ZoneInfo

    from app.core.config import settings

    tz_name = (candidate.timezone if candidate is not None else None) or settings.INTERVIEW_DEFAULT_TIMEZONE
    local = value.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz_name))
    return f"{local:%A %d %B %Y, %I:%M %p} ({tz_name})".replace(", 0", ", ")


def _role(panel: Optional[InterviewPanel]) -> Optional[str]:
    job = getattr(panel, "job", None) if panel is not None else None
    return getattr(job, "jobTitle", None) or None


def _first_name(candidate: Optional[Candidate]) -> str:
    return (candidate.candidateFirstName if candidate is not None else None) or "there"


def _join(interview: Interview, screening: bool) -> str:
    if interview.meeting_link:
        link = html.escape(interview.meeting_link, quote=True)
        label = "Join the call" if screening else "Join the interview"
        return f"<p><a href=\"{link}\"><strong>{label}</strong></a> (Microsoft Teams, from your browser or the app)</p>"
    return "<p>Your Teams link will follow in a separate email.</p>"


def was_moved(db: Session, interview: Interview) -> bool:
    """The candidate was already invited to this interview at another time (a reschedule): the new invitation says so."""
    from app.models.pipeline_email import PipelineEmail

    current = f"{interview.start_time:%Y%m%dT%H%M}"
    refs = db.query(PipelineEmail.ref).filter(PipelineEmail.kind == "INTERVIEW_INVITE",
                                              PipelineEmail.ref.like(f"{interview.id}:%")).all()
    return any((ref or "").split(":")[1:2] != [current] for (ref,) in refs)


def invite_subject(db: Session, interview: Interview, candidate: Optional[Candidate]) -> str:
    panel = db.query(InterviewPanel).filter(InterviewPanel.id == interview.panel_id).first()
    company = company_name(db, candidate.tenant_id if candidate is not None else None)
    when = local_time(candidate, interview.start_time).split(",")[0]  # the day
    moved = "New time: " if was_moved(db, interview) else ""
    if is_screening(db, panel):
        return f"{moved}Let's talk: your call with {_people(panel_names(db, interview.panel_id))} at {company}, {when}"
    role = _role(panel)
    return moved + f"Your {panel.round_name if panel and panel.round_name else 'interview'} with {company}" + (
        f" for {role}" if role else "") + f", {when}"


def invite_body(db: Session, interview: Interview, candidate: Optional[Candidate], portal_link: Optional[str] = None,
                notes: str = "", join: bool = True) -> str:
    """The candidate's invitation, HTML. join=False leaves out the join line (the Teams event adds its own link)."""
    panel = db.query(InterviewPanel).filter(InterviewPanel.id == interview.panel_id).first()
    company = html.escape(company_name(db, candidate.tenant_id if candidate is not None else None))
    people = html.escape(_people(panel_names(db, interview.panel_id)))
    minutes = _minutes(interview)
    when = html.escape(local_time(candidate, interview.start_time))
    length = f" for about {minutes} minutes" if minutes else ""
    screening = is_screening(db, panel)
    if screening:
        parts = [
            f"<p>Hi {html.escape(_first_name(candidate))},</p>",
            f"<p>Thank you for your time so far. {people} from {company} would like to get to know you. We have "
            f"set aside time to talk on <strong>{when}</strong>{length}.</p>",
            "<p>This is a conversation, not an interview. We would like to hear what you are looking for next, the "
            "work you enjoy most and what matters to you in a role, and to answer anything you want to know about "
            "us. There is nothing to prepare.</p>",
        ]
    else:
        role = _role(panel)
        round_name = html.escape(panel.round_name if panel and panel.round_name else "interview")
        parts = [
            f"<p>Hi {html.escape(_first_name(candidate))},</p>",
            f"<p>Your {round_name} with {company}" + (f" for the {html.escape(role)} role" if role else "")
            + f" is booked for <strong>{when}</strong>{length}, with {people}.</p>",
        ]
    if join:
        parts.append(_join(interview, screening))
    if was_moved(db, interview):
        parts.insert(1, "<p>We have moved our time together to the time below, sorry for the change. The calendar "
                        "invitation you have is updated too.</p>")
    if notes and notes.strip():
        parts.append(f"<p>{notes.strip()}</p>")  # written by the recruiter on the screen (already HTML)
    parts.append("<p>If the time does not suit you, just reply to this email and we will find another one.</p>")
    if portal_link:
        parts.append(f"<p><a href=\"{html.escape(portal_link, quote=True)}\">Open my candidate portal</a></p>")
    parts.append("<p>We look forward to speaking with you.</p>")
    return "".join(parts)


def reminder_subject(db: Session, interview: Interview, candidate: Optional[Candidate]) -> str:
    panel = db.query(InterviewPanel).filter(InterviewPanel.id == interview.panel_id).first()
    company = company_name(db, candidate.tenant_id if candidate is not None else None)
    if is_screening(db, panel):
        return f"Coming up: your call with {company}"
    return f"Reminder: your interview with {company}"


def reminder_body(db: Session, interview: Interview, candidate: Optional[Candidate]) -> str:
    panel = db.query(InterviewPanel).filter(InterviewPanel.id == interview.panel_id).first()
    screening = is_screening(db, panel)
    people = html.escape(_people(panel_names(db, interview.panel_id)))
    what = "call" if screening else html.escape(panel.round_name if panel and panel.round_name else "interview")
    return (f"<p>Hi {html.escape(_first_name(candidate))},</p>"
            f"<p>A quick reminder that your {what} with {people} starts at "
            f"<strong>{html.escape(local_time(candidate, interview.start_time))}</strong>.</p>"
            f"{_join(interview, screening)}"
            "<p>If anything has changed, just reply to this email.</p>")


def calendar_subject(db: Session, interview: Interview, candidate: Optional[Candidate]) -> str:
    """The Teams event title: the candidate and the panel both see it."""
    panel = db.query(InterviewPanel).filter(InterviewPanel.id == interview.panel_id).first()
    company = company_name(db, candidate.tenant_id if candidate is not None else None)
    name = " ".join(p for p in (getattr(candidate, "candidateFirstName", None),
                                getattr(candidate, "candidateLastName", None)) if p) or "Candidate"
    if is_screening(db, panel):
        return f"Introductory call: {name} and {company}"
    role = _role(panel)
    return f"{panel.round_name if panel and panel.round_name else 'Interview'}: {name}" + (f" | {role}" if role else "")


def calendar_body(db: Session, interview: Interview, candidate: Optional[Candidate]) -> str:
    """The Teams event body: the invitation, and the recording said plainly (it is recorded for every call)."""
    return (invite_body(db, interview, candidate, join=False)  # Teams adds the join link to the event (#657)
            + "<p style=\"color:#6b7280\">The call is recorded and transcribed, so we can listen to you "
              "instead of taking notes.</p>")
