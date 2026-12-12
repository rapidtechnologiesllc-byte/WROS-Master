"""Every background job production may run, run by app.workers.scheduled_jobs_worker
(cron every 5 min). Only the jobs in enabled_names() run: SCHEDULED_JOBS_DEFAULT plus SCHEDULED_JOBS_ENABLED.

A job that contacts people outside the company (sends_external=True) must
declare a backlog_guard: a function that expires stale work before the first
run, so enabling it can never act on a months-old backlog. Jobs superseded by
the Thunder email cadence (follow-ups, campaigns, reactivation, ghosting,
keep-warm) are deliberately absent.
"""
from dataclasses import dataclass
from datetime import timedelta
from typing import Dict, Optional


SWEEP_INTERVAL = timedelta(minutes=30)  # Thunder's engagement sweep (CEO 2026-12-10, #666)


@dataclass(frozen=True)
class ScheduledJob:
    name: str
    target: str  # "package.module:function", called as fn(db)
    interval: timedelta
    timeout_s: int
    sends_external: bool = False
    daily_after_utc: Optional[str] = None  # "HH:MM": at most once per UTC day, after this time
    backlog_guard: Optional[str] = None  # "package.module:function", called as fn(db, now)


_JOBS = (
    ScheduledJob("timesheet_draft_creation", "app.services.timesheet_service:create_weekly_draft_batch",
                 timedelta(hours=6), timeout_s=300),
    # internal staff only (employee, then reporting manager); last completed week only
    ScheduledJob("timesheet_reminders", "app.services.timesheet_nag_service:run_timesheet_nag_job",
                 timedelta(days=1), timeout_s=300, daily_after_utc="13:00"),
    ScheduledJob("ar_follow_up", "app.services.ar_followup_service:run_ar_follow_up_job",
                 timedelta(days=1), timeout_s=300, daily_after_utc="09:30"),
    ScheduledJob("expire_bu_ownerships", "app.services.candidate_pool_service:expire_bu_ownerships",
                 timedelta(days=1), timeout_s=120, daily_after_utc="00:00"),
    ScheduledJob("daily_revenue_scan", "app.services.revenue_scanning_service:run_daily_revenue_scan_job",
                 timedelta(days=1), timeout_s=300, daily_after_utc="02:00"),
    ScheduledJob("reconciliation_scan", "app.services.revenue_scanning_service:run_reconciliation_scan_job",
                 timedelta(days=1), timeout_s=300, daily_after_utc="02:30"),
    # New client roles to approved sub-vendors, by email (sub_vendor_roles_service)
    ScheduledJob("sub_vendor_new_roles", "app.services.sub_vendor_roles_service:run_new_roles_job",
                 timedelta(hours=1), timeout_s=300),
    # Teams transcripts of finished interviews; recording and transcription on for upcoming ones
    # Thunder picks a paused conversation back up when its pause ends; risk and readiness scores stay current
    ScheduledJob("thunder_pause_expiry", "app.services.thunder_pause_service:run_pause_expiry_job",
                 timedelta(minutes=15), timeout_s=120),
    ScheduledJob("drop_risk_scoring", "app.services.drop_risk_service:run_drop_risk_scoring_job",
                 timedelta(hours=4), timeout_s=300),
    ScheduledJob("abandonment_scoring", "app.services.abandonment_scoring_service:run_abandonment_scoring_job",
                 timedelta(hours=6), timeout_s=300),
    ScheduledJob("joining_readiness", "app.services.joining_readiness_service:run_joining_readiness_job",
                 timedelta(hours=6), timeout_s=300),
    # a candidate who missed an interview and has not answered
    ScheduledJob("interview_no_show_followups", "app.services.interview_missed_service:run_followups",
                 timedelta(hours=1), timeout_s=120, sends_external=True,
                 backlog_guard="app.services.interview_missed_service:backlog_guard"),
    ScheduledJob("welcome_followup", "app.services.account_activation_service:run_welcome_followup_job",
                 timedelta(hours=6), timeout_s=120),
    # closes IT Admin's Microsoft 365 account/license tasks once Microsoft shows the license
    ScheduledJob("m365_license_check", "app.services.m365_account_service:run_license_check_job",
                 timedelta(minutes=30), timeout_s=120),
    ScheduledJob("interview_feedback", "app.services.interview_transcript_service:run_interview_feedback_job",
                 timedelta(minutes=15), timeout_s=120),
    # internal only: held client-contact messages escalate after one business day and expire after five
    ScheduledJob("client_contact_hold_sweep", "app.services.client_contact_holds:run_hold_sweep",
                 timedelta(minutes=30), timeout_s=120),
    ScheduledJob("interview_transcripts", "app.services.interview_transcript_service:run_interview_transcripts_job",
                 timedelta(hours=1), timeout_s=300),
    # Existing candidates get what new ones get: resumes read again when the parser improves; blank recruiter and BU
    ScheduledJob("resume_refresh", "app.services.candidate_resume_intake:run_resume_refresh_job",
                 timedelta(hours=1), timeout_s=300),
    ScheduledJob("submitted_candidates_backfill", "app.services.candidate_assignment_service:run_submitted_candidates_backfill",
                 timedelta(hours=1), timeout_s=120),
    ScheduledJob("engagement_metrics", "app.services.engagement_metrics_service:run_engagement_metrics_job",
                 timedelta(hours=4), timeout_s=300),
    # internal only: re-derives hiring stages from facts and backfills pipelines
    ScheduledJob("hiring_pipeline_sweep", "app.services.hiring_pipeline_service:run_pipeline_sweep",
                 timedelta(hours=1), timeout_s=300),
    # internal only: confirmed client start dates become placements + allocations
    ScheduledJob("client_start_date", "app.services.client_onboarding_service:run_start_date_job",
                 timedelta(days=1), timeout_s=300, daily_after_utc="01:00"),
    # internal only: last month's fully approved timesheets -> DRAFT invoice + review task for Finance
    # (Senior Manager+); the client is emailed only after Finance approves (invoice_automation_service)
    ScheduledJob("auto_invoicing", "app.services.invoice_automation_service:run_auto_invoicing",
                 timedelta(days=1), timeout_s=600, daily_after_utc="04:00",
                 backlog_guard="app.services.invoice_automation_service:backlog_guard"),
    # candidate-facing: every 30 minutes, queues first engagement (email cadence) for candidates not turned off,
    # a few per run (THUNDER_FIRST_TOUCH_PER_DAY); the cadence itself enforces send caps, window, gap and consent
    ScheduledJob("thunder_engagement_sweep", "app.services.thunder_engagement_sweep:run_sweep",
                 SWEEP_INTERVAL, timeout_s=120, sends_external=True,
                 backlog_guard="app.services.thunder_engagement_sweep:backlog_guard"),
    # internal only: employees who meet the Core certification rules get one approval task for
    # their BU Head; pending requests follow the current head (core_certification_service)
    ScheduledJob("core_certification_sweep", "app.services.core_certification_service:run_daily_sweep",
                 timedelta(days=1), timeout_s=300, daily_after_utc="05:00"),
    # candidate- and interviewer-facing: interview reminders (before the start) and feedback
    # nudges (after the end), each sent once and only near its due time
    ScheduledJob("interview_reminders", "app.services.interview_reminder_job:run",
                 timedelta(minutes=5), timeout_s=120, sends_external=True,
                 backlog_guard="app.services.interview_reminder_job:backlog_guard"),
    # candidate- and interviewer-facing: every upcoming interview against its Teams event and invitation (#676) --
    # a missing or wrong-time meeting, a cancelled interview's live invite, a missing invitation are repaired by
    # queueing the same idempotent tasks the screens use; what it cannot repair is listed in the run's result
    ScheduledJob("interview_consistency", "app.services.interview_consistency_service:run",
                 timedelta(minutes=15), timeout_s=300, sends_external=True,
                 backlog_guard="app.services.interview_consistency_service:backlog_guard"),
    # candidate- and interviewer-facing: Flash missions (jobs created in the Flash chat) -- bench
    # first, sourcing, interview scheduling as the requester, feedback chasing, until positions are
    # filled by candidates who joined (flash_mission_service); off unless FLASH_MISSIONS_ENABLED
    ScheduledJob("flash_auto_missions", "app.services.flash_mission_service:start_missions_for_open_jobs",
                 timedelta(hours=1), timeout_s=120),
    # candidate-facing: every open job's boolean search criteria capture the candidates who match (skills,
    # title, resume) and each new match gets one personal email, at most JOB_OUTREACH_PER_RUN per job per run
    # (job_search_service); every Thunder rule applies to the send
    ScheduledJob("job_search_capture", "app.services.job_search_service:run_capture_job",
                 timedelta(hours=1), timeout_s=600, sends_external=True,
                 backlog_guard="app.services.job_search_service:backlog_guard"),
    ScheduledJob("flash_mission_sweep", "app.services.flash_mission_service:run_sweep",
                 timedelta(minutes=5), timeout_s=240, sends_external=True,
                 backlog_guard="app.services.flash_mission_service:backlog_guard"),
    # internal only: every billable working employee's weekly utilization for the last completed
    # weeks (resource_management_service.run_utilization_snapshot); writes metrics, tells nobody
    ScheduledJob("utilization_snapshot", "app.services.resource_management_service:run_utilization_snapshot",
                 timedelta(days=7), timeout_s=600, daily_after_utc="06:00"),
    # internal only: one task for the renewal owner when an ACTIVE allocation ends in
    # RENEWAL_ALERT_DAYS (60/30/15) days; never twice for the same allocation, term and threshold
    ScheduledJob("renewal_alerts", "app.services.allocation_renewal_service:run_renewal_alerts",
                 timedelta(days=1), timeout_s=300, daily_after_utc="06:00"),
    # internal only: certificates expiring (CERT_EXPIRY_ALERT_DAYS before, and on the day) -- the
    # employee and their reporting manager are emailed, one renewal task per certificate term
    ScheduledJob("certification_expiry", "app.services.certification_expiry_monitor:run_expiry_monitor",
                 timedelta(days=1), timeout_s=300, daily_after_utc="03:30"),
    # internal only: Finance gets one task per client PO (work order) ending within
    # PO_EXPIRY_ALERT_DAYS, so it is renewed before hours stop being invoiceable
    ScheduledJob("po_expiry_alerts", "app.services.work_order_service:run_po_expiry_alerts",
                 timedelta(days=1), timeout_s=120, daily_after_utc="06:00"),
    # internal only: a SOW with under 20% of its hours left, or ending within 30 days, raises one ticket for the
    # client's account owner and the partner (CEO 2026-12-01)
    ScheduledJob("sow_alerts", "app.services.work_order_service:run_sow_alerts",
                 timedelta(days=1), timeout_s=120, daily_after_utc="06:10"),
    # internal only: on the last working day of the month, timesheets still waiting for their approver move up the
    # approver chain so the month's invoice is not held up (CEO 2026-12-02); other days it does nothing
    ScheduledJob("timesheet_escalation", "app.services.timesheet_unlock_service:escalate_pending_approvals",
                 timedelta(days=1), timeout_s=120, daily_after_utc="06:20"),
    # internal only: the asset ledger's daily checks (asset_service.run_asset_sweep) -- kit asked back
    # before a placement ends, a clearance for every leaver, overdue returns climbing from the holder to
    # their manager to their BU head, couriers chased, missing project kit raised with IT Admin
    ScheduledJob("asset_sweep", "app.services.asset_service:run_asset_sweep",
                 timedelta(days=1), timeout_s=600, daily_after_utc="05:30"),
    # internal only: performance reviews by the reporting chain (manager bi-weekly, BU head monthly,
    # partner quarterly) -- a task for the reviewer, a Teams meeting with the employee, the
    # recording pulled from Teams afterwards, missed reviews marked (performance_service)
    ScheduledJob("performance_reviews", "app.services.performance_service:run_performance_reviews",
                 timedelta(hours=6), timeout_s=600),
    # internal only: an email to the assignee when an open task falls due (task_notification_service);
    # assignment and next-step emails go out when the task is created, not from this job
    # internal only: a daily email per person listing their tasks due in 2 days or overdue, until done; overdue 3
    # working days copies the reporting manager, 7 the BU head (#741, CEO 2026-12-11)
    ScheduledJob("task_followups", "app.services.task_followup_service:run_task_followups",
                 timedelta(hours=1), timeout_s=300),
    # internal only: each employee's morning digest, 8 am their time, Mon-Fri: birthdays, anniversaries, their tasks
    # due and overdue, and the day's learning (#751, CEO 2026-12-12)
    ScheduledJob("employee_digest", "app.services.employee_digest_service:run_employee_digest",
                 timedelta(hours=1), timeout_s=600),
    ScheduledJob("task_due_reminders", "app.services.task_notification_service:run_due_reminders",
                 timedelta(minutes=5), timeout_s=120,
                 backlog_guard="app.services.task_notification_service:backlog_guard"),
    # internal only: an expense step left waiting past its due date goes up the chain, once per step
    ScheduledJob("expense_escalations", "app.services.expense_service:run_expense_escalations",
                 timedelta(hours=1), timeout_s=120),
    # internal only: P1/P2 notifications held outside the recipient's business hours are sent once
    # the hold ends (notification_service); nothing released them before this job
    ScheduledJob("notification_release", "app.services.notification_service:release_pending_notifications",
                 timedelta(minutes=5), timeout_s=120,
                 backlog_guard="app.services.notification_service:release_backlog_guard"),
    # internal only: a reported issue left in READY_FOR_RETEST past RETEST_AUTO_CLOSE_DAYS closes as fixed and its
    # reporter is told (reported_issue_service)
    ScheduledJob("reported_issue_retest_close", "app.services.reported_issue_service:run_retest_auto_close",
                 timedelta(hours=6), timeout_s=120),
    # Wishes go by themselves (occasion_email_service), so there are no drafts to approve any more
    ScheduledJob("occasion_emails", "app.services.occasion_email_service:run_occasion_emails_job",
                 timedelta(days=1), timeout_s=300, daily_after_utc="13:30"),
    ScheduledJob("birthday_drafts", "app.services.culture_agent_service:generate_birthday_drafts",
                 timedelta(days=1), timeout_s=120, daily_after_utc="03:00"),
)

