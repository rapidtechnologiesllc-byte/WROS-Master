"""Thunder's research before the first email to a person (#726, CEO 2026-12-11: "think like me ... not just
automating for the heck of it").

Before Thunder first writes to someone it builds a brief, by rules, every time (the AI is often down):
1. What our people know: the notes on their profile and their history (who added them, from where, and why).
2. Who they are like: candidates Thunder already wrote to with the same kind of role, overlapping skills, the
   same country and a similar experience.
3. What made those people answer and what did not: the angle (variant), AI or template, whether a role was
   named, with the emails that got a positive reply and ones that got silence.
4. The open role that fits them, matched on the kind of role as well as skills (a BA is not offered an
   Architect role because both mention Guidewire).

The brief goes to the AI that writes the email, is put on the candidate's timeline (so recruiters see why
Thunder wrote what it wrote), and every reply or silence feeds the next brief: it learns each day.
"""
import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from app.core.logging import logger

LOOKBACK_DAYS = 180
MAX_LOOKALIKES = 60
MIN_SIMILARITY = 2
EXAMPLES = 2
NOTES = 5
HISTORY = 8
FIRST_STEPS = ("1",)

# Kinds of role, from title words (prefix match, so "Analysy" and "Analyst" are one kind)
ROLE_KINDS = {
    "analyst": ("analys", "ba"),
    "architect": ("architect",),
    "developer": ("develop", "engineer", "programmer", "sde"),
    "tester": ("test", "qa", "quality"),
    "manager": ("manager", "pm", "scrum", "delivery"),
    "lead": ("lead", "principal"),
    "consultant": ("consultant",),
    "admin": ("admin", "dba", "devops", "support"),
}


def _words(text: Optional[str]) -> List[str]:
    return [w for w in re.split(r"[^a-z0-9+#]+", (text or "").lower()) if w]


def role_kinds(title: Optional[str]) -> set:
    words = _words(title)
    return {kind for kind, stems in ROLE_KINDS.items()
            if any(w == s or (len(s) > 2 and w.startswith(s)) for w in words for s in stems)}


def role_fits(candidate_title: Optional[str], job_title: Optional[str]) -> bool:
    """The job is the same kind of role as the candidate's (unknown on either side does not block)."""
    mine, theirs = role_kinds(candidate_title), role_kinds(job_title)
    core = {"analyst", "architect", "developer", "tester", "manager", "admin"}
    mine_core, theirs_core = mine & core, theirs & core
    return not mine_core or not theirs_core or bool(mine_core & theirs_core)


def years(text) -> Optional[float]:
    match = re.search(r"\d+(?:\.\d+)?", str(text or ""))
    return float(match.group(0)) if match else None


def country(location: Optional[str]) -> str:
    parts = [p.strip().lower() for p in (location or "").split(",") if p.strip()]
    return parts[-1] if parts else ""


def _skills(candidate) -> set:
    from app.services.thunder_mail.cadence_service import _tokens

    return _tokens(candidate.candidateSkills)


def similarity(me, other) -> int:
    """0 unless they do the same kind of role or share two skills: location and experience alone are not alike."""
    same_kind = bool(role_kinds(me.candidateJobTitle) & role_kinds(other.candidateJobTitle))
    shared = len(_skills(me) & _skills(other))
    if not same_kind and shared < 2:
        return 0
    score = (2 if same_kind else 0) + min(shared, 3)
    if country(me.candidateCurrentLocation) and country(me.candidateCurrentLocation) == country(
            other.candidateCurrentLocation):
        score += 1
    mine, theirs = years(me.candidateExperience), years(other.candidateExperience)
    if mine is not None and theirs is not None and abs(mine - theirs) <= 3:
        score += 1
    return score


