"""#632: an ATS export (title rows, then a header row, then thousands of candidates) imports whole, in the
background, with every useful column mapped and Thunder off."""
import gzip
import io
import uuid

import openpyxl
import pytest

from app.models.candidate import Candidate, CandidateEducationForm, CandidateExperienceForm
from app.models.candidate_history import CandidateHistory
from app.models.candidate_import import CandidateImportJob
from app.services import candidate_import_service as imports

HEADER = ["Candidate Name", "Job Title", "Experience", "Preferred Location", "Email", "Phone", "Expected Salary",
          "Expected Salary Pay Perio", "Current Salary", "Current Salary Pay Period", "Applied On", "Skills",
          "School / College", "Gender", "Date of Birth", "Recruiter", "Previous Company", "Source", "Current Stage",
          "Available To Join (in day", "Current Location", "Owner", "LinkedIn"]


@pytest.fixture
def test_tenant(db):
    from app.models import Tenant

    tenant = Tenant(name=f"import_{uuid.uuid4().hex[:8]}")
    db.add(tenant)
    db.commit()
    return tenant


def _row(name, email, **kw):
    values = dict(zip(HEADER, ["Not Available"] * len(HEADER)))
    values.update({"Candidate Name": name, "Email": email, "Job Title": "Guidewire Developer", "Experience": "3y 6m",
                   "Phone": "+91 98" + uuid.uuid4().hex[:8].translate(str.maketrans("abcdef", "123456")),
                   "Expected Salary": "INR 3,00,000.00", "Expected Salary Pay Perio": "Annual",
                   "Current Salary": "INR 0.00", "Skills": "Gosu, PolicyCenter", "School / College": "JNTU",
                   "Gender": "Female", "Date of Birth": "25-09-1995", "Previous Company": "Acme Insurance",
                   "Source": "Linkedin", "Current Stage": "Sourced", "Available To Join (in day": "30 days",
                   "Current Location": "Hyderabad", "Applied On": "December 09, 2026"})
    values.update(kw)
    return [values[h] for h in HEADER]


def _xlsx(rows):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["BlitzenX Solutions"])
    sheet.append(["All Candidates Report"])
    sheet.append(HEADER)
    for row in rows:
        sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_the_header_row_is_found_under_title_rows_and_cut_headers_still_map():
    header_at, found, _ = imports.read_header("report.xlsx", _xlsx([_row("Ana Rao", "ana.rao@gmail.com")]))
    assert header_at == 2
    assert {"name", "email", "phone", "notice", "expected_period", "owner", "linkedin"} <= set(found)


def test_a_file_without_name_and_email_columns_or_of_another_type_is_refused():
    with pytest.raises(imports.ImportRefused):
        imports.read_header("x.csv", b"foo,bar\n1,2\n")
    with pytest.raises(imports.ImportRefused):
        imports.read_header("x.pdf", b"%PDF")


def test_a_row_maps_every_useful_column():
    found, rows, header = imports.data_rows("r.xlsx", _xlsx([_row("Ana Lakshmi Rao", "Ana.Rao@Gmail.com", **{"Owner": "Khyathi Kotha", "Date of Birth": "sometime in 1990"})]))
    item = imports.map_row(rows[0], found, header)
    f = item["fields"]
    assert item["email"] == "ana.rao@gmail.com"
    assert (f["candidateFirstName"], f["candidateLastName"]) == ("Ana", "Lakshmi Rao")
    assert f["candidateExperience"] == "3.5 years"
    assert (f["candidateExpectedSalary"], f["candidateExpectedSalaryType"]) == ("300000", "INR/Year")
    assert "candidateCurrentSalary" not in f  # INR 0.00 is no salary
    assert "candidateDateOfBirth" not in f and f["candidate_notice_period"] == 30
    assert item["school"] == "JNTU" and item["company"] == "Acme Insurance"
    assert "Current Stage: Sourced" in item["note"] and "Applied On: December 09, 2026" in item["note"]
    assert "Owner: Khyathi Kotha" in item["note"] and "Preferred Location" not in item["note"]  # Not Available
    assert "Date of Birth: sometime in 1990" in item["note"]  # unreadable, kept as written
    assert "Email:" not in item["note"] and "Skills:" not in item["note"]  # stored on the candidate


def test_conversions():
    assert imports._experience("0y 0m") == "0 years" and imports._experience("12y 3m") == "12.2 years"
    assert imports._notice_days("Immediate") == 0 and imports._notice_days("2 months") == 60
    assert imports._salary("INR 50,000.00", "Monthly") == ("50000", "INR/Monthly")
    assert imports._dob("31-02-1990") is None


