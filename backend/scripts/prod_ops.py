"""Production operations, piped over SSH by .github/workflows/prod-ops.yml:

    OPS_COMMAND=... venv/bin/python - < backend/scripts/prod_ops.py   (cwd: backend/)

OPS_COMMAND:
  enroll-dry-run   how many existing candidates Thunder would enrol, and why others are excluded
  enroll           enrol up to OPS_LIMIT of them (starts staggered by the hourly send cap)
  smoke-candidate  create a candidate for OPS_EMAIL through the real queue (create_candidate ->
                   engage -> email cadence -> thunder_send_email) and follow it until the first
                   email is sent or held, printing every stage. OPS_TIMEZONE is set on the test
                   candidate so the candidate-local send window doesn't hold the email until morning.
  repair-employee-logins-dry-run  employees who can't log in (account created with a password nobody
                   knows, no open set-password link): count and roles, nothing sent
  repair-employee-logins          email each of them a set-password link (up to OPS_LIMIT)
  default-password-check          read-only: whether admin@ / superuser@ / test@ still have a password that was once
                                  published in the docs (prints yes/no only)
  triage-issue     run the automatic triage on one reported issue (OPS_REFERENCE: its ticket number, #42, or the
                   end of an old DEFECT-... reference, e.g. 6303) and print it: the report, its thread, the verdict, root
                   cause, fix steps and fix brief. Writes the triage on the ticket (the same as "Run triage again")
  test-data-report  read-only: candidates whose details are test or throwaway data (reserved example domains such
                   as example.com, disposable inboxes such as mailinator, pentest addresses, placeholder names), by
                   the same rules that now refuse them at creation (candidate_email_guard)
  test-data-delete  permanently delete exactly those candidates and everything attached (candidate_delete_service:
                   never one who became an employee; the audit log keeps each one). OPS_LIMIT must equal the number
                   the report found, so only the list that was reviewed is deleted
  candidate-audit  read-only: what is wrong across all candidates (a resume heading as the name, a client's or our
                   own address, test data, resumes never read or read by an older parser, a resume on file with empty
                   Experience / Education), counts and up to 15 candidate IDs each. Needs the 2026-12-09 release.
  thunder-why      read-only: for one candidate (OPS_REFERENCE = its ID), why Thunder has or has not emailed them:
                   switched on, contactable (consent, window, caps), closed or employee, cadence stage and next step,
                   every outbound email and why one was not sent, the candidate's queue items and their errors, and
                   the details still missing. Never prints an address or an email body.
  open-issues      read-only: every reported issue not closed, most severe first: ticket, status, severity, screen,
                   summary, description, triage verdict and root cause, and the thread
  issue-note       write a progress note on one reported issue (OPS_REFERENCE = its ticket number, OPS_NOTE = the
                   text); an OPEN issue moves to IN_PROGRESS. The status never moves past that here: a fix goes to
                   READY_FOR_RETEST from the Reported issues screen, where the reporter confirms it
  prod-query       read only: one SELECT/WITH statement in OPS_NOTE, in a READ ONLY transaction, 20 s timeout,
                   200 rows; secrets, emails and phone numbers are masked (#664)
  approver-why     read only: why an employee's timesheet goes to its approver (OPS_NOTE = part of the employee's
                   name): the org-chart walk seat by seat, absences, BU head and partner, the reminder log (#663)
  interview-rename  rename one candidate's interview round and update its Teams event (OPS_REFERENCE = the candidate
                   ID, OPS_LIMIT = the interview's number as the screen shows it, OPS_NOTE = the new name) (#659)
  interview-repair  for one candidate (OPS_REFERENCE = its ID): each upcoming Scheduled online interview without a
                   Teams meeting gets one (the calendar invite reaches the candidate and the panel), and the candidate's
                   invitation for its current time is queued if it was never sent. Prints the state before and after.
  load-stats       read-only (#627): Postgres connection limit and use (by state, longest-running), the slowest
                   statements when pg_stat_statements is on, table sizes, the backend processes (workers, threads,
                   memory), CPU and memory of the host, and recent upstream timeouts in the nginx error log.
  issue-fixed      a reported issue's fix is live: OPS_REFERENCE = ticket (#42), OPS_NOTE = what was done and where (PR).
                   The ticket moves to READY_FOR_RETEST (the reporter confirms and closes it) with that resolution.
  delete-candidate  permanently delete one candidate, OPS_REFERENCE = its candidate ID (CEO-approved records only),
                   through candidate_delete_service (never an employee; the audit log keeps it)
  teams-transcript-check          read-only: for each interview with a Teams link, which Microsoft Graph step
                   works (organizer lookup, meeting lookup, transcripts, the calendar event): status codes and
                   Graph error codes only, never addresses or content

Output masks other people's emails and never echoes a line that mentions a credential.
"""
import os
import re
import sys
import time
import traceback
import uuid
from datetime import datetime

sys.path.insert(0, os.getcwd())

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
SECRETISH = re.compile(r"(secret|password|passwd|token|api[_-]?key|database_url)", re.IGNORECASE)
POLL_SECONDS, SMOKE_TIMEOUT = 5, 210


def say(text):
    text = str(text)
    if SECRETISH.search(text):
        text = "<line mentioning a credential: redacted>"
    print(EMAIL.sub("<email>", text), flush=True)


def enroll(dry_run: bool) -> int:
    from app.core.database import SessionLocal
    from app.services.thunder_mail.enrollment_service import enroll_existing_candidates

    limit = int(os.getenv("OPS_LIMIT") or "200")
    db = SessionLocal()
    try:
        result = enroll_existing_candidates(db, limit=limit, dry_run=dry_run)
    finally:
        db.close()
    for key, value in result.items():
        say(f"{key}: {value}")
    return 0


def repair_employee_logins(dry_run: bool) -> int:
    from app.core.database import SessionLocal
    from app.models.role_template import RoleTemplate
    from app.services.account_activation_service import queue_account_email, users_never_activated

    limit = int(os.getenv("OPS_LIMIT") or "200")
    db = SessionLocal()
    try:
        users = users_never_activated(db)
        roles = {r.id: r.name for r in db.query(RoleTemplate).all()}
        by_role = {}
        for user in users:
            name = roles.get(user.role_template_id, "none")
            by_role[name] = by_role.get(name, 0) + 1
        say(f"employees_without_working_login: {len(users)}")
        say(f"by_role: {by_role}")
        if dry_run:
            return 0
        queued = sum(1 for user in users[:limit] if queue_account_email(user, "ACTIVATE"))
        say(f"activation_emails_queued: {queued}")
    finally:
        db.close()
    return 0


def _stage(db, candidate_id):
    from sqlalchemy import text

    rows = db.execute(text(
        "SELECT type, status, left(coalesce(error, ''), 140), created_at FROM channel_queue_item "
        "WHERE payload->>'candidate_id' = :cid ORDER BY created_at"), {"cid": candidate_id}).fetchall()
    sent = db.execute(text(
        "SELECT step, status, sent_at FROM thunder_email_messages WHERE candidate_id = :cid AND direction = 'OUT' "
        "ORDER BY created_at"), {"cid": candidate_id}).fetchall()
    return [f"queue {r[0]}: {r[1]} {r[2]}".rstrip() for r in rows] + \
           [f"email step {r[0]}: {r[1]} at {r[2]}" for r in sent], sent


