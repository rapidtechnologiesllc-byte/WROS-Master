"""Each employee's morning digest (#751, CEO 2026-12-12), Monday to Friday from 8 am in their own time zone.

Contents: whose birthday and work anniversary it is today (day and month only, never a birth year), the reader's own
tasks due today, overdue and due within 2 days, and the day's learning.

The learning (CEO: "short, informative and attractive for the employee to read or it is just waste of time"):
- It is always written by AI from a news item of the last 7 days on the day's topic: a title of at most 8 words,
  what happened in 2 sentences, why it matters to the reader, one thing to try today, and the source link.
- It is written up to 3 working days ahead, so an unreliable AI provider gets many attempts.
- A day without one leaves the section out; the digest never carries a dull or invented item.

One email per person per day (a deterministic key), so the hourly run never sends twice. This digest replaces the
personal list task_followups used to send; that job keeps the manager and BU head escalations.
"""
import html
import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Callable, Dict, List, Optional
from urllib.parse import quote
from xml.etree import ElementTree

import requests
from sqlalchemy.orm import Session

from app.models.daily_learning import DailyLearning, DailyLearningTopic
from app.models.employee import Employee
from app.models.task import Task
from app.models.user import Users
from app.services.task_followup_service import (DAYS_BEFORE_DUE, OPEN_STATUSES, _local, _ready,
                                                working_days_overdue)

logger = logging.getLogger(__name__)

PREPARE_DAYS_AHEAD = 3
NEWS_MAX_AGE_DAYS = 7
NEWS_ITEMS_PER_EDITION = 5
NEWS_TIMEOUT_SECONDS = 15
NEWS_URL = "https://news.google.com/rss/search?q={query}&hl={lang}&gl={country}&ceid={country}:en"
NEWS_EDITIONS = (("en-US", "US"), ("en-IN", "IN"))  # our people work in the US and India
MAX_TASKS = 15
NOT_EMPLOYED = ("PRE_JOINING", "EXITED")

PROMPT_TYPE = "employee_daily_learning"
SYSTEM_PROMPT = (
    "You write a one-minute daily learning for the employees of an IT consulting company in the US and India. Pick the one "
    "news item below that is most useful and interesting to an ordinary employee, and write about it in plain, warm "
    "English. Never invent facts beyond the item. Reply with JSON only: "
    '{"item": <number>, "title": "<catchy, at most 8 words>", "what_happened": "<2 short sentences>", '
    '"why_it_matters": "<1 sentence, to the reader>", "try_this": "<1 concrete action for today>"}')


# --- the learning ---------------------------------------------------------------------------------------------------

def working_days_from(day: date, count: int) -> List[date]:
    days, current = [], day
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days


def topic_for(db: Session, tenant_id: int, day: date) -> Optional[DailyLearningTopic]:
    if day.weekday() > 4:
        return None
    week = "A" if day.isocalendar()[1] % 2 else "B"
    return (db.query(DailyLearningTopic)
            .filter_by(tenant_id=tenant_id, week=week, weekday=day.weekday(), enabled=True).first())


def fetch_news(query: str, http_get: Callable = requests.get) -> List[Dict]:
    """Recent news on the query from the US and India editions: [{title, source, url, published, snippet}]."""
    items, seen = [], set()
    for lang, country in NEWS_EDITIONS:
        url = NEWS_URL.format(query=quote(f"{query} when:{NEWS_MAX_AGE_DAYS}d"), lang=lang, country=country)
        response = http_get(url, timeout=NEWS_TIMEOUT_SECONDS, headers={"User-Agent": "HRMS daily digest"})
        response.raise_for_status()
        taken = 0
        for node in ElementTree.fromstring(response.content).iter("item"):
            title = (node.findtext("title") or "").strip()
            link = (node.findtext("link") or "").strip()
            source = (node.findtext("source") or "").strip()
            if source and title.endswith(f" - {source}"):
                title = title[:-len(source) - 3].strip()
            snippet = re.sub(r"<[^>]+>", " ", node.findtext("description") or "")
            if title and link and title.lower() not in seen:
                seen.add(title.lower())
                items.append({"title": title, "url": link, "source": source, "published": node.findtext("pubDate") or "",
                              "snippet": re.sub(r"\s+", " ", html.unescape(snippet)).strip()[:300]})
                taken += 1
            if taken >= NEWS_ITEMS_PER_EDITION:
                break
    return items


