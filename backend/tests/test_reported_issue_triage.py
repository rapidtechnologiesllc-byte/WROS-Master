"""Automatic triage of reported issues (2026-12-04: a report was not checked for being a real bug, had no root cause on
the ticket and no steps to fix it). A report is checked against what failed for its reporter (the server's error_log
and the failed calls the browser sends) and the ticket gets a verdict, root cause, fix steps, evidence and a fix brief."""
import json
from datetime import datetime, timedelta
from unittest.mock import patch

from app.models.error_log import ErrorLog
from app.services import error_log_service
from app.services import reported_issue_service as issues
from app.services import reported_issue_triage_service as triage
from tests import factories as f

STACK = '''Traceback (most recent call last):
  File "/usr/lib/python3.12/site-packages/starlette/routing.py", line 70, in app
    response = await func(request)
  File "/home/HRMS/WROS-Master/backend/app/api/v1/endpoints/jobs/crud.py", line 212, in update_job
    job.title = payload["title"]
  File "/home/HRMS/WROS-Master/backend/app/services/job_service.py", line 88, in apply_title
    return client.name.strip()
AttributeError: 'NoneType' object has no attribute 'name'
'''


def _report(db, user, description="Saving the job fails", failures=None, page="/jobs/JOB-123456", **kw):
    return issues.report(db, user, screen="Jobs", description=description, severity="HIGH", blocking=False,
                         client_context={"page_url": page, "recent_failures": failures or []}, **kw)


def _server_error(db, user, *, path="/api/v1/jobs/JOB-123456", status=500, stack=STACK, minutes_ago=5):
    row = ErrorLog(error_type="AttributeError" if status >= 500 else f"HTTP {status}",
                   severity="ERROR" if status >= 500 else "INFO",
                   message="'NoneType' object has no attribute 'name'" if status >= 500 else '{"detail":"refused"}',
                   stack_trace=stack if status >= 500 else None, user_id=user.UserID, request_method="PUT",
                   request_path=path, status_code=status, tenant_id=user.tenant_id,
                   created_at=datetime.utcnow() - timedelta(minutes=minutes_ago))
    db.add(row)
    db.flush()
    return row


def test_a_server_error_confirms_the_bug_with_the_failing_line_and_fix_steps(db):
    reporter = f.user(db, UserName="Asha Rao")
    _server_error(db, reporter)
    issue = triage.triage(db, _report(db, reporter))
    assert issue.triage_verdict == "CONFIRMED_BUG" and issue.triage_confidence == "HIGH"
    assert "backend/app/services/job_service.py:88 in apply_title()" in issue.root_cause
    assert "PUT /api/v1/jobs/JOB-123456" in issue.root_cause and "record that is not there" in issue.root_cause
    steps = triage.fix_steps_of(issue)
    assert steps[0].startswith("Reproduce: as Asha Rao") and "job_service.py line 88" in steps[1]
    assert any("regression test" in s for s in steps) and "Fixed" in steps[-1]
    assert issue.failure_signature == "500 PUT /api/v1/jobs/{id} AttributeError@job_service.py:88"
    thread = issues.comments(db, issue.id)
    assert thread[-1].body.startswith("Automatic triage: Confirmed bug (high confidence).")
    brief = triage.fix_brief(issue)
    assert issue.ticket in brief and "job_service.py" in brief and "Done when" in brief


def test_the_same_failure_reported_again_points_at_the_open_issue_and_its_assignee(db):
    first_reporter, second_reporter, dev = f.user(db), f.user(db), f.user(db)
    _server_error(db, first_reporter)
    first = triage.triage(db, _report(db, first_reporter))
    first.assignee_user_id = dev.UserID
    _server_error(db, second_reporter, path="/api/v1/jobs/JOB-999999")
    second = triage.triage(db, _report(db, second_reporter, page="/jobs/JOB-999999"))
    assert second.duplicate_of_id == first.id and second.assignee_user_id == dev.UserID
    assert f"Same failure as {first.ticket}" in issues.comments(db, second.id)[-1].body


def test_an_old_failure_is_not_evidence(db):
    reporter = f.user(db)
    _server_error(db, reporter, minutes_ago=60 * 5)
    issue = triage.triage(db, _report(db, reporter))
    assert issue.triage_verdict == "NEEDS_INFO"


