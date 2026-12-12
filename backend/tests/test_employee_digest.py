"""#751 (CEO 2026-12-12): each employee's morning digest, Mon-Fri from 8 am their time: birthdays, work anniversaries,
their tasks due today, overdue and coming up, and a one-minute learning written from current news ("short,
informative and attractive ... or it is just waste of time")."""
import json
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest

from app.models.daily_learning import DailyLearning, DailyLearningTopic
from app.models.task import Task
from app.services import employee_digest_service as digest
from tests import factories

QUEUE = "app.services.staff_mail_service.queue_staff_html"
NOW = datetime(2026, 12, 14, 9, 0)  # Monday 9 am UTC; ISO week 51 (odd): week A
NEWS = [{"title": "New phishing wave copies payroll emails", "url": "https://news.example/phish", "source": "Example News",
         "published": "Sun, 13 Dec 2026", "snippet": "Attackers imitate HR payroll notices."},
        {"title": "Chip maker earnings", "url": "https://news.example/chips", "source": "Example Wire",
         "published": "Sat, 12 Dec 2026", "snippet": "Quarterly results."}]
WRITTEN = {"item": 1, "title": "Fake payroll emails are back", "what_happened": "Scammers copy payroll notices. "
           "They ask you to log in to see your pay slip.", "why_it_matters": "One click can hand over your account.",
           "try_this": "Open pay slips only from the HRMS, never from an email link."}


@pytest.fixture
def world(db):
    from app.models.tenant import Tenant

    if db.get(Tenant, 1) is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    for week, weekday in (("A", d) for d in range(5)):
        if not db.query(DailyLearningTopic).filter_by(tenant_id=1, week=week, weekday=weekday).first():
            db.add(DailyLearningTopic(tenant_id=1, week=week, weekday=weekday, name=f"Topic {week}{weekday}",
                                      news_query="phishing scam"))
    for week, weekday in (("B", d) for d in range(5)):
        if not db.query(DailyLearningTopic).filter_by(tenant_id=1, week=week, weekday=weekday).first():
            db.add(DailyLearningTopic(tenant_id=1, week=week, weekday=weekday, name=f"Topic {week}{weekday}",
                                      news_query="career skills"))
    db.query(DailyLearning).filter(DailyLearning.tenant_id == 1).delete()
    reader = factories.user(db, UserName="Riya Reader", timezone="UTC")
    factories.employee(db, wros_user_id=reader.UserID, first_name="Riya", last_name="Reader", status="BENCH",
                       joining_date=date(2025, 3, 1), date_of_birth=date(1990, 6, 1))
    birthday = factories.employee(db, first_name="Bina", last_name="Birthday", status="BENCH",
                                  joining_date=date(2025, 1, 5), date_of_birth=date(1991, 12, 14))
    anniversary = factories.employee(db, first_name="Arun", last_name="Anniversary", status="ALLOCATED",
                                     joining_date=date(2023, 12, 14))
    db.commit()
    return {"reader": reader, "birthday": birthday, "anniversary": anniversary}


def _llm(reply):
    return lambda system, user, max_tokens, temperature: reply


def _task(db, who, title, due):
    task = Task(title=title, tenant_id=1, assigned_to_user_id=who.UserID, status="NEW", priority="MEDIUM", due_date=due)
    db.add(task)
    db.commit()
    return task


def test_topics_rotate_over_two_weeks(db, world):
    assert digest.topic_for(db, 1, date(2026, 12, 14)).week == "A"  # ISO week 51
    assert digest.topic_for(db, 1, date(2026, 12, 21)).week == "B"
    assert digest.topic_for(db, 1, date(2026, 12, 19)) is None  # Saturday


def test_the_learning_is_written_ahead_from_news_and_kept_short(db, world):
    result = digest.prepare_learnings(db, 1, date(2026, 12, 14), news=lambda q: NEWS, llm_call=_llm(json.dumps(WRITTEN)))
    assert result["written"] == digest.PREPARE_DAYS_AHEAD
    learning = db.query(DailyLearning).filter_by(tenant_id=1, day=date(2026, 12, 14)).one()
    assert learning.title == WRITTEN["title"] and learning.source_url == "https://news.example/phish"
    assert learning.source_name == "Example News"
    again = digest.prepare_learnings(db, 1, date(2026, 12, 14), news=lambda q: NEWS, llm_call=_llm("{}"))
    assert again["written"] == 0 and again["failed"] == 0  # written once, never rewritten