def test_the_import_creates_candidates_skips_duplicates_reports_bad_rows_and_turns_thunder_on(db, test_tenant):
    tag = uuid.uuid4().hex[:8]
    rows = [_row("Ana Rao", f"ana.{tag}@gmail.com"), _row("Ana Rao", f"ana.{tag}@gmail.com"),
            _row("No Mail", "Not Available"), _row("Ravi Kumar", f"ravi.{tag}@gmail.com", **{"LinkedIn": "junk"})]
    job = CandidateImportJob(id=str(uuid.uuid4()), tenant_id=test_tenant.id, file_name="report.xlsx",
                             file_blob=gzip.compress(_xlsx(rows)), status="QUEUED", next_row=0, imported=0,
                             duplicates=0, errors_count=0, error_rows=[], candidate_ids=[])
    db.add(job)
    db.commit()
    db.close = lambda: None  # the worker closes its session; the test keeps using this one

    imports.run(job.id, session_factory=lambda: db)

    db.refresh(job)
    assert (job.status, job.total_rows, job.imported, job.duplicates, job.errors_count) == ("COMPLETED", 4, 2, 1, 1)
    assert job.error_rows[0]["row"] == 3 and job.error_rows[0]["reason"] == "no email"
    assert job.file_blob is None  # the upload (personal data) is not kept
    ana = db.query(Candidate).filter_by(candidateEmail=f"ana.{tag}@gmail.com").one()
    assert ana.thunder_enabled is True and ana.candidateTempPassword is None  # #666: imports are reached
    assert ana.candidateJobTitle == "Guidewire Developer" and ana.total_experience_months == 42
    assert db.query(CandidateEducationForm).filter_by(candidateID=ana.candidateID).count() == 1
    assert db.query(CandidateExperienceForm).filter_by(candidateID=ana.candidateID).count() == 1
    assert "Imported from report.xlsx" in db.query(CandidateHistory).filter_by(candidateID=ana.candidateID).one().note
    assert sorted(job.candidate_ids) == sorted(
        [ana.candidateID, db.query(Candidate).filter_by(candidateEmail=f"ravi.{tag}@gmail.com").one().candidateID])


def test_a_cancelled_import_stops(db, test_tenant):
    job = CandidateImportJob(id=str(uuid.uuid4()), tenant_id=test_tenant.id, file_name="r.xlsx",
                             file_blob=gzip.compress(_xlsx([_row("A B", "ab@gmail.com")])), status="CANCELLED",
                             next_row=0, imported=0, duplicates=0, errors_count=0)
    db.add(job)
    db.commit()
    db.close = lambda: None
    imports.run(job.id, session_factory=lambda: db)
    db.refresh(job)
    assert job.imported == 0 and job.status == "CANCELLED"


def _job(db, tenant_id, rows):
    job = CandidateImportJob(id=str(uuid.uuid4()), tenant_id=tenant_id, file_name="report.xlsx",
                             file_blob=gzip.compress(_xlsx(rows)), status="QUEUED", next_row=0, imported=0,
                             duplicates=0, errors_count=0, error_rows=[], candidate_ids=[])
    db.add(job)
    db.commit()
    return job


def test_a_second_runner_of_the_same_import_stops_while_the_first_holds_it(db, test_tenant):
    """#641: with 3 server processes, two ran the same import; one added each row, the other counted it a duplicate."""
    tag = uuid.uuid4().hex[:8]
    job = _job(db, test_tenant.id, [_row("Ana Rao", f"ana.{tag}@gmail.com")])
    db.close = lambda: None
    first = imports._own(db, job.id)
    assert first not in (None, False)
    try:
        imports.run(job.id, session_factory=lambda: db)  # another process's runner
        db.refresh(job)
        assert (job.status, job.next_row, job.imported) == ("QUEUED", 0, 0)
    finally:
        imports._release(first, job.id)
    imports.run(job.id, session_factory=lambda: db)  # the lock is free again (a dead process frees it too)
    db.refresh(job)
    assert (job.status, job.imported, job.duplicates) == ("COMPLETED", 1, 0)
    again = imports._own(db, job.id)  # and the runner gave it back: not left on a pooled connection
    assert again not in (None, False)
    imports._release(again, job.id)


def test_a_fresh_import_is_not_taken_for_stalled(db, test_tenant, monkeypatch):
    launched = []
    monkeypatch.setattr(imports, "launch", lambda job_id, session_factory=None: launched.append(job_id))
    job = imports.start(db, "report.xlsx", _xlsx([_row("Ana Rao", f"a.{uuid.uuid4().hex[:8]}@gmail.com")]),
                        None, test_tenant.id)
    assert launched == [job.id] and job.heartbeat_at is not None
    imports.resume_stalled(db, test_tenant.id)  # a status read answered by another server process
    assert launched == [job.id]
    imports.cancel(db, job)


def test_a_row_added_by_someone_else_mid_insert_is_a_duplicate_not_an_error(db, test_tenant, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    tag = uuid.uuid4().hex[:8]
    job = _job(db, test_tenant.id, [_row("Ana Rao", f"ana.{tag}@gmail.com"), _row("Ana Rao", f"ana.{tag}@gmail.com")])
    db.close = lambda: None
    real, calls = imports._one, []

    def racing(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:  # the duplicate check passed, then the insert met the unique email index
            raise IntegrityError("INSERT", {}, Exception("duplicate key value violates unique constraint"))
        return real(*args, **kwargs)

    monkeypatch.setattr(imports, "_one", racing)
    imports.run(job.id, session_factory=lambda: db)
    db.refresh(job)
    assert (job.status, job.imported, job.duplicates, job.errors_count) == ("COMPLETED", 1, 1, 0)
