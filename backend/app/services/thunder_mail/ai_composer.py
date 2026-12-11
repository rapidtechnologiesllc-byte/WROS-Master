"""Thunder's emails written by the AI, learning from what works (#629, CEO 2026-12-09: "everything should be
running via an AI machine to learn and grow its autonomous work").

For every cadence email Gemini writes the subject and body for this one candidate, from:
- the facts we hold (name, current role, skills, experience, location), never invented ones;
- the approved template the A/B selector picked for this step, as the angle and the facts it must carry;
- what we still need from them and the job, if any;
- the thread so far (their last replies), so a follow-up reads as one conversation;
- what worked: recent emails at this step that got a positive reply, as examples.

The parts that must be exact are not left to the model: the details request (with the portal link) and the
salary come from the rendered template and are put back verbatim; a draft that drops a required part, leaves a
merge slot, invents a salary or runs too long is refused. Any failure (no key, the model down, a refused draft)
sends the approved template instead, and the reason is logged. Each sent email records whether the AI or the
template wrote it (composed_by), and the variant, so reply rates compare AI against templates and angle against
angle: the selector keeps shifting to what gets replies, and the examples fed back are the latest winners.
"""
import json
import re
from typing import List, Optional, Tuple

from sqlalchemy.orm import Session

from app.core.logging import logger

PROMPT_TYPE = "thunder_outreach_compose"
PROMPT_VERSION = "v1"
MAX_BODY_CHARS = 2400
EXAMPLES = 2
THREAD_TURNS = 4

SYSTEM_PROMPT = """You write one recruiting email from a staffing company to one candidate.
Rules:
- Write as the named sender, warm, plain and brief (90-170 words before the required blocks). No hype, no emojis.
- Use only the facts given. Never invent a salary, a client name, a role detail or anything about the candidate.
- Follow the approved draft's purpose and angle; make it personal with the candidate's facts and the thread.
- If the candidate replied before, answer what they said first, briefly.
- When a research brief is given, write the email most likely to get THIS person to answer: lead with what our
  people's notes say about them and the role, follow what got people like them to reply, avoid what got silence.
- Never claim an earlier conversation or say "following up" unless the brief shows contact with us.
- Do not include any details request, links, or a signature: those are added after your text.
- Output JSON only: {"subject": "...", "body_html": "<p>...</p><p>...</p>"} using only <p>, <br>, <strong>, <ul>, <li>."""


def _facts(candidate) -> str:
    parts = [f"First name: {candidate.candidateFirstName or ''}",
             f"Current title: {candidate.candidateJobTitle or 'unknown'}",
             f"Experience: {candidate.candidateExperience or 'unknown'}",
             f"Location: {candidate.candidateCurrentLocation or 'unknown'}",
             f"Skills: {(candidate.candidateSkills or '')[:300] or 'unknown'}"]
    return "\n".join(parts)


def _thread(db: Session, candidate_id: str) -> str:
    from app.models.thunder_email import ThunderEmailMessage

    rows = (db.query(ThunderEmailMessage).filter(ThunderEmailMessage.candidate_id == candidate_id,
                                                 ThunderEmailMessage.status.in_(("SENT", "PROCESSED")))
            .order_by(ThunderEmailMessage.created_at.desc()).limit(THREAD_TURNS).all())
    lines = []
    for row in reversed(rows):
        who = "We wrote" if row.direction == "OUT" else "They replied"
        lines.append(f"{who}: {(row.body_text or '')[:500]}")
    return "\n".join(lines) or "(no earlier messages)"


def _winners(db: Session, step_family: str, candidate_id: str) -> List[str]:
    """Recent emails at this step that drew a positive reply: what is working now."""
    from app.models.thunder_email import ThunderEmailMessage
    from app.services.thunder_mail.reply_classifier import POSITIVE_INTENTS

    replies = (db.query(ThunderEmailMessage.credited_out_id)
               .filter(ThunderEmailMessage.direction == "IN", ThunderEmailMessage.intent.in_(tuple(POSITIVE_INTENTS)),
                       ThunderEmailMessage.credited_out_id.isnot(None))
               .order_by(ThunderEmailMessage.received_at.desc()).limit(50).all())
    ids = [r[0] for r in replies]
    if not ids:
        return []
    rows = (db.query(ThunderEmailMessage).filter(ThunderEmailMessage.id.in_(ids),
                                                 ThunderEmailMessage.candidate_id != candidate_id).all())
    out = [r.body_text for r in rows if r.body_text and (r.step or "").startswith(step_family)]
    return [t[:700] for t in out[:EXAMPLES]]