def _write(db: Session, tenant_id: int, topic: DailyLearningTopic, items: List[Dict],
           llm_call: Optional[Callable]) -> Dict:
    from app.services.prompt_framework_service import call_llm

    listing = "\n".join(f"{i + 1}. {it['title']} ({it['source']}, {it['published']}): {it['snippet']}"
                        for i, it in enumerate(items))
    text = call_llm(db, str(tenant_id), None, PROMPT_TYPE, "1", SYSTEM_PROMPT,
                    f"Topic: {topic.name}\nNews items:\n{listing}", 400, 0.6, llm_call=llm_call)
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise ValueError(f"The learning reply had no JSON: {(text or '')[:200]}")
    written = json.loads(match.group(0))
    index = int(written.get("item") or 1) - 1
    if not 0 <= index < len(items):
        raise ValueError(f"The learning reply picked item {index + 1} of {len(items)}")
    for field in ("title", "what_happened", "why_it_matters", "try_this"):
        if not str(written.get(field) or "").strip():
            raise ValueError(f"The learning reply has no {field}")
    if len(written["title"].split()) > 12:
        raise ValueError(f"The learning title is too long: {written['title']}")
    return {**{k: str(written[k]).strip() for k in ("title", "what_happened", "why_it_matters", "try_this")},
            "source_name": items[index]["source"][:200] or None, "source_url": items[index]["url"][:1000]}


def prepare_learnings(db: Session, tenant_id: int, today: date, *, news: Callable = fetch_news,
                      llm_call: Optional[Callable] = None) -> Dict:
    """Write the learning for each of the next working days that has none yet. A failure is counted and tried again
    next run, never replaced by a weaker item."""
    result = {"written": 0, "failed": 0, "errors": []}
    for day in working_days_from(today, PREPARE_DAYS_AHEAD):
        if db.query(DailyLearning).filter_by(tenant_id=tenant_id, day=day).first() is not None:
            continue
        topic = topic_for(db, tenant_id, day)
        if topic is None:
            continue
        name, query = topic.name, topic.news_query
        try:
            items = news(query)
            if not items:
                raise ValueError(f"no news in the last {NEWS_MAX_AGE_DAYS} days for '{query}'")
            written = _write(db, tenant_id, topic, items, llm_call)
            with db.begin_nested():  # this day's row only; nothing else of the caller's is undone on failure
                db.add(DailyLearning(tenant_id=tenant_id, day=day, topic=name, **written))
            db.commit()
            result["written"] += 1
        except Exception as exc:  # retried next run; the digest leaves the section out until then
            result["failed"] += 1
            result["errors"].append(f"{day}: {exc}"[:300])
            logger.error(f"[EmployeeDigest] learning for {day} ({name}) not written: {exc}")
    return result


# --- the digest ------------------------------------------------------------------------------------------------------

def _is_today(day: Optional[date], today: date) -> bool:
    from app.services.occasion_email_service import _is_today as same_day

    return same_day(day, today)


def _occasions(db: Session, tenant_id: int, today: date) -> Dict[str, List[str]]:
    people = (db.query(Employee).filter(Employee.tenant_id == tenant_id, Employee.status.notin_(NOT_EMPLOYED)).all())
    name = lambda e: f"{e.first_name} {e.last_name or ''}".strip()  # noqa: E731
    birthdays = sorted(name(e) for e in people if _is_today(e.date_of_birth, today))
    anniversaries = sorted(
        (f"{name(e)} ({today.year - e.joining_date.year} year{'s' if today.year - e.joining_date.year != 1 else ''})")
        for e in people if e.joining_date and today.year > e.joining_date.year and _is_today(e.joining_date, today))
    return {"birthdays": birthdays, "anniversaries": anniversaries}


