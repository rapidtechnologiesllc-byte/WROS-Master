"""#664: the read-only production query refuses anything but one SELECT, never writes, and masks what must not be
logged."""
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import prod_readonly_query as q


@pytest.fixture
def db(test_db_engine):
    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.mark.parametrize("sql", ["", "delete from users", "update users set \"UserName\"='x'", "drop table users",
                                 "select 1; delete from users", "insert into users default values",
                                 "-- select\ndelete from users", "select 'a;b'; delete from users",
                                 "select 'it''s'; delete from users"])
def test_anything_but_one_select_is_refused(sql):
    with pytest.raises(q.QueryRefused):
        q.checked(sql)


def test_select_and_with_pass_and_comments_are_ignored():
    assert q.checked("select 1;") == "select 1"
    assert q.checked("/* why */ with a as (select 1) select * from a") .startswith("with a")


def test_a_semicolon_inside_quotes_is_data():
    assert q.checked("select string_agg(x, '; ') from (select 'a' as x) t") .endswith("t")
    assert q.checked("select 'it''s; fine'") == "select 'it''s; fine'"


def test_a_write_hidden_in_a_cte_is_refused_by_the_database(db):
    with pytest.raises(Exception):
        q.run(db, "with x as (update tenants set name = name returning id) select * from x")


def test_secret_columns_emails_and_phones_are_masked():
    rows = q.masked_rows(["UserPassword", "api_key", "note", "candidatePhone", "sent_at"],
                         [("hunter2", "k-1", "mail bob@example.com", "+1 (415) 555-0199", "2026-12-10 06:46:30")])
    assert rows == [["***", "***", "mail <email>", "*" * 15 + "99", "2026-12-10 06:46:30"]]


def test_rows_are_capped_and_values_truncated(db, monkeypatch):
    monkeypatch.setattr(q, "MAX_ROWS", 3)
    columns, rows, truncated = q.run(db, "select g, repeat('x', 500) as long from generate_series(1, 10) g")
    assert columns == ["g", "long"] and len(rows) == 3 and truncated
    assert rows[0][1].endswith("...") and len(rows[0][1]) == q.MAX_CELL + 3
    assert db.execute(text("select 1")).scalar() == 1  # the session is usable after the rollback