JOBS: Dict[str, ScheduledJob] = {job.name: job for job in _JOBS}

# what each job does, in words for System > Background Jobs (#672), where each can be paused and resumed
ABOUT: Dict[str, str] = {
    "timesheet_draft_creation": "Creates each employee's weekly draft timesheet",
    "timesheet_reminders": "Emails employees with missing timesheets, then escalates to their approver",
    "ar_follow_up": "Follows up on unpaid client invoices",
    "expire_bu_ownerships": "Releases candidates a business unit has held too long",
    "daily_revenue_scan": "Daily revenue scan",
    "reconciliation_scan": "Revenue reconciliation scan",
    "sub_vendor_new_roles": "Emails approved sub-vendors about new client roles",
    "thunder_pause_expiry": "Resumes Thunder conversations whose pause has ended",
    "drop_risk_scoring": "Scores the risk of a candidate dropping out",
    "abandonment_scoring": "Scores candidates who may abandon the process",
    "joining_readiness": "Scores how ready a joining candidate is",
    "interview_no_show_followups": "Follows up with candidates who missed an interview",
    "welcome_followup": "Follows up on account welcome emails not acted on",
    "m365_license_check": "Closes Microsoft 365 account tasks once the license shows",
    "interview_feedback": "Builds interview feedback from Teams transcripts",
    "client_contact_hold_sweep": "Escalates and expires held client-contact messages",
    "interview_transcripts": "Pulls Teams transcripts of finished interviews",
    "resume_refresh": "Reads resumes again when the parser improves",
    "submitted_candidates_backfill": "Fills in recruiter and business unit on submitted candidates",
    "engagement_metrics": "Refreshes candidate engagement metrics",
    "hiring_pipeline_sweep": "Keeps every candidate's hiring stage in line with the facts",
    "client_start_date": "Turns confirmed client start dates into placements",
    "auto_invoicing": "Drafts last month's invoices for Finance to review",
    "thunder_engagement_sweep": "Thunder: first emails to candidates not yet contacted",
    "core_certification_sweep": "Raises Core certification approvals for BU heads",
    "interview_reminders": "Interview reminders and feedback nudges",
    "interview_consistency": "Checks each upcoming interview against its Teams meeting and invitation, repairs what it can, and reads the attendees' replies",
    "flash_auto_missions": "Starts Flash missions for open jobs",
    "job_search_capture": "Emails matching candidates about open jobs",
    "flash_mission_sweep": "Runs Flash missions: sourcing, scheduling, chasing feedback",
    "utilization_snapshot": "Weekly utilization snapshot",
    "renewal_alerts": "Tasks for allocations nearing their end",
    "certification_expiry": "Emails employees and managers about expiring certificates",
    "po_expiry_alerts": "Tasks for Finance on client POs nearing their end",
    "sow_alerts": "Tickets for SOWs running out of hours or time",
    "timesheet_escalation": "Month end: moves waiting timesheet approvals up the chain",
    "asset_sweep": "Asset ledger checks: returns, clearances, couriers",
    "performance_reviews": "Schedules performance reviews by the reporting chain",
    "task_due_reminders": "Emails people when their open tasks fall due",
    "task_followups": "Escalates tasks overdue 3+ working days to the manager, 7+ to the BU head",
    "employee_digest": "Each employee's morning digest: birthdays, anniversaries, tasks and the day's learning",
    "expense_escalations": "Escalates expense approvals left waiting",
    "notification_release": "Sends notifications held outside business hours",
    "reported_issue_retest_close": "Closes reported issues left waiting for a retest",
    "occasion_emails": "Birthday and anniversary wishes",
    "birthday_drafts": "Prepares birthday messages",
}


def enabled_names() -> list:
    """The jobs this deployment runs: the defaults every deployment runs, plus the deployment's own additions
    (SCHEDULED_JOBS_ENABLED). An addition never removes a default; a job is stopped by pausing it (#672)."""
    from app.core.config import settings

    names = []
    for name in f"{settings.SCHEDULED_JOBS_DEFAULT},{settings.SCHEDULED_JOBS_ENABLED or ''}".split(","):
        if name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names