def test_a_refused_access_is_a_decision_naming_the_permission_and_role(db):
    reporter = f.user(db, UserName="Ravi")
    failures = [{"at": datetime.utcnow().isoformat() + "Z", "method": "GET", "path": "/defects", "status": 403,
                 "message": "Forbidden", "screen": "/admin/system"}]
    issue = triage.triage(db, _report(db, reporter, failures=failures, page="/admin/system"))
    assert issue.triage_verdict == "ACCESS_DECISION"
    assert "error-logs.view" in issue.root_cause
    assert any("grant error-logs.view" in s for s in triage.fix_steps_of(issue))


def test_a_call_to_an_endpoint_that_does_not_exist_is_a_confirmed_bug(db):
    reporter = f.user(db)
    failures = [{"at": datetime.utcnow().isoformat() + "Z", "method": "GET", "path": "/no-such-endpoint/42",
                 "status": 404, "message": "Not Found"}]
    issue = triage.triage(db, _report(db, reporter, failures=failures))
    assert issue.triage_verdict == "CONFIRMED_BUG" and "does not exist" in issue.root_cause


def test_not_found_on_a_real_endpoint_is_a_missing_or_out_of_scope_record(db):
    reporter = f.user(db)
    failures = [{"at": datetime.utcnow().isoformat() + "Z", "method": "GET", "path": "/defects/mine/99999",
                 "status": 404, "message": "Reported issue not found"}]
    issue = triage.triage(db, _report(db, reporter, failures=failures))
    assert issue.triage_verdict == "CONFIRMED_BUG" and issue.triage_confidence == "MEDIUM"
    assert "defect_reporting.get_my_reported_issue" in issue.root_cause


def test_the_worst_failure_decides(db):
    reporter = f.user(db)
    now = datetime.utcnow().isoformat() + "Z"
    failures = [{"at": now, "method": "POST", "path": "/jobs", "status": 422, "message": "Title is required"},
                {"at": now, "method": "GET", "path": "/defects", "status": 403, "message": "Forbidden"}]
    issue = triage.triage(db, _report(db, reporter, failures=failures))
    assert issue.triage_verdict == "ACCESS_DECISION"
    assert len(triage.evidence_of(issue)["failures"]) == 2


def test_nothing_on_record_asks_the_reporter_for_steps_and_a_question_is_a_question(db):
    reporter = f.user(db)
    issue = triage.triage(db, _report(db, reporter, description="The margin looks wrong for Acme"))
    assert issue.triage_verdict == "NEEDS_INFO" and issue.failure_signature is None
    assert "exact steps" in issues.comments(db, issue.id)[-1].body
    question = triage.triage(db, _report(db, reporter, description="How do I add a second approver?"))
    assert question.triage_verdict == "QUESTION"


def test_retriage_replaces_the_previous_verdict_and_never_repeats_the_same_finding(db):
    reporter = f.user(db)
    issue = triage.triage(db, _report(db, reporter))
    assert issue.triage_verdict == "NEEDS_INFO"
    before = len(issues.comments(db, issue.id))
    triage.triage(db, issue)
    assert len(issues.comments(db, issue.id)) == before
    _server_error(db, reporter, minutes_ago=1)
    triage.triage(db, issue)
    assert issue.triage_verdict == "CONFIRMED_BUG"


def test_reporting_through_the_endpoint_triages_and_acknowledges_with_the_finding(db):
    from app.api.v1.endpoints import defect_reporting
    from app.schemas.defect import DefectReportRequest

    reporter = f.user(db)
    _server_error(db, reporter)
    with patch("app.services.staff_mail_service.queue_staff_email", return_value=True) as queue:
        result = defect_reporting.report_defect(
            DefectReportRequest(description="Saving the job fails", affected_screen="Jobs", severity="HIGH",
                                page_url="/jobs/JOB-123456"), db=db, current_user=reporter)
    assert result.triage_verdict == "CONFIRMED_BUG" and "job_service.py:88" in result.root_cause
    paragraphs = queue.call_args.kwargs["paragraphs"]
    assert "We checked it automatically: Confirmed bug." in paragraphs
    assert any(p.startswith("What we found:") for p in paragraphs)


def test_failed_requests_are_recorded_against_the_signed_in_person():
    assert error_log_service.should_record_request(500, None)
    assert error_log_service.should_record_request(403, "USR-1")
    assert not error_log_service.should_record_request(403, None)  # anonymous: scanners, not users
    assert not error_log_service.should_record_request(401, "USR-1")  # a sign-in, not a defect
    assert not error_log_service.should_record_request(400, "USR-1")


