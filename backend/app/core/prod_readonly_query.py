"""Read-only production query for diagnosis (CEO 2026-12-10, #664: "we need to analyze these issues or we will have
too much bugs in prod"). Used by prod-ops `prod-query`: one SELECT/WITH statement, run in a READ ONLY transaction with a
statement timeout and a row cap; secret-looking columns, emails and phone columns never reach the log."""
import re
from typing import Iterable, List, Sequence, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

MAX_ROWS = 200
MAX_CELL = 200
TIMEOUT = "20s"
SECRET_COLUMN = re.compile(r"(password|passwd|hash|token|secret|api_?key|otp|salt|credential)", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_COLUMN = re.compile(r"(phone|mobile|whatsapp)", re.IGNORECASE)
COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
LITERAL = re.compile(r"'(?:[^']|'')*'")  # a quoted string, '' inside it included


class QueryRefused(ValueError):
    pass


def checked(sql: str) -> str:
    """The statement, or QueryRefused: exactly one SELECT or WITH statement (comments ignored)."""
    statement = COMMENT.sub(" ", sql or "").strip().rstrip(";").strip()
    if not statement:
        raise QueryRefused("No query given")
    if ";" in LITERAL.sub("''", statement):  # a ; inside quotes (e.g. a string_agg separator) is data (#721)
        raise QueryRefused("One statement only")
    if not re.match(r"(?is)^(select|with)\b", statement):
        raise QueryRefused("Only SELECT or WITH queries are allowed")
    return statement


def _cell(column: str, value) -> str:
    if value is None:
        return "-"
    if SECRET_COLUMN.search(column):
        return "***"
    shown = EMAIL.sub("<email>", str(value))
    if PHONE_COLUMN.search(column):  # a phone number shows its last two digits only (dates elsewhere stay readable)
        shown = "*" * max(len(shown) - 2, 0) + shown[-2:]
    return shown if len(shown) <= MAX_CELL else shown[:MAX_CELL] + "..."


def masked_rows(columns: Sequence[str], rows: Iterable[Sequence]) -> List[List[str]]:
    return [[_cell(c, v) for c, v in zip(columns, row)] for row in rows]


def run(db: Session, sql: str) -> Tuple[List[str], List[List[str]], bool]:
    """(columns, masked rows, truncated). Never writes: the transaction is READ ONLY and is rolled back."""
    statement = checked(sql)
    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
        db.execute(text(f"SET LOCAL statement_timeout = '{TIMEOUT}'"))
        result = db.execute(text(f"SELECT * FROM ({statement}) AS q LIMIT {MAX_ROWS + 1}"))
        columns = list(result.keys())
        rows = result.fetchall()
    finally:
        db.rollback()
    return columns, masked_rows(columns, rows[:MAX_ROWS]), len(rows) > MAX_ROWS