@pytest.mark.parametrize("reply", ["the AI is down", json.dumps({**WRITTEN, "item": 9}),
                                   json.dumps({**WRITTEN, "try_this": ""}),
                                   json.dumps({**WRITTEN, "title": "a " * 20})])
def test_no_weak_learning_is_ever_stored(db, world, reply):
    result = digest.prepare_learnings(db, 1, date(2026, 12, 14), news=lambda q: NEWS, llm_call=_llm(reply))
    assert result["written"] == 0 and result["failed"] == digest.PREPARE_DAYS_AHEAD
    assert db.query(DailyLearning).filter_by(tenant_id=1).count() == 0


def test_the_digest_shows_occasions_tasks_and_the_learning_once_a_day(db, world):
    reader = world["reader"]
    overdue = _task(db, reader, "Write the review", NOW - timedelta(days=3))
    today = _task(db, reader, "Call the client", NOW + timedelta(hours=2))
    soon = _task(db, reader, "Prepare the deck", NOW + timedelta(days=2))
    later = _task(db, reader, "Plan next quarter", NOW + timedelta(days=9))
    with patch(QUEUE, return_value=True) as queue:
        result = digest.run_employee_digest(db, now=NOW, news=lambda q: NEWS, llm_call=_llm(json.dumps(WRITTEN)))
    calls = {c.args[0].UserID: c.kwargs for c in queue.call_args_list}
    mail = calls[reader.UserID]
    page = mail["html_body"]
    assert "Bina Birthday" in page and "1991" not in page
    assert "Arun Anniversary (3 years)" in page
    for task in (overdue, today, soon):
        assert f"#{task.id}" in page
    assert f"#{later.id}" not in page
    assert page.index("Write the review") < page.index("Call the client")  # overdue first
    assert WRITTEN["title"] in page and "https://news.example/phish" in page and "Try this today" in page
    assert mail["key"] == f"digest-{reader.UserID}-20261214"
    assert "1 overdue" in mail["subject"] and "1 due today" in mail["subject"]
    assert result["sent"] >= 1 and result["failed"] == 0


def test_no_digest_at_the_weekend_or_before_8_am(db, world):
    with patch(QUEUE, return_value=True) as queue:
        digest.run_employee_digest(db, now=datetime(2026, 12, 12, 9, 0), news=lambda q: NEWS,
                                   llm_call=_llm(json.dumps(WRITTEN)))  # Saturday
        digest.run_employee_digest(db, now=datetime(2026, 12, 14, 6, 0), news=lambda q: NEWS,
                                   llm_call=_llm(json.dumps(WRITTEN)))  # Monday 6 am
    assert world["reader"].UserID not in {c.args[0].UserID for c in queue.call_args_list}


def test_without_a_learning_the_digest_still_goes_and_the_job_says_why(db, world):
    _task(db, world["reader"], "Call the client", NOW + timedelta(hours=2))
    with patch(QUEUE, return_value=True) as queue:
        with pytest.raises(RuntimeError, match="without today's learning"):
            digest.run_employee_digest(db, now=NOW, news=lambda q: NEWS, llm_call=_llm("the AI is down"))
    page = {c.args[0].UserID: c.kwargs for c in queue.call_args_list}[world["reader"].UserID]["html_body"]
    assert "Call the client" in page and "Today's learning" not in page


def test_news_is_read_from_the_feed():
    feed = b"""<?xml version="1.0"?><rss><channel><item><title>Scam alert - N Example</title><link>https://n.example/1</link>
    <source url="https://n.example">N Example</source><pubDate>Sun, 13 Dec 2026</pubDate>
    <description>&lt;a&gt;Scam&lt;/a&gt; details</description></item></channel></rss>"""

    class Reply:
        content = feed

        def raise_for_status(self):
            return None

    urls = []
    items = digest.fetch_news("phishing", http_get=lambda url, **kw: urls.append(url) or Reply())
    assert len(urls) == 2 and "gl=IN" in urls[1]  # US and India editions; the same story once
    assert items == [{"title": "Scam alert", "url": "https://n.example/1", "source": "N Example",
                      "published": "Sun, 13 Dec 2026", "snippet": "Scam details"}]
