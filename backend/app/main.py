# PRODUCTION-READY MINIMAL - 136 ENDPOINTS (Clean)

# Load .env file FIRST (before any other imports that use os.getenv)
from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI
import os

from app.core.config import settings
from app.core.database import engine, startup_engine
from app.core.logging import logger
from app.models.base import Base  # noqa: F401  (model registration)
from app.core import tenant_context as _tenant_context  # noqa: F401  (side effects)
from app.core.db_contract import initialize_database

# COMPLETE API ROUTES - All production endpoints
from app.api.v1.routes import router as api_router

# Import models for registration
try:
    from app import models as _all_models  # noqa: F401  (registers every model)
except ImportError:
    pass

app = FastAPI(title=settings.APP_NAME, version=settings.APP_VERSION)

# #627: no more requests inside than database connections (and threads), or they deadlock under load
from app.core.admission import AdmissionControl  # noqa: E402
REQUEST_SLOTS = int(os.getenv("REQUEST_SLOTS", "0")) or (engine.pool.size() + engine.pool._max_overflow)
app.add_middleware(AdmissionControl, limit=REQUEST_SLOTS, wait_seconds=float(os.getenv("REQUEST_WAIT_SECONDS", "45")))

# Setup middleware - CRITICAL: CORSMiddleware MUST run first (added last in FastAPI)
from app.middleware import setup_cors, RequestLoggingMiddleware
from app.middleware.auth_middleware import AuthenticationMiddleware

# Add in REVERSE order: CORS last (runs first), Logging first (runs last)
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(AuthenticationMiddleware)
# The top-bar business unit selector (X-BU-View) narrows what this request shows
from app.core.bu_view import ActiveBUMiddleware

app.add_middleware(ActiveBUMiddleware)
# A form too large for the web server arrives in pieces; this rebuilds it before auth and the endpoint run
from app.middleware.large_upload import LargeUploadMiddleware

app.add_middleware(LargeUploadMiddleware)
setup_cors(app)  # Add CORS LAST so it runs FIRST
# Compress JSON / text responses over GZIP_MIN_BYTES: list endpoints shrink ~5-10x on the wire.
# Outermost, so it sees the final body (CORS and logging headers included).
from starlette.middleware.gzip import GZipMiddleware

app.add_middleware(GZipMiddleware, minimum_size=settings.GZIP_MIN_BYTES)

# Register complete API router (all production endpoints)
app.include_router(api_router)

# Microsoft OAuth redirect URI registered in Azure is
# https://hrms-backend.blitzenx.com/msgraph/auth/callback -- that host proxies
# to this app without the /api/v1 prefix, so serve the callback (and the
# sign-in redirect the login page links to) at the bare paths too.
from app.api.v1.endpoints.msgraph import oauth_callback as _msgraph_oauth_callback, signin as _msgraph_signin
app.add_api_route("/msgraph/auth/callback", _msgraph_oauth_callback, methods=["GET"], include_in_schema=False)
app.add_api_route("/msgraph/auth/signin", _msgraph_signin, methods=["GET"], include_in_schema=False)

logger.info(f"[STARTUP] Endpoint registration complete - {len(app.routes)} top-level routes registered")

@app.get("/health")
async def health():
    return {
        "status": "ok",
        "message": "Backend is running - 9 core endpoints active"
    }

@app.on_event("startup")
async def startup_event():
    from app.core.database import SAFE_DATABASE_URL
    logger.info("[STARTUP] DATABASE_URL=%s", SAFE_DATABASE_URL)
    from app.core.config import settings as startup_settings
    startup_settings.validate_email_links()
    # #627: plain-def endpoints and dependencies run in this thread pool, each waiting on the database in
    # parallel. Sized to the connections this process may open (pool_size + max_overflow), never more.
    import anyio.to_thread
    threads = int(os.getenv("THREADPOOL_SIZE", "0")) or REQUEST_SLOTS
    anyio.to_thread.current_default_thread_limiter().total_tokens = threads
    logger.info(f"[STARTUP] request thread pool: {threads}")
    logger.info("[STARTUP] Connecting to database...")

    try:
        # Initialize database: create schema, tables, roles, permissions, users
        # one worker at a time: several processes starting together must not race to create the same rows
        from sqlalchemy import text as _sql
        if startup_engine.dialect.name == "postgresql":
            # the startup engine: no lock_timeout, so a worker waits its turn instead of failing after 5s (#721)
            with startup_engine.connect() as lock:
                lock.execute(_sql("select pg_advisory_lock(627001)"))
                try:
                    initialize_database()
                finally:
                    lock.execute(_sql("select pg_advisory_unlock(627001)"))
        else:
            initialize_database()
        logger.info("[STARTUP] Database initialization complete")
    except Exception as e:
        logger.error(f"[STARTUP ERROR] Database initialization failed: {e}", exc_info=True)
        raise RuntimeError(f"Database initialization failed: {e}")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8081)
