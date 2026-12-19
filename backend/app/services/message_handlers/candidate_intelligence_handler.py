"""Message Handler: candidate_intelligence_refresh (#801, #818)

Queued when Flash approves a Thunder email. Sends the candidate's profile fields to the in-house
small model (FLASH_SMALL_LLM_BASE_URL) first, and writes the result to the candidate's Intelligence tab
(CandidateIntelligenceProfile, keyed "candidate:<id>"). Gemini answers only when the in-house model is
not configured or fails. Each profile field records which model answered.

If neither model is configured, the message fails at once (a non-retryable ValueError), so the queue
monitor shows it. A model that is configured but down raises BrainUnavailable, which retries
(MAX_RETRIES) and then shows as FAILED.
"""
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.candidate_intelligence import CandidateIntelligenceProfile
from app.services.flash_brain.llm import BrainUnavailable, GeminiBrain, small_tier, _gemini_brain
from app.services.message_handlers.base_message_handler import time_bound
from app.services.thunder_mail import held_notes

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 60
IN_HOUSE_SOURCE = "in_house_slm"
PIPELINE_PREFIX = "candidate:"

SYSTEM = (
    "You summarise a recruitment candidate's profile for the recruiter. Use only the facts given. "
    "Do not invent skills, employers or dates."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "summary": {"type": "string"},
        "skills": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["headline", "summary", "skills"],
}


def intelligence_model():
    """The in-house model first, Gemini when the in-house one is not configured or fails (#818). A
    non-retryable error when neither is configured."""
    brain, reason = small_tier(_gemini_brain())
    if brain is None:
        raise ValueError(f"in-house model not configured ({reason}) and no external model is set: set "
                         "FLASH_SMALL_LLM_BASE_URL and FLASH_SMALL_LLM_MODEL, or GEMINI_API_KEY")
    return brain


def _answered_by(brain) -> str:
    """The model that gave the answer: the tier's record, else the only model there is."""
    provider = getattr(brain, "last_provider", None)
    if provider:
        return provider
    return "gemini" if isinstance(brain, GeminiBrain) else IN_HOUSE_SOURCE


def profile_text(candidate: Candidate) -> str:
    fields = {
        "Current title": candidate.candidateJobTitle,
        "Current company": getattr(candidate, "candidateCurrentCompany", None),
        "Skills": candidate.candidateSkills,
        "Location": candidate.candidateCurrentLocation,
        "Experience": getattr(candidate, "candidateExperience", None),
    }
    return "\n".join(f"{label}: {value}" for label, value in fields.items() if value)


def write_profile(db: Session, candidate: Candidate, result: Dict[str, Any], now: datetime, source: str) -> None:
    key = f"{PIPELINE_PREFIX}{candidate.candidateID}"
    profile = db.query(CandidateIntelligenceProfile).filter_by(pipeline_id=key).first()
    if profile is None:
        profile = CandidateIntelligenceProfile(pipeline_id=key, candidate_id=candidate.candidateID,
                                               tenant_id=candidate.tenant_id, linkedin_slug="")
        db.add(profile)
    profile.profile_json = {
        field: {"value": result[field], "source": source, "confidence": None, "updated_at": now.isoformat()}
        for field in ("headline", "summary", "skills")
    }
    profile.status, profile.last_error = "DONE", None
    profile.attempts = (profile.attempts or 0) + 1
    db.flush()


class CandidateIntelligenceHandler:
    TIMEOUT_SECONDS = TIMEOUT_SECONDS
    MAX_RETRIES = 6

    @staticmethod
    @time_bound(timeout_seconds=TIMEOUT_SECONDS)
    def refresh_profile(message: Any, db: Session, model: Optional[Any] = None) -> Dict[str, Any]:
        payload = message.payload or {}
        candidate_id = payload.get("candidate_id")
        if not candidate_id:
            raise ValueError(f"Message {message.id} missing candidate_id")
        candidate = db.query(Candidate).filter(Candidate.candidateID == candidate_id).first()
        if candidate is None:
            raise ValueError(f"No candidate {candidate_id} for intelligence refresh")

        brain = model or intelligence_model()
        text = profile_text(candidate)
        if not text:
            return {"status": "skipped_no_profile", "candidate_id": candidate_id}
        try:
            result = brain.extract_json(purpose="candidate_intelligence", system=SYSTEM, user=text,
                                        schema=SCHEMA, tenant_id=candidate.tenant_id)
        except BrainUnavailable as exc:
            # every configured model is down: retried by the queue, then visible as FAILED
            db.rollback()
            raise RuntimeError(f"models unavailable for {candidate_id}: {exc}") from exc

        source = _answered_by(brain)
        now = datetime.utcnow()
        write_profile(db, candidate, result, now, source)
        db.commit()
        held_notes.note(db, candidate_id, f"Intelligence updated by {source} after Flash approval")
        logger.info(f"[CandidateIntelligence] updated candidate={candidate_id} model={source}")
        return {"status": "updated", "candidate_id": candidate_id, "model": source}
