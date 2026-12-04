"""Reported issues (CEO 2026-11-27): every report from the app is tracked in HRMS until it is fixed, laid out like an
issue log with comments; the reports written to the old DEFECTS_LOG.md file are brought in once."""
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.models.reported_issue import ReportedIssue
from app.services import reported_issue_service as issues
from tests import factories as f


def test_a_report_is_tracked_with_summary_and_blocking_means_critical(db):
    reporter = f.user(db, UserName="Asha Rao")
    issue = issues.report(db, reporter, screen="Candidates", description="Schedule button does nothing\nsteps...",
                          severity="LOW", blocking=True)
    assert issue.status == "OPEN" and issue.severity == "CRITICAL" and issue.blocking
    assert issue.summary == "Schedule button does nothing" and issue.reporter_name == "Asha Rao"
    assert issue.reference == issue.ticket == f"#{issue.id}" and issue.legacy_reference is None
    with pytest.raises(issues.IssueRefused):
        issues.report(db, reporter, screen="Candidates", description="  ", severity="LOW", blocking=False)


def test_open_blocking_issues_come_first(db):
    user = f.user(db)
    low = issues.report(db, user, screen="Jobs", description="typo", severity="LOW", blocking=False)
    blocking = issues.report(db, user, screen="Jobs", description="cannot save", severity="MEDIUM", blocking=True)
    fixed = issues.report(db, user, screen="Jobs", description="old", severity="CRITICAL", blocking=False)
    issues.update(db, fixed, user, status="FIXED", resolution="PR #1")
    order = [i.id for i in issues.list_issues(db, user.tenant_id) if i.id in (low.id, blocking.id, fixed.id)]
    assert order == [blocking.id, low.id, fixed.id]


def test_status_changes_need_a_resolution_to_close_and_are_written_to_the_thread(db):
    user = f.user(db, UserName="Fixer")
    assignee = f.user(db, UserName="Dev One")
    issue = issues.report(db, user, screen="P&L", description="totals wrong", severity="HIGH", blocking=False)
    with pytest.raises(issues.IssueRefused):
        issues.update(db, issue, user, status="FIXED", resolution=None)
    issues.assign(db, issue, user, assignee.UserID)
    issues.comment(db, issue, user, "Reproduced on the CEO dashboard")
    issues.update(db, issue, user, status="FIXED", resolution="Fixed in PR #584")
    thread = issues.comments(db, issue.id)
    assert [c.kind for c in thread] == ["CHANGE", "COMMENT", "CHANGE"]
    assert "Dev One" in thread[0].body and "OPEN -> FIXED" in thread[2].body
    assert issue.resolved_by_user_id == user.UserID and issue.resolved_at is not None
    issues.update(db, issue, user, status="OPEN", resolution=None)  # reopened
    assert issue.resolved_at is None


def test_the_old_log_file_is_imported_once(db, tmp_path):
    log = tmp_path / "DEFECTS_LOG.md"
    log.write_text("""# Defect Reports - Production

## [DEFECT-2026-11-20T101500] CRITICAL - Candidates

**Reporter:** Nobody (nobody@nowhere.test)
**Timestamp:** 2026-11-20T10:15:00.123456
**Severity:** CRITICAL
**Blocking Production Function:** Yes
**Screen:** Candidates

**Description:**
Cannot schedule interviews at all

**Status:** OPEN
**Resolution:** Pending review

---
""", encoding="utf-8")
    assert issues.import_legacy_log(db, str(log)) == 1
    assert issues.import_legacy_log(db, str(log)) == 0
    row = db.query(ReportedIssue).filter(ReportedIssue.reference == "DEFECT-2026-11-20T101500").one()
    assert row.ticket == f"#{row.id}" and row.legacy_reference == "DEFECT-2026-11-20T101500"
    assert issues.find_by_ticket(db, "101500") == [row]  # the end of the old reference
    assert issues.find_by_ticket(db, f"#{row.id}") == [row]
    assert row.blocking and row.severity == "CRITICAL" and row.summary == "Cannot schedule interviews at all"
    assert row.screen == "Candidates" and row.reporter_name == "Nobody"


