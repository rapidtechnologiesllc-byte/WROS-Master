"""Automatic triage of a reported issue (2026-12-04: a report was not checked for being a real bug, no root cause was
written on the ticket and there were no steps to fix it).

The moment a report is logged, it is checked against what actually failed for its reporter:
  - the failed calls their browser sent with the report (method, path, status, message, screen), and
  - the failed requests the server recorded for them (error_log, with the stack trace of a server error),
in the two hours before the report. The most telling failure decides the verdict (TRIAGE_VERDICTS in the model):
a server error or a missing endpoint is a CONFIRMED_BUG, a refusal of access an ACCESS_DECISION, a refused input a
REFUSED_INPUT; nothing on record is NEEDS_INFO (the reporter is asked for steps) or a QUESTION. The ticket gets the
root cause (the failing endpoint, the exception and the line of code), numbered fix steps, the evidence, and a link to
an earlier open issue with the same failure. Rules only: production has no AI keys, and every step here must work
without one. A developer (or Claude Code) starts the fix from fix_brief(), which carries all of it."""
import functools
import inspect
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.reported_issue import CLOSED_STATUSES, ReportedIssue
from app.models.user import Users

logger = logging.getLogger(__name__)

EVIDENCE_WINDOW = timedelta(hours=2)  # how far before the report a failure still counts as its cause
AFTER_REPORT = timedelta(minutes=2)  # the report's own request lands just after created_at
REPORT_PATH = "/defects/report"

VERDICT_LABELS = {
    "CONFIRMED_BUG": "Confirmed bug",
    "ACCESS_DECISION": "Access refused: needs a decision",
    "REFUSED_INPUT": "Input refused by a rule",
    "NEEDS_INFO": "Needs steps from the reporter",
    "QUESTION": "Question, not a defect",
}

_FRAME = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<func>[\w<>]+)')
_QUESTION = re.compile(r"^\s*(how|where|what|why|can i|could i|is there|do i|does)\b", re.IGNORECASE)

# what an exception means and what fixes it: (pattern on "Type: message", meaning, fix step)
_CAUSES = (
    (r"UndefinedColumn|UndefinedTable|column .* does not exist|relation .* does not exist",
     "the database is missing a column or table the code expects: a schema change did not reach this database",
     "Add the missing column or table as an idempotent step in db_contract._run_schema_migrations (ADD COLUMN IF "
     "NOT EXISTS), restart, and check the startup log shows it applied"),
    (r"UniqueViolation|duplicate key", "a write broke a uniqueness rule: the record already exists",
     "Check for the existing record before writing and answer 409 with a message that names it, instead of a 500"),
    (r"ForeignKeyViolation|violates foreign key", "a write pointed at a record that does not exist",
     "Verify the parent record exists before writing and answer 422 naming the missing record"),
    (r"NotNullViolation|null value in column", "a required field was saved empty",
     "Validate the field in the request schema (or set its value in the service) so it is never saved empty"),
    (r"IntegrityError", "a database rule refused the write",
     "Validate before writing and answer 409/422 with the rule that was broken, instead of a 500"),
    (r"AttributeError: 'NoneType'", "the code read a field of a record that is not there (None)",
     "Handle the missing record at the failing line: answer 404/422 when it is required, or skip it when optional"),
    (r"KeyError|IndexError", "the code expected a value the data does not have",
     "Read the value defensively at the failing line and fail with a clear 422 when it is required"),
    (r"ResponseValidationError|ValidationError", "the endpoint's answer does not match its response schema",
     "Align the response model with what the endpoint returns (a missing or wrongly typed field)"),
    (r"TypeError", "the code passed a value of the wrong type or the wrong arguments",
     "Fix the call at the failing line (argument names, types, a None where a value is needed)"),
    (r"OperationalError|TimeoutError|ConnectionError|timed out", "a dependency (database or outside service) was "
     "unreachable or too slow", "Check the dependency's health at that time; add a timeout and a clear 503 instead "
     "of a hang or 500"),
)


class TriageError(RuntimeError):
    """The triage could not run (bad stored evidence); the report itself stands."""


def _loads(value: Optional[str], default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError) as exc:
        raise TriageError(f"Stored triage data is not JSON: {exc}") from exc


