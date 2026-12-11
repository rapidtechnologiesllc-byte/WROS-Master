"""Bulk candidate import from a CSV or Excel export (CEO 2026-12-10, #632).

An ATS export (e.g. the "All Candidates Report": title rows, then a header row, then 38k candidates) is imported
whole: the header row is found wherever it is, every useful column is mapped, and a background worker creates the
candidates in batches through candidate_service.create_candidate (the one sanctioned path: duplicate check by
email / phone / LinkedIn, and the client / test-address guard). Per-row problems are reported, never fatal.

Imported candidates start with Thunder on (CEO 2026-12-10, #666): Thunder reaches everyone not turned off by a
person or by their own request, a few at a time (thunder_engagement_sweep), and writes it on their history.
"""
import csv
import gzip
import io
import re
import secrets
import threading
import uuid
from datetime import date, datetime, timedelta
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import logger
from app.models.candidate_import import CandidateImportJob

MAX_ROWS = 100_000
BATCH = 250
ERROR_ROWS_KEPT = 300
LAUNCHABLE_IDS = 200  # Bulk Launch (step 2) takes up to this many
STALE_SECONDS = 120  # a PROCESSING import with no heartbeat this long is resumed by the next status read
HEADER_SCAN_ROWS = 15
EMPTY = {"", "not available", "n/a", "na", "none", "null", "-", "not specified"}

# header (lower-case, spaces collapsed) -> field. The first header found for a field wins.
ALIASES = {
    "name": ("candidate name", "name", "full name"),
    "first_name": ("first name",),
    "last_name": ("last name",),
    "email": ("email", "email address", "email id"),
    "phone": ("phone", "mobile", "phone number", "mobile number", "contact number"),
    "linkedin": ("linkedin", "linkedin url", "linkedin profile"),
    "job_title": ("job title", "current title", "title", "designation"),
    "experience": ("experience", "total experience", "years of experience"),
    "skills": ("skills", "key skills"),
    "school": ("school / college", "school", "college", "education"),
    "company": ("previous company", "current company", "current employer", "company"),
    "gender": ("gender",),
    "dob": ("date of birth", "dob"),
    "source": ("source",),
    "notice": ("available to join (in days)", "notice period", "notice period (days)"),
    "location": ("current location", "location", "city"),
    "preferred_location": ("preferred location",),
    "expected_salary": ("expected salary",),
    "expected_period": ("expected salary pay period",),
    "current_salary": ("current salary",),
    "current_period": ("current salary pay period",),
    "recruiter": ("recruiter",),
    "owner": ("owner", "candidate owner"),
    "stage": ("current stage", "stage", "status"),
    "applied_on": ("applied on", "created on", "date added"),
    "archive_reason": ("archive reason",),
    "tags": ("tags",),
    "talent_pool": ("talent pool",),
    "nationality": ("nationality",),
}
PERIOD_UNIT = {"annual": "Year", "annually": "Year", "yearly": "Year", "year": "Year", "monthly": "Monthly",
               "month": "Monthly", "hourly": "Hour", "hour": "Hour", "daily": "Day", "day": "Day"}

_running: set = set()
_running_lock = threading.Lock()


class ImportRefused(ValueError):
    """The whole file cannot be imported (wrong type, no header row, too many rows)."""


# ---- reading the file ---------------------------------------------------------------------------------------------

def _key(text) -> str:
    return re.sub(r"[\s_]+", " ", str(text or "").strip().lower())


def _header_map(cells: Iterable) -> Dict[str, int]:
    found: Dict[str, int] = {}
    keys = [_key(c) for c in cells]
    for field, names in ALIASES.items():
        for name in names:
            # exact, or the export cut the header short ("Available To Join (in day")
            hit = next((i for i, k in enumerate(keys) if k and (k == name or (len(k) >= 18 and name.startswith(k)))),
                       None)
            if hit is not None:
                found.setdefault(field, hit)
                break
    return found


def _usable(found: Dict[str, int]) -> bool:
    return "email" in found and ("name" in found or "first_name" in found)


def _rows(file_name: str, data: bytes) -> Iterable[List]:
    if file_name.lower().endswith(".xlsx"):
        import openpyxl

        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            for row in workbook.worksheets[0].iter_rows(values_only=True):
                yield list(row)
        finally:
            workbook.close()
    elif file_name.lower().endswith(".csv"):
        text = data.decode("utf-8-sig", errors="replace")
        yield from csv.reader(io.StringIO(text))
    else:
        raise ImportRefused("The file must be .xlsx or .csv")