@dataclass
class Brief:
    notes: List[str] = field(default_factory=list)
    history: List[str] = field(default_factory=list)
    contact: List[str] = field(default_factory=list)  # real contact with us so far (emails, interviews, calls)
    compared: int = 0
    emails: int = 0
    replied: int = 0
    positive: int = 0
    angles: List[Dict] = field(default_factory=list)
    named_role: Dict = field(default_factory=dict)
    winners: List[str] = field(default_factory=list)
    silent: List[str] = field(default_factory=list)
    job_title: str = ""

    def prompt(self) -> str:
        parts = []
        if self.notes:
            parts.append("Our people's notes on them (use what they say; never name a client):\n- "
                         + "\n- ".join(self.notes))
        if self.history:
            parts.append("Their history with us:\n- " + "\n- ".join(self.history))
        parts.append("Contact with us so far: " + ("; ".join(self.contact) if self.contact else
                     "none. This is the first time we write: do not say 'following up' or refer to an earlier "
                     "conversation"))
        if self.emails:
            lines = [f"Thunder wrote to {self.compared} people like them ({self.emails} emails): {self.replied} "
                     f"replied, {self.positive} positively."]
            for angle in self.angles[:4]:
                lines.append(f"- angle '{angle['angle']}': {angle['positive']}/{angle['sent']} positive replies")
            if self.named_role.get("sent"):
                lines.append(f"- naming a role: {self.named_role['positive']}/{self.named_role['sent']} positive; "
                             f"without: {self.named_role['positive_without']}/{self.named_role['sent_without']}")
            parts.append("What made people like them answer:\n" + "\n".join(lines))
        if self.winners:
            parts.append("Emails to people like them that got a positive reply:\n" + "\n---\n".join(self.winners))
        if self.silent:
            parts.append("Emails to people like them that got no reply (avoid what these do):\n"
                         + "\n---\n".join(self.silent))
        return "\n\n".join(parts)

    def summary(self) -> str:
        bits = []
        if self.notes:
            bits.append(f"notes: {self.notes[0][:160]}")
        bits.append(f"role named: {self.job_title}" if self.job_title else "no matching open role")
        if self.emails:
            bits.append(f"{self.compared} similar people emailed, {self.replied} replied ({self.positive} positive)")
            if self.angles:
                best = self.angles[0]
                bits.append(f"best angle so far: {best['angle']} ({best['positive']}/{best['sent']})")
        else:
            bits.append("no similar people emailed yet")
        bits.append("contact so far: " + ("; ".join(self.contact) if self.contact else "none (first contact)"))
        return "Thunder research before the first email: " + " | ".join(bits)


def _notes(db: Session, candidate_id: str) -> List[str]:
    from app.models.internal_note import InternalNote

    rows = (db.query(InternalNote).filter(InternalNote.candidate_id == candidate_id)
            .order_by(InternalNote.created_at.desc()).limit(NOTES).all())
    return [f"{(r.created_by_name or 'one of our people')}: {' '.join((r.content or '').split())[:400]}" for r in rows]


def _history(db: Session, candidate) -> List[str]:
    from app.models.candidate_history import CandidateHistory
    from app.services.thunder_mail.preflight import SYSTEM_HISTORY_EVENTS

    rows = (db.query(CandidateHistory).filter(CandidateHistory.candidateID == candidate.candidateID,
                                              CandidateHistory.event_type.notin_(SYSTEM_HISTORY_EVENTS),
                                              ~CandidateHistory.event_type.like("Thunder%"))
            .order_by(CandidateHistory.id.desc()).limit(HISTORY).all())
    lines = [f"{r.event_type}: {' '.join((r.note or '').split())[:200]}" for r in reversed(rows)]
    source = getattr(candidate, "recruitment_source", None) or getattr(candidate, "source_channel", None)
    if source:
        lines.insert(0, f"Source: {source}")
    return lines


def _contact(db: Session, candidate) -> List[str]:
    """Real contact only: emails either way and interviews (a note is our people's view, not contact)."""
    from app.models.thunder_email import ThunderEmailMessage
    from app.models.user import Interview

    cid, found = candidate.candidateID, []
    received = db.query(ThunderEmailMessage.id).filter(ThunderEmailMessage.candidate_id == cid,
                                                       ThunderEmailMessage.direction == "IN").count()
    if received:
        found.append(f"{received} email(s) from them")
    sent = db.query(ThunderEmailMessage.id).filter(ThunderEmailMessage.candidate_id == cid,
                                                   ThunderEmailMessage.direction == "OUT",
                                                   ThunderEmailMessage.status == "SENT").count()
    if sent:
        found.append(f"{sent} email(s) from us")
    interviews = db.query(Interview.id).filter(Interview.candidate_id == cid, Interview.status != "Cancelled").count()
    if interviews:
        found.append(f"{interviews} interview(s)")
    return found


