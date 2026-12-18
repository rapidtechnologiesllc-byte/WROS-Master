from zoneinfo import ZoneInfo
"""Employee performance (CEO 2026-10-24): scheduled reviews by the reporting chain, Teams meeting and
recording, the reviewer's write-up and who sees it, peer praise / feedback, internal notes."""
from datetime import timezone, date, datetime, time, timedelta
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.models.business_unit import BusinessUnitLocationHead
from app.models.location import Location
from app.models.performance import PerformanceReview
from app.models.role_template import Module, Resource, RoleTemplate, RoleTemplatePermission
from app.models.task import Task
from app.services import performance_service as perf
from app.services import performance_teams
from tests import factories
from tests.hiring_fixtures import full_access_role
from tests.scope_fixtures import ApiClient

_REAL_RECORD_AND_TRANSCRIBE = performance_teams.record_and_transcribe  # tests stub it; one test checks it
JOINED = date(2026, 1, 5)
TODAY = date(2026, 1, 20)


@pytest.fixture(autouse=True)
def _teams_off_unless_a_test_turns_it_on(monkeypatch):
    """Teams booking and fetching are on in production; the tests fake Microsoft where they need it."""
    monkeypatch.setattr(settings, "PERF_REVIEW_TEAMS_ENABLED", False)
    monkeypatch.setattr(settings, "PERF_REVIEW_FETCH_RECORDINGS", False)
    from app.core.graph_auth import GraphServiceAuth

    monkeypatch.setattr(GraphServiceAuth, "is_configured", staticmethod(lambda: False))  # Outlook faked where needed
    monkeypatch.setattr(performance_teams, "record_and_transcribe", lambda join_url: None)


@pytest.fixture
def api(db):
    client = ApiClient(db)
    yield client
    client.close()


def _role(db, views, specialization="General"):
    """A role granting view on these contract resources (created if missing)."""
    from app.contracts.api_contract import MODULES_AND_RESOURCES

    role = RoleTemplate(tenant_id=1, name=f"perf-{factories.uid()}", display_name="Perf", hierarchy_level=5,
                        enabled=True, org_level_access=False, specialization=specialization)
    db.add(role)
    db.flush()
    for name in views:
        module_name = next(m for m, names in MODULES_AND_RESOURCES.items() if name in names)
        module = db.query(Module).filter_by(name=module_name).first()
        if module is None:
            module = Module(tenant_id=1, name=module_name, display_name=module_name, enabled=True)
            db.add(module)
            db.flush()
        resource = db.query(Resource).filter_by(module_id=module.id, name=name).first()
        if resource is None:
            resource = Resource(tenant_id=1, module_id=module.id, name=name, display_name=name, enabled=True)
            db.add(resource)
            db.flush()
        db.add(RoleTemplatePermission(role_template_id=role.id, resource_id=resource.id, tenant_id=1, can_view=True))
    db.flush()
    return role


@pytest.fixture
def world(db):
    unit = factories.business_unit(db)
    company = Location(tenant_id=1, name=f"co-{factories.uid()}")
    db.add(company)
    db.flush()
    staff_role = _role(db, ["my-tasks", "employees"])
    manager = factories.user(db, UserName="Mira Manager", role_template_id=staff_role.id)
    bu_head = factories.user(db, UserName="Hari Head", role_template_id=staff_role.id)
    partner = factories.user(db, UserName="Paul Partner", role_template_id=staff_role.id)
    hr = factories.user(db, UserName="Hema HR", role_template_id=_role(db, ["my-tasks", "employees"], "HR").id)
    peer = factories.user(db, UserName="Pia Peer", role_template_id=staff_role.id)
    peer2 = factories.user(db, UserName="Raj Peer", role_template_id=staff_role.id)
    me = factories.user(db, UserName="Asha Rao", role_template_id=_role(db, ["my-tasks"]).id)
    unit.partner_user_id = partner.UserID
    db.add(BusinessUnitLocationHead(tenant_id=1, business_unit_id=unit.id, company_id=company.id,
                                    head_user_id=bu_head.UserID))
    factories.employee(db, wros_user_id=manager.UserID, first_name="Mira", last_name="Manager", status="ALLOCATED",
                       joining_date=date(2024, 1, 1))
    employee = factories.employee(db, wros_user_id=me.UserID, first_name="Asha", last_name="Rao", status="BENCH",
                                  bu_id=unit.id, company_id=company.id, joining_date=JOINED,
                                  reporting_manager_user_id=manager.UserID)
    db.commit()
    return SimpleNamespace(unit=unit, company=company, manager=manager, bu_head=bu_head, partner=partner, hr=hr,
                           peer=peer, peer2=peer2, me=me, employee=employee)


