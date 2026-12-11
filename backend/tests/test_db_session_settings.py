"""#721: the connection settings must outlive the pool's rollback (they were undone on every connection)."""
from sqlalchemy import text

from app.core.database import SessionLocal, StartupSessionLocal, engine


def _settings(db):
    return db.execute(text("SELECT current_setting('search_path'), current_setting('TimeZone'), "
                           "current_setting('statement_timeout'), current_setting('lock_timeout'), "
                           "current_setting('default_transaction_isolation')")).one()


def test_request_connections_keep_schema_utc_and_timeouts_after_a_rollback():
    engine.dispose()  # a fresh connection runs the connect hook
    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        db.rollback()
        search_path, zone, statement, lock, isolation = _settings(db)
    finally:
        db.close()
    assert search_path.replace(" ", "").startswith("app_schema,")
    assert zone == "UTC"
    assert (statement, lock) == ("30s", "5s")
    assert isolation == "read committed"


def test_a_pooled_connection_keeps_them_for_the_next_session():
    engine.dispose()
    first = SessionLocal()
    first.execute(text("SELECT 1"))
    first.close()  # back to the pool, which rolls it back
    second = SessionLocal()
    try:
        assert _settings(second)[0].replace(" ", "").startswith("app_schema,")
        assert _settings(second)[2] == "30s"
    finally:
        second.close()


def test_the_startup_contract_has_the_schema_but_no_request_timeouts():
    db = StartupSessionLocal()
    try:
        db.execute(text("SELECT 1"))
        db.rollback()
        search_path, zone, statement, lock, _ = _settings(db)
    finally:
        db.close()
    assert search_path.replace(" ", "").startswith("app_schema,")
    assert zone == "UTC"
    assert (statement, lock) == ("0", "0")


def test_prod_query_reads_the_app_tables_and_reports_a_bad_column_in_one_line(capsys):
    from scripts import prod_ops

    assert prod_ops.prod_query("SELECT current_schema() AS schema") == 0
    assert "app_schema" in capsys.readouterr().out
    assert prod_ops.prod_query('SELECT no_such_column FROM candidates') == 2
    out = capsys.readouterr().out
    assert "query failed:" in out and "no_such_column" in out and "Traceback" not in out


def test_the_startup_lock_waits_its_turn_without_a_lock_timeout():
    """#721: three workers start together; the 2nd and 3rd waited on the startup lock and failed after 5s."""
    import inspect

    from app import main

    source = inspect.getsource(main.startup_event)
    assert "startup_engine.connect()" in source and "pg_advisory_lock(627001)" in source
    with main.startup_engine.connect() as conn:
        assert conn.exec_driver_sql("show lock_timeout").scalar() == "0"