def _lookalikes(db: Session, candidate, brief: Brief, now: datetime) -> None:
    from app.models.candidate import Candidate
    from app.models.thunder_email import ThunderEmailMessage, ThunderOutreachVariant
    from app.services.thunder_mail.reply_classifier import POSITIVE_INTENTS

    since = now - timedelta(days=LOOKBACK_DAYS)
    sent = (db.query(ThunderEmailMessage, Candidate)
            .join(Candidate, Candidate.candidateID == ThunderEmailMessage.candidate_id)
            .filter(ThunderEmailMessage.direction == "OUT", ThunderEmailMessage.status == "SENT",
                    ThunderEmailMessage.sent_at >= since, ThunderEmailMessage.candidate_id != candidate.candidateID,
                    Candidate.tenant_id == candidate.tenant_id)
            .order_by(ThunderEmailMessage.sent_at.desc()).limit(2000).all())
    scored: Dict[str, int] = {}
    for _, other in sent:
        if other.candidateID not in scored:
            scored[other.candidateID] = similarity(candidate, other)
    alike = {cid for cid, s in sorted(scored.items(), key=lambda p: -p[1])[:MAX_LOOKALIKES] if s >= MIN_SIMILARITY}
    emails = [out for out, other in sent if other.candidateID in alike]
    if not emails:
        return
    replies = db.query(ThunderEmailMessage.credited_out_id, ThunderEmailMessage.intent).filter(
        ThunderEmailMessage.direction == "IN", ThunderEmailMessage.credited_out_id.in_([e.id for e in emails])).all()
    answered, positive = set(), set()
    for out_id, intent in replies:
        answered.add(out_id)
        if intent in POSITIVE_INTENTS:
            positive.add(out_id)
    variants = dict(db.query(ThunderOutreachVariant.id, ThunderOutreachVariant.key).all())
    angles: Dict[str, Dict] = {}
    named = {"sent": 0, "positive": 0, "sent_without": 0, "positive_without": 0}
    for email in emails:
        angle = f"{variants.get(email.variant_id, 'personal')} ({email.composed_by or 'template'})"
        row = angles.setdefault(angle, {"angle": angle, "sent": 0, "positive": 0})
        row["sent"] += 1
        row["positive"] += email.id in positive
        if email.step in FIRST_STEPS:
            has_role = bool(variants.get(email.variant_id, "").startswith("s1_role"))
            key = ("sent", "positive") if has_role else ("sent_without", "positive_without")
            named[key[0]] += 1
            named[key[1]] += email.id in positive
    brief.compared = len({e.candidate_id for e in emails})
    brief.emails, brief.replied, brief.positive = len(emails), len(answered), len(positive)
    brief.angles = sorted(angles.values(), key=lambda a: (-(a["positive"] / a["sent"]), -a["sent"]))
    brief.named_role = named
    brief.winners = [(e.body_text or "")[:600] for e in emails if e.id in positive and e.body_text][:EXAMPLES]
    brief.silent = [(e.body_text or "")[:400] for e in emails if e.id not in answered and e.body_text][:EXAMPLES]


def build(db: Session, candidate, job=None, now: Optional[datetime] = None) -> Brief:
    now = now or datetime.utcnow()
    brief = Brief(notes=_notes(db, candidate.candidateID), history=_history(db, candidate),
                  contact=_contact(db, candidate), job_title=(job.jobTitle if job is not None else ""))
    try:
        _lookalikes(db, candidate, brief, now)
    except Exception as exc:  # the email still goes out from notes and history; the gap is logged
        logger.error(f"[ThunderResearch] {candidate.candidateID}: lookalike analysis failed: {exc}", exc_info=True)
    return brief


def record(db: Session, candidate, brief: Brief) -> None:
    """The brief on the candidate's timeline, once per distinct brief."""
    from app.models.candidate_history import CandidateHistory

    note = brief.summary()[:2000]
    if db.query(CandidateHistory.id).filter(CandidateHistory.candidateID == candidate.candidateID,
                                            CandidateHistory.event_type == "Thunder Research",
                                            CandidateHistory.note == note).first():
        return
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Thunder Research", note=note,
                            performed_by_name="Thunder"))


def job_intro(job) -> str:
    if job is None:
        return ""
    where = f" ({html.escape(job.jobLocation)})" if job.jobLocation else ""
    return f"<p>One open role that fits your background: <strong>{html.escape(job.jobTitle)}</strong>{where}.</p>"
