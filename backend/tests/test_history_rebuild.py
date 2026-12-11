"""#705 (CEO 2026-12-10: "yes rebuild the missing timeline entries"): the timeline entries screens could not write
during the #695 outage are rebuilt from the bookings and job submissions themselves."""
from datetime import datetime, timedelta

from app.models.candidate import CandidateJobApplication
from app.models.candidate_history import CandidateHistory
from app.models.user import Interview, InterviewPanel
from scripts import prod_ops
from tests import factories as f


def _booking(db, candidate, at):
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name="L1 Interview", created_at=at)
    db.add(panel)
    db.flush()
    start = datetime(2026, 12, 11, 16, 0)
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                          end_time=start + timedelta(hours=1), status="Scheduled", mode="ONLINE")
    db.add(interview)
    db.flush()
    return interview


def test_lost_bookings_and_submissions_are_rebuilt_once_and_only_from_the_outage(db, monkeypatch):
    monkeypatch.setattr("app.core.database.SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    inside, before = datetime(2026, 12, 10, 18, 0), datetime(2026, 12, 9, 18, 0)
    candidate = f.candidate(db)
    lost = _booking(db, candidate, inside)
    kept = _booking(db, candidate, inside)
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Interview Scheduled", interview_id=kept.id,
                            note="saved at the time"))
    older = _booking(db, candidate, before)
    job = f.job(db)
    db.add(CandidateJobApplication(candidate_id=candidate.candidateID, job_id=job.jobID, applied_at=inside))
    db.commit()

    prod_ops.history_rebuild(apply=False)
    assert not db.query(CandidateHistory).filter_by(performed_by_name="System (restored)").count()  # dry run

    prod_ops.history_rebuild(apply=True)
    restored = db.query(CandidateHistory).filter_by(performed_by_name="System (restored)").all()
    assert {r.interview_id for r in restored if r.event_type == "Interview Scheduled"} == {lost.id}
    assert older.id not in {r.interview_id for r in restored}
    row = next(r for r in restored if r.interview_id == lost.id)
    assert row.event_at == inside and "L1 Interview booked for 2026-12-11 16:00" in row.note
    assert [r.job_id for r in restored if r.event_type == "Applied"] == [job.jobID]

    prod_ops.history_rebuild(apply=True)  # again: nothing more
    assert db.query(CandidateHistory).filter_by(performed_by_name="System (restored)").count() == len(restored)