def smoke(email: str, timezone: str) -> int:
    from sqlalchemy import text

    from app.core.database import SessionLocal
    from app.models.candidate import Candidate
    from app.models.thunder_email import ThunderCadenceState
    from app.services.message_queue_service import MessageQueueService

    if not email:
        say("OPS_EMAIL is required")
        return 2
    db = SessionLocal()
    try:
        db.execute(text("SET search_path TO app_schema, public"))
        candidate = db.query(Candidate).filter(Candidate.candidateEmail.ilike(email)).first()
        if candidate is None:
            task_id = str(uuid.uuid4())
            MessageQueueService.enqueue(task_name="create_candidate", task_id=task_id, data={
                "candidate_email": email, "candidate_first_name": "Avinash", "candidate_last_name": "Thunder Test",
                "candidate_source": "THUNDER_SMOKE_TEST", "thunder_enabled": True, "tenant_id": 1,
            })
            say(f"[{datetime.utcnow():%H:%M:%S}] queued create_candidate {task_id}")
        else:
            say(f"candidate already exists: {candidate.candidateID} thunder_enabled={candidate.thunder_enabled}")

        deadline, fixed_tz, seen = time.time() + SMOKE_TIMEOUT, False, []
        while time.time() < deadline:
            db.expire_all()
            candidate = db.query(Candidate).filter(Candidate.candidateEmail.ilike(email)).first()
            if candidate is not None and not fixed_tz:
                say(f"[{datetime.utcnow():%H:%M:%S}] candidate {candidate.candidateID} exists")
                candidate.timezone, candidate.thunder_enabled = timezone, True
                db.commit()
                fixed_tz = True
                if db.query(ThunderCadenceState).filter_by(candidate_id=candidate.candidateID).first() is None \
                        and not db.execute(text("SELECT 1 FROM channel_queue_item WHERE type = 'engage_candidate_with_thunder' "
                                                "AND payload->>'candidate_id' = :cid"),
                                           {"cid": candidate.candidateID}).first():
                    # an existing candidate that was never engaged: engage it the same way creation does
                    MessageQueueService.enqueue(task_name="engage_candidate_with_thunder",
                                                task_id=f"smoke-engage-{candidate.candidateID}",
                                                data={"candidate_id": candidate.candidateID, "tenant_id": 1})
                    say("queued engage_candidate_with_thunder")
            if candidate is not None:
                # a step held only by the send window before the timezone was set goes now
                db.execute(text(
                    "UPDATE channel_queue_item SET next_retry_at = now() AT TIME ZONE 'utc' WHERE type = 'thunder_send_email' "
                    "AND status = 'PENDING' AND error LIKE 'NOT_SENT: outside candidate-local send window%' "
                    "AND payload->>'candidate_id' = :cid"), {"cid": candidate.candidateID})
                db.commit()
                lines, sent = _stage(db, candidate.candidateID)
                for line in lines:
                    if line not in seen:
                        seen.append(line)
                        say(f"[{datetime.utcnow():%H:%M:%S}] {line}")
                if any(r[1] == "SENT" for r in sent):
                    say("RESULT: first Thunder email SENT")
                    return 0
                if any(("FAILED" in line or "NOT_SENT" in line) for line in lines[-2:]) and time.time() > deadline - 60:
                    break
            time.sleep(POLL_SECONDS)
        say("RESULT: no email sent within the time limit; stages above show where it stopped")
        return 1
    finally:
        db.close()


def _graph_code(response) -> str:
    try:
        return (response.json().get("error") or {}).get("code") or ""
    except ValueError:
        return ""


def _token_roles(token: str) -> list:
    """The application permissions Microsoft put in HRMS's token (its "roles" claim). Read only, never verified or
    printed whole: only the permission names."""
    import base64
    import json as json_lib

    try:
        part = token.split(".")[1]
        claims = json_lib.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return ["(token unreadable)"]
    return sorted(claims.get("roles") or [])


def _graph_message(response) -> str:
    try:
        return ((response.json().get("error") or {}).get("message") or "")[:160]
    except ValueError:
        return ""


def teams_transcript_check() -> int:
    from urllib.parse import quote

    import requests

    from app.core.config import settings
    from app.core.database import SessionLocal
    from app.models.interview_log import InterviewLog
    from app.models.user import Interview
    from app.services import interview_transcript_service as ts

    db = SessionLocal()
    try:
        token = ts._token()
        headers = {"Authorization": f"Bearer {token}"}
        graph, timeout = ts.GRAPH, ts.TIMEOUT_SECONDS
        roles = _token_roles(token)
        say(f"permissions Microsoft granted HRMS (token roles): {', '.join(roles) or 'none'}")
        for needed in ("OnlineMeetings.Read.All", "OnlineMeetingTranscript.Read.All", "Calendars.ReadWrite"):
            if not {needed, needed.replace(".Read.", ".ReadWrite.")} & set(roles):
                say(f"  MISSING: {needed}")
        interviews = db.query(Interview).filter(Interview.meeting_link.ilike("%teams.microsoft.com%")).order_by(Interview.id).all()
        say(f"{len(interviews)} interview(s) with a Teams link")
        for interview in interviews:
            log = db.get(InterviewLog, interview.id)
            say(f"interview {interview.id}: status={interview.status} end={interview.end_time:%Y-%m-%d %H:%M} "
                f"event_id={'yes' if interview.outlook_event_id else 'no'} transcript_kept={bool(log and log.transcript_text)}")
            organizers = ts._organizers(db, interview)
            for n, email in enumerate(organizers, 1):
                role = "service mailbox" if email == settings.THUNDER_MAILBOX else "panel member"
                user = requests.get(f"{graph}/users/{quote(email)}?$select=id", headers=headers, timeout=timeout)
                line = f"  organizer {n} ({role}): user={user.status_code} {_graph_code(user)}"
                if user.status_code == 200:
                    uid = user.json()["id"]
                    found = requests.get(f"{graph}/users/{uid}/onlineMeetings", headers=headers, timeout=timeout,
                                         params={"$filter": f"JoinWebUrl eq '{interview.meeting_link}'"})
                    meetings = (found.json().get("value") or []) if found.status_code == 200 else []
                    line += f" meeting_lookup={found.status_code} {_graph_code(found)} found={len(meetings)}"
                    if meetings:
                        listed = requests.get(f"{graph}/users/{uid}/onlineMeetings/{meetings[0]['id']}/transcripts",
                                              headers=headers, timeout=timeout)
                        count = len(listed.json().get("value") or []) if listed.status_code == 200 else 0
                        line += f" transcripts={listed.status_code} {_graph_code(listed)} count={count}"
                        if listed.status_code >= 300:
                            line += f" ({_graph_message(listed)})"
                        line += (f" recordAutomatically={meetings[0].get('recordAutomatically')}"
                                 f" allowTranscription={meetings[0].get('allowTranscription')}")
                    if interview.outlook_event_id and role == "service mailbox":
                        event = requests.get(f"{graph}/users/{uid}/events/{quote(interview.outlook_event_id, safe='')}?$select=isOnlineMeeting",
                                             headers=headers, timeout=timeout)
                        line += f" calendar_event={event.status_code} {_graph_code(event)}"
                        raw = requests.get(f"{graph}/users/{uid}/events/{interview.outlook_event_id}?$select=isOnlineMeeting",
                                           headers=headers, timeout=timeout)
                        line += f" calendar_event_unencoded={raw.status_code} {_graph_code(raw)}"
                say(line)
        return 0
    finally:
        db.close()


def requisition_migration(real: bool) -> int:
    """Recruitment vs Workforce PR 3 (docs/RECRUITMENT_VS_WORKFORCE_DESIGN.md 4-5). Dry run: the report, nothing
    changed. Real run (only after the CEO approved the dry-run report): Thunder and Flash must be paused for it
    (THUNDER_ENGAGEMENT_ENABLED and FLASH_MISSIONS_ENABLED false in production's .env); prints the run id that
    reverses it."""
    from app.core.config import settings
    import json as json_lib

    from app.core.database import SessionLocal
    from app.services import requisition_migration as migration

    db = SessionLocal()
    try:
        report = migration.run(db, dry_run=not real, flash_thunder_paused=(not real) or (
            not settings.THUNDER_ENGAGEMENT_ENABLED and not settings.FLASH_MISSIONS_ENABLED))
        summary = {k: report[k] for k in ("run_id", "dry_run", "historical", "review", "collisions", "client_rounds",
                                          "moved", "earmarks", "allocation_links", "moves")}
        summary["split"] = [{"title": s["title"], "hiring": s["hiring"], "pre_joining": s["pre_joining"]}
                            for s in report["split"]]
        summary["allocation_unmatched"] = len(report["allocation_unmatched"])
        say(json_lib.dumps(summary, indent=1, default=str))
        return 0
    except migration.MigrationRefused as exc:
        say(f"refused: {exc}")
        return 2
    finally:
        db.close()