def _my_tasks(db: Session, user: Users, today: date) -> Dict[str, List[Task]]:
    horizon = datetime.combine(today + timedelta(days=DAYS_BEFORE_DUE + 1), datetime.min.time())
    tasks = (db.query(Task).filter(Task.assigned_to_user_id == user.UserID, Task.status.in_(OPEN_STATUSES),
                                   Task.due_date.isnot(None), Task.due_date < horizon).order_by(Task.due_date).all())
    return {"overdue": [t for t in tasks if t.due_date.date() < today],
            "today": [t for t in tasks if t.due_date.date() == today],
            "soon": [t for t in tasks if t.due_date.date() > today]}


def _section(title: str, rows: List[str]) -> str:
    if not rows:
        return ""
    items = "".join(f'<li style="margin:4px 0">{row}</li>' for row in rows)
    return (f'<div style="background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:14px 18px;margin:12px 0">'
            f'<div style="font-weight:600;font-size:15px;margin-bottom:6px">{html.escape(title)}</div>'
            f'<ul style="margin:0;padding-left:18px;font-size:14px;color:#374151">{items}</ul></div>')


def _task_row(task: Task, today: date) -> str:
    from app.services.staff_mail_service import app_link

    late = working_days_overdue(task.due_date.date(), today)
    when = (f"{late} working day{'s' if late != 1 else ''} overdue" if late
            else "due today" if task.due_date.date() == today else f"due {task.due_date:%a %d %b}")
    link = app_link(f"/my-tasks?task={task.id}")
    return (f'<a href="{html.escape(link, quote=True)}" style="color:#1d4ed8;text-decoration:none">'
            f"#{task.id} {html.escape(task.title or '')}</a> &middot; {when}")


def _learning_card(learning: DailyLearning) -> str:
    e = html.escape
    source = e(learning.source_name or "Read the story")
    return ('<div style="background:#fff7ed;border:1px solid #fed7aa;border-radius:10px;padding:16px 18px;margin:12px 0">'
            f'<div style="font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:#c2410c">'
            f"Today's learning &middot; {e(learning.topic)}</div>"
            f'<div style="font-size:18px;font-weight:700;margin:6px 0 8px;color:#111827">{e(learning.title)}</div>'
            f'<p style="margin:0 0 8px;font-size:14px;color:#374151">{e(learning.what_happened)}</p>'
            f'<p style="margin:0 0 6px;font-size:14px"><b>Why it matters to you:</b> {e(learning.why_it_matters)}</p>'
            f'<p style="margin:0 0 8px;font-size:14px"><b>Try this today:</b> {e(learning.try_this)}</p>'
            f'<a href="{e(learning.source_url, quote=True)}" style="font-size:13px;color:#c2410c">{source} &rarr;</a>'
            "</div>")


def build_digest(db: Session, user: Users, today: date, occasions: Dict, learning: Optional[DailyLearning]) -> Optional[Dict]:
    """The subject and body for this person today, or None when there is nothing at all to say."""
    from app.services.staff_mail_service import app_link

    tasks = _my_tasks(db, user, today)
    overdue, due_today, soon = tasks["overdue"], tasks["today"], tasks["soon"]
    if not (occasions["birthdays"] or occasions["anniversaries"] or overdue or due_today or soon or learning):
        return None
    e = html.escape
    body = "".join([
        _section("Birthdays today", [f"&#127874; {e(n)}" for n in occasions["birthdays"]]),
        _section("Work anniversaries today", [f"&#127881; {e(n)}" for n in occasions["anniversaries"]]),
        _section(f"Overdue ({len(overdue)})", [_task_row(t, today) for t in overdue[:MAX_TASKS]]),
        _section(f"Due today ({len(due_today)})", [_task_row(t, today) for t in due_today[:MAX_TASKS]]),
        _section(f"Coming up in the next {DAYS_BEFORE_DUE} days ({len(soon)})", [_task_row(t, today) for t in soon[:MAX_TASKS]]),
        _learning_card(learning) if learning is not None else "",
    ])
    first = (user.UserName or user.UserEmail.split("@")[0]).split()[0]
    page = (f'<div style="font-family:Segoe UI,Arial,sans-serif;max-width:620px;margin:0 auto;background:#f3f4f6;padding:16px">'
            f'<div style="background:#ea580c;color:#fff;border-radius:10px;padding:18px 20px">'
            f'<div style="font-size:12px;text-transform:uppercase;letter-spacing:.05em">Daily digest &middot; {today:%A, %d %b}</div>'
            f'<div style="font-size:22px;font-weight:700;margin-top:6px">Good morning, {e(first)}</div></div>'
            f"{body}"
            f'<p style="text-align:center;font-size:13px"><a href="{e(app_link("/my-tasks"), quote=True)}" '
            f'style="color:#1d4ed8">Open My Tasks</a></p></div>')
    parts = []
    if overdue:
        parts.append(f"{len(overdue)} overdue")
    if due_today:
        parts.append(f"{len(due_today)} due today")
    if learning is not None:
        parts.append(learning.title)
    subject = f"Your day, {today:%a %d %b}" + (f": {', '.join(parts)}" if parts else "")
    return {"subject": subject[:250], "html": page, "tasks": overdue + due_today + soon}


