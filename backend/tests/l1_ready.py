"""Test helper (#709): the facts every L1 booking now needs, for tests about something else (scheduling, verdicts,
Flash missions). The candidate was added before the ID rule's start date (the rule is for future candidates only) and
their screening is recorded as passed on the hiring pipeline."""
from datetime import datetime

from app.models.hiring_pipeline import HiringPipeline

ADDED_BEFORE_THE_ID_RULE = datetime(2026, 11, 1)


def ready_for_l1(db, candidate):
    candidate.candidateCreatedAt = ADDED_BEFORE_THE_ID_RULE
    pipeline = (db.query(HiringPipeline)
                .filter(HiringPipeline.candidate_id == candidate.candidateID, HiringPipeline.closed_at.is_(None))
                .first())
    if pipeline is None:
        pipeline = HiringPipeline(candidate_id=candidate.candidateID, tenant_id=candidate.tenant_id or 1)
        db.add(pipeline)
    pipeline.screen_decision, pipeline.screen_decided_by = "PASS", "system"
    db.flush()
    return candidate