def open_tasks_report() -> int:
    """Read-only: every open task, grouped by kind (category / type), with counts by age and whether the person it is
    assigned to still works here, and a few titles per group (no personal data beyond the task's own title)."""
    from collections import Counter, defaultdict
    from datetime import datetime

    from app.core.database import SessionLocal
    from app.models.task import Task
    from app.models.user import Users

    db = SessionLocal()
    try:
        now = datetime.utcnow()
        tasks = db.query(Task).filter(Task.status.notin_(("COMPLETED", "CANCELLED"))).all()
        leavers = {u for (u,) in db.query(Users.UserID).filter(Users.terminated_at.isnot(None))}
        groups = defaultdict(list)
        for task in tasks:
            groups[(task.category or "-", task.task_type or "-")].append(task)
        say(f"{len(tasks)} open task(s) in {len(groups)} group(s)")
        for (category, kind), rows in sorted(groups.items(), key=lambda g: -len(g[1])):
            ages = Counter("<7d" if (now - (t.created_at or now)).days < 7 else "7-30d" if (now - (t.created_at or now)).days <= 30
                           else ">30d" for t in rows)
            unassigned = sum(1 for t in rows if not t.assigned_to_user_id)
            to_leavers = sum(1 for t in rows if t.assigned_to_user_id in leavers)
            overdue = sum(1 for t in rows if t.due_date and t.due_date < now)
            say(f"- {category} / {kind}: {len(rows)} | age {dict(ages)} | overdue {overdue} | unassigned {unassigned} "
                f"| assigned to leavers {to_leavers}")
            for t in sorted(rows, key=lambda t: t.created_at or now)[:3]:
                say(f"    #{t.id} {(t.title or '')[:90]} (created {t.created_at:%Y-%m-%d})" if t.created_at else
                    f"    #{t.id} {(t.title or '')[:90]}")
        return 0
    finally:
        db.close()


def _guard():
    """candidate_email_guard's test_data_reason: from the deployed code, else from the source the workflow sent
    (OPS_GUARD_SOURCE: the same file from this branch), so the rules are never copied."""
    try:
        from app.services.candidate_email_guard import test_data_reason
        return test_data_reason
    except ImportError:
        namespace = {"__name__": "candidate_email_guard"}
        exec(compile(os.environ["OPS_GUARD_SOURCE"], "candidate_email_guard.py", "exec"), namespace)
        return namespace["test_data_reason"]


