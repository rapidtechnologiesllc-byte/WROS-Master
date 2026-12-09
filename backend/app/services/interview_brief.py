"""The panel's brief, sent with the interviewers' reminder an hour before the call (reported issue #3, 2026-12-08:
the brief went out at booking with no details). It carries what we know about the candidate (profile, resume,
recruiters' notes, summarized), what we do not know yet (the questions to ask), and the link to the profile.
Built at send time from the database, so it is as complete as it can be when the panel reads it. HTML."""
import html
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.user import Interview, InterviewPanel

# what a person wrote about the candidate (not the system's own events)
NOTE_EVENTS = ("Call", "Meeting", "Custom", "Screening", "LinkedIn Message", "WhatsApp Message", "Activity Logged",
               "Feedback Submitted", "Interview Completed")
NOTES_SHOWN, NOTE_CHARS, JOBS_SHOWN = 5, 400, 3


def _e(value) -> str:
    return html.escape(str(value)) if value not in (None, "") else ""


def _row(label: str, value) -> str:
    return f"<tr><td style='padding:2px 12px 2px 0;color:#555'>{label}</td><td>{_e(value)}</td></tr>" if value else ""


def _skills(candidate: Candidate, parsed) -> str:
    listed = [s.get("name") if isinstance(s, dict) else s for s in ((parsed.skills if parsed else None) or [])]
    listed = [s for s in listed if s]
    return ", ".join(listed[:15]) or (candidate.candidateSkills or "")


def _jobs(parsed) -> List[str]:
    lines = []
    for job in ((parsed.work_history if parsed else None) or [])[:JOBS_SHOWN]:
        if not isinstance(job, dict):
            continue
        when = " - ".join(x for x in (job.get("start_date"), job.get("end_date") or "now") if x)
        head = " at ".join(x for x in (job.get("title"), job.get("employer")) if x)
        what = (job.get("description") or "")[:300]
        lines.append(f"<li><strong>{_e(head)}</strong> {_e(when)}" + (f"<br><span style='color:#555'>{_e(what)}"
                                                                         f"{'...' if len(job.get('description') or '') > 300 else ''}</span>" if what else "") + "</li>")
    return lines


def _notes(db: Session, candidate_id: str) -> List[str]:
    from app.models.candidate_history import CandidateHistory

    rows = (db.query(CandidateHistory).filter(CandidateHistory.candidateID == candidate_id,
                                              CandidateHistory.event_type.in_(NOTE_EVENTS),
                                              CandidateHistory.note.isnot(None))
            .order_by(CandidateHistory.id.desc()).limit(NOTES_SHOWN).all())
    out = []
    for row in rows:
        note = " ".join((row.note or "").split())
        if not note:
            continue
        out.append(f"<li>{_e(row.event_type)}, {_e(row.performed_by_name or 'someone')}"
                   f"{(' on ' + row.event_at.strftime('%d %b')) if row.event_at else ''}: "
                   f"{_e(note[:NOTE_CHARS])}{'...' if len(note) > NOTE_CHARS else ''}</li>")
    return out


def _to_ask(db: Session, candidate: Candidate, screening: bool) -> List[str]:
    from app.services.ai_conversation_service import get_missing_fields

    asks = [f"<li>{_e(m['label'])}</li>" for m in get_missing_fields(candidate, db) if m.get("label")]
    if screening:
        asks += ["<li>What they are looking for next, and why they would move now</li>",
                 "<li>The work they enjoy most and are proudest of</li>",
                 "<li>Anything they want to know about us</li>"]
    return asks


def panel_brief(db: Session, interview: Interview, candidate: Candidate, minutes: int) -> str:
    from app.core.config import settings
    from app.models.candidate_resume_parsed import CandidateResumeParsed
    from app.services import interview_wording
    from app.services.interview_scheduling_service import candidate_display_name

    panel = db.query(InterviewPanel).filter(InterviewPanel.id == interview.panel_id).first()
    screening = interview_wording.is_screening(db, panel)
    parsed = db.query(CandidateResumeParsed).filter_by(candidate_id=candidate.candidateID).first()
    name = candidate_display_name(candidate)
    years = candidate.candidateExperience or (f"{parsed.total_experience_years:g} years"
                                              if parsed and parsed.total_experience_years else None)
    kind = "screening call (a conversation, not an interview)" if screening else (
        panel.round_name if panel and panel.round_name else "interview")
    parts = [
        f"<p>Your {_e(kind)} with <strong>{_e(name)}</strong> starts in {minutes} minutes: "
        f"{interview.start_time:%d %b %Y %H:%M} UTC ({_e(interview_wording.local_time(candidate, interview.start_time))}"
        " for the candidate).</p>",
        (f"<p><a href='{_e(interview.meeting_link)}'>Join the call</a></p>" if interview.meeting_link
         else "<p>No meeting link is on the booking yet.</p>"),
        "<h3 style='margin:16px 0 4px'>Who they are</h3><table>"
        + _row("Current role", candidate.candidateJobTitle or (parsed.current_title if parsed else None))
        + _row("Current employer", parsed.current_employer if parsed else None)
        + _row("Experience", years)
        + _row("Location", candidate.candidateCurrentLocation)
        + _row("Notice period", f"{candidate.candidate_notice_period} days" if candidate.candidate_notice_period else None)
        + _row("Skills", _skills(candidate, parsed)) + "</table>",
    ]
    jobs = _jobs(parsed)
    parts.append("<h3 style='margin:16px 0 4px'>From the resume</h3>"
                 + (f"<ul>{''.join(jobs)}</ul>" if jobs else "<p>No resume has been read yet: ask them to walk you "
                                                                "through their last roles.</p>"))
    notes = _notes(db, candidate.candidateID)
    parts.append("<h3 style='margin:16px 0 4px'>What we have noted</h3>"
                 + (f"<ul>{''.join(notes)}</ul>" if notes else "<p>No notes yet.</p>"))
    asks = _to_ask(db, candidate, screening)
    if asks:
        parts.append("<h3 style='margin:16px 0 4px'>What to ask (we do not know it yet)</h3>"
                     f"<ul>{''.join(asks)}</ul>")
    link = f"{settings.FRONTEND_BASE_URL.rstrip('/')}/candidates/{candidate.candidateID}"
    parts.append(f"<p><a href='{_e(link)}'>Open the full profile and resume</a></p>")
    return "".join(parts)


def brief_minutes() -> Optional[int]:
    """The reminder that carries the brief: the earliest one (60 minutes by default)."""
    from app.core.config import settings

    offsets = [m for m in settings.INTERVIEW_REMINDER_MINUTES_BEFORE if m > 0]
    return max(offsets) if offsets else None