def test_any_signed_in_person_may_report_but_only_error_log_viewers_see_the_log():
    """CEO 2026-11-27: the Report button is on every screen; reports needed error-logs create (administrators only)
    and staff reports were refused."""
    from app.api.v1.endpoints import defect_reporting
    from app.core.route_security_audit import _iter_leaf_routes

    deps = {}
    for route in _iter_leaf_routes(defect_reporting.router.routes):
        for dep in route.dependant.dependencies:
            closure = getattr(dep.call, "__closure__", None) or ()
            values = [c.cell_contents for c in closure if isinstance(c.cell_contents, str)]
            deps.setdefault((route.path, tuple(sorted(route.methods))), []).extend(values)
    assert "my-tasks" in deps[("/defects/report", ("POST",))]
    assert "error-logs" in deps[("/defects", ("GET",))]


QUEUE = "app.services.staff_mail_service.queue_staff_email"


def _sent(mock):
    """(recipient id, subject, paragraphs, link) of each email queued."""
    return [(c.args[0].UserID, c.kwargs["subject"], c.kwargs["paragraphs"], c.kwargs["link_path"])
            for c in mock.call_args_list]


def test_the_reporter_is_acknowledged_with_the_ticket_id(db):
    """2026-12-03: a reporter got no acknowledgment and no ticket ID to quote."""
    from app.services.action_emails import reported_issues as emails

    reporter = f.user(db, UserName="Asha Rao")
    issue = issues.report(db, reporter, screen="Jobs", description="Save fails", severity="HIGH", blocking=False)
    with patch(QUEUE, return_value=True) as queue:
        assert emails.notify_reported(db, issue) == 1
    (to, subject, paragraphs, link), = _sent(queue)
    assert to == reporter.UserID and issue.ticket in subject
    assert any(f"Ticket number: {issue.ticket}" == p for p in paragraphs)
    assert link == f"/my-issues?issue={issue.id}"


def test_a_fix_by_someone_else_waits_for_the_reporters_retest_and_they_are_told(db):
    from app.services.action_emails import reported_issues as emails

    reporter, dev = f.user(db, UserName="Reporter"), f.user(db, UserName="Dev")
    issue = issues.report(db, reporter, screen="P&L", description="totals wrong", severity="HIGH", blocking=False)
    issues.update(db, issue, dev, status="IN_PROGRESS", resolution=None)
    with pytest.raises(issues.IssueRefused):
        issues.update(db, issue, dev, status="READY_FOR_RETEST", resolution=None)
    issues.update(db, issue, dev, status="FIXED", resolution="Fixed in PR #900")
    assert issue.status == "READY_FOR_RETEST" and issue.resolved_at is not None
    with patch(QUEUE, return_value=True) as queue:
        assert emails.notify_status(db, issue, previous="IN_PROGRESS", actor_id=dev.UserID) == 1
    (to, subject, paragraphs, _), = _sent(queue)
    assert to == reporter.UserID and "retest" in subject
    assert "What was done: Fixed in PR #900" in paragraphs


def test_only_the_reporter_retests_works_closes_and_still_broken_reopens(db):
    reporter, dev = f.user(db), f.user(db)
    issue = issues.report(db, reporter, screen="Jobs", description="x", severity="LOW", blocking=False)
    with pytest.raises(issues.IssueRefused):  # not waiting for a retest yet
        issues.retest(db, issue, reporter, passed=True, note=None)
    issues.update(db, issue, dev, status="FIXED", resolution="PR #1")
    with pytest.raises(issues.IssueRefused):
        issues.retest(db, issue, dev, passed=True, note=None)
    with pytest.raises(issues.IssueRefused):  # a reopen says what still fails
        issues.retest(db, issue, reporter, passed=False, note=" ")
    issues.retest(db, issue, reporter, passed=False, note="Still 500 on save")
    assert issue.status == "OPEN" and issue.resolved_at is None
    issues.update(db, issue, dev, status="FIXED", resolution="PR #2")
    issues.retest(db, issue, reporter, passed=True, note=None)
    assert issue.status == "FIXED"
    assert "still broken" in issues.comments(db, issue.id)[1].body


