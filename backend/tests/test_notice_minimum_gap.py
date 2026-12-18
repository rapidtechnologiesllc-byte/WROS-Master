"""A candidate notice is paced against every other email to the candidate: none within the minimum gap."""
from datetime import datetime, timedelta

from app.services.thunder_mail.candidate_notices import notice_gap_until


def test_no_recent_contact_means_the_notice_may_go_now():
    assert notice_gap_until(None, datetime(2026, 12, 18, 9), 48) is None


def test_a_contact_inside_the_gap_defers_the_notice_to_the_end_of_the_gap():
    last = datetime(2026, 12, 17, 9)
    assert notice_gap_until(last, datetime(2026, 12, 18, 9), 48) == last + timedelta(hours=48)


def test_a_contact_older_than_the_gap_does_not_block():
    assert notice_gap_until(datetime(2026, 12, 14, 9), datetime(2026, 12, 18, 9), 48) is None
