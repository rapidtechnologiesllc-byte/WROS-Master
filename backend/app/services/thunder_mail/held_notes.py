"""Why Thunder held back, in the candidate's History (CEO 2026-12-09: "put this in history so it is
transparent"). One "Thunder" event per reason: the same reason is not written again until a different
one (or a send) came in between, so a sweep that skips someone every hour leaves one line, not hundreds.

Written in its own session on the caller's connection: a deferral raises and the caller's work is
rolled back, but the reason must stay."""
import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.models.candidate_history import CandidateHistory

logger = logging.getLogger(__name__)

EVENT_TYPE = "Thunder"
# normal pacing, not a hold: the email goes out at the next slot
NOT_A_HOLD = ("outside candidate-local send window", "minimum gap between emails")


def note(db: Session, candidate_id: Optional[str], reason: str) -> bool:
    """Record why Thunder did not (or no longer will) email this candidate. Returns whether a line was written.
    Never raises: the History line explains the hold, it must not cause one."""
    reason = (reason or "").strip()
    if not candidate_id or not reason or reason.startswith(NOT_A_HOLD):
        return False
    text = f"Thunder held back: {reason}"
    own = Session(bind=db.get_bind(), join_transaction_mode="create_savepoint")
    try:
        last = (own.query(CandidateHistory.note).filter(CandidateHistory.candidateID == candidate_id,
                                                         CandidateHistory.event_type == EVENT_TYPE)
                .order_by(CandidateHistory.id.desc()).first())
        if last is not None and last[0] == text:
            return False
        own.add(CandidateHistory(candidateID=candidate_id, event_type=EVENT_TYPE, note=text,
                                 performed_by_name="Thunder"))
        own.commit()
        return True
    except Exception as exc:
        own.rollback()
        logger.error(f"[ThunderHeld] could not record '{reason}' for {candidate_id}: {exc}", exc_info=True)
        return False
    finally:
        own.close()


def note_sent(db: Session, candidate_id: str, subject: Optional[str]) -> None:
    """A send ends the hold, so a later hold for the same reason is written again."""
    own = Session(bind=db.get_bind(), join_transaction_mode="create_savepoint")
    try:
        own.add(CandidateHistory(candidateID=candidate_id, event_type=EVENT_TYPE,
                                 note=f"Thunder emailed the candidate: {subject or '(no subject)'}",
                                 performed_by_name="Thunder"))
        own.commit()
    except Exception as exc:
        own.rollback()
        logger.error(f"[ThunderHeld] could not record a send for {candidate_id}: {exc}", exc_info=True)
    finally:
        own.close()