def test_reporter_fixing_their_own_issue_closes_it_directly(db):
    user = f.user(db)
    issue = issues.report(db, user, screen="Jobs", description="x", severity="LOW", blocking=False)
    issues.update(db, issue, user, status="FIXED", resolution="PR #3")
    assert issue.status == "FIXED"


def test_an_untested_fix_closes_itself_and_the_reporter_is_told(db):
    reporter, dev = f.user(db), f.user(db)
    stale = issues.report(db, reporter, screen="Jobs", description="old", severity="LOW", blocking=False)
    fresh = issues.report(db, reporter, screen="Jobs", description="new", severity="LOW", blocking=False)
    for issue in (stale, fresh):
        issues.update(db, issue, dev, status="FIXED", resolution="PR #4")
    stale.resolved_at = datetime.utcnow() - timedelta(days=30)
    db.flush()
    with patch(QUEUE, return_value=True) as queue:
        result = issues.run_retest_auto_close(db)
    assert result["closed"] >= 1 and stale.status == "FIXED" and fresh.status == "READY_FOR_RETEST"
    assert any(to == reporter.UserID and stale.ticket in subject for to, subject, _, _ in _sent(queue))


def test_comments_reach_the_other_side_never_the_author(db):
    from app.services.action_emails import reported_issues as emails

    reporter, dev, admin = f.user(db), f.user(db), f.user(db)
    issue = issues.report(db, reporter, screen="Jobs", description="x", severity="LOW", blocking=False)
    issues.assign(db, issue, admin, dev.UserID)
    with patch(QUEUE, return_value=True) as queue:
        emails.notify_comment(db, issue, author_id=reporter.UserID, body="more detail")
        emails.notify_comment(db, issue, author_id=dev.UserID, body="found it")
        emails.notify_assigned(db, issue, actor_id=admin.UserID)
    recipients = [to for to, _, _, _ in _sent(queue)]
    assert recipients == [dev.UserID, reporter.UserID, dev.UserID]


def test_my_issues_lists_only_mine_retest_first(db):
    me, other, dev = f.user(db), f.user(db), f.user(db)
    open_one = issues.report(db, me, screen="Jobs", description="a", severity="LOW", blocking=False)
    to_retest = issues.report(db, me, screen="Jobs", description="b", severity="LOW", blocking=False)
    issues.report(db, other, screen="Jobs", description="c", severity="LOW", blocking=False)
    issues.update(db, to_retest, dev, status="FIXED", resolution="PR #5")
    assert [i.id for i in issues.list_mine(db, me)] == [to_retest.id, open_one.id]


def test_the_reporters_own_routes_need_only_a_sign_in():
    from app.api.v1.endpoints import defect_reporting
    from app.core.route_security_audit import _iter_leaf_routes

    paths = [r.path for r in _iter_leaf_routes(defect_reporting.router.routes)]
    # /defects/mine must be matched before /defects/{issue_id}
    assert paths.index("/defects/mine") < paths.index("/defects/{issue_id}")
    for route in _iter_leaf_routes(defect_reporting.router.routes):
        if route.path.startswith("/defects/mine"):
            values = [c.cell_contents for dep in route.dependant.dependencies
                      for c in (getattr(dep.call, "__closure__", None) or ()) if isinstance(c.cell_contents, str)]
            assert "my-tasks" in values and "error-logs" not in values


def test_ticket_numbers_are_plain_numbers_and_digits_find_the_ticket(db):
    """CEO 2026-12-04: "make the defect# easier, go from #1 and so on"."""
    user = f.user(db)
    issue = issues.report(db, user, screen="Jobs", description="x", severity="LOW", blocking=False)
    assert issue.ticket == f"#{issue.id}"
    assert issues.find_by_ticket(db, issue.ticket) == [issue]
    assert issues.find_by_ticket(db, str(issue.id)) == [issue]
    assert issues.find_by_ticket(db, "#999999999") == []