def _api_path(path: str) -> str:
    """Client paths may carry /api/v1 (the server records the full path); compare without query strings."""
    path = (path or "").split("?")[0]
    return path if path.startswith("/api") else f"/api/v1{path}"


def normalized_path(path: str) -> str:
    """/api/v1/jobs/JOB-1234/notes -> /api/v1/jobs/{id}/notes: one signature for the same failure on any record."""
    parts = []
    for part in _api_path(path).split("/"):
        looks_like_id = part.isdigit() or (len(part) >= 6 and any(c.isdigit() for c in part))
        parts.append("{id}" if looks_like_id else part)
    return "/".join(parts)


def _code_location(stack: Optional[str]) -> Optional[Dict[str, str]]:
    """The deepest frame of the application's own code: where it actually broke."""
    frames = [m for m in _FRAME.finditer(stack or "")
              if re.search(r"[/\\]app[/\\]", m.group("file")) and "site-packages" not in m.group("file")]
    if not frames:
        return None
    last = frames[-1]
    file = re.split(r"[/\\](?=app[/\\])", last.group("file"))[-1].replace("\\", "/")
    return {"file": f"backend/{file}", "line": last.group("line"), "function": last.group("func")}


def _routes_under(router, base: str):
    """(full path, APIRoute) for every endpoint of a router; an include's context prefix already holds its router's."""
    from fastapi.routing import APIRoute

    for route in router.routes:
        if isinstance(route, APIRoute):
            yield base + route.path, route
        elif hasattr(route, "original_router"):
            context = getattr(route, "include_context", None)
            yield from _routes_under(route.original_router,
                                     base + (getattr(context, "prefix", "") or ""))


@functools.lru_cache(maxsize=1)
def _app_routes():
    """Every endpoint of the running app with its full path (FastAPI keeps included routers unflattened)."""
    from fastapi.routing import APIRoute
    from starlette.routing import compile_path

    from app.main import app

    found = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            pairs = [(route.path, route)]
        elif hasattr(route, "original_router"):
            context = getattr(route, "include_context", None)
            pairs = _routes_under(route.original_router, getattr(context, "prefix", "") or "")
        else:
            continue
        for full, leaf in pairs:
            found.append((compile_path(full)[0], full, leaf))
    return found


def _route_for(method: str, path: str) -> Optional[Dict]:
    """The endpoint a path reaches and the permission it checks; None when no route matches (a missing endpoint)."""
    path, method = _api_path(path), method.upper()
    for regex, full, route in _app_routes():
        if not regex.match(path) or method not in (route.methods or ()):
            continue
        needs = []
        for dep in route.dependant.dependencies:
            # require_role_template_permission's check closes over resource_name and action
            try:
                names = inspect.getclosurevars(dep.call).nonlocals
            except TypeError:  # a class or builtin dependency: not a permission check
                continue
            if isinstance(names.get("resource_name"), str) and isinstance(names.get("action"), str):
                needs.append(f"{names['resource_name']}.{names['action']}")
        endpoint = route.endpoint
        return {"endpoint": f"{endpoint.__module__}.{endpoint.__name__}", "route": full, "permissions": needs}
    return None