def _reviews(db, world, **filters):
    return db.query(PerformanceReview).filter(PerformanceReview.employee_id == world.employee.id, **{}) \
        .filter_by(**filters).order_by(PerformanceReview.level).all()


def _open(db, world, today=TODAY):
    result = perf.run_performance_reviews(db, today=today, now=datetime.combine(today, datetime.min.time()))
    db.expire_all()
    return result


# --- periods and reviewers ---------------------------------------------------------------------

def test_periods_manager_fortnights_from_joining_month_and_quarter(world):
    # CEO 2026-12-01: the manager monthly, the BU head every 2 months, the partner quarterly
    assert perf.period("MANAGER", world.employee, TODAY) == (date(2026, 1, 1), date(2026, 1, 31))
    assert perf.period("BU_HEAD", world.employee, TODAY) == (date(2026, 1, 1), date(2026, 2, 28))
    assert perf.period("BU_HEAD", world.employee, date(2026, 4, 9)) == (date(2026, 3, 1), date(2026, 4, 30))
    assert perf.period("PARTNER", world.employee, date(2026, 5, 9)) == (date(2026, 4, 1), date(2026, 6, 30))


def test_reviewer_at_each_level(db, world):
    assert perf.reviewer_for(db, "MANAGER", world.employee).UserID == world.manager.UserID
    assert perf.reviewer_for(db, "BU_HEAD", world.employee).UserID == world.bu_head.UserID
    assert perf.reviewer_for(db, "PARTNER", world.employee).UserID == world.partner.UserID
    world.employee.bu_id = None
    assert perf.reviewer_for(db, "BU_HEAD", world.employee) is None
    assert perf.reviewer_for(db, "PARTNER", world.employee) is None


# --- the job -----------------------------------------------------------------------------------

def test_job_opens_one_review_by_the_reporting_manager_idempotently(db, world):
    """CEO 2026-12-01: BU heads and partners review their direct reports only; everyone else is reviewed by their
    reporting manager."""
    _open(db, world)
    reviews = _reviews(db, world)
    assert {r.level: r.reviewer_user_id for r in reviews} == {"MANAGER": world.manager.UserID}
    for review in reviews:
        task = db.query(Task).filter(Task.id == review.task_id).one()
        assert task.assigned_to_user_id == review.reviewer_user_id
        assert task.link == f"/employees/{world.employee.id}?tab=performance&review={review.id}"
        assert review.status == "PENDING" and review.due_date == review.period_end
    _open(db, world)
    assert len(_reviews(db, world)) == 1


@pytest.mark.parametrize("leader", ["bu_head", "partner"])
def test_one_reviewer_is_one_touch_point(db, world, leader):
    """A BU head or partner who is also the reporting manager holds the monthly touch point, not a second one."""
    world.employee.reporting_manager_user_id = getattr(world, leader).UserID
    db.commit()
    _open(db, world)
    assert {r.level: r.reviewer_user_id for r in _reviews(db, world)} == {"MANAGER": getattr(world, leader).UserID}


def test_a_review_by_someone_who_is_not_the_manager_is_withdrawn(db, world):
    """Reviews opened before the rule (a BU head reviewing everyone in the BU) are cancelled with their tasks."""
    stray = PerformanceReview(tenant_id=1, employee_id=world.employee.id, level="BU_HEAD",
                              reviewer_user_id=world.bu_head.UserID, period_start=date(2026, 1, 1),
                              period_end=date(2026, 1, 31), due_date=date(2026, 1, 31), status="PENDING")
    db.add(stray)
    db.commit()
    result = _open(db, world)
    assert result["withdrawn"] == 1 and db.get(PerformanceReview, stray.id).status == "CANCELLED"


