"""#733 (CEO 2026-12-11): a candidate who wants to talk or move a call is offered times read from the calendars of the
people on the call; the time they choose is booked; any booking closes the call-time task and stops a reply that it
overtook."""
import json
from datetime import datetime, timedelta

from app.models.candidate_history import CandidateHistory
from app.models.reply_draft import ReplyDraft
from app.models.task import Task
from app.models.user import Interview, InterviewPanel, PanelMember
from app.services import call_coordination as calls, interview_slot_service, thunder_autonomy_service as autonomy
from tests.test_thunder_autonomy import _setup, db, queued, w  # noqa: F401 -- shared fixtures

MON = datetime(2030, 12, 16, 14, 30)  # Monday 9:30 AM in New York
SLOTS = [(MON, MON + timedelta(minutes=30)), (MON + timedelta(days=1), MON + timedelta(days=1, minutes=30)),
         (MON + timedelta(days=2), MON + timedelta(days=2, minutes=30))]


def _offered():
    return [{"start": s.isoformat(), "end": e.isoformat(), "interview_id": None} for s, e in SLOTS]


def _person(db, w):
    candidate, task, draft = _setup(db, w, assigned_recruiter_id=w.org_user.UserID)
    candidate.timezone, candidate.timezone_source = "America/New_York", "candidate"  # where they are is known
    db.commit()
    return candidate, task, draft


def test_a_choice_is_read_and_another_time_is_not(db, w):
    candidate, _, _ = _person(db, w)
    offered = _offered()
    assert calls.picked(candidate, "2", offered) == 1
    assert calls.picked(candidate, "Option 3 please", offered) == 2
    assert calls.picked(candidate, "The second one works for me", offered) == 1
    assert calls.picked(candidate, "Tuesday works", offered) == 1
    assert calls.picked(candidate, "Tuesday at 9:30 am is good", offered) == 1
    assert calls.picked(candidate, "Tuesday at 4pm would be better", offered) is None  # another time
    assert calls.picked(candidate, "2 years of Guidewire, happy to talk", offered) is None
    assert calls.picked(candidate, "Can we do Friday instead?", offered) is None


def test_an_interested_candidate_is_never_offered_times_or_booked_the_recruiter_decides(db, w, queued, monkeypatch):
    """CEO 2026-12-14: Thunder does not put calls in the calendar. The recruiter gets a task (and its email) asking
    whether to speak with the candidate; no time is offered and nothing is booked."""
    monkeypatch.setattr(interview_slot_service, "free_slots", lambda *a, **k: SLOTS)
    candidate, task, draft = _person(db, w)
    draft.intent = "INTERESTED"
    db.commit()
    assert autonomy.act_on_reply(db, candidate, "INTERESTED", "Yes, happy to talk", task, draft) == "asked the recruiter"
    db.expire_all()
    sent = db.get(ReplyDraft, draft.id)
    assert sent.offered_slots is None
    decision = db.query(Task).filter(Task.title == "Speak with Ria Das or not?").one()
    assert decision.assigned_to_user_id is not None  # the recruiter who owns the candidate
    assert "Nothing has been booked" in decision.description
    assert db.query(Interview).filter_by(candidate_id=candidate.candidateID).count() == 0


def test_no_times_are_offered_until_we_know_where_they_are(db, w, queued, monkeypatch):
    """#734: a time in a guessed zone is wrong; Thunder asks where they are first, then offers times."""
    from app.services import candidate_location

    monkeypatch.setattr(interview_slot_service, "free_slots", lambda *a, **k: SLOTS)
    asked = []
    monkeypatch.setattr(candidate_location, "locate", lambda db_, c, **k: asked.append(c.candidateID) or "asked")
    candidate, task, draft = _person(db, w)
    candidate.timezone, candidate.timezone_source = "Asia/Kolkata", None  # only the column default
    db.commit()
    assert calls.offer_times(db, candidate, w.org_user, draft, moving=False) == []
    assert asked == [candidate.candidateID] and draft.offered_slots is None


def _call(db, w, candidate, start):
    panel = InterviewPanel(candidate_id=candidate.candidateID, round_name="Screening")
    db.add(panel)
    db.flush()
    db.add(PanelMember(panel_id=panel.id, interviewer_id=w.org_user.UserID))
    interview = Interview(panel_id=panel.id, candidate_id=candidate.candidateID, start_time=start,
                          end_time=start + timedelta(minutes=30), status="Scheduled", mode="ONLINE")
    db.add(interview)
    db.commit()
    return interview