def _evidence(db: Session, issue: ReportedIssue) -> List[Dict]:
    """The failures behind the report, newest first: server records (with stacks) merged with the browser's calls."""
    from app.services.error_log_service import failures_for_user

    reported_at = issue.created_at or datetime.utcnow()
    since, until = reported_at - EVIDENCE_WINDOW, reported_at + AFTER_REPORT
    found: List[Dict] = []
    if issue.reported_by_user_id:
        for row in failures_for_user(db, issue.reported_by_user_id, since, until):
            if REPORT_PATH in (row.request_path or ""):
                continue
            found.append({"source": "server", "at": row.created_at.isoformat() if row.created_at else None,
                          "method": row.request_method, "path": row.request_path, "status": row.status_code,
                          "error_type": row.error_type, "message": (row.message or "")[:500],
                          "location": _code_location(row.stack_trace), "error_log_id": row.id})
    seen = {(f["method"], f["path"], f["status"]) for f in found}
    context = _loads(issue.client_context, {})
    for call in context.get("recent_failures") or []:
        try:
            at = datetime.fromisoformat(str(call.get("at", "")).replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            at = None
        if at is not None and not (since <= at <= until):
            continue
        key = ((call.get("method") or "GET").upper(), _api_path(call.get("path") or ""), call.get("status"))
        if REPORT_PATH in key[1] or key in seen:
            continue
        seen.add(key)
        found.append({"source": "browser", "at": call.get("at"), "method": key[0], "path": key[1], "status": key[2],
                      "error_type": None, "message": str(call.get("message") or "")[:500], "location": None,
                      "screen": call.get("screen")})
    return sorted(found, key=lambda f: f.get("at") or "", reverse=True)


def _rank(failure: Dict) -> int:
    status = failure.get("status") or 0
    if status >= 500:
        return 0
    return {404: 1, 403: 2, 422: 3, 409: 3, 0: 4}.get(status, 5)


def _primary(failures: List[Dict], page: Optional[str]) -> Optional[Dict]:
    """The most telling failure: worst kind first, then one raised on the page reported from, then the newest."""
    if not failures:
        return None
    page = (page or "").split("?")[0]
    return min(enumerate(failures), key=lambda pair: (
        _rank(pair[1]), 0 if page and pair[1].get("screen") == page else 1, pair[0]))[1]


def _cause_of(error: str):
    for pattern, meaning, step in _CAUSES:
        if re.search(pattern, error or ""):
            return meaning, step
    return None, None


def _role_name(db: Session, user: Optional[Users]) -> str:
    from app.models.role_template import RoleTemplate

    template = db.get(RoleTemplate, user.role_template_id) if user is not None and user.role_template_id else None
    return template.name if template is not None else "their role"


def _diagnose(db: Session, issue: ReportedIssue, reporter: Optional[Users], failure: Optional[Dict]) -> Dict:
    """verdict, confidence, root cause, fix steps and failure signature for the primary failure (or none)."""
    page = _loads(issue.client_context, {}).get("page_url") or issue.screen
    if failure is None:
        text = issue.description or ""
        if issue.issue_type == "QUESTION" or (_QUESTION.match(text) and text.rstrip().endswith("?")):
            return {"verdict": "QUESTION", "confidence": "MEDIUM", "signature": None,
                    "root_cause": "No call failed for the reporter around the report and it reads as a how-to question.",
                    "steps": ["Answer the question in a comment (the reporter is emailed)",
                              "If the answer is not obvious from the screen, note it as an improvement to the screen",
                              "Close as Will not fix with the answer as the resolution"]}
        return {"verdict": "NEEDS_INFO", "confidence": "LOW", "signature": None,
                "root_cause": "Nothing failed on record for the reporter in the two hours before the report, so the "
                              "issue could not be confirmed from the logs: it may be a wrong result rather than an "
                              "error, or it happened in another session.",
                "steps": [f"Open {page} as {issue.reporter_name or 'the reporter'} and follow the description",
                          "If the screen shows a wrong value, find the endpoint that supplies it (browser network tab) "
                          "and compare its answer with the database",
                          "The reporter has been asked for the exact steps, what they expected and what they saw",
                          "Once reproduced, run the triage again from the issue to record the root cause"]}

    method, path, status = failure["method"], failure["path"], failure.get("status") or 0
    route = _route_for(method, path)
    endpoint = route["endpoint"] if route else None
    location = failure.get("location")
    where = f" at {location['file']}:{location['line']} in {location['function']}()" if location else ""
    call = f"{method} {path}"
    signature_tail = (f" {failure.get('error_type')}@{location['file'].rsplit('/', 1)[-1]}:{location['line']}"
                      if location else "")
    signature = f"{status} {method} {normalized_path(path)}{signature_tail}"[:512]
    reproduce = f"Reproduce: as {issue.reporter_name or 'the reporter'} ({_role_name(db, reporter)}), open {page}, " \
                f"do what the description says; the screen calls {call} and gets {status or 'no answer'}"
    test_step = f"Add a regression test that calls {method} {normalized_path(path)} the same way and expects success"
    ship = "Commit to master with the ticket ID, release, then mark the issue Fixed: it goes to the reporter to retest"

    if status >= 500:
        error = f"{failure.get('error_type') or 'Server error'}: {failure.get('message') or ''}".strip()
        meaning, fix = _cause_of(error)
        return {"verdict": "CONFIRMED_BUG", "confidence": "HIGH" if location else "MEDIUM", "signature": signature,
                "root_cause": f"{call} fails with a server error ({error[:300]}){where}."
                              + (f" Meaning: {meaning}." if meaning else "")
                              + (f" Endpoint: {endpoint}." if endpoint else ""),
                "steps": [reproduce,
                          f"Open {location['file']} line {location['line']} ({location['function']}): the line that "
                          "fails" if location else "Find the server log entry for this call (Admin > System > "
                          "Error Logs) to get the stack trace",
                          fix or "Fix the failing line so the call answers, or fails with a clear 4xx message",
                          test_step, ship]}
    if status == 404 and route is None:
        return {"verdict": "CONFIRMED_BUG", "confidence": "HIGH", "signature": signature,
                "root_cause": f"The screen calls {call}, an endpoint that does not exist on the server.",
                "steps": [reproduce,
                          f"Find the caller: search frontend/src/services/api for \"{normalized_path(path).replace('/api/v1', '')}\"",
                          "Point it at the endpoint that exists, or add the missing endpoint", test_step, ship]}
    if status == 404:
        return {"verdict": "CONFIRMED_BUG", "confidence": "MEDIUM", "signature": signature,
                "root_cause": f"{call} answered not found ({failure.get('message') or 'no detail'}): the screen asked "
                              f"for a record the server could not find or that is outside the reporter's scope."
                              + (f" Endpoint: {endpoint}." if endpoint else ""),
                "steps": [reproduce, "Check the record exists and is within the reporter's tenant and BU scope",
                          "If it exists, fix the lookup or scope in the endpoint; if not, fix the link that led there",
                          test_step, ship]}
    if status == 403:
        needs = ", ".join(route["permissions"]) if route and route["permissions"] else "a permission"
        role = _role_name(db, reporter)
        return {"verdict": "ACCESS_DECISION", "confidence": "HIGH", "signature": signature,
                "root_cause": f"{call} refused the reporter: {role} does not hold {needs}"
                              + (f" (endpoint {endpoint})." if endpoint else "."),
                "steps": [f"Decide whether {role} should be able to do this",
                          f"If yes: Admin > Roles > {role}, grant {needs}; the reporter retests",
                          "If no: the screen offered an action the role cannot use; hide it behind the same "
                          f"permission (hasPermission) so nobody hits the refusal, and add a test that the role no longer sees it",
                          ship]}
    if status in (409, 422, 400):
        return {"verdict": "REFUSED_INPUT", "confidence": "MEDIUM", "signature": signature,
                "root_cause": f"{call} refused the input: {failure.get('message') or 'no message'}."
                              + (f" Endpoint: {endpoint}." if endpoint else ""),
                "steps": [reproduce, "Decide whether the rule is right",
                          "If right: make the screen check it before sending and show the message in plain words",
                          f"If wrong: change the rule in {endpoint or 'the endpoint'}", test_step, ship]}
    return {"verdict": "CONFIRMED_BUG", "confidence": "LOW", "signature": signature,
            "root_cause": f"{call} did not answer ({failure.get('message') or 'network error'}): the server was "
                          "unreachable or too slow for the reporter.",
            "steps": [reproduce, "Check the server's uptime and response times at the report's time (Admin > System "
                      "> System Health)", "If the call is slow, find the slow query or outside call and add a "
                      "timeout and a clear 503", test_step, ship]}


def triage(db: Session, issue: ReportedIssue) -> ReportedIssue:
    """Check the issue against what failed for its reporter and write the verdict, root cause, fix steps and evidence
    on it, with a line in its thread. Re-running replaces the previous triage. The caller commits."""
    from app.services import reported_issue_service as issues

    reporter = db.get(Users, issue.reported_by_user_id) if issue.reported_by_user_id else None
    failures = _evidence(db, issue)
    page = _loads(issue.client_context, {}).get("page_url")
    primary = _primary(failures, page)
    found = _diagnose(db, issue, reporter, primary)

    issue.triage_verdict, issue.triage_confidence = found["verdict"], found["confidence"]
    issue.root_cause, issue.fix_steps = found["root_cause"], json.dumps(found["steps"])
    issue.failure_signature = found["signature"]
    issue.triage_evidence = json.dumps({"primary": primary, "failures": failures[:15]}, default=str)
    issue.triaged_at = datetime.utcnow()
    issue.duplicate_of_id = None
    # Only a server error is the same defect for two reports. A 404 / 403 / 422 is an answer: the same answer
    # (e.g. "No logged transcript for this interview.") behind different reports merged three unrelated
    # issues into one in production (#2, #3, #4, 2026-12-08).
    if found["signature"] and (primary or {}).get("status", 0) >= 500:
        earlier = (db.query(ReportedIssue)
                   .filter(ReportedIssue.failure_signature == found["signature"], ReportedIssue.id != issue.id,
                           ReportedIssue.status.notin_(CLOSED_STATUSES),
                           (ReportedIssue.tenant_id == issue.tenant_id) | ReportedIssue.tenant_id.is_(None))
                   .order_by(ReportedIssue.id).first())
        if earlier is not None:
            issue.duplicate_of_id = earlier.id
            if earlier.assignee_user_id and not issue.assignee_user_id:
                issue.assignee_user_id = earlier.assignee_user_id
    if issue.triage_verdict == "CONFIRMED_BUG" and issue.issue_type != "BUG":
        issue.issue_type = "BUG"

    lines = [f"Automatic triage: {VERDICT_LABELS[found['verdict']]} ({found['confidence'].lower()} confidence).",
             f"Root cause: {found['root_cause']}"]
    if issue.duplicate_of_id:
        lines.append(f"Same failure as {issues.ticket_id(issue.duplicate_of_id)}, still open: tracked together.")
    lines.append("Fix steps:\n" + "\n".join(f"{n}. {step}" for n, step in enumerate(found["steps"], 1)))
    body = "\n".join(lines)
    earlier = [c for c in issues.comments(db, issue.id) if (c.body or "").startswith("Automatic triage:")]
    if earlier and earlier[-1].body == body:
        # the same finding again: the ticket is refreshed (triaged_at), the thread is not repeated
        db.flush()
        logger.info(f"[ReportedIssue] {issue.ticket} triage unchanged: {found['verdict']}")
        return issue
    issues.comment(db, issue, None, body, kind="CHANGE")
    if found["verdict"] == "NEEDS_INFO":
        issues.comment(db, issue, None, "We could not find an error on record for this, so we need a little more to "
                       "fix it: the exact steps (screen, what you clicked, which record), what you expected, and what "
                       "you saw instead. Please reply here; a screenshot helps.")
    db.flush()
    logger.info(f"[ReportedIssue] {issue.ticket} triaged {found['verdict']}/{found['confidence']}"
                + (f" sig={found['signature']}" if found["signature"] else ""))
    return issue


def fix_steps_of(issue: ReportedIssue) -> List[str]:
    return _loads(issue.fix_steps, [])


def evidence_of(issue: ReportedIssue) -> Dict:
    return _loads(issue.triage_evidence, {})


def fix_brief(issue: ReportedIssue) -> str:
    """Everything needed to start the fix in one paste (for a developer or Claude Code): the ticket, the verdict, the
    root cause, the evidence and the steps, with the rule that the fix ships with a test and goes back for retest."""
    evidence = evidence_of(issue)
    primary = evidence.get("primary") or {}
    lines = [f"Fix reported issue {issue.ticket}" + (f" (formerly {issue.legacy_reference})" if issue.legacy_reference
                                                      else "") + f": {issue.summary}",
             f"Screen: {issue.screen} · Severity: {issue.severity}{' (blocking)' if issue.blocking else ''}",
             f"Reported by {issue.reporter_name or 'unknown'}: {issue.description}", "",
             f"Triage: {VERDICT_LABELS.get(issue.triage_verdict or '', 'not triaged')}"
             f" ({(issue.triage_confidence or '-').lower()} confidence)",
             f"Root cause: {issue.root_cause or 'unknown'}"]
    if primary:
        lines.append(f"Failing call: {primary.get('method')} {primary.get('path')} -> {primary.get('status')} "
                     f"{primary.get('error_type') or ''} {primary.get('message') or ''}".rstrip())
    if issue.duplicate_of_id:
        from app.services.reported_issue_service import ticket_id

        lines.append(f"Same failure as {ticket_id(issue.duplicate_of_id)}: fix both together.")
    lines += ["", "Steps:"] + [f"{n}. {step}" for n, step in enumerate(fix_steps_of(issue), 1)]
    lines += ["", f"Done when: the call succeeds for the reporter's role, a regression test covers it, the commit "
                  f"names issue {issue.ticket}, and the issue is marked Fixed (it goes to the reporter to retest)."]
    return "\n".join(lines)
