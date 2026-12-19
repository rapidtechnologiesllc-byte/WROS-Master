"""Message Handler: candidate_intelligence_refresh (#801)

Queued when Flash approves a Thunder email. Sends the candidate's profile fields to the in-house
small model (SmallBrain, FLASH_SMALL_LLM_BASE_URL) and writes the result to the candidate's
Intelligence tab (CandidateIntelligenceProfile, keyed "candidate:<id>").

Only the in-house model is used. There is no fallback to Gemini or Claude: if the model is not
configured, the message fails at once, so the queue monitor shows it. A model that is configured
but down raises BrainUnavailable, which retries (MAX_RETRIES) and then shows as FAILED.
"""
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.candidate import Candidate
from app.models.candidate_intelligence import CandidateIntelligenceProfile
from app.services.flash_brain.llm import BrainUnavailable, SmallBrain
from app.services.message_handlers.base_message_handler import time_bound
from app.services.thunder_mail import held_notes

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 60
SOURCE = "in_house_slm"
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


def in_house_model() -> SmallBrain:
    """The self-hosted model, or a non-retryable error when it is not configured (never an external one)."""
    if not settings.FLASH_SMALL_LLM_BASE_URL or not settings.FLASH_SMALL_LLM_MODEL:
        raise ValueError("in-house model not configured: set FLASH_SMALL_LLM_BASE_URL and FLASH_SMALL_LLM_MODEL")
    return SmallBrain(base_url=settings.FLASH_SMALL_LLM_BASE_URL, model=settings.FLASH_SMALL_LLM_MODEL,
                      timeout_s=settings.FLASH_SMALL_LLM_TIMEOUT_S)


def profile_text(candidate: Candidate) -> str:
    fields = {
        "Current title": candidate.candidateJobTitle,
        "Current company": getattr(candidate, "candidateCurrentCompany", None),
        "Skills": candidate.candidateSkills,
        "Location": candidate.candidateCurrentLocation,
        "Experience": getattr(candidate, "candidateExperience", None),
    }
    return "\n".join(f"{label}: {value}" for label, value in fields.items() if value)


def write_profile(db: Session, candidate: Candidate, result: Dict[str, Any], now: datetime) -> None:
    key = f"{PIPELINE_PREFIX}{candidate.candidateID}"
    profile = db.query(CandidateIntelligenceProfile).filter_by(pipeline_id=key).first()
    if profile is None:
        profile = CandidateIntelligenceProfile(pipeline_id=key, candidate_id=candidate.candidateID,
                                               tenant_id=candidate.tenant_id, linkedin_slug="")
        db.add(profile)
    profile.profile_json = {
        field: {"value": result[field], "source": SOURCE, "confidence": None, "updated_at": now.isoformat()}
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
    def refresh_profile(message: Any, db: Session, model: Optional[SmallBrain] = None) -> Dict[str, Any]:
        payload = message.payload or {}
        candidate_id = payload.get("candidate_id")
        if not candidate_id:
            raise ValueError(f"Message {message.id} missing candidate_id")
        candidate = db.query(Candidate).filter(Candidate.candidateID == candidate_id).first()
        if candidate is None:
            raise ValueError(f"No candidate {candidate_id} for intelligence refresh")

        brain = model or in_house_model()
        text = profile_text(candidate)
        if not text:
            return {"status": "skipped_no_profile", "candidate_id": candidate_id}
        try:
            result = brain.extract_json(purpose="candidate_intelligence", system=SYSTEM, user=text,
                                        schema=SCHEMA, tenant_id=candidate.tenant_id)
        except BrainUnavailable as exc:
            # a model that is configured but down: retried by the queue, then visible as FAILED
            db.rollback()
            raise RuntimeError(f"in-house model unavailable for {candidate_id}: {exc}") from exc

        now = datetime.utcnow()
        write_profile(db, candidate, result, now)
        db.commit()
        held_notes.note(db, candidate_id, "Intelligence updated by the in-house model after Flash approval")
        logger.info(f"[CandidateIntelligence] updated candidate={candidate_id}")
        return {"status": "updated", "candidate_id": candidate_id}
