"""System > Background Jobs (CEO 2026-12-10, #672): any background job can be paused and resumed; a paused job does
not run at all (timesheet reminders while employee records are cleaned up)."""
from datetime import timedelta

from app.core.scheduled_jobs import ABOUT, JOBS
from app.models.scheduled_job_run import ScheduledJobRun
from tests.scope_fixtures import ApiClient, two_bu_world
from tests.test_scheduled_jobs_worker import CALLS, NOW, _job, _reset, _row, _run, db  # noqa: F401 -- fixtures


def test_a_paused_job_does_not_run_until_resumed(db):
    registry = {"a": _job("a", "ok_job")}
    db.add(ScheduledJobRun(name="a", run_count=0, consecutive_failures=0, paused_at=NOW, paused_by="CEO",
                           paused_reason="cleaning up employee records"))
    db.commit()
    assert _run(db, registry, "a") == {"a": "PAUSED"}
    assert CALLS == []
    row = _row(db, "a")
    row.paused_at = row.paused_by = row.paused_reason = None
    db.commit()
    assert _run(db, registry, "a", NOW + timedelta(minutes=1)) == {"a": "SUCCESS"}
    assert CALLS == ["ok"]


def test_every_job_is_described():
    assert set(JOBS) <= set(ABOUT)


def test_the_screen_lists_every_job_and_an_administrator_pauses_and_resumes_one(db):
    from app.models.tenant import Tenant

    if not db.get(Tenant, 1):
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    w = two_bu_world(db)
    api = ApiClient(db)
    try:
        listed = api.get(w.org_user, "/api/v1/system/background-jobs")
        assert listed.status_code == 200, listed.text
        names = [j["name"] for j in listed.json()["jobs"]]
        assert names[0] == "thunder" and set(JOBS) <= set(names)

        refused = api.post(w.org_user, "/api/v1/system/background-jobs/timesheet_reminders/pause", json={"reason": ""})
        assert refused.status_code == 422  # a pause says why
        paused = api.post(w.org_user, "/api/v1/system/background-jobs/timesheet_reminders/pause",
                          json={"reason": "cleaning up reporting managers"})
        assert paused.status_code == 200, paused.text
        row = _row(db, "timesheet_reminders")
        assert row.paused_at is not None and row.paused_reason == "cleaning up reporting managers" and row.paused_by
        shown = next(j for j in api.get(w.org_user, "/api/v1/system/background-jobs").json()["jobs"]
                     if j["name"] == "timesheet_reminders")
        assert shown["paused"] and shown["emails_people"]

        assert api.post(w.org_user, "/api/v1/system/background-jobs/timesheet_reminders/resume").status_code == 200
        assert _row(db, "timesheet_reminders").paused_at is None
        assert api.post(w.org_user, "/api/v1/system/background-jobs/nope/pause",
                        json={"reason": "why not"}).status_code == 404
    finally:
        api.close()