@pytest.mark.parametrize("status", ["PRE_JOINING", "NOTICE_PERIOD", "EXITED"])
def test_people_not_reviewed(db, world, status):
    world.employee.status = status
    db.commit()
    _open(db, world)
    assert _reviews(db, world) == []


def test_serving_notice_cancels_open_reviews_and_their_tasks(db, world):
    _open(db, world)
    world.employee.status = "NOTICE_PERIOD"
    db.commit()
    _open(db, world)
    reviews = _reviews(db, world)
    assert {r.status for r in reviews} == {"CANCELLED"}
    assert {t.status for t in db.query(Task).filter(Task.id.in_([r.task_id for r in reviews]))} == {"COMPLETED"}


def test_reviews_past_due_are_missed_and_the_next_period_opens(db, world):
    _open(db, world)
    _open(db, world, today=date(2026, 2, 2))
    manager_reviews = _reviews(db, world, level="MANAGER")
    assert [(r.period_start, r.status) for r in manager_reviews] == [
        (date(2026, 1, 1), "MISSED"), (date(2026, 2, 1), "PENDING")]


def test_the_bu_head_and_partner_review_only_their_reporting_tree(db, world):
    """The BU head (every 2 months) and the partner (quarterly) review the employee only when they are above them
    in the org chart; otherwise only the reporting manager does (never BU- or org-wide)."""
    _open(db, world)
    assert {r.level for r in _reviews(db, world)} == {"MANAGER"}
    manager_row = factories.employee(db, wros_user_id=world.bu_head.UserID, first_name="Hari", last_name="Head",
                                     status="ALLOCATED", joining_date=date(2024, 1, 1),
                                     reporting_manager_user_id=world.partner.UserID)
    db.query(perf.Employee).filter(perf.Employee.wros_user_id == world.manager.UserID).update(
        {"reporting_manager_user_id": world.bu_head.UserID})
    db.commit()
    assert manager_row is not None
    plan = {level: reviewer.UserID for level, reviewer in perf.review_plan(db, world.employee)}
    assert plan == {"MANAGER": world.manager.UserID, "BU_HEAD": world.bu_head.UserID, "PARTNER": world.partner.UserID}


def test_a_booking_failure_is_recorded_and_tried_again_next_run(db, world, monkeypatch):
    """#741 / #776: Flash proposes; Outlook is asked only once both have accepted. A refusal there is raised, the
    proposal is kept, and accepting again tries the booking once more."""
    calls = []

    def fail(**kw):
        calls.append(kw)
        raise performance_teams.GraphError("Booking the Teams meeting: HTTP 403 Access denied")

    monkeypatch.setattr(settings, "PERF_REVIEW_TEAMS_ENABLED", True)
    monkeypatch.setattr(performance_teams, "book_meeting", fail)
    _open(db, world, today=date(2026, 1, 29))  # 2 days before the 31 Jan due date
    review = _reviews(db, world, level="MANAGER")[0]
    assert calls == [] and review.proposed_start is not None and review.status == "PENDING"
    pair = meetings.pair_for(db, review)
    meetings.respond(db, pair, world.me, accept=True)  # the employee accepts
    with pytest.raises(performance_teams.GraphError):
        meetings.respond(db, pair, world.manager, accept=True)  # the reviewer accepts: Outlook refuses
    assert len(calls) == 1 and review.proposed_start is not None
    with pytest.raises(performance_teams.GraphError):
        meetings.respond(db, pair, world.manager, accept=True)  # accepting again tries once more
    assert len(calls) == 2


def _scheduled(db, world):
    review = _reviews(db, world, level="MANAGER")[0]
    review.meeting_join_url = "https://teams.example/join/1"
    review.meeting_start = datetime(2026, 1, 21, 11, 0)
    review.meeting_end = datetime(2026, 1, 21, 12, 0)
    review.status = "SCHEDULED"
    db.commit()
    return review


