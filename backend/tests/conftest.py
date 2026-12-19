"""
Pytest configuration and shared fixtures for regression test suite.

POSTGRESQL ONLY - No SQLite fallback
"""

import pytest
import os
import logging
from urllib.parse import urlparse
from sqlalchemy import create_engine, text, event, inspect
from sqlalchemy.orm import sessionmaker, Session
from fastapi.testclient import TestClient

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Token signing needs a secret; tests never use the real one.
os.environ.setdefault("JWT_SECRET", "test-only-jwt-secret-not-used-anywhere-else-000000")

# PostgreSQL ONLY configuration. TEST_DATABASE_URL wins over DATABASE_URL so a
# developer's .env (which points at wros_dev) can never be the test target.
DATABASE_URL = os.getenv("TEST_DATABASE_URL") or os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://postgres:123@localhost:5432/wros_test"
)
# Pin the psycopg2 driver: SQLAlchemy 2.1 maps a bare postgresql:// URL to psycopg 3,
# which is not installed.
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = "postgresql+psycopg2://" + DATABASE_URL[len("postgresql://"):]

# These fixtures DROP and recreate the schema. Refuse anything that is not a
# throwaway test database (name must end in _test), whatever the env says.
_TEST_DB_NAME = urlparse(DATABASE_URL).path.lstrip("/")
if not _TEST_DB_NAME.endswith("_test"):
    raise RuntimeError(
        f"Refusing to run tests against database '{_TEST_DB_NAME}': the test fixtures drop the "
        "schema. Set TEST_DATABASE_URL to a database whose name ends in _test (e.g. wros_test)."
    )
# App code under test builds its own engine from DATABASE_URL (app.core.database, and
# initialize_database() during the app lifespan). Point it at the same test database
# before any app module is imported, or tests silently read and write the dev database.
os.environ["DATABASE_URL"] = DATABASE_URL
os.environ["TEST_DATABASE_URL"] = DATABASE_URL  # app.core.config: wins over backend/.env.local

# Enforce PostgreSQL
if "postgresql" not in DATABASE_URL:
    raise ValueError(
        "ERROR: Only PostgreSQL is supported for testing.\n"
        "Set DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/wros_test\n"
        "SQLite testing is no longer permitted."
    )


def create_test_database():
    """Create fresh PostgreSQL test database"""
    try:
        # Connect to the postgres default database with autocommit, using the
        # same host/user/password/driver as DATABASE_URL (not a hardcoded
        # local-dev credential that doesn't exist in CI).
        admin_url = urlparse(DATABASE_URL)._replace(path="/postgres").geturl()
        admin_engine = create_engine(admin_url)

        @event.listens_for(admin_engine, 'connect')
        def on_connect(dbapi_conn, connection_record):
            dbapi_conn.set_isolation_level(0)  # autocommit mode

        with admin_engine.connect() as conn:
            # Terminate any existing connections to wros_test
            try:
                conn.execute(text("""
                    SELECT pg_terminate_backend(pg_stat_activity.pid)
                    FROM pg_stat_activity
                    WHERE pg_stat_activity.datname = :name
                    AND pid <> pg_backend_pid()
                """), {"name": _TEST_DB_NAME})
            except Exception:
                pass

            # Drop existing database
            try:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{_TEST_DB_NAME}"'))
            except Exception:
                pass

            # Create fresh database
            conn.execute(text(f'CREATE DATABASE "{_TEST_DB_NAME}"'))
            print("✓ PostgreSQL: Created fresh wros_test database")

        admin_engine.dispose()
        return True

    except Exception as e:
        logger.error(f"Error: {str(e)}", exc_info=True)
        print("✗ FATAL: Cannot create PostgreSQL test database")
        print(f"  Error: {e}")
        print("  Ensure PostgreSQL is running on localhost:5432")
        print("  Set POSTGRES_PASSWORD environment variable if needed")
        raise


def verify_database_empty():
    """Verify test database has no tables before schema creation"""
    test_engine = create_engine(DATABASE_URL)
    inspector = inspect(test_engine)
    tables = inspector.get_table_names()
    test_engine.dispose()

    if tables:
        print(f"✗ ERROR: wros_test database has {len(tables)} tables before setup")
        print(f"  Tables: {tables[:5]}{'...' if len(tables) > 5 else ''}")
        raise RuntimeError("Test database not clean - schema already exists")

    print("✓ PostgreSQL: Verified wros_test database is empty")


def verify_models_loaded():
    """Verify all models are loaded into SQLAlchemy metadata"""
    from app.models.base import Base
    from app import models  # This triggers all model imports

    table_count = len(Base.metadata.tables)
    if table_count == 0:
        raise RuntimeError("No models registered in SQLAlchemy metadata!")

    print(f"✓ Verified {table_count} models loaded in SQLAlchemy metadata")


# Create test engine with PostgreSQL-specific settings
engine = create_engine(
    DATABASE_URL,
    # PostgreSQL connection pooling
    pool_size=5,
    max_overflow=10,
    pool_recycle=3600,
    echo=False,
    connect_args={
        "application_name": "wros_test_suite",
        # Naive timestamps vs datetime.utcnow(): run the session in UTC (as app.core.database does)
        # The app's pool sets lock_timeout/statement_timeout (app.core.database); this engine did not, so a test
        # connection waiting on a row or schema lock held by another session waited forever and the CI job hung for
        # 30 minutes with no error. With these limits a blocked statement fails in seconds, with its SQL in the log.
        "options": "-c timezone=UTC -c lock_timeout=10s -c statement_timeout=60s",
    }
)

TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(scope="session", autouse=True)
def setup_database():
    """Setup PostgreSQL test database before any tests run"""
    from app.models.base import Base

    print("\n" + "="*70)
    print("REGRESSION TEST DATABASE SETUP (PostgreSQL Only)")
    print("="*70)

    # Step 1: Create fresh test database
    create_test_database()

    # Step 2: Verify it's empty
    verify_database_empty()

    # Step 3: Verify all models are loaded into Base.metadata
    verify_models_loaded()

    # Step 4: Create all tables from models
    print("Creating schema from SQLAlchemy models...")
    try:
        # All models default to schema="app_schema" (app/models/base.py) - it
        # doesn't exist on a freshly created database, only public does.
        with engine.begin() as conn:
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS app_schema"))

        # Use checkfirst=True to check if tables already exist
        # This prevents errors when indexes already exist
        Base.metadata.create_all(bind=engine, checkfirst=True)
        print("✓ PostgreSQL: Schema created successfully")
    except Exception as e:
        logger.error(f"Error: {str(e)}", exc_info=True)
        # If schema creation still fails, try forcing a complete cleanup
        print(f"  Warning: create_all failed: {type(e).__name__}")
        print("  Attempting forced cleanup and retry...")
        try:
            # Drop all tables with CASCADE - app_schema is where the models
            # actually live, not public.
            with engine.connect() as conn:
                conn.connection.set_isolation_level(0)
                conn.execute(text("DROP SCHEMA IF EXISTS app_schema CASCADE"))
                conn.execute(text("CREATE SCHEMA app_schema"))
                conn.connection.set_isolation_level(1)
            print("  Dropped and recreated app_schema")

            # Try create_all again
            Base.metadata.create_all(bind=engine)
            print("✓ PostgreSQL: Schema created successfully (after cleanup)")
        except Exception as e2:
            logger.error(f"Error: {str(e2)}", exc_info=True)
            print(f"✗ FATAL: Cannot create schema: {e2}")
            raise

    # Step 5: Verify tables were created
    inspector = inspect(engine)
    table_count = len(inspector.get_table_names(schema="app_schema"))
    if table_count == 0:
        raise RuntimeError("Schema creation reported success but no tables exist in database!")
    print(f"✓ PostgreSQL: {table_count} tables created")

    yield

    # Cleanup after all tests
    print("\nCleaning up test database...")
    try:
        # drop_all cannot order tables with circular foreign keys; the schema drop can.
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS app_schema CASCADE"))
        print("✓ PostgreSQL: Test schema dropped")
    except Exception as e:
        logger.error(f"Error: {str(e)}", exc_info=True)
        print(f"⚠ Warning during cleanup: {e}")

    engine.dispose()
    print("="*70 + "\n")


@pytest.fixture(scope="session")
def test_db_engine():
    """Return the PostgreSQL engine for tests"""
    return engine


@pytest.fixture
def db(test_db_engine) -> Session:
    """Get a PostgreSQL database session for a single test"""
    connection = engine.connect()
    transaction = connection.begin()
    session = TestingSessionLocal(bind=connection)

    yield session

    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture(scope="session")
def _app_lifespan():
    """Run the FastAPI app's startup/shutdown lifespan exactly once for the
    whole test session. It runs initialize_database() (RBAC seeding, schema
    migrations, etc.), which is expensive and only meant to run once against
    an already-migrated database - entering a fresh TestClient(app) context
    per test re-ran it for every single test, hammering the same "already
    exists" migrations over and over and stalling the suite.
    """
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def client(_app_lifespan, db: Session):
    """Get a test client for FastAPI with PostgreSQL backend - reuses the
    session-scoped app/lifespan, but swaps in this test's own transactional
    db session so each test still gets an isolated, rolled-back transaction.
    """
    from app.core.database import get_db
    from app.main import app

    def override_get_db():
        return db

    app.dependency_overrides[get_db] = override_get_db

    yield _app_lifespan

    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _flash_brains_offline(monkeypatch):
    """No test reaches a real language model: Flash runs on its rules unless a test passes its
    own (fake) brains or switches the agent back on with fake settings."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "FLASH_AGENT_ENABLED", False)


@pytest.fixture
def flash_approves(monkeypatch):
    """#801: opt-in. Flash approves each Thunder proposal as soon as it is held, then the send runs again.
    Used by the send-path tests; the approval-gate tests do not use it, so they still see the hold."""
    from types import SimpleNamespace

    from app.models.thunder_email import ThunderSendApproval
    from app.services.message_handlers.thunder_send_email_handler import ThunderSendEmailHandler
    from app.services.thunder_mail import send_approval

    original = ThunderSendEmailHandler.process
    approver = SimpleNamespace(UserID="flash-test", UserName="Flash (test)", UserEmail="flash-test@example.com")

    def approving(message, db, *args, **kwargs):
        result = original(message, db, *args, **kwargs)
        if isinstance(result, dict) and result.get("status") == "awaiting_approval":
            payload = message.payload or {}
            approval = db.query(ThunderSendApproval).filter_by(
                candidate_id=payload["candidate_id"], cadence_seq=int(payload.get("cadence_seq") or 1),
                step=payload["step"], status="PENDING").one()
            from datetime import datetime
            assert send_approval.approve_proposal(db, approval, approver, datetime.utcnow())
            db.commit()
            result = original(message, db, *args, **kwargs)
        return result

    monkeypatch.setattr(ThunderSendEmailHandler, "process", staticmethod(approving))
    return approver