def _masked(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    return f"{local[:2]}***@{domain}" if domain else "(no email)"


def _test_candidates(db):
    from app.models.candidate import Candidate
    from app.models.employee import Employee

    reason_of = _guard()
    employees = {c for (c,) in db.query(Employee.candidate_id).filter(Employee.candidate_id.isnot(None))}
    found = []
    for c in db.query(Candidate).order_by(Candidate.candidateCreatedAt).all():
        reason = reason_of(c.candidateEmail, c.candidateFirstName, c.candidateLastName)
        if reason and c.candidateID not in employees:
            found.append((c, reason.replace(c.candidateEmail, "the address") if c.candidateEmail else reason))
    return found


def test_data_report() -> int:
    from app.core.database import SessionLocal

    db = SessionLocal()
    try:
        found = _test_candidates(db)
        say(f"{len(found)} test candidate(s)")
        for c, reason in found:
            name = f"{c.candidateFirstName or ''} {c.candidateLastName or ''}".strip() or "-"
            created = f"{c.candidateCreatedAt:%Y-%m-%d}" if c.candidateCreatedAt else "-"
            print(f"- {c.candidateID} | {name} | {_masked(c.candidateEmail)} | created {created} | "
                  f"source {c.candidateSource or '-'} | {reason}", flush=True)
        return 0
    finally:
        db.close()


def test_data_delete(expected: int) -> int:
    from app.core.database import SessionLocal
    from app.services.candidate_delete_service import CandidateDeleteError, delete_candidate

    db = SessionLocal()
    try:
        found = _test_candidates(db)
        if len(found) != expected:
            say(f"{len(found)} test candidate(s) now, {expected} approved: nothing deleted. Run the report again.")
            return 1
        failed = 0
        for c, _ in found:
            candidate_id = c.candidateID
            try:
                result = delete_candidate(db, c, deleted_by="prod-ops:test-data-delete")
                say(f"deleted {candidate_id} ({result['records_removed']} attached record(s))")
            except CandidateDeleteError as exc:
                failed += 1
                db.rollback()
                say(f"NOT deleted {candidate_id}: {exc}")
        say(f"{len(found) - failed} deleted, {failed} not deleted")
        return 1 if failed else 0
    finally:
        db.close()


def candidate_audit() -> int:
    from collections import defaultdict

    from app.core.database import SessionLocal
    from app.models.candidate import Candidate, CandidateEducationForm, CandidateExperienceForm
    from app.models.candidate_resume_parsed import PARSER_VERSION, CandidateResumeParsed
    from app.models.document import CandidateDocument
    try:
        from app.services import candidate_email_guard as guard
        from app.services.candidate_resume_intake import unread_resumes
        from app.services.resume_parser_slm import ResumeSLM
        ResumeSLM.NOT_A_NAME  # noqa: B018 (present from the 2026-12-09 release)
    except (ImportError, AttributeError):
        say("candidate-audit needs the 2026-12-09 release (resume parser and candidate guard): deploy it first")
        return 2

    db = SessionLocal()
    try:
        found = defaultdict(list)
        with_resume = {c for (c,) in db.query(CandidateDocument.candidate_id).filter(
            CandidateDocument.document_type == "resume", CandidateDocument.is_deleted.isnot(True))}
        with_jobs = {c for (c,) in db.query(CandidateExperienceForm.candidateID)}
        with_schools = {c for (c,) in db.query(CandidateEducationForm.candidateID)}
        candidates = db.query(Candidate).filter(Candidate.merged_into_id.is_(None)).all()
        for c in candidates:
            name = f"{c.candidateFirstName or ''} {c.candidateLastName or ''}".strip()
            if not name:
                found["no name"].append(c.candidateID)
            elif ResumeSLM.NOT_A_NAME.search(name):
                found["a resume heading as the name"].append(c.candidateID)
            if guard.test_data_reason(c.candidateEmail, c.candidateFirstName, c.candidateLastName):
                found["test or throwaway data"].append(c.candidateID)
            if guard.client_reason(db, c.candidateEmail, c.tenant_id):
                found["a client's email address"].append(c.candidateID)
            if guard.own_domain_reason(db, c.candidateEmail, c.tenant_id):
                found["our own company's email address"].append(c.candidateID)
            if c.candidateID in with_resume and c.candidateID not in with_jobs:
                found["resume on file, Experience empty"].append(c.candidateID)
            if c.candidateID in with_resume and c.candidateID not in with_schools:
                found["resume on file, Education empty"].append(c.candidateID)
        found["resume never read"] = [d.candidate_id for d in unread_resumes(db)]
        found["resume read by an older parser"] = [r for (r,) in db.query(CandidateResumeParsed.candidate_id).filter(
            CandidateResumeParsed.parser_version != PARSER_VERSION, CandidateResumeParsed.raw_text.isnot(None))]
        found["resume with no readable text (a scan)"] = [r for (r,) in db.query(CandidateResumeParsed.candidate_id)
                                                          .filter(CandidateResumeParsed.raw_text.is_(None))]
        say(f"{len(candidates)} candidate(s); {len(with_resume)} with a resume on file")
        for problem, ids in found.items():
            say(f"- {problem}: {len(ids)}")
            for candidate_id in ids[:15]:
                say(f"    {candidate_id}")
        return 0
    finally:
        db.close()


def thunder_why(candidate_id: str) -> int:
    from sqlalchemy import String, cast

    from app.core.database import SessionLocal
    from app.models.candidate import Candidate
    from app.models.channel_queue import ChannelQueueItem
    from app.models.thunder_email import ThunderCadenceState, ThunderEmailMessage
    from app.services.candidate_contact_policy import is_contactable
    from app.services.thunder_mail.cadence_service import email_consent_revoked
    from app.services.thunder_mail.status_service import thunder_status

    db = SessionLocal()
    try:
        candidate = db.get(Candidate, candidate_id)
        if candidate is None:
            say(f"{candidate_id} not found")
            return 1
        say(f"candidate {candidate_id}: created {candidate.candidateCreatedAt}, source {candidate.candidateSource or '-'}, "
            f"timezone {candidate.timezone or '-'}, has email {bool(candidate.candidateEmail)}, "
            f"thunder_enabled {candidate.thunder_enabled}")
        contactable, reason = is_contactable(db, candidate)
        say(f"contactable: {contactable} ({reason or 'no restriction'}); email consent revoked: "
            f"{email_consent_revoked(db, candidate_id)}")
        state = db.query(ThunderCadenceState).filter_by(candidate_id=candidate_id).first()
        if state is None:
            say("cadence: NONE - Thunder never enrolled this candidate (no cadence was started)")
        else:
            say(f"cadence: stage {state.stage}, next {state.next_step} at {state.next_action_at}, touches "
                f"{state.touches_sent}, last out {state.last_outbound_at}, stop reason {state.stop_reason or '-'}")
        status = thunder_status(db, candidate)
        say(f"missing details ({len(status['missing_fields'])}): {', '.join(status['missing_fields']) or '-'}")
        emails = (db.query(ThunderEmailMessage).filter(ThunderEmailMessage.candidate_id == candidate_id)
                  .order_by(ThunderEmailMessage.created_at).all())
        say(f"thunder emails: {len(emails)}")
        for m in emails:
            say(f"  {m.created_at} {m.direction} step {m.step or '-'} status {m.status} "
                f"sent {m.sent_at or '-'} not sent: {m.not_sent_reason or '-'}")
        items = (db.query(ChannelQueueItem).filter(cast(ChannelQueueItem.payload, String).contains(candidate_id))
                 .order_by(ChannelQueueItem.created_at).all())
        say(f"queue items mentioning the candidate: {len(items)}")
        for q in items:
            say(f"  {q.created_at} {q.type} {q.status} retries {q.retry_count} scheduled {q.scheduled_for or '-'} "
                f"retry at {q.next_retry_at or '-'} last tried {q.last_attempted_at or '-'} "
                f"error: {(q.error or '-')[:300]} result: {str(q.result or '-')[:200]}")
        from app.models.pipeline_email import PipelineEmail

        sent = (db.query(PipelineEmail).filter(PipelineEmail.candidate_id == candidate_id)
                .order_by(PipelineEmail.created_at).all())
        say(f"pipeline emails: {len(sent)}")
        for e in sent:
            say(f"  {e.created_at} {e.kind} ref {e.ref} draft {'yes' if e.graph_id else 'no'} sent {e.sent_at or 'NOT SENT'}")
        return 0
    finally:
        db.close()


def perf_meetings(action: str) -> int:
    """#755: review meetings. cancel-dry (default) lists every future review meeting and recurring series; cancel
    cancels them in Outlook (attendees told) and clears them in WROS, so the job books each pair again at a time both
    work and are free; plan shows the times the job would book now, sending nothing."""
    from datetime import date, datetime

    from app.core.database import SessionLocal
    from app.models.performance import PerformanceReview, PerformanceReviewSeries
    from app.services import performance_teams
    from app.services import review_meeting_service as meetings

    db = SessionLocal()
    now = datetime.utcnow()
    try:
        if action == "plan":
            booked = meetings.auto_book(db, now=now, today=date.today(), dry_run=True)
            rows = (db.query(PerformanceReview).filter(PerformanceReview.status == "SCHEDULED",
                                                       PerformanceReview.meeting_start >= now)
                    .order_by(PerformanceReview.reviewer_user_id, PerformanceReview.meeting_start).all())
            for review in rows:
                pair = meetings.pair_for(db, review)
                hours = meetings._hours_pair(db, pair)
                say(f"  {review.meeting_start:%a %d %b %H:%M} UTC | {pair.reviewer.UserName if pair.reviewer else '?'} "
                    f"({hours[0].label}) with {pair.employee.first_name} {pair.employee.last_name} ({hours[1].label})"
                    f" | {review.level} {review.period_start}..{review.period_end}")
            waiting = db.query(PerformanceReview).filter(PerformanceReview.status.in_(("PENDING", "MISSED")),
                                                         PerformanceReview.meeting_start.is_(None),
                                                         PerformanceReview.meeting_note.isnot(None)).all()
            for review in waiting:
                say(f"  not booked: {review.id[:8]} {review.meeting_note[:140]}")
            say(f"perf-meetings plan: {booked} would be booked now (nothing sent)")
            db.rollback()
            return 0
        real = action == "cancel"
        note = ("This review meeting was booked at a time that did not suit. A new time is being found from both "
                "calendars, in both people's working hours.")
        events = {}
        for series in db.query(PerformanceReviewSeries).filter(PerformanceReviewSeries.cancelled_at.is_(None)).all():
            if series.event_id:
                events[series.event_id] = f"series {series.id[:8]} reviewer {series.reviewer_user_id[-8:]}"
            if real:
                series.cancelled_at = now
        reviews = db.query(PerformanceReview).filter(PerformanceReview.meeting_start >= now).all()
        for review in reviews:
            if review.meeting_event_id and review.meeting_event_id not in events:
                events[review.meeting_event_id] = f"review {review.id[:8]} at {review.meeting_start:%d %b %H:%M} UTC"
        failed = 0
        for event_id, what in events.items():
            if not real:
                say(f"  would cancel {what}")
                continue
            try:
                performance_teams.cancel_meeting(event_id, note)
                say(f"  cancelled {what}")
            except performance_teams.GraphError as exc:
                failed += 1
                say(f"  FAILED {what}: {exc}")
        if real and not failed:
            for review in reviews:
                review.meeting_start = review.meeting_end = None
                review.meeting_event_id = review.meeting_join_url = None
                if review.status == "SCHEDULED":
                    review.status = "PENDING" if review.due_date >= date.today() else "MISSED"
                review.meeting_note = "Meeting cancelled (#755): a new time is being found from both calendars."
            db.commit()
        elif real:
            db.rollback()
        say(f"perf-meetings {action}: {len(events)} meetings, {len(reviews)} reviews"
            f"{'' if real else ' (dry run: nothing cancelled)'}{f', {failed} failed: nothing cleared' if failed else ''}")
        return 1 if failed else 0
    finally:
        db.close()


def perf_probe() -> int:
    """Read-only: what the app loads at login, timed on the live server, and the tables Postgres reads without an
    index. Calls GETs as an org-level user (the widest scope, as the CEO sees it)."""
    import json as _json
    import time as _time
    import urllib.request

    from sqlalchemy import text

    from app.core.database import SessionLocal
    from app.core.security import create_access_token
    from app.models.role_template import RoleTemplate
    from app.models.user import Users

    db = SessionLocal()
    try:
        q = lambda sql: db.execute(text(sql)).fetchall()  # noqa: E731
        say("== largest tables (rows, sequential scans, rows read by them, index scans)")
        for row in q("select relname, n_live_tup, seq_scan, seq_tup_read, coalesce(idx_scan, 0) "
                     "from pg_stat_user_tables order by n_live_tup desc limit 15"):
            say(f"  {row[0]}: {row[1]} rows; seq scans {row[2]} reading {row[3]} rows; index scans {row[4]}")
        say("== tables read mostly by full scans (rows read by sequential scans, most first)")
        for row in q("select relname, seq_scan, seq_tup_read, coalesce(idx_scan, 0), n_live_tup "
                     "from pg_stat_user_tables where n_live_tup > 1000 order by seq_tup_read desc limit 10"):
            say(f"  {row[0]}: {row[1]} seq scans reading {row[2]} rows vs {row[3]} index scans ({row[4]} rows)")
        try:
            rows = q("select round(mean_exec_time::numeric, 1), calls, left(regexp_replace(query, '\\s+', ' ', 'g'), 160) "
                     "from pg_stat_statements order by total_exec_time desc limit 10")
            say("== slowest queries in total (mean ms, calls, query)")
            for row in rows:
                say(f"  {row[0]} ms x {row[1]}: {row[2]}")
        except Exception as exc:  # the extension is optional; the rest of the report stands
            db.rollback()
            say(f"(pg_stat_statements not available: {str(exc).splitlines()[0][:100]})")

        user = (db.query(Users).join(RoleTemplate, RoleTemplate.id == Users.role_template_id)
                .filter(RoleTemplate.org_level_access.is_(True), Users.terminated_at.is_(None)).first())
        if user is None:
            say("no active org-level user to call as")
            return 1
        token = create_access_token({"sub": user.UserID, "type": "user", "tenant_id": user.tenant_id,
                                     "role_template_id": user.role_template_id})
    finally:
        db.close()

    # the backend listens on 8080 (deploy.yml checks the same /health); port 8000 is another service
    base = "http://127.0.0.1:8080"
    try:
        urllib.request.urlopen(f"{base}/health", timeout=5)
    except Exception as exc:
        say(f"the live server did not answer on {base}/health: {exc}")
        return 1
    say(f"== login-time requests on the live server ({base}), as an org-level user")
    for path in ("/api/v1/candidates/all", "/api/v1/jobs/all", "/api/v1/interviews", "/api/v1/offer-letter/all",
                 "/api/v1/status/all", "/api/v1/hr/users/directory", "/api/v1/analytics/hiring",
                 "/api/v1/candidates/page?page_size=50", "/api/v1/candidates/summary"):
        request = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
        started = _time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                body = response.read()
            elapsed = _time.monotonic() - started
            try:
                parsed = _json.loads(body)
                items = next((len(v) for v in (parsed.values() if isinstance(parsed, dict) else [parsed])
                              if isinstance(v, list)), "?")
            except ValueError:
                items = "?"
            say(f"  {path}: {elapsed:.2f}s, {len(body) / 1048576:.1f} MB, {items} items")
        except Exception as exc:  # report each request; one failure must not hide the others
            say(f"  {path}: failed after {_time.monotonic() - started:.2f}s: {str(exc)[:120]}")
    return 0


def load_stats() -> int:
    import subprocess

    from sqlalchemy import text

    from app.core.database import SessionLocal, engine

    def sh(cmd: str) -> str:
        try:
            return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=20).stdout.strip()
        except Exception as exc:  # a read-only report: one missing tool must not hide the rest
            return f"({cmd.split()[0]} unavailable: {exc})"

    say("== host")
    say(sh("nproc") + " CPUs; " + sh("uptime"))
    say(sh("free -m"))
    say("== backend processes (pid, threads, rss MB, cpu%, command)")
    say(sh("ps -eo pid,nlwp,rss,pcpu,args --sort=-rss | grep -E 'gunicorn|uvicorn|celery|python' | grep -v grep "
           "| awk '{printf \"%s %s %d %s \", $1, $2, $3/1024, $4; for (i=5;i<=NF && i<12;i++) printf \"%s \", $i; print \"\"}' | head -30"))
    say("== systemd unit")
    say(sh("systemctl cat wros-backend 2>/dev/null | grep -v '^#' | grep -v '^\\s*$' | head -40"))
    say(sh("systemctl show wros-backend -p EnvironmentFiles -p User -p WorkingDirectory -p Restart 2>/dev/null"))
    say("WEB_CONCURRENCY in the running backend: " + sh("for p in $(pgrep -f 'uvicorn app.main:app'); do "
        "tr '\\0' '\\n' < /proc/$p/environ 2>/dev/null | grep -E '^(WEB_CONCURRENCY|UVICORN_|DB_POOL|DB_CONNECTION)' "
        "| sed 's/=.*/=set/'; done | sort -u"))
    say("== engine pool in this process: " + str(engine.pool.status()))
    db = SessionLocal()
    try:
        q = lambda sql: db.execute(text(sql)).fetchall()  # noqa: E731
        say("== postgres")
        say(f"max_connections {q('show max_connections')[0][0]}, shared_buffers {q('show shared_buffers')[0][0]}, "
            f"work_mem {q('show work_mem')[0][0]}")
        for row in q("select coalesce(application_name,''), coalesce(state,''), count(*) from pg_stat_activity "
                     "where datname = current_database() group by 1, 2 order by 3 desc"):
            say(f"  connections app={row[0]!r} state={row[1]!r}: {row[2]}")
        say("longest running now:")
        for row in q("select now() - query_start, state, left(regexp_replace(query, '\\s+', ' ', 'g'), 140) "
                     "from pg_stat_activity where datname = current_database() and state <> 'idle' "
                     "order by 1 desc nulls last limit 8"):
            say(f"  {row[0]} {row[1]} | {row[2]}")
        has_pss = q("select count(*) from pg_extension where extname = 'pg_stat_statements'")[0][0]
        if has_pss:
            say("slowest statements by total time:")
            for row in q("select calls, round(total_exec_time)::bigint, round(mean_exec_time::numeric, 1), "
                         "left(regexp_replace(query, '\\s+', ' ', 'g'), 160) from pg_stat_statements "
                         "order by total_exec_time desc limit 15"):
                say(f"  calls {row[0]} total {row[1]} ms mean {row[2]} ms | {row[3]}")
        else:
            say("pg_stat_statements is not installed: no per-statement timings")
        say("largest tables (rows estimate, total size):")
        for row in q("select relname, n_live_tup, pg_size_pretty(pg_total_relation_size(relid)), seq_scan, "
                     "coalesce(idx_scan, 0) from pg_stat_user_tables order by pg_total_relation_size(relid) desc limit 15"):
            say(f"  {row[0]}: {row[1]} rows, {row[2]}, seq scans {row[3]}, index scans {row[4]}")
        say("tables read mostly by sequential scan (missing indexes):")
        for row in q("select relname, seq_scan, seq_tup_read, coalesce(idx_scan, 0), n_live_tup from pg_stat_user_tables "
                     "where n_live_tup > 1000 order by seq_tup_read desc limit 10"):
            say(f"  {row[0]}: {row[1]} seq scans reading {row[2]} rows, {row[3]} index scans, {row[4]} rows")
    finally:
        db.close()
    say("== nginx: upstream timeouts and errors in the last log")
    say(sh("sudo -n tail -n 4000 /var/log/nginx/error.log 2>/dev/null | grep -E 'upstream timed out|connect\\(\\) failed|"
           "no live upstreams|worker_connections' | tail -12 || echo '(no access to the nginx error log)'"))
    say(sh("sudo -n tail -n 20000 /var/log/nginx/access.log 2>/dev/null | awk '{print $9}' | sort | uniq -c | sort -rn | head -8"))
    return 0