def test_recording_is_pulled_from_teams_after_the_meeting(db, world, monkeypatch, tmp_path):
    _open(db, world)
    review = _scheduled(db, world)
    monkeypatch.setattr(settings, "PERF_REVIEW_FETCH_RECORDINGS", True)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(performance_teams, "fetch_occurrence_recording", lambda url, s, e, max_bytes: b"video-bytes")
    monkeypatch.setattr(performance_teams, "fetch_occurrence_transcript", lambda url, s, e: "We agreed three goals.")
    perf.run_performance_reviews(db, today=date(2026, 1, 22), now=datetime(2026, 1, 22, 9, 0))
    db.refresh(review)
    assert review.recording_source == "TEAMS" and review.transcript_text == "We agreed three goals."
    with open(review.recording_path, "rb") as handle:
        assert handle.read() == b"video-bytes"


@pytest.mark.parametrize("outcome, message", [
    (None, "Teams has no recording for this meeting yet"),
    (performance_teams.GraphError("Listing the meeting recordings: HTTP 403 denied"), "HTTP 403 denied"),
])
def test_recording_fetch_problems_are_recorded(db, world, monkeypatch, tmp_path, outcome, message):
    _open(db, world)
    review = _scheduled(db, world)

    def fetch(url, start, end, max_bytes):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(settings, "PERF_REVIEW_FETCH_RECORDINGS", True)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(performance_teams, "fetch_occurrence_recording", fetch)
    monkeypatch.setattr(performance_teams, "fetch_occurrence_transcript", lambda url, s, e: None)
    perf.run_performance_reviews(db, today=date(2026, 1, 22), now=datetime(2026, 1, 22, 9, 0))
    db.refresh(review)
    assert review.recording_path is None and message in review.recording_fetch_error


# --- reviews: writing and who sees them ----------------------------------------------------------

def _seen(api, user, world):
    response = api.get(user, f"/api/v1/performance/employees/{world.employee.id}")
    assert response.status_code == 200, response.text
    return response.json()


def test_chain_and_hr_see_reviews_peers_do_not(db, api, world):
    _open(db, world)
    # one review (the reporting manager's); the whole chain, the partner included, reads it
    assert len(_seen(api, world.manager, world)["reviews"]) == 1
    assert len(_seen(api, world.partner, world)["reviews"]) == 1
    assert len(_seen(api, world.hr, world)["reviews"]) == 1
    assert _seen(api, world.peer, world)["reviews"] == []
    assert api.get(world.me, "/api/v1/performance/me").json()["reviews"] == []


def test_reviewer_writes_and_completes_and_the_employee_sees_only_what_is_shared(db, api, world):
    _open(db, world)
    manager_review = _reviews(db, world, level="MANAGER")[0]
    url = f"/api/v1/performance/reviews/{manager_review.id}"
    assert api.put(world.peer, url, json={"summary": "x"}).status_code == 403
    assert api.put(world.manager, url, json={"rating": 9}).status_code == 400
    assert api.put(world.manager, url, json={"summary": "Good fortnight", "complete": True}).status_code == 400
    saved = api.put(world.manager, url, json={"rating": 4, "summary": "Good fortnight", "goals": "Lead a demo",
                                               "visibility": "EMPLOYEE_AND_CHAIN"})
    assert saved.status_code == 200 and saved.json()["status"] == "PENDING"
    assert api.get(world.me, "/api/v1/performance/me").json()["reviews"] == []  # not until completed
    done = api.put(world.manager, url, json={"complete": True})
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "COMPLETED"
    assert db.query(Task).filter(Task.id == manager_review.task_id).one().status == "COMPLETED"
    assert api.put(world.manager, url, json={"summary": "changed"}).status_code == 400  # final
    # a review the reviewer keeps to the chain is never shown to the employee
    db.query(perf.Employee).filter(perf.Employee.wros_user_id == world.manager.UserID).update(
        {"reporting_manager_user_id": world.partner.UserID})  # the partner is now in the reporting tree
    db.commit()
    _open(db, world)
    bu_review = _reviews(db, world, level="PARTNER")[0]
    api.put(world.partner, f"/api/v1/performance/reviews/{bu_review.id}",
            json={"rating": 3, "summary": "Chain only", "visibility": "CHAIN_ONLY", "complete": True})
    mine = api.get(world.me, "/api/v1/performance/me").json()
    assert [r["summary"] for r in mine["reviews"]] == ["Good fortnight"]