def test_a_call_they_cannot_make_is_moved_to_the_time_they_choose(db, w, queued, monkeypatch):
    seen = {}

    def slots(db_, people, candidate, **kwargs):
        seen["people"], seen["skip"] = [p.UserID for p in people], kwargs.get("skip_interview_id")
        return SLOTS

    monkeypatch.setattr(interview_slot_service, "free_slots", slots)
    candidate, task, draft = _person(db, w)
    interview = _call(db, w, candidate, datetime.utcnow() + timedelta(hours=3))
    words = "Sorry, something came up at work and I can't make it today. Can we reschedule?"
    draft.intent = "OTHER"
    db.commit()
    assert autonomy.act_on_reply(db, candidate, "OTHER", words, task, draft) == "offered times"
    assert seen == {"people": [w.org_user.UserID], "skip": interview.id}  # the panel's calendars, its own time free
    offer = db.get(ReplyDraft, draft.id)
    assert "find a new time for our call" in offer.body_html
    offer.status, offer.sent_at = "SENT", datetime.utcnow()
    db.commit()

    answer = db.query(ReplyDraft).filter_by(id=draft.id).one()
    from app.models.thunder_email import ThunderEmailMessage

    in_row = db.get(ThunderEmailMessage, answer.in_message_id)
    assert calls.act_on_pick(db, candidate, in_row, "2 works, thanks", task) == "call booked"
    db.expire_all()
    moved = db.get(Interview, interview.id)
    assert moved.start_time == SLOTS[1][0] and moved.status == "Scheduled"
    assert db.query(Interview).filter_by(candidate_id=candidate.candidateID).count() == 1  # moved, not a second call
    confirm = db.query(ReplyDraft).filter_by(candidate_id=candidate.candidateID, intent="CONFIRMED").one()
    assert confirm.status == "APPROVED" and "Tuesday 17 December 2030, 9:30 AM" in confirm.body_html
    assert db.get(Task, task.id).status == "COMPLETED"
    assert db.query(CandidateHistory).filter_by(candidateID=candidate.candidateID,
                                                event_type="Interview Rescheduled").count() == 1


def test_a_booking_by_a_person_closes_the_task_and_stops_the_reply_it_overtook(db, w):
    candidate, task, draft = _person(db, w)
    task.title = "Coordinate a call time with Ria Das"
    draft.intent, draft.status, draft.decided_at = "INTERESTED", "APPROVED", datetime.utcnow() - timedelta(hours=1)
    draft.task_id = task.id
    db.commit()
    assert calls.overtaken(db, draft) is False
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Interview Rescheduled", note="moved"))
    db.commit()
    assert calls.overtaken(db, draft) is True
    calls.call_booked(db, candidate.candidateID, MON, "A recruiter")
    db.expire_all()
    assert db.get(Task, task.id).status == "COMPLETED" and "A recruiter" in db.get(Task, task.id).description
    assert db.get(ReplyDraft, draft.id).status == "DISCARDED"


def test_thunders_own_booking_reply_is_not_overtaken_by_it(db, w):
    candidate, _, draft = _person(db, w)
    draft.intent, draft.status, draft.note = "INTERESTED", "APPROVED", calls.BOOKED_NOTE
    draft.decided_at = datetime.utcnow() - timedelta(minutes=1)
    db.add(CandidateHistory(candidateID=candidate.candidateID, event_type="Interview Scheduled", note="booked"))
    db.commit()
    assert calls.overtaken(db, draft) is False


def test_an_external_candidates_chosen_time_is_never_booked_by_thunder(db, w, queued, monkeypatch):
    """CEO 2026-12-16: the system auto-scheduled an intro call ("Introductory call: <candidate> and BlitzenX") for an
    external candidate who picked a time. Thunder books employees only; an external pick becomes a recruiter task."""
    monkeypatch.setattr(interview_slot_service, "free_slots", lambda *a, **k: SLOTS)
    candidate, _, _ = _person(db, w)
    recruiter = w.org_user
    interview = calls.book_pick(db, candidate, recruiter, _offered()[0])
    assert interview is None
    assert db.query(Interview).filter_by(candidate_id=candidate.candidateID).count() == 0
    handed = db.query(Task).filter(Task.candidate_id == candidate.candidateID,
                                   Task.title.like("Book the call%")).one()
    assert handed.assigned_to_user_id == recruiter.UserID