def run_employee_digest(db: Session, now: Optional[datetime] = None, *, news: Callable = fetch_news,
                        llm_call: Optional[Callable] = None) -> Dict:
    """Scheduled job employee_digest (hourly; each person's digest once a day)."""
    from app.services.staff_mail_service import queue_staff_html
    from app.services.task_communication_service import record

    now = now or datetime.utcnow()
    people = (db.query(Users, Employee).join(Employee, Employee.wros_user_id == Users.UserID)
              .filter(Users.terminated_at.is_(None), Employee.status.notin_(NOT_EMPLOYED)).all())
    result = {"sent": 0, "already": 0, "nothing": 0, "failed": 0, "learnings_written": 0, "learning_errors": []}
    prepared, occasions, learnings = set(), {}, {}
    for user, _employee in people:
        if not user.UserEmail:
            continue
        tenant = user.tenant_id
        if tenant not in prepared:  # once a run per tenant, from the earliest local date in use
            outcome = prepare_learnings(db, tenant, _local(user, now).date() - timedelta(days=1), news=news,
                                        llm_call=llm_call)
            result["learnings_written"] += outcome["written"]
            result["learning_errors"] += outcome["errors"]
            prepared.add(tenant)
        today = _ready(user, now)
        if today is None:
            continue
        try:
            if (tenant, today) not in occasions:
                occasions[(tenant, today)] = _occasions(db, tenant, today)
                learnings[(tenant, today)] = db.query(DailyLearning).filter_by(tenant_id=tenant, day=today).first()
            if learnings[(tenant, today)] is None:
                result["sent_without_learning"] = result.get("sent_without_learning", 0) + 1
            digest = build_digest(db, user, today, occasions[(tenant, today)], learnings[(tenant, today)])
            if digest is None:
                result["nothing"] += 1
                continue
            if not queue_staff_html(user, key=f"digest-{user.UserID}-{today:%Y%m%d}", subject=digest["subject"],
                                    html_body=digest["html"]):
                result["already"] += 1
                continue
            for task in digest["tasks"]:  # the task's trail shows each reminder
                record(db, task, direction="OUT", channel="EMAIL", counterpart=user.UserEmail,
                       subject=digest["subject"], summary="Listed in the morning digest", status="QUEUED")
            db.commit()
            result["sent"] += 1
        except Exception as exc:  # one person's digest must not stop the others; counted and raised at the end
            db.rollback()
            result["failed"] += 1
            logger.error(f"[EmployeeDigest] {user.UserID}: {exc}", exc_info=True)
    logger.info(f"[EmployeeDigest] {result}")
    if result["failed"]:
        raise RuntimeError(f"{result['failed']} digest(s) not queued (see log); {result}")
    if result.get("sent_without_learning") and result["learning_errors"]:
        # the digests went; the job shows FAILED so a learning that could not be written is seen, not hidden
        raise RuntimeError(f"Digests went without today's learning: {result['learning_errors'][:3]}")
    return result