def test_reviews_i_owe_are_listed_on_my_performance(db, api, world):
    _open(db, world)
    owed = api.get(world.manager, "/api/v1/performance/me").json()
    assert [(r["employee_id"], r["employee_name"], r["level_label"]) for r in owed["to_review"]] == [
        (world.employee.id, "Asha Rao", "Reporting manager")]


# --- peer feedback and notes -------------------------------------------------------------------

def test_praise_for_all_feedback_for_the_chain_and_the_anonymous_author_for_hr_only(db, api, world):
    url = f"/api/v1/performance/employees/{world.employee.id}/feedback"
    assert api.post(world.peer, url, json={"kind": "PRAISE", "body": "Great demo!"}).status_code == 201
    assert api.post(world.peer, url, json={"kind": "FEEDBACK", "body": "Share updates earlier",
                                           "anonymous": True}).status_code == 201
    assert api.post(world.me, url, json={"kind": "PRAISE", "body": "Me!"}).status_code == 400
    assert api.post(world.peer, url, json={"kind": "GOSSIP", "body": "nope"}).status_code == 400

    def authors(user):
        data = _seen(api, user, world) if user is not world.me else api.get(user, "/api/v1/performance/me").json()
        return {item["kind"]: item["author_name"] for item in data["feedback"]}

    assert authors(world.peer2) == {"PRAISE": "Pia Peer"}  # another peer: praise only
    assert authors(world.me) == {"PRAISE": "Pia Peer", "FEEDBACK": None}
    assert authors(world.manager) == {"PRAISE": "Pia Peer", "FEEDBACK": None}
    assert authors(world.hr) == {"PRAISE": "Pia Peer", "FEEDBACK": "Pia Peer"}
    assert authors(world.peer) == {"PRAISE": "Pia Peer", "FEEDBACK": "Pia Peer"}  # the author


def test_internal_notes_are_for_the_chain_and_hr(db, api, world):
    url = f"/api/v1/performance/employees/{world.employee.id}/notes"
    assert api.post(world.manager, url, json={"body": "Discussed workload"}).status_code == 201
    assert api.post(world.peer, url, json={"body": "Not mine to write"}).status_code == 403
    assert [n["body"] for n in _seen(api, world.hr, world)["notes"]] == ["Discussed workload"]
    assert _seen(api, world.peer, world)["notes"] == []
    assert api.get(world.me, "/api/v1/performance/me").json()["notes"] == []


def test_colleagues_list_excludes_me(db, api, world):
    names = [c["name"] for c in api.get(world.me, "/api/v1/performance/colleagues").json()["colleagues"]]
    assert "Asha Rao" not in names and "Mira Manager" in names


# --- recordings --------------------------------------------------------------------------------

