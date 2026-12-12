"""Fit a text value to its column (#731): a value longer than the column is cut at the limit, with a log line naming the
column, so one long field from an email or a resume never fails the whole save."""
import logging

logger = logging.getLogger(__name__)


def fit(obj, field: str, value):
    """`value`, cut to the length of `obj`'s column `field` when it is text and too long."""
    if not isinstance(value, str):
        return value
    column = obj.__table__.columns.get(field)
    length = getattr(getattr(column, "type", None), "length", None)
    if not length or len(value) <= length:
        return value
    logger.warning(f"[ColumnFit] {obj.__tablename__}.{field}: {len(value)} characters cut to {length}")
    return value[:length - 1].rstrip() + "\u2026"