def open_issues() -> int:
    from sqlalchemy import case

    from app.core.database import SessionLocal
    from app.models.reported_issue import CLOSED_STATUSES, ReportedIssue
    from app.services import reported_issue_service as issues

    db = SessionLocal()
    try:
        rank = case({"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}, value=ReportedIssue.severity, else_=4)
        rows = (db.query(ReportedIssue).filter(ReportedIssue.status.notin_(CLOSED_STATUSES))
                .order_by(rank, ReportedIssue.created_at).all())
        say(f"{len(rows)} issues not closed")
        for issue in rows:
            say("=" * 100)
            say(f"{issue.ticket} | {issue.status} | {issue.severity}{' blocking' if issue.blocking else ''} | "
                f"{issue.issue_type} | screen {issue.screen} | reported {issue.created_at:%Y-%m-%d %H:%M} UTC by "
                f"{issue.reporter_name or '-'} | updated {issue.updated_at:%Y-%m-%d %H:%M}")
            say(f"Summary: {issue.summary}")
            for line in (issue.description or "").splitlines()[:40]:
                say(f"  | {line}")
            say(f"Triage: {issue.triage_verdict or '-'} ({issue.triage_confidence or '-'}); root cause: "
                f"{(issue.root_cause or '-')[:600]}")
            if issue.resolution:
                say(f"Resolution: {issue.resolution[:600]}")
            for c in issues.comments(db, issue.id)[-8:]:
                say(f"  > {c.created_at:%Y-%m-%d %H:%M} {c.author_name or '-'} [{c.kind}]: {(c.body or '')[:600]}")
        return 0
    finally:
        db.close()


def issue_note(reference: str, note: str) -> int:
    from app.core.database import SessionLocal
    from app.services import reported_issue_service as issues

    if not re.fullmatch(r"#?[0-9]{1,9}", reference or ""):
        say("OPS_REFERENCE must be a ticket number (#42)")
        return 2
    if not (note or "").strip():
        say("OPS_NOTE is empty: nothing written")
        return 2
    db = SessionLocal()
    try:
        matches = issues.find_by_ticket(db, reference)
        if len(matches) != 1:
            say(f"{len(matches)} issues match {reference!r}")
            return 2
        issue = matches[0]
        issues.comment(db, issue, None, f"Engineering update: {note.strip()}")
        if issue.status == "OPEN":
            issue.status = "IN_PROGRESS"
            issues.comment(db, issue, None, "Status OPEN -> IN_PROGRESS", kind="CHANGE")
        db.commit()
        say(f"{issue.ticket}: note written; status {issue.status}")
        return 0
    finally:
        db.close()


def issue_fixed(reference: str, note: str) -> int:
    from app.core.database import SessionLocal
    from app.services import reported_issue_service as issues

    if not re.fullmatch(r"#[0-9]{1,9}", reference or ""):
        say("OPS_REFERENCE must be a ticket number with its # (#42)")
        return 2
    if not (note or "").strip():
        say("OPS_NOTE must say what was done and where (the PR)")
        return 2
    db = SessionLocal()
    try:
        matches = issues.find_by_ticket(db, reference)
        if len(matches) != 1:
            say(f"{len(matches)} issues match {reference!r}")
            return 2
        issue = issues.update(db, matches[0], None, status="FIXED", resolution=note.strip())
        db.commit()
        say(f"{issue.ticket}: status {issue.status}")
        return 0
    finally:
        db.close()


_URL_KEY = re.compile(r"([?&]key=)[^&\s'\"]+")


def _unkeyed(text: str) -> str:
    """Any API key in a URL (?key=..., &key=...) replaced, so an error message can be shown."""
    return _URL_KEY.sub(r"\1<redacted>", text)


def ai_log_scrub(apply: bool) -> int:
    """Error messages in prompt_execution_log that hold the Gemini key in a URL (older code raised requests' own
    error, whose text holds the URL): count them, and with apply redact the key in place. Nothing else changes."""
    from app.core.database import SessionLocal
    from app.models.prompt_execution_log import PromptExecutionLog

    db = SessionLocal()
    try:
        rows = db.query(PromptExecutionLog).filter(PromptExecutionLog.error_message.ilike("%key=%")).all()
        changed = [r for r in rows if _unkeyed(r.error_message) != r.error_message]
        say(f"== {len(changed)} logged error(s) hold an API key in a URL")
        if not apply:
            say("dry run: nothing changed (run again with reference=apply to redact)")
            return 0
        for row in changed:
            row.error_message = _unkeyed(row.error_message)
        db.commit()
        left = db.query(PromptExecutionLog).filter(PromptExecutionLog.error_message.ilike("%key=%")).all()
        still = sum(1 for r in left if _unkeyed(r.error_message) != r.error_message)
        say(f"== redacted {len(changed)}; still holding a key: {still}")
        return 0 if still == 0 else 1
    finally:
        db.close()


def ai_check() -> int:
    """Read-only: is Gemini usable from production? Never prints the key. One tiny call, then the last 7 days of
    logged AI calls (prompt_execution_log) by outcome."""
    import os
    import time
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import func

    from app.core.database import SessionLocal
    from app.models.prompt_execution_log import PromptExecutionLog
    from app.services import prompt_framework_service as pf

    key = os.getenv("GEMINI_API_KEY", "")
    say(f"== Gemini access as this process sees it: {'present' if key else 'MISSING'}, {len(key)} characters")
    say(f"   model: {pf.GEMINI_MODEL_NAME}")
    if key:
        for attempt in (1, 2, 3):  # Google answers 503 under load; a real fault fails all three
            started = time.monotonic()
            try:
                reply = pf._default_llm_call("Answer with the single word OK.", "Say OK.", 5, 0.0, key)
                say(f"== test call {attempt}: answered in {time.monotonic() - started:.2f}s: {reply[:40]!r}")
                break
            except Exception as exc:
                say(f"== test call {attempt} FAILED after {time.monotonic() - started:.2f}s: {_unkeyed(str(exc))[:300]}")
                time.sleep(5 * attempt)
    db = SessionLocal()
    try:
        since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=7)  # the log stores naive UTC
        rows = (db.query(PromptExecutionLog.success, func.count(PromptExecutionLog.id))
                .filter(PromptExecutionLog.created_at >= since).group_by(PromptExecutionLog.success).all())
        say(f"== logged AI calls, last 7 days: {dict((('ok' if ok else 'failed'), n) for ok, n in rows) or 'none'}")
        errors = (db.query(PromptExecutionLog.error_message, func.count(PromptExecutionLog.id))
                  .filter(PromptExecutionLog.created_at >= since, PromptExecutionLog.success.is_(False))
                  .group_by(PromptExecutionLog.error_message).order_by(func.count(PromptExecutionLog.id).desc())
                  .limit(5).all())
        for message, n in errors:
            say(f"   {n} x {_unkeyed(message or '')[:160]}")
        keyed = db.query(func.count(PromptExecutionLog.id)).filter(PromptExecutionLog.error_message.ilike("%key=%")).scalar()
        say(f"== logged errors holding an API key in a URL (all time): {keyed} (prod-ops ai-log-scrub redacts them)")
    finally:
        db.close()
    return 0


def import_status() -> int:
    """#641: the last bulk imports as stored, against the candidates actually created (counters can be wrong)."""
    from sqlalchemy import func

    from app.core.database import SessionLocal
    from app.models.candidate import Candidate
    from app.models.candidate_history import CandidateHistory
    from app.models.candidate_import import CandidateImportJob

    db = SessionLocal()
    try:
        for job in db.query(CandidateImportJob).order_by(CandidateImportJob.created_at.desc()).limit(5).all():
            say(f"import {job.id[:8]} {job.status} rows {job.next_row}/{job.total_rows} counted: {job.imported} new, "
                f"{job.duplicates} duplicates, {job.errors_count} errors; created {job.created_at} "
                f"heartbeat {job.heartbeat_at} finished {job.finished_at} file kept {job.file_blob is not None}")
            created = db.query(func.count(Candidate.candidateID)).filter(
                Candidate.recruitment_source == "bulk_import", Candidate.tenant_id == job.tenant_id,
                Candidate.candidateCreatedAt >= job.created_at,
                Candidate.candidateCreatedAt <= (job.finished_at or datetime.utcnow())).scalar()
            noted = db.query(func.count(CandidateHistory.id)).filter(
                CandidateHistory.note.like(f"Imported from {job.file_name}%"),
                CandidateHistory.event_at >= job.created_at).scalar()
            say(f"  actually created in its window: {created} candidates; import notes written: {noted}")
            for row in (job.error_rows or [])[:3]:
                say(f"  error row {row.get('row')}: {str(row.get('reason'))[:120]}")
        say(f"bulk_import candidates in total: "
            f"{db.query(func.count(Candidate.candidateID)).filter(Candidate.recruitment_source == 'bulk_import').scalar()}")
        return 0
    finally:
        db.close()


def interview_history_repair(apply: bool) -> int:
    """#642: the old cancel deleted the interview row and wrote nothing, so the history still says 'scheduled'. Each
    scheduled entry whose interview no longer exists, and that has no cancellation entry, gets one. Dry run unless
    OPS_REFERENCE=apply."""
    from app.core.database import SessionLocal
    from app.models.candidate_history import CandidateHistory
    from app.models.user import Interview

    db = SessionLocal()
    try:
        scheduled = (db.query(CandidateHistory).filter(CandidateHistory.event_type == "Interview Scheduled",
                                                       CandidateHistory.interview_id.isnot(None))
                     .order_by(CandidateHistory.event_at).all())
        existing = {i for (i,) in db.query(Interview.id).filter(
            Interview.id.in_({h.interview_id for h in scheduled}))} if scheduled else set()
        noted = {i for (i,) in db.query(CandidateHistory.interview_id).filter(
            CandidateHistory.event_type == "Interview Cancelled", CandidateHistory.interview_id.isnot(None))}
        done = set()
        for h in scheduled:
            if h.interview_id in existing or h.interview_id in noted or h.interview_id in done:
                continue
            done.add(h.interview_id)
            say(f"{h.candidateID}: interview {h.interview_id} ({(h.note or '')[:70]!r}) was deleted; "
                f"{'cancellation written' if apply else 'would write the cancellation'}")
            if apply:
                db.add(CandidateHistory(
                    candidateID=h.candidateID, event_type="Interview Cancelled", interview_id=h.interview_id,
                    performed_by_name="System (repair)",
                    note="Cancelled. The interview record was removed when it was cancelled (before 2026-12-10), "
                         "and no reason was recorded."))
        if apply:
            db.commit()
        say(f"{len(done)} deleted interviews {'repaired' if apply else 'found (dry run; OPS_REFERENCE=apply writes)'}")
        return 0
    finally:
        db.close()


def prod_query(sql: str) -> int:
    """#664: any read-only question about production, without a new command and release each time."""
    from app.core.database import SessionLocal
    from sqlalchemy.exc import SQLAlchemyError

    from app.core.prod_readonly_query import QueryRefused, run

    db = SessionLocal()
    try:
        try:
            columns, rows, truncated = run(db, sql)
        except QueryRefused as exc:
            say(f"refused: {exc}")
            return 2
        except SQLAlchemyError as exc:  # a bad column or table: say which, not a stack trace (#721)
            say(f"query failed: {str(getattr(exc, 'orig', exc)).strip().splitlines()[0]}")
            return 2
        say(" | ".join(columns))
        for row in rows:
            say(" | ".join(row))
        say(f"{len(rows)} row(s)" + (" (more not shown: the first 200)" if truncated else ""))
        return 0
    finally:
        db.close()

# #695: every timeline entry a screen wrote failed (500) from #671's release until #695's (10 Dec 2026, UTC)
HISTORY_OUTAGE = ("2026-12-10 15:30", "2026-12-10 21:45")


def history_rebuild(apply: bool) -> int:
    """#705: put back the timeline entries the screens could not write during the #695 outage. Bookings (a round
    created in the window with an interview and no 'Interview Scheduled' entry) and job submissions (an application
    made in the window with no 'Applied' entry) are rebuilt from their records. Typed activity notes kept no copy and
    cannot be rebuilt: they are counted. Idempotent. Dry run unless OPS_REFERENCE=apply."""
    from datetime import datetime

    from app.core.database import SessionLocal
    from app.models.candidate import CandidateJobApplication
    from app.models.candidate_history import CandidateHistory
    from app.models.user import Interview, InterviewPanel

    start, end = (datetime.strptime(t, "%Y-%m-%d %H:%M") for t in HISTORY_OUTAGE)
    db = SessionLocal()
    try:
        written = []
        booked = (db.query(Interview, InterviewPanel).join(InterviewPanel, Interview.panel_id == InterviewPanel.id)
                  .filter(InterviewPanel.created_at >= start, InterviewPanel.created_at < end).all())
        noted = {i for (i,) in db.query(CandidateHistory.interview_id).filter(
            CandidateHistory.event_type == "Interview Scheduled", CandidateHistory.interview_id.isnot(None))}
        for interview, panel in booked:
            if interview.id in noted:
                continue
            note = (f"{panel.round_name or 'Interview'} booked for {interview.start_time:%Y-%m-%d %H:%M} to "
                    f"{interview.end_time:%H:%M} UTC ({(interview.mode or 'online').lower()}). Restored: the entry "
                    "could not be saved when it was booked.")
            written.append(CandidateHistory(candidateID=interview.candidate_id, event_type="Interview Scheduled",
                                            interview_id=interview.id, performed_by_name="System (restored)",
                                            event_at=panel.created_at, note=note))
        applied = db.query(CandidateJobApplication).filter(CandidateJobApplication.applied_at >= start,
                                                           CandidateJobApplication.applied_at < end).all()
        for application in applied:
            if db.query(CandidateHistory.id).filter(CandidateHistory.candidateID == application.candidate_id,
                                                    CandidateHistory.event_type == "Applied",
                                                    CandidateHistory.job_id == application.job_id).first():
                continue
            written.append(CandidateHistory(candidateID=application.candidate_id, event_type="Applied",
                                            job_id=application.job_id, performed_by_name="System (restored)",
                                            event_at=application.applied_at,
                                            note="Submitted to the job. Restored: the entry could not be saved at the time."))
        for row in written:
            say(f"{row.candidateID}: {row.event_type} at {row.event_at:%Y-%m-%d %H:%M} "
                f"{'written' if apply else 'would be written'}: {row.note[:90]}")
        if apply:
            db.add_all(written)
            db.commit()
        say(f"{len(written)} timeline entries {'restored' if apply else 'to restore (dry run; reference=apply writes)'}. "
            "Typed activity notes from that window kept no copy and cannot be restored.")
        return 0
    finally:
        db.close()


def approver_why(name: str) -> int:
    from datetime import date

    from sqlalchemy import func, or_

    from app.core.database import SessionLocal
    from app.models.business_unit import BusinessUnit
    from app.models.employee import Employee
    from app.models.org_structure import OrgNode
    from app.models.timesheet_nag import TimesheetNagLog
    from app.models.user import Users
    from app.services.absence_service import is_absent
    from app.services.bu_leadership import head_user_id
    from app.services.timesheet_unlock_service import approver_chain

    def who(user_id):
        user = db.get(Users, user_id) if user_id else None
        if user is None:
            return "nobody" if not user_id else f"{user_id} (no such login)"
        flags = [f for f, on in (("TERMINATED", user.terminated_at is not None),
                                 ("ABSENT today", is_absent(db, user.UserID, date.today()))) if on]
        return f"{user.UserName} [{user.UserID[:8]}]" + (f" ({', '.join(flags)})" if flags else "")

    db = SessionLocal()
    try:
        words = [w for w in name.split() if w]
        query = db.query(Employee)
        for w in words:
            query = query.filter(or_(func.lower(Employee.first_name).contains(w.lower()),
                                     func.lower(Employee.last_name).contains(w.lower())))
        people = query.limit(5).all()
        say(f"employees matching {name!r}: {len(people)}")
        for e in people:
            login = db.get(Users, e.wros_user_id) if e.wros_user_id else None
            say(f"- {e.first_name} {e.last_name} [{e.id}] status {e.status}, company {e.company_id}, bu {e.bu_id}, "
                f"login {who(e.wros_user_id)}")
            say(f"  employee row: org_node {e.org_node_id or '-'}, reporting_manager {who(e.reporting_manager_user_id)}")
            seat_id = (login.org_node_id if login is not None else None) or e.org_node_id
            say(f"  seat used: {seat_id or 'NONE (falls back to the reporting manager on the employee row)'}")
            node = db.query(OrgNode).filter(OrgNode.id == seat_id).first() if seat_id else None
            if node is not None:
                say(f"  own seat: {node.name!r} level {node.hierarchy_level} active {node.active}")
            parent_id, seen, step = (node.parent_id if node else None), set(), 0
            while parent_id and parent_id not in seen and step < 15:
                seen.add(parent_id)
                step += 1
                up = db.query(OrgNode).filter(OrgNode.id == parent_id).first()
                holders = db.query(Users).filter(Users.org_node_id == parent_id, Users.tenant_id == e.tenant_id).all()
                say(f"  up {step}: seat {up.name if up else parent_id!r} level {up.hierarchy_level if up else '?'} "
                    f"active {up.active if up else '?'} -> holders: {', '.join(who(h.UserID) for h in holders) or 'VACANT'}")
                parent_id = up.parent_id if up else None
            unit = db.get(BusinessUnit, e.bu_id) if e.bu_id else None
            say(f"  BU {unit.name if unit else '-'}: head {who(head_user_id(db, e.bu_id, e.company_id))}, "
                f"partner {who(unit.partner_user_id if unit else None)}")
            say(f"  approver chain now: {' -> '.join(who(u.UserID) for u in approver_chain(db, e)) or 'EMPTY'}")
            for log in (db.query(TimesheetNagLog).filter(TimesheetNagLog.employee_id == e.id)
                        .order_by(TimesheetNagLog.week_starting_date.desc()).limit(4)):
                say(f"  reminders week {log.week_starting_date}: level {log.escalation_level}, last {log.last_nagged_at}, "
                    f"resolved {log.resolved}")
        return 0
    finally:
        db.close()


def interview_rename(candidate_id: str, number: int, name: str) -> int:
    from app.core.database import SessionLocal
    from app.models.user import Interview
    from app.services import interview_scheduling_service as scheduling
    from app.services import interview_wording
    from app.services.interview_meeting_service import change_meeting

    db = SessionLocal()
    try:
        ids = [i for i, n in scheduling.interview_numbers(db, candidate_id).items() if n == number]
        interview = db.get(Interview, ids[0]) if ids else None
        if interview is None:
            say(f"{candidate_id}: no interview {number}")
            return 1
        old = scheduling.rename_round(db, interview, name, by="HRMS (prod-ops)")
        db.commit()
        say(f"{candidate_id} interview {number} (id {interview.id}, {interview.status}, {interview.start_time} UTC): "
            f"round {old!r} -> {name!r}")
        say(f"Teams event: {change_meeting(db, interview.id, 'details')}")
        from app.models.candidate import Candidate
        say(f"event title now: {interview_wording.calendar_subject(db, interview, db.get(Candidate, candidate_id))}")
        return 0
    finally:
        db.close()


def interview_repair(candidate_id: str) -> int:
    from datetime import datetime

    from app.core.database import SessionLocal
    from app.models.pipeline_email import PipelineEmail
    from app.models.user import Interview
    from app.services import interview_scheduling_service as scheduling
    from app.services.interview_meeting_service import needs_meeting, queue_meeting

    db = SessionLocal()
    try:
        rows = (db.query(Interview).filter(Interview.candidate_id == candidate_id)
                .order_by(Interview.start_time).all())
        say(f"{candidate_id}: {len(rows)} interviews")
        for iv in rows:
            ref = f"{iv.id}:{iv.start_time:%Y%m%dT%H%M}" if iv.start_time else None
            invited = bool(ref) and db.query(PipelineEmail.id).filter(PipelineEmail.kind == "INTERVIEW_INVITE",
                                                                     PipelineEmail.ref == ref).first() is not None
            say(f"  interview {iv.id}: {iv.status} {iv.start_time} UTC mode {getattr(iv, 'mode', '-')} "
                f"teams event {'yes' if iv.outlook_event_id else 'NO'} link {'yes' if iv.meeting_link else 'NO'} "
                f"invitation for this time {'queued/sent' if invited else 'NONE'}")
            if iv.status != "Scheduled" or iv.start_time is None or iv.start_time <= datetime.utcnow():
                continue
            if iv.mode == "ONLINE" and not iv.outlook_event_id and iv.meeting_link:
                # the old reschedule deleted the Teams event and then wrote the dead link back on the booking
                say("    -> meeting link without a Teams event (deleted by the old reschedule): cleared, a new one follows")
                iv.meeting_link = None
                db.flush()
            if needs_meeting(iv):
                from app.models.candidate import Candidate
                person = db.get(Candidate, iv.candidate_id)
                db.commit()  # the meeting handler reads the row in its own session
                say(f"    -> Teams meeting queued: {queue_meeting(iv, person.tenant_id if person else None)}")
            if not invited:
                say(f"    -> invitation queued: {scheduling.queue_invite(db, iv)}")
        db.commit()
        return 0
    finally:
        db.close()


def delete_one_candidate(candidate_id: str) -> int:
    from app.core.database import SessionLocal
    from app.models.candidate import Candidate
    from app.services.candidate_delete_service import CandidateDeleteError, delete_candidate

    db = SessionLocal()
    try:
        candidate = db.get(Candidate, candidate_id)
        if candidate is None:
            say(f"{candidate_id} not found: nothing deleted")
            return 1
        name = f"{candidate.candidateFirstName or ''} {candidate.candidateLastName or ''}".strip()
        print(f"deleting {candidate_id} | {name} | {_masked(candidate.candidateEmail)}", flush=True)
        try:
            result = delete_candidate(db, candidate, deleted_by="prod-ops:delete-candidate")
        except CandidateDeleteError as exc:
            say(f"NOT deleted: {exc}")
            return 1
        say(f"deleted {candidate_id} ({result['records_removed']} attached record(s))")
        return 0
    finally:
        db.close()


def default_password_check() -> int:
    """Read-only. The docs once listed fixed passwords for the built-in accounts (removed 2026-12-01); this says, per
    account, whether its stored hash still matches one of them. Prints only yes/no, never a password or hash."""
    from sqlalchemy import func

    from app.core.database import SessionLocal
    from app.core.security import verify_password
    from app.models.user import Users

    published = os.getenv("OPS_PUBLISHED_PASSWORDS", "").split("|")  # passed by the workflow from a secret
    published = [p for p in published if p]
    if not published:
        say("no published passwords given (OPS_PUBLISHED_PASSWORDS secret): nothing to compare")
        return 2
    db = SessionLocal()
    try:
        for email in ("admin@blitzenx.com", "superuser@blitzenx.com", "test@blitzenx.com"):
            users = db.query(Users).filter(func.lower(Users.UserEmail) == email).all()
            if not users:
                say(f"{email}: no account")
            for user in users:
                weak = any(verify_password(p, user.UserPassword) for p in published if user.UserPassword)
                say(f"{email} ({user.UserID[:8]}...): published password still works={'YES' if weak else 'no'} "
                    f"active={user.terminated_at is None} reset_required={bool(user.password_reset_required)}")
        return 0
    finally:
        db.close()


def triage_issue(reference: str) -> int:
    """Triage one reported issue and print what an engineer needs to fix it."""
    from app.core.database import SessionLocal
    from app.services import reported_issue_service as issues
    from app.services import reported_issue_triage_service as triage

    if not re.fullmatch(r"#?[A-Za-z0-9-]{1,64}", reference or ""):
        say("OPS_REFERENCE must be a ticket number (#42) or the end of an old reference (letters, digits, dashes)")
        return 2
    db = SessionLocal()
    try:
        matches = issues.find_by_ticket(db, reference)
        if len(matches) != 1:
            say(f"{len(matches)} issues match {reference!r}: "
                + ", ".join(f"{i.ticket} ({i.reference})" for i in matches[:20]))
            return 2
        issue = matches[0]
        triage.triage(db, issue)
        db.commit()
        formerly = f" (formerly {issue.legacy_reference})" if issue.legacy_reference else ""
        say(f"{issue.ticket}{formerly} | {issue.status} | {issue.severity}{' blocking' if issue.blocking else ''}"
            f" | screen {issue.screen} | reported {issue.created_at:%Y-%m-%d %H:%M} UTC by {issue.reporter_name or '-'}")
        say(f"Summary: {issue.summary}")
        for line in (issue.description or "").splitlines():
            say(f"  | {line}")
        say("Thread:")
        for comment in issues.comments(db, issue.id)[-12:]:
            first, *rest = (comment.body or "").splitlines() or [""]
            say(f"  - {comment.created_at:%Y-%m-%d %H:%M} {comment.author_name or 'System'}: {first}")
            for line in rest:
                say(f"      {line}")
        say("Fix brief:")
        for line in triage.fix_brief(issue).splitlines():
            say(f"  {line}")
        return 0
    finally:
        db.close()


def main() -> int:
    import importlib
    importlib.import_module("app.models")  # every table known before queries
    command = os.getenv("OPS_COMMAND", "")
    if command == "enroll-dry-run":
        return enroll(dry_run=True)
    if command == "enroll":
        return enroll(dry_run=False)
    if command == "repair-employee-logins-dry-run":
        return repair_employee_logins(dry_run=True)
    if command == "repair-employee-logins":
        return repair_employee_logins(dry_run=False)
    if command == "open-tasks-report":
        return open_tasks_report()
    if command == "requisition-migration-dry-run":
        return requisition_migration(real=False)
    if command == "requisition-migration-run":
        return requisition_migration(real=True)
    if command == "default-password-check":
        return default_password_check()
    if command == "teams-transcript-check":
        return teams_transcript_check()
    if command == "triage-issue":
        return triage_issue(os.getenv("OPS_REFERENCE", "").strip())
    if command == "interview-repair":
        reference = os.getenv("OPS_REFERENCE", "")
        if not reference.startswith("CAN-"):
            say("interview-repair needs OPS_REFERENCE = the candidate ID (CAN-...)")
            return 2
        return interview_repair(reference)
    if command == "issue-fixed":
        return issue_fixed(os.getenv("OPS_REFERENCE", ""), os.getenv("OPS_NOTE", ""))
    if command == "perf-meetings":
        return perf_meetings(os.getenv("OPS_REFERENCE", "").strip() or "cancel-dry")
    if command == "perf-probe":
        return perf_probe()
    if command == "load-stats":
        return load_stats()
    if command == "ai-check":
        return ai_check()
    if command == "ai-log-scrub":
        return ai_log_scrub(apply=os.getenv("OPS_REFERENCE", "").strip() == "apply")
    if command == "import-status":
        return import_status()
    if command == "history-rebuild":
        return history_rebuild(apply=os.getenv("OPS_REFERENCE", "") == "apply")
    if command == "interview-history-repair":
        return interview_history_repair(os.getenv("OPS_REFERENCE", "").strip() == "apply")
    if command == "prod-query":
        return prod_query(os.getenv("OPS_NOTE", ""))
    if command == "approver-why":
        if not os.getenv("OPS_NOTE", "").strip():
            say("approver-why needs OPS_NOTE = part of the employee's name")
            return 2
        return approver_why(os.getenv("OPS_NOTE", "").strip())
    if command == "interview-rename":
        reference, name = os.getenv("OPS_REFERENCE", ""), os.getenv("OPS_NOTE", "").strip()
        if not reference.startswith("CAN-") or not name:
            say("interview-rename needs OPS_REFERENCE = the candidate ID, OPS_LIMIT = the interview number, OPS_NOTE = the name")
            return 2
        return interview_rename(reference, int(os.getenv("OPS_LIMIT") or "0"), name)
    if command == "open-issues":
        return open_issues()
    if command == "issue-note":
        return issue_note(os.getenv("OPS_REFERENCE", ""), os.getenv("OPS_NOTE", ""))
    if command == "thunder-why":
        reference = os.getenv("OPS_REFERENCE", "")
        if not reference.startswith("CAN-"):
            say("thunder-why needs OPS_REFERENCE = the candidate ID (CAN-...)")
            return 2
        return thunder_why(reference)
    if command == "candidate-audit":
        return candidate_audit()
    if command == "delete-candidate":
        reference = os.getenv("OPS_REFERENCE", "")
        if not reference.startswith("CAN-"):
            say("delete-candidate needs OPS_REFERENCE = the candidate ID (CAN-...)")
            return 2
        return delete_one_candidate(reference)
    if command == "test-data-report":
        return test_data_report()
    if command == "test-data-delete":
        return test_data_delete(int(os.getenv("OPS_LIMIT") or "-1"))
    if command == "smoke-candidate":
        return smoke(os.getenv("OPS_EMAIL", "").strip(), os.getenv("OPS_TIMEZONE") or "America/Los_Angeles")
    say(f"unknown OPS_COMMAND {command!r}")
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        for line in traceback.format_exc()[-3000:].splitlines():
            say(line)
        sys.exit(1)
