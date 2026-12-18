"""Flash's instruction to Thunder about a candidate's missing details (#738, CEO 2026-12-17).

Candidate replies and Thunder's details reminders both come to Flash first. Flash decides whether anything still needs
asking and which items, and gives Thunder that instruction. Thunder sends only what Flash instructs. Flash never
books, offers or changes status from here.
"""
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

ASK = "ask_for_items"
NOTHING = "nothing_to_ask"


def instruction_for(db: Session, candidate, *, reason: str) -> Dict:
    """What Thunder should do about missing details now. Candidate-supplied items only: documents are handled by
    their own requests."""
    from app.services.ai_conversation_service import get_missing_fields

    items: List[str] = [m["label"] for m in get_missing_fields(candidate, db)
                        if m.get("source") == "candidate"]
    if not items:
        return {"action": NOTHING, "items": [], "reason": reason}
    return {"action": ASK, "items": items, "reason": reason}


def drops_details_ack(intent: str, ack_step: Optional[str], instruction: Dict, stop_intents) -> bool:
    """True when Flash says nothing is left to ask, so a DETAILS acknowledgement must not go out. Stop intents
    (unsubscribe, hostile, auto-reply, not now) are never asked again, and only a details acknowledgement is dropped."""
    from app.services.thunder_mail.cadence_service import DETAILS

    return (intent not in stop_intents and instruction.get("action") == NOTHING
            and (ack_step or "").startswith(DETAILS))