def test_recording_upload_link_and_access_checked_download(db, api, world, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    _open(db, world)
    review = _reviews(db, world, level="MANAGER")[0]
    base = f"/api/v1/performance/reviews/{review.id}"
    assert api.post(world.manager, f"{base}/recording",
                    files={"file": ("notes.txt", b"hello", "text/plain")}).status_code == 400
    assert api.post(world.peer, f"{base}/recording",
                    files={"file": ("s.mp4", b"video", "video/mp4")}).status_code == 403
    monkeypatch.setattr(settings, "PERF_REVIEW_RECORDING_MAX_BYTES", 3)
    assert api.post(world.manager, f"{base}/recording",
                    files={"file": ("s.mp4", b"video", "video/mp4")}).status_code == 400
    monkeypatch.setattr(settings, "PERF_REVIEW_RECORDING_MAX_BYTES", 1024)
    assert api.post(world.manager, f"{base}/recording",
                    files={"file": ("s.mp4", b"video", "video/mp4")}).status_code == 200
    assert api.get(world.manager, f"{base}/recording").content == b"video"
    assert api.get(world.me, f"{base}/recording").status_code == 404  # not shared with them
    assert api.get(world.peer, f"{base}/recording").status_code == 404
    assert api.put(world.manager, f"{base}/recording-link", json={"url": "http://x"}).status_code == 400
    linked = api.put(world.manager, f"{base}/recording-link", json={"url": "https://stream.example/rec/1"})
    assert linked.status_code == 200 and linked.json()["recording_source"] == "LINK"


def test_my_performance_works_without_an_employee_record(db, api, world):
    world.employee.reporting_manager_user_id = world.bu_head.UserID  # a direct report of the BU head
    db.commit()
    _open(db, world)
    owed = api.get(world.bu_head, "/api/v1/performance/me")
    assert owed.status_code == 200, owed.text
    data = owed.json()
    assert data["employee_id"] is None and data["reviews"] == []
    assert [r["level_label"] for r in data["to_review"]] == ["Reporting manager"]


# --- #741: meetings that were booked but lost, retried bookings, and a one-off at a free time ------------------

def test_a_failed_recording_switch_keeps_the_booked_meeting(monkeypatch):
    def refuse(join_url):
        raise performance_teams.GraphError("Finding the Teams meeting: HTTP 400 not a valid GUID")

    monkeypatch.setattr(performance_teams, "_online_meeting_id", refuse)
    assert "GUID" in _REAL_RECORD_AND_TRANSCRIBE("https://teams.example/join/1")  # reported, not raised


def test_the_meeting_lookup_uses_the_mailbox_account_id(monkeypatch):
    calls = []

    class Reply:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    def get(url, headers=None, params=None, timeout=None):
        calls.append(url)
        return Reply({"id": "0000-guid"} if url.endswith("?$select=id") else {"value": [{"id": "m1"}]})

    monkeypatch.setattr(performance_teams, "_headers", lambda: {})
    monkeypatch.setattr(performance_teams.requests, "get", get)
    performance_teams._organizer_ids.clear()
    assert performance_teams._online_meeting_id("https://teams.example/join/1") == "m1"
    assert calls[-1].endswith("/users/0000-guid/onlineMeetings")




# --- #755: review meetings in both people's working hours, both calendars checked, spread out --------------------

from app.models.employee import Employee  # noqa: E402
from app.models.work_hours import WorkHoursRule  # noqa: E402
from app.services import review_meeting_service as meetings  # noqa: E402

BOOKED = []


@pytest.fixture
def teams(db, monkeypatch):
    """Microsoft faked: bookings, moves and cancels recorded; every country's working hours seeded."""
    from app.core.db_contract import WORK_HOURS_RULES

    have = {r.country_code for r in db.query(WorkHoursRule).filter_by(tenant_id=1)}
    for code, zone, start, end in WORK_HOURS_RULES:
        if code not in have:
            db.add(WorkHoursRule(tenant_id=1, country_code=code, timezone=zone, start_time=start, end_time=end))
    db.commit()
    calls = SimpleNamespace(booked=[], moved=[], cancelled=[])
    monkeypatch.setattr(settings, "PERF_REVIEW_TEAMS_ENABLED", True)
    monkeypatch.setattr(performance_teams, "book_meeting", lambda **kw: calls.booked.append(kw) or (
        f"event-{len(calls.booked)}", f"https://teams.example/join/{len(calls.booked)}"))
    monkeypatch.setattr(performance_teams, "update_meeting", lambda event_id, **kw: calls.moved.append((event_id, kw)))
    monkeypatch.setattr(performance_teams, "cancel_meeting", lambda event_id, note: calls.cancelled.append(event_id))
    return calls


def _company(db, country):
    company = Location(tenant_id=1, name=f"co-{factories.uid()}", country=country)
    db.add(company)
    db.flush()
    return company


def _place(db, world, manager_country, employee_country):
    manager_row = db.query(Employee).filter(Employee.wros_user_id == world.manager.UserID).one()
    manager_row.company_id = _company(db, manager_country).id
    world.employee.company_id = _company(db, employee_country).id
    db.commit()


def _pair(db, world, today=date(2026, 1, 29)):
    _open(db, world, today=today) if not _reviews(db, world, level="MANAGER") else None
    return meetings.pair_for(db, _reviews(db, world, level="MANAGER")[-1])


def test_working_hours_come_from_where_each_person_works(db, world, teams):
    _place(db, world, "USA", "India")
    pair = _pair(db, world)
    reviewer, employee = meetings._hours_pair(db, pair)
    assert (reviewer.zone, reviewer.start, reviewer.end) == ("America/New_York", time(8), time(17))
    assert (employee.zone, employee.start, employee.end) == ("Asia/Kolkata", time(13), time(22))


def test_an_india_us_pair_meets_only_in_the_overlap(db, world, teams):
    """CEO: IST 1-10 PM and US 8-5 Eastern: the common time is 8:00-11:30 Eastern (18:30-22:00 IST)."""
    _place(db, world, "USA", "India")
    pair = _pair(db, world)
    times = meetings.find_times(db, pair, now=datetime(2026, 2, 2, 0, 0), count=5)
    assert len(times) == 5
    for start, end in times:
        assert time(13, 0) <= start.time() and end.time() <= time(16, 30), (start, end)  # UTC; EST is UTC-5 in Feb
        assert start.weekday() < 5


def test_a_same_country_pair_meets_in_their_own_hours(db, world, teams):
    _place(db, world, "India", "India")
    pair = _pair(db, world)
    for start, end in meetings.find_times(db, pair, now=datetime(2026, 2, 2, 0, 0), count=3):
        assert time(7, 30) <= start.time() and end.time() <= time(16, 30)  # 13:00-22:00 IST in UTC


def test_outlook_busy_times_are_avoided_and_an_unreadable_calendar_books_nothing(db, world, teams):
    _place(db, world, "India", "India")
    pair = _pair(db, world)
    now = datetime(2026, 2, 2, 0, 0)
    first = meetings.find_times(db, pair, now=now, count=1, one_per_day=False)[0]
    busy = lambda email, s, e: [(first[0], first[0] + timedelta(hours=2))]  # noqa: E731
    later = meetings.find_times(db, pair, now=now, count=1, one_per_day=False, graph_call=busy)[0]
    assert later[0] >= first[0] + timedelta(hours=2)

    def down(email, s, e):
        raise RuntimeError("HTTP 403")

    with pytest.raises(meetings.CalendarUnreadable):
        meetings.find_times(db, pair, now=now, graph_call=down)


def test_a_managers_reviews_are_spread_out_never_at_once(db, world, teams, monkeypatch):
    """CEO: "all the reporting manager tasks are for the same day and time, it has to be round robin". Times are
    proposed (#776), and a proposal holds its time for the others."""
    _place(db, world, "India", "India")
    for n in range(4):
        factories.employee(db, wros_user_id=factories.user(db).UserID, first_name=f"Report{n}", last_name="X",
                           status="BENCH", joining_date=JOINED, company_id=world.employee.company_id,
                           reporting_manager_user_id=world.manager.UserID)
    db.commit()
    _open(db, world, today=date(2026, 1, 29))
    starts = sorted(r.proposed_start for r in db.query(PerformanceReview).filter_by(
        reviewer_user_id=world.manager.UserID).filter(PerformanceReview.proposed_start.isnot(None)))
    assert len(starts) == 5 and teams.booked == []  # proposed, nothing put in Outlook yet
    assert len(set(starts)) == 5  # never two at once
    per_day = {}
    for start in starts:  # the cap is on the reviewer's own day (the Indian day, not UTC)
        local = (start.replace(tzinfo=timezone.utc)).astimezone(ZoneInfo("Asia/Kolkata")).date()
        per_day[local] = per_day.get(local, 0) + 1
    assert max(per_day.values()) <= settings.PERF_REVIEW_MAX_PER_DAY


def test_one_meeting_per_pair_covers_older_missed_reviews(db, world, teams):
    _place(db, world, "India", "India")
    settings_off = settings.PERF_REVIEW_TEAMS_ENABLED
    settings.PERF_REVIEW_TEAMS_ENABLED = False
    try:
        _open(db, world, today=date(2026, 1, 20))
        _open(db, world, today=date(2026, 2, 2))
        _open(db, world, today=date(2026, 3, 2))  # January and February missed, March open
    finally:
        settings.PERF_REVIEW_TEAMS_ENABLED = settings_off
    _open(db, world, today=date(2026, 3, 2))
    reviews = _reviews(db, world, level="MANAGER")
    booked = [r for r in reviews if r.meeting_start]
    assert len(booked) == 0 and teams.booked == []  # proposed only (#776)
    proposed = [r for r in reviews if r.proposed_start]
    assert len(proposed) == 1 and proposed[0].period_start == max(r.period_start for r in reviews)
    assert all("Covered by" in r.meeting_note for r in reviews if r.period_start != proposed[0].period_start)


def _book_body(start, **extra):
    return {"start": start.isoformat() + "Z", "minutes": 30, **extra}


def test_the_reviewer_reschedules_changes_and_cancels_in_the_app(db, api, world, teams):
    _place(db, world, "India", "India")
    _open(db, world, today=date(2026, 1, 29))
    review = _reviews(db, world, level="MANAGER")[0]
    assert review.status == "PENDING" and review.proposed_start is not None and teams.booked == []
    url = f"/api/v1/performance/reviews/{review.id}/meeting"
    future = datetime.utcnow() + timedelta(days=7)
    good = datetime.combine(future.date() + timedelta(days=(7 - future.weekday()) % 7), time(9, 0))  # a Monday 14:30 IST

    response = api.post(world.peer, url, json=_book_body(good))
    assert response.status_code == 403
    times = api.get(world.manager, f"{url}/times").json()
    assert times["times"] and "Asia/Kolkata" in times["employee_hours"]

    night = datetime.combine(good.date(), time(20, 0))  # 01:30 IST: nobody works then
    response = api.post(world.manager, url, json=_book_body(night))
    assert response.status_code == 409 and any("works 13:00-22:00" in b for b in response.json()["detail"]["blockers"])

    # #776: the reviewer's time is a proposal; Outlook is asked only once the employee accepts too
    response = api.post(world.manager, url, json=_book_body(good, minutes=45, note="Bring your goals"))
    assert response.status_code == 200, response.text
    assert teams.booked == [] and teams.moved == []
    db.expire_all()
    assert review.proposed_start == good.replace(tzinfo=None) and review.meeting_start is None
    response = api.post(world.peer, f"{url}/respond", json={"accept": True})
    assert response.status_code == 403  # a peer cannot answer for either person
    response = api.post(world.me, f"{url}/respond", json={"accept": True})
    assert response.status_code == 200, response.text
    db.expire_all()
    assert len(teams.booked) == 1 and review.status == "SCHEDULED"
    assert (review.meeting_end - review.meeting_start) == timedelta(minutes=45)
    assert review.proposed_start is None

    response = api.post(world.hr, f"{url}/cancel", json={"reason": "On leave that week"})
    assert response.status_code == 200, response.text
    db.expire_all()
    assert teams.cancelled == ["event-1"] and review.meeting_start is None and review.status != "SCHEDULED"
    assert review.meeting_cancelled_by == world.hr.UserID and "On leave" in review.meeting_note
    _open(db, world, today=date(2026, 1, 30))
    db.expire_all()
    assert review.meeting_start is None and review.proposed_start is None  # a person's cancel is not undone by the job

    response = api.post(world.manager, url, json=_book_body(night, anyway=True))
    assert response.status_code == 200, response.text  # proposed anyway, the problems having been shown
    response = api.post(world.me, f"{url}/respond", json={"accept": False})
    assert response.status_code == 200, response.text
    db.expire_all()
    assert review.proposed_start is None and review.meeting_start is None and "Declined" in review.meeting_note
    assert len(teams.booked) == 1  # a decline puts nothing in Outlook
