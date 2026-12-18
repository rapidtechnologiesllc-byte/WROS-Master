"""Daily dashboard learning record (#728): a day is saved per recruiter and re-running it never double counts."""
from datetime import date, datetime

from app.models.audit_log import AuditLog
from app.models.daily_dashboard_snapshot import DailyDashboardSnapshot
from app.services import recruiter_dashboard_service as dash
from tests import factories


def test_recording_a_day_saves_each_recruiters_figures_once(db):
    owner = factories.user(db)
    day = date(2026, 12, 17)
    db.add(AuditLog(tenant_id=1, entity_type="candidate", entity_id="x", action="update", user_id=owner.UserID,
                    timestamp=datetime(2026, 12, 17, 9, 0)))
    db.commit()

    first = dash.record_day(db, 1, day)
    second = dash.record_day(db, 1, day)  # re-run the same day

    rows = db.query(DailyDashboardSnapshot).filter_by(tenant_id=1, day=day, recruiter_id=owner.UserID).all()
    assert first == second == 1
    assert len(rows) == 1
    assert rows[0].actions == 1 and rows[0].active_minutes == 1.0


def test_an_action_five_days_earlier_is_not_counted_in_the_day(db):
    owner = factories.user(db)
    db.add(AuditLog(tenant_id=1, entity_type="candidate", entity_id="x", action="update", user_id=owner.UserID,
                    timestamp=datetime(2026, 12, 12, 9, 0)))  # five days before the recorded day
    db.commit()

    dash.record_day(db, 1, date(2026, 12, 17))

    # no activity and no points on the day: no row is written for this recruiter that day
    assert db.query(DailyDashboardSnapshot).filter_by(day=date(2026, 12, 17), recruiter_id=owner.UserID).first() is None