def read_header(file_name: str, data: bytes) -> Tuple[int, Dict[str, int], List[str]]:
    """(index of the header row, field -> column, the header texts). Raises ImportRefused when no row in the
    first HEADER_SCAN_ROWS has a name and an email column."""
    for index, row in enumerate(_rows(file_name, data)):
        if index >= HEADER_SCAN_ROWS:
            break
        found = _header_map(row)
        if _usable(found):
            return index, found, [str(c).strip() if c is not None else "" for c in row]
    raise ImportRefused(f"No header row with a name and an email column in the first {HEADER_SCAN_ROWS} rows")


def data_rows(file_name: str, data: bytes) -> Tuple[Dict[str, int], List[List], List[str]]:
    header_at, found, header = read_header(file_name, data)
    rows = [row for i, row in enumerate(_rows(file_name, data)) if i > header_at and any(_clean(c) for c in row)]
    if len(rows) > MAX_ROWS:
        raise ImportRefused(f"The file has {len(rows)} candidates; one import takes up to {MAX_ROWS}")
    return found, rows, header


# ---- one row ------------------------------------------------------------------------------------------------------

def _clean(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    return None if text.lower() in EMPTY else text


def _experience(text: Optional[str]) -> Optional[str]:
    """"3y 6m" -> "3.5 years" (what total_experience_months reads); other text as it is."""
    if not text:
        return None
    match = re.fullmatch(r"(\d+)\s*y(?:rs?|ears?)?\s*(\d+)?\s*m?(?:onths?)?", text.strip(), re.IGNORECASE)
    if not match:
        return text[:512]
    years = int(match.group(1)) + int(match.group(2) or 0) / 12
    return f"{round(years, 1):g} years"


def _salary(text: Optional[str], period: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """"INR 3,00,000.00" + "Annual" -> ("300000", "INR/Year"). Zero is no salary."""
    if not text:
        return None, None
    currency = "INR" if re.search(r"INR|₹|Rs\.?", text, re.IGNORECASE) else "$" if "$" in text or "USD" in text.upper() else None
    number = re.sub(r"[^\d.]", "", text)
    try:
        amount = float(number) if number else None
    except ValueError:
        amount = None
    if not amount:
        return None, None
    unit = PERIOD_UNIT.get((period or "").strip().lower())
    return f"{amount:.2f}".rstrip("0").rstrip("."), (f"{currency}/{unit}" if currency and unit else None)


def _dob(text: Optional[str]) -> Optional[date]:
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%d %b %Y", "%B %d, %Y"):
        try:
            value = datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
        return value if date(1930, 1, 1) <= value <= date.today() else None
    return None


def _notice_days(text: Optional[str]) -> Optional[int]:
    if not text:
        return None
    if text.strip().lower() in ("immediate", "immediately", "0"):
        return 0
    match = re.search(r"(\d+)\s*(day|week|month)?", text, re.IGNORECASE)
    if not match:
        return None
    n = int(match.group(1))
    unit = (match.group(2) or "day").lower()
    return n * {"day": 1, "week": 7, "month": 30}[unit]


# fields whose column is stored on the candidate itself; every other non-empty column goes into the import note
STORED = {"name", "first_name", "last_name", "email", "phone", "linkedin", "job_title", "experience", "skills",
          "school", "company", "gender", "dob", "source", "notice", "location", "expected_salary", "expected_period",
          "current_salary", "current_period"}


def map_row(row: List, found: Dict[str, int], header: Optional[List[str]] = None) -> Dict:
    """One spreadsheet row -> {email, mobile, linkedin_url, fields{...}, school, company, recruiter, note}.
    Nothing in the row is lost (CEO 2026-12-10: "we need all the data in that import file"): a column without a
    field of its own, or a value that could not be read into one, is kept in the note under its own header."""
    def get(field):
        at = found.get(field)
        return _clean(row[at]) if at is not None and at < len(row) else None

    first, last = get("first_name"), get("last_name")
    if not first and get("name"):
        first, _, last = get("name").partition(" ")
    expected, expected_type = _salary(get("expected_salary"), get("expected_period"))
    current, current_type = _salary(get("current_salary"), get("current_period"))
    email = (get("email") or "").split(",")[0].split(";")[0].strip().lower() or None
    fields = {
        "candidateFirstName": (first or "")[:150] or None,
        "candidateLastName": (last or "")[:150] or None,
        "candidateJobTitle": (get("job_title") or "")[:512] or None,
        "candidateExperience": _experience(get("experience")),
        "candidateSkills": get("skills"),
        "candidateGender": (get("gender") or "")[:100] or None,
        "candidateDateOfBirth": _dob(get("dob")),
        "candidateSource": (get("source") or "")[:512] or None,
        "candidate_notice_period": _notice_days(get("notice")),
        "candidateCurrentLocation": (get("location") or "")[:512] or None,
        "candidateExpectedSalary": expected, "candidateExpectedSalaryType": expected_type,
        "candidateCurrentSalary": current, "candidateCurrentSalaryType": current_type,
    }
    header = header or []
    stored_at = {found[f] for f in STORED if f in found}
    unread = {"dob": "candidateDateOfBirth", "notice": "candidate_notice_period",
              "expected_salary": "candidateExpectedSalary", "current_salary": "candidateCurrentSalary"}
    for field, target in unread.items():  # a value that did not convert is kept as written
        if get(field) and fields.get(target) in (None, "") and not re.fullmatch(r"\D*0+(\.0+)?", get(field)):
            stored_at.discard(found[field])
    extra = []
    for at, cell in enumerate(row):
        value = _clean(cell)
        if value is not None and at not in stored_at:
            label = header[at] if at < len(header) and header[at] else f"Column {at + 1}"
            extra.append(f"{label}: {value}")
    return {
        "email": email,
        "mobile": (get("phone") or "")[:50] or None,
        "linkedin_url": get("linkedin"),
        "fields": {k: v for k, v in fields.items() if v not in (None, "")},
        "school": get("school"),
        "company": get("company"),
        "recruiter": get("owner") or get("recruiter"),
        "note": "\n".join(extra),
    }


# ---- the job ------------------------------------------------------------------------------------------------------

def start(db: Session, file_name: str, data: bytes, user, tenant_id: int) -> CandidateImportJob:
    """Check the file has a usable header row, store it and start the worker. Raises ImportRefused."""
    read_header(file_name, data)
    active = (db.query(CandidateImportJob).filter(CandidateImportJob.tenant_id == tenant_id,
                                                  CandidateImportJob.status.in_(("QUEUED", "PROCESSING"))).first())
    if active:
        raise ImportRefused(f"An import is already running ({active.file_name}); cancel it or wait for it to finish")
    job = CandidateImportJob(
        id=str(uuid.uuid4()), tenant_id=tenant_id, file_name=file_name[:512], file_blob=gzip.compress(data),
        # #641: a fresh heartbeat, or another server process's status read takes it for stalled and runs it too
        status="QUEUED", heartbeat_at=datetime.utcnow(), next_row=0, imported=0, duplicates=0, errors_count=0,
        error_rows=[], candidate_ids=[],
        created_by_user_id=getattr(user, "UserID", None), created_by_name=getattr(user, "UserName", None),
    )
    db.add(job)
    db.commit()
    launch(job.id)
    return job


def launch(job_id: str, session_factory: Optional[Callable[[], Session]] = None) -> None:
    with _running_lock:
        if job_id in _running:
            return
        _running.add(job_id)
    threading.Thread(target=_run_guarded, args=(job_id, session_factory), name=f"import-{job_id[:8]}",
                     daemon=True).start()


def _run_guarded(job_id: str, session_factory) -> None:
    try:
        run(job_id, session_factory)
    except Exception as exc:
        logger.error(f"[CandidateImport] {job_id} stopped: {exc}", exc_info=True)
    finally:
        with _running_lock:
            _running.discard(job_id)


def _recruiters(db: Session, tenant_id: int) -> Dict[str, str]:
    from app.models.user import Users

    users = db.query(Users.UserID, Users.UserName, Users.UserEmail).filter(
        Users.tenant_id == tenant_id, Users.terminated_at.is_(None)).all()
    names = {}
    for user_id, name, email in users:
        for key in (name, email):
            if key:
                names[_key(key)] = user_id
    return names


def _one(db: Session, job: CandidateImportJob, item: Dict, password_hash: str, recruiters: Dict[str, str]) -> str:
    """'imported:<id>' | 'duplicate' | raises ValueError(reason)."""
    from app.models.candidate import CandidateEducationForm, CandidateExperienceForm
    from app.models.candidate_history import CandidateHistory
    from app.services.candidate_service import create_candidate, normalize_linkedin_url

    if not item["email"]:
        raise ValueError("no email")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", item["email"]):
        raise ValueError(f"not an email address: {item['email'][:80]}")
    if not item["fields"].get("candidateFirstName"):
        raise ValueError("no name")
    try:
        linkedin = normalize_linkedin_url(item["linkedin_url"]) if item["linkedin_url"] else None
    except ValueError:
        linkedin = None
    candidate, is_new = create_candidate(
        db, email=item["email"], mobile=item["mobile"], linkedin_url=linkedin, tenant_id=job.tenant_id,
        password_hash=password_hash, thunder_enabled=True, created_by_user_id=job.created_by_user_id,
        created_by_name=job.created_by_name, recruitment_source="bulk_import",
        assigned_recruiter_id=recruiters.get(_key(item["recruiter"])) if item["recruiter"] else None,
        **item["fields"],
    )
    if not is_new:
        return "duplicate"
    db.flush()
    if item["school"]:
        db.add(CandidateEducationForm(candidateID=candidate.candidateID, education_institute=item["school"][:512]))
    if item["company"]:
        db.add(CandidateExperienceForm(candidateID=candidate.candidateID, company_name=item["company"][:512],
                                       job_title=item["fields"].get("candidateJobTitle")))
    db.add(CandidateHistory(
        candidateID=candidate.candidateID, event_type="Custom", performed_by_id=job.created_by_user_id,
        performed_by_name=job.created_by_name,
        note=f"Imported from {job.file_name}" + (f":\n{item['note']}" if item["note"] else ""),
    ))
    return f"imported:{candidate.candidateID}"


def _exists(db: Session, item: Dict) -> bool:
    from app.models.candidate import Candidate

    return bool(item["email"]) and db.query(Candidate.candidateID).filter(
        func.lower(Candidate.candidateEmail) == item["email"].lower()).first() is not None


def run(job_id: str, session_factory: Optional[Callable[[], Session]] = None) -> None:
    from app.core.database import SessionLocal
    from app.core.security import get_password_hash

    db = (session_factory or SessionLocal)()
    owner = _own(db, job_id)
    if owner is False:
        db.close()
        logger.info(f"[CandidateImport] {job_id}: another server process is running it")
        return
    try:
        job = db.query(CandidateImportJob).filter_by(id=job_id).one()
        if job.status not in ("QUEUED", "PROCESSING") or job.file_blob is None:
            return
        try:
            found, rows, header = data_rows(job.file_name, gzip.decompress(job.file_blob))
        except ImportRefused as exc:
            _finish(db, job, "FAILED", str(exc))
            return
        job.status, job.total_rows, job.heartbeat_at = "PROCESSING", len(rows), datetime.utcnow()
        job.failure = None  # a resumed import: the reason it stopped no longer applies
        db.commit()
        # One password hash per import for a secret nobody knows: candidates set their own through the portal's
        # reset. Hashing per row (bcrypt) would take hours for 38k rows.
        password_hash = get_password_hash(secrets.token_urlsafe(32))
        recruiters = _recruiters(db, job.tenant_id)
        while job.next_row < len(rows):
            db.refresh(job)
            if job.status == "CANCELLED":
                return
            start_at, end_at = job.next_row, min(job.next_row + BATCH, len(rows))
            errors, ids = list(job.error_rows or []), list(job.candidate_ids or [])
            # #641: counted here and written once per batch: a counter changed per row would hold the job's row
            # locked for the whole batch (cancel and every other writer wait, then time out)
            new = duplicates = failed = 0
            for index in range(start_at, end_at):
                item = map_row(rows[index], found, header)
                try:
                    with db.begin_nested():
                        outcome = _one(db, job, item, password_hash, recruiters)
                except IntegrityError as exc:
                    # added by someone else between the duplicate check and the insert: a duplicate, not an error
                    if _exists(db, item):
                        duplicates += 1
                        continue
                    failed += 1
                    if len(errors) < ERROR_ROWS_KEPT:
                        errors.append({"row": index + 1, "email": item["email"], "reason": str(exc.orig)[:300]})
                    continue
                except Exception as exc:  # one bad row is reported, the import goes on
                    failed += 1
                    if len(errors) < ERROR_ROWS_KEPT:
                        errors.append({"row": index + 1, "email": item["email"], "reason": str(exc)[:300]})
                    continue
                if outcome == "duplicate":
                    duplicates += 1
                else:
                    new += 1
                    ids.append(outcome.split(":", 1)[1])
            job.error_rows, job.candidate_ids = errors, ids
            job.imported, job.duplicates = job.imported + new, job.duplicates + duplicates
            job.errors_count += failed
            job.next_row, job.heartbeat_at = end_at, datetime.utcnow()
            db.commit()
            logger.info(f"[CandidateImport] {job.id}: {end_at}/{len(rows)} rows, {job.imported} new, "
                        f"{job.duplicates} duplicates, {job.errors_count} errors")
        _finish(db, job, "COMPLETED", None)
    except Exception as exc:
        db.rollback()
        logger.error(f"[CandidateImport] {job_id} failed: {exc}", exc_info=True)
        job = db.query(CandidateImportJob).filter_by(id=job_id).first()
        if job is not None:
            job.failure = f"Stopped at row {job.next_row + 1}: {str(exc)[:900]}"
            db.commit()  # stays PROCESSING: the next status read resumes it from next_row
        raise
    finally:
        if owner is not None:
            _release(owner, job_id)
        db.close()


def _own(db: Session, job_id: str):
    """#641: one runner per import across every server process. A Postgres session lock held for the whole run on
    its own connection: a second runner (another process's resume, a double launch) gets False and stops; a
    process that dies loses the lock with its connection, so the next resume takes over. None = no Postgres
    (tests): the in-process guard in launch() is all there is."""
    from sqlalchemy import text

    bind = db.get_bind()
    bind = getattr(bind, "engine", bind)  # a session bound to a connection (tests) still locks on its own one
    if bind.dialect.name != "postgresql":
        return None
    connection = bind.connect()
    took = connection.execute(text("select pg_try_advisory_lock(641001, hashtext(:job))"), {"job": job_id}).scalar()
    if not took:
        connection.close()
        return False
    return connection


def _release(connection, job_id: str) -> None:
    """Unlock before the connection goes back to the pool: a pooled connection keeps a session lock."""
    from sqlalchemy import text

    try:
        connection.execute(text("select pg_advisory_unlock(641001, hashtext(:job))"), {"job": job_id})
    finally:
        connection.close()


def _finish(db: Session, job: CandidateImportJob, status: str, failure: Optional[str]) -> None:
    job.status, job.failure, job.finished_at, job.file_blob = status, failure, datetime.utcnow(), None
    db.commit()
    logger.info(f"[CandidateImport] {job.id} {status}: {job.imported} new, {job.duplicates} duplicates, "
                f"{job.errors_count} errors{f' ({failure})' if failure else ''}")


def resume_stalled(db: Session, tenant_id: int) -> None:
    """A server restart (deploy) stops the worker thread: the next status read claims the import and carries on."""
    cutoff = datetime.utcnow() - timedelta(seconds=STALE_SECONDS)
    stalled = db.query(CandidateImportJob.id).filter(
        CandidateImportJob.tenant_id == tenant_id, CandidateImportJob.status.in_(("QUEUED", "PROCESSING")),
        (CandidateImportJob.heartbeat_at.is_(None)) | (CandidateImportJob.heartbeat_at < cutoff)).all()
    for (job_id,) in stalled:
        claimed = db.execute(update(CandidateImportJob).where(
            CandidateImportJob.id == job_id,
            (CandidateImportJob.heartbeat_at.is_(None)) | (CandidateImportJob.heartbeat_at < cutoff),
        ).values(heartbeat_at=datetime.utcnow())).rowcount
        db.commit()
        if claimed:
            logger.warning(f"[CandidateImport] {job_id}: no progress for {STALE_SECONDS}s; resuming")
            launch(job_id)


def view(job: CandidateImportJob) -> Dict:
    ids = job.candidate_ids or []
    return {
        "id": job.id, "file_name": job.file_name, "status": job.status, "total_rows": job.total_rows,
        "processed": job.next_row, "imported": job.imported, "duplicates": job.duplicates,
        "errors_count": job.errors_count, "error_rows": job.error_rows or [], "failure": job.failure,
        "candidate_ids": ids if len(ids) <= LAUNCHABLE_IDS else [], "created_by_name": job.created_by_name,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


def cancel(db: Session, job: CandidateImportJob) -> CandidateImportJob:
    if job.status in ("QUEUED", "PROCESSING"):
        job.status, job.finished_at, job.file_blob = "CANCELLED", datetime.utcnow(), None
        db.commit()
    return job
