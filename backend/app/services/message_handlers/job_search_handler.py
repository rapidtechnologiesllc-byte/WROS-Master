"""job_search_on_open: the moment a job opens, Flash builds its boolean search, captures the candidates who match it
and hands the best of them to Thunder (outreach). Queued from recruiting_service.start_recruiting, so it runs
through the queue like every other recruiting step; nothing waits for the daily capture run.

Flash owns the job (criteria, matches, ranking). Thunder owns the candidate (outreach, keeping them warm). The
hand-off is the queue: capture writes the matches, reach_out queues Thunder's messages."""
import logging
from typing import Any, Dict

from sqlalchemy.orm import Session

from app.models.user import Jobs

logger = logging.getLogger(__name__)


class JobSearchOnOpenHandler:
    HANDLER_NAME = "job_search_on_open"
    TIMEOUT_SECONDS = 60  # a job's search and first outreach batch; reach_out is capped per run
    @staticmethod
    def process(message: Any, db: Session) -> Dict[str, Any]:
        from app.services import job_search_service as job_search

        job_id = (message.payload or {}).get("job_id")
        job = db.query(Jobs).filter(Jobs.jobID == job_id).first() if job_id else None
        if job is None:
            raise ValueError(f"job_search_on_open: job {job_id!r} not found")
        criteria = job_search.ensure_criteria(db, job)
        matches = job_search.capture_for_job(db, job)
        db.commit()
        queued = job_search.reach_out(db, job)
        logger.info(f"[JobSearch] {job.jobID}: query {criteria.boolean_query!r}, {len(matches)} new match(es), "
                    f"{queued} outreach queued")
        return {"job_id": job.jobID, "query": criteria.boolean_query, "new_matches": len(matches),
                "outreach_queued": queued}
