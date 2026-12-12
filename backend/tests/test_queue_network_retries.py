"""#731: a network fault (a Graph timeout) is retried over about 24 hours instead of 5 tries in 20 minutes, and a
long value read from a candidate's email is cut to its column instead of failing the whole inbound reply."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import requests

from app.core.column_fit import fit
from app.models.candidate import Candidate
from app.services.email_retry_strategy import EmailRetryStrategy
from app.workers import message_queue_worker as worker

NOW = datetime(2026, 12, 14, 9, 0)


def _message(retry_count=0):
    return SimpleNamespace(retry_count=retry_count, status="PROCESSING", error=None, completed_at=None,
                           next_retry_at=None)


def test_network_faults_are_recognised_through_the_cause_chain():
    try:
        try:
            raise requests.ReadTimeout("HTTPSConnectionPool(host='graph.microsoft.com'): Read timed out.")
        except requests.ReadTimeout as inner:
            raise RuntimeError("Graph send failed") from inner
    except RuntimeError as outer:
        assert EmailRetryStrategy.is_transient(outer)
    assert EmailRetryStrategy.is_transient(RuntimeError("503 Service Unavailable"))
    assert not EmailRetryStrategy.is_transient(ValueError("Candidate CAN-x not found"))


def test_a_network_fault_retries_for_about_a_day_then_stays_visible():
    message, total = _message(), 0
    for attempt in range(len(EmailRetryStrategy.TRANSIENT_DELAYS)):
        worker._schedule_retry(message, requests.ConnectTimeout("timed out"), NOW)
        assert message.status == "FAILED" and message.next_retry_at is not None
        assert message.error.startswith(worker.NETWORK_ERROR_PREFIX)
        total += (message.next_retry_at - NOW).total_seconds()
    assert message.retry_count > worker.MAX_RETRIES  # past the ordinary 5 tries
    assert timedelta(hours=20) < timedelta(seconds=total) < timedelta(hours=28)
    worker._schedule_retry(message, requests.ConnectTimeout("timed out"), NOW)
    assert message.next_retry_at is None and "gave up" in message.error


def test_any_other_error_keeps_the_five_minute_retries():
    message = _message(retry_count=2)
    worker._schedule_retry(message, ValueError("bad data"), NOW)
    assert message.retry_count == 3 and message.next_retry_at == NOW + timedelta(minutes=5)
    assert message.error == "bad data"


def test_a_long_value_is_cut_to_its_column():
    candidate = Candidate()
    length = Candidate.__table__.columns["candidateCurrentLocation"].type.length
    cut = fit(candidate, "candidateCurrentLocation", "x" * (length + 300))
    assert len(cut) == length and cut.endswith("\u2026")
    assert fit(candidate, "candidateCurrentLocation", "Pune") == "Pune"
    assert fit(candidate, "candidateCurrentLocation", 5) == 5