def _split_required(template_body: str, fields_request: str) -> Tuple[str, str]:
    """The template's own prose (the angle) and the verbatim tail the model must not touch (details request,
    signature). The tail starts at the details request when there is one, else at the signature."""
    for marker in (fields_request, "<p>Regards,"):
        if marker and marker in template_body:
            at = template_body.index(marker)
            return template_body[:at], template_body[at:]
    return template_body, ""


def _clean(raw: str) -> Optional[dict]:
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        data = json.loads(text)
    except ValueError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except ValueError:
            return None
    return data if isinstance(data, dict) and data.get("subject") and data.get("body_html") else None


def refused(subject: str, body: str, salary: str) -> Optional[str]:
    """Why a draft may not go out, or None."""
    if "{" in body or "}" in body or "{" in subject:
        return "left a merge slot"
    if len(body) > MAX_BODY_CHARS or len(subject) > 140:
        return "too long"
    if re.search(r"<(?!/?(p|br|strong|ul|li)\b)[a-z]", body, re.IGNORECASE):
        return "used markup outside the allowed tags"
    money = re.findall(r"[$₹€£]\s?\d[\d,.]*\s*[kKlL]?|\b\d+(?:\.\d+)?\s?(?:LPA|lakhs?|per hour|/hr|/hour)\b", body)
    if money and not salary:
        return "named a salary the job record does not have"
    if salary and any(m.strip() not in salary for m in money):
        return "changed the salary"
    return None


def available() -> bool:
    import os

    return bool(os.getenv("GEMINI_API_KEY"))


def compose(db: Session, candidate, step: str, step_family: str, template_subject: str, template_body: str,
            fields_request: str, salary: str, job_title: str, *, llm_call=None,
            brief: str = "") -> Optional[Tuple[str, str]]:
    """(subject, body_html) written for this candidate, or None to send the approved template."""
    from app.core.config import settings
    from app.services.prompt_framework_service import call_llm

    import os

    if llm_call is None and not os.getenv("GEMINI_API_KEY"):
        logger.info(f"[ThunderCompose] {candidate.candidateID} step {step}: no GEMINI_API_KEY; template sent")
        return None
    angle, tail = _split_required(template_body, fields_request)
    winners = _winners(db, step_family, candidate.candidateID)
    user_prompt = "\n\n".join([
        f"Sender: {settings.OUTREACH_SENDER_NAME}",
        f"Cadence step: {step}",
        "Candidate facts:\n" + _facts(candidate),
        f"Role we are discussing: {job_title or 'none named'}" + (f"; salary on record: {salary}" if salary else ""),
        "We still need from them (asked separately below your text): "
        + (re.sub(r"<[^>]+>", " ", fields_request).strip()[:400] if fields_request else "nothing"),
        "Thread so far:\n" + _thread(db, candidate.candidateID),
        f"Approved draft for this step (purpose and angle):\nSubject: {template_subject}\n{re.sub(r'<[^>]+>', ' ', angle)[:1500]}",
        ("Emails at this step that recently got a positive reply:\n" + "\n---\n".join(winners)) if winners else "",
        ("Research brief (#726):\n" + brief) if brief else "",
    ])
    try:
        raw = call_llm(db, str(candidate.tenant_id or ""), candidate.candidateID, PROMPT_TYPE, PROMPT_VERSION,
                       SYSTEM_PROMPT, user_prompt, 700, 0.6, llm_call=llm_call)
    except Exception as exc:
        logger.warning(f"[ThunderCompose] {candidate.candidateID} step {step}: AI unavailable ({exc}); template sent")
        return None
    data = _clean(raw)
    if data is None:
        logger.warning(f"[ThunderCompose] {candidate.candidateID} step {step}: unreadable AI output; template sent")
        return None
    subject, body = str(data["subject"]).strip(), str(data["body_html"]).strip()
    why = refused(subject, body, salary)
    if why:
        logger.warning(f"[ThunderCompose] {candidate.candidateID} step {step}: AI draft {why}; template sent")
        return None
    return subject, body + tail
