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