def test_a_recorded_failure_carries_user_path_status_and_stack(db):
    user = f.user(db)

    class _Shared:  # the test session, not closed by the recorder
        def __getattr__(self, name):
            return (lambda: None) if name == "close" else getattr(db, name)

    try:
        raise KeyError("title")
    except KeyError as exc:
        with patch("app.core.database.SessionLocal", return_value=_Shared()):
            error_log_service.record_request_failure(method="PUT", path="/api/v1/jobs/J1", status_code=500,
                                                     user_id=user.UserID, message="KeyError: 'title'", exc=exc)
    row = db.query(ErrorLog).filter(ErrorLog.user_id == user.UserID).one()
    assert (row.request_method, row.request_path, row.status_code, row.error_type) == ("PUT", "/api/v1/jobs/J1", 500,
                                                                                      "KeyError")
    assert "KeyError" in row.stack_trace and json.loads(row.request_context)["status"] == 500


def test_ids_in_paths_do_not_split_the_same_failure():
    assert triage.normalized_path("/jobs/JOB-1234/notes?x=1") == "/api/v1/jobs/{id}/notes"
    assert triage.normalized_path("/api/v1/candidates/42") == "/api/v1/candidates/{id}"
    assert triage.normalized_path("/api/v1/hr/me") == "/api/v1/hr/me"


def test_the_middleware_records_failures_and_hands_back_the_same_response():
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.testclient import TestClient
    from starlette.middleware.base import BaseHTTPMiddleware

    from app.middleware.auth_middleware import RequestLoggingMiddleware

    app = FastAPI()

    @app.get("/refused")
    def refused():
        raise HTTPException(status_code=422, detail="Title is required")

    @app.get("/fine")
    def fine():
        return {"ok": True}

    @app.get("/broken")
    def broken():
        raise KeyError("title")

    class _SignedIn(BaseHTTPMiddleware):  # stands in for AuthenticationMiddleware (outermost)
        async def dispatch(self, request: Request, call_next):
            request.state.user_id = "USR-42"
            return await call_next(request)

    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(_SignedIn)
    with patch("app.services.error_log_service.record_request_failure") as record:
        client = TestClient(app, raise_server_exceptions=False)
        refused_response = client.get("/refused")
        assert client.get("/fine").json() == {"ok": True}
        assert client.get("/broken").status_code == 500
    assert refused_response.status_code == 422 and refused_response.json() == {"detail": "Title is required"}
    calls = [c.kwargs for c in record.call_args_list]
    assert [(c["path"], c["status_code"], c["user_id"]) for c in calls] == [("/refused", 422, "USR-42"),
                                                                           ("/broken", 500, "USR-42")]
    assert "Title is required" in calls[0]["message"] and isinstance(calls[1]["exc"], KeyError)


def test_the_same_not_found_answer_behind_different_reports_does_not_merge_them(db):
    # production 2026-12-08: "No logged transcript for this interview." was behind #2, #3 and #4 and merged them
    reporter = f.user(db)
    not_found = [{"at": datetime.utcnow().isoformat() + "Z", "method": "GET", "path": "/interviews/12/transcript",
                  "status": 404, "message": '{"detail":"No logged transcript for this interview."}'}]
    first = triage.triage(db, _report(db, reporter, description="No time zone when scheduling", failures=not_found))
    second = triage.triage(db, _report(db, reporter, description="The brief comes too early", failures=not_found))
    assert first.failure_signature and second.failure_signature == first.failure_signature
    assert second.duplicate_of_id is None



def test_the_system_moves_a_live_fix_to_ready_for_retest_never_to_fixed():
    """prod-ops issue-fixed (2026-12-09): the system is not the reporter, so the reporter still confirms."""
    from types import SimpleNamespace

    from app.services import reported_issue_service as issues

    issue = SimpleNamespace(reported_by_user_id="U1")
    assert issues.is_reporter(issue, None) is False
    assert issues.is_reporter(issue, SimpleNamespace(UserID="U1")) is True



def test_the_system_can_move_a_reported_issue_to_ready_for_retest(monkeypatch):
    """prod-ops issue-fixed calls update() with no user (2026-12-10: it crashed on user.UserID)."""
    from types import SimpleNamespace

    from app.services import reported_issue_service as issues

    said = []
    monkeypatch.setattr(issues, "comment", lambda db, issue, user, body, kind="COMMENT": said.append((user, body)))
    db = SimpleNamespace(flush=lambda: None)
    issue = SimpleNamespace(reported_by_user_id="U1", status="IN_PROGRESS", resolution=None, resolved_at=None,
                            resolved_by_user_id=None)
    issues.update(db, issue, None, status="FIXED", resolution="Live since release PR #634")
    assert issue.status == "READY_FOR_RETEST" and issue.resolved_by_user_id is None and issue.resolved_at
    assert said[0][0] is None and "READY_FOR_RETEST" in said[0][1]
