"""CEO 2026-12-09: "Resume parsing is failing miserably".

- Create Candidate: experience, education and certifications never came through (the browser flattened each PDF page
  into one line). The screens now read the resume on the backend (POST /candidates/resume/parse).
- A client's email with a resume became a candidate named "Professional Summary" with the client's address.
- Test records (Pen Test, pentest...@example.com, mailinator) reached production.
"""
import io
import os
from unittest.mock import patch

import pytest

from app.models.candidate import Candidate
from app.models.client import Client, ClientEmail
from app.models.mailbox_intake import MailboxIntakeMessage
from app.services import candidate_email_guard as guard
from app.services.resume_parser_slm import ResumeSLM
from app.services.resume_text import extract_text
from tests.scope_fixtures import ApiClient
from tests.test_mailbox_forward_intake import (  # noqa: F401  (fixtures)
    ceo, db, file_attachment, forwarded_body, llm_down, pdf_bytes, received_forward, run_handler, storage, uid,
    _no_llm_retry_wait,
)

PARBEEN = """PARBEEN KUMAR
Senior Talent Acquisition Lead
Gurgaon, Haryana | +91 9822510504 | parbeenkumar.mba@gmail.com
PROFESSIONAL SUMMARY
Talent acquisition leader with 12+ years of experience in IT and BFSI hiring.
PROFESSIONAL EXPERIENCE
Senior Talent Acquisition Lead | Genpact | Apr 2021 - Present
- Led end-to-end hiring for 400+ roles a year.
Talent Acquisition Manager | Infosys BPM | Jun 2017 - Mar 2021
- Managed a team of 8 recruiters.
EDUCATION
MBA in Human Resources, Symbiosis Institute of Business Management, Pune, 2013
B.Com, Delhi University, 2011
CERTIFICATIONS
LinkedIn Certified Recruiter, 2019
SHRM Certified Professional (SHRM-CP), 2022
SKILLS
Sourcing, Stakeholder Management, ATS (Workday, Taleo), Boolean Search
"""


def _pdf(text: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    page = canvas.Canvas(buffer, pagesize=A4)
    y = 800
    for line in text.splitlines():
        page.drawString(50, y, line)
        y -= 16
    page.save()
    return buffer.getvalue()


# ---- the parser ----------------------------------------------------------------------------------

def test_a_pdf_resume_gives_every_section():
    parsed = ResumeSLM.parse_resume(extract_text("Parbeen_Kumar.pdf", _pdf(PARBEEN)))
    assert parsed["full_name"] == "Parbeen Kumar"
    assert [(j["employer"], j["title"], j["start_date"], j["end_date"]) for j in parsed["work_history"]] == [
        ("Genpact", "Senior Talent Acquisition Lead", "2021-04", None),
        ("Infosys BPM", "Talent Acquisition Manager", "2017-06", "2021-03")]
    assert [e["institution"] for e in parsed["education"]] == ["Symbiosis Institute of Business Management", "Delhi University"]
    assert [c["name"] for c in parsed["certifications"]] == ["LinkedIn Certified Recruiter", "SHRM Certified Professional (SHRM-CP)"]
    assert "ATS (Workday, Taleo)" in parsed["skills"], "a list in brackets is one skill"
    assert parsed["location"] == "Gurgaon, Haryana"
    assert parsed["total_experience_years"] == 12


def test_a_heading_is_never_the_name():
    text = "Professional Summary\nGuidewire developer with 8 years of experience.\nSANTOSH KUMAR\nsantosh.k@gmail.com"
    assert ResumeSLM.parse_resume(text)["full_name"] == "Santosh Kumar"
    from app.services.thunder_mail.forward_classifier import _leading_name
    assert _leading_name(text) is None


def test_a_word_resume_laid_out_in_tables_is_read():
    from docx import Document

    document = Document()
    document.sections[0].header.paragraphs[0].text = "Anita Desai | anita.desai@gmail.com"
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "EXPERIENCE", ""
    table.cell(1, 0).text, table.cell(1, 1).text = "Jan 2020 - Present", "Business Analyst at Acme Insurance"
    buffer = io.BytesIO()
    document.save(buffer)
    text = extract_text("resume.docx", buffer.getvalue())
    assert "anita.desai@gmail.com" in text and "Business Analyst at Acme Insurance" in text


def test_a_scanned_resume_says_so():
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    canvas.Canvas(buffer).save()
    with pytest.raises(ValueError, match="no text layer"):
        extract_text("scan.pdf", buffer.getvalue())


# ---- the screens' endpoint ------------------------------------------------------------------------

def test_the_screen_endpoint_returns_rows_ready_for_the_form(db, ceo):
    api = ApiClient(db)
    try:
        response = api.post(ceo, "/api/v1/candidates/resume/parse",
                            files={"file": ("Parbeen_Kumar.pdf", _pdf(PARBEEN), "application/pdf")})
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["first_name"], body["last_name"], body["email"]) == ("Parbeen", "Kumar", "parbeenkumar.mba@gmail.com")
        assert len(body["work_history"]) == 2 and len(body["education"]) == 2 and len(body["certifications"]) == 2
        assert body["warning"] is None
        refused = api.post(ceo, "/api/v1/candidates/resume/parse", files={"file": ("cv.doc", b"x", "application/msword")})
        assert refused.status_code == 400 and ".docx" in refused.json()["detail"]
    finally:
        api.close()


# ---- who is never a candidate ---------------------------------------------------------------------

@pytest.mark.parametrize("email,first,last", [
    ("t38993@example.com", "Test", "38993"), ("pentest1796713881@example.com", "Test", "User"),
    ("wkr39199chat@mailinator.com", "Test", "User"), ("qq17140@example.com", "Pen", "Test"),
    ("someone@gmail.com", "Pen", "Test"), ("pentest01@gmail.com", "Asha", "Rao")])
def test_test_data_is_recognised(email, first, last):
    assert guard.test_data_reason(email, first, last)


@pytest.mark.parametrize("email,first,last", [
    ("parbeenkumar.mba@gmail.com", "Parbeen", "Kumar"), ("testa.priya@gmail.com", "Priya", "Testa"),
    ("t.user@acme.com", "Tara", "User")])
def test_real_people_are_not_test_data(email, first, last):
    assert guard.test_data_reason(email, first, last) is None


def test_production_refuses_test_data_and_a_client_address_everywhere(db, ceo):
    client = Client(tenant_id=1, company_name=f"Acme Client {uid()}", website="https://www.acmeclient-{}.com".format(uid()))
    db.add(client)
    db.commit()
    domain = client.website.split("www.", 1)[1]
    with pytest.raises(guard.NotACandidateError, match="belongs to the client"):
        guard.ensure_candidate_allowed(db, f"hiring@{domain}", 1, "Hiring", "Manager")
    guard.ensure_candidate_allowed(db, "pentest1@example.com", 1, "Pen", "Test")  # outside production: allowed
    with patch.dict(os.environ, {"ENVIRONMENT": "production"}):
        with pytest.raises(guard.NotACandidateError, match="reserved example address"):
            guard.ensure_candidate_allowed(db, "pentest1@example.com", 1, "Pen", "Test")
        from app.services.candidate_service import create_candidate
        with pytest.raises(guard.NotACandidateError):
            create_candidate(db, email="wkr1@mailinator.com", tenant_id=1, candidateFirstName="Test",
                             candidateLastName="User")


def test_a_clients_email_with_a_resume_is_filed_on_the_client_not_made_a_candidate(db, ceo, storage):
    """The incident: a client sent a resume; the resume had no email of its own, the text layer opened with
    "Professional Summary". It became a candidate with that name and the client's address."""
    domain = f"acmeclient-{uid()}.com"
    client = Client(tenant_id=1, company_name="Acme Client", website=f"https://{domain}")
    db.add(client)
    db.commit()
    resume = file_attachment("SantoshKumar_Resume.pdf",
                             pdf_bytes("Professional Summary Guidewire PolicyCenter developer, 9 years. +1 415 555 0177"))
    body = forwarded_body("From the client", "Rita Shah", f"rita.shah@{domain}", "Please review this profile.")
    row, mailbox = received_forward(db, ceo, body, [resume])
    result, queued = run_handler(db, row.id, mailbox, llm_down)
    assert not any(q["task_name"] == "create_candidate" for q in queued)
    assert result["status"] == "processed" and client.id in result["client_ids"]
    db.refresh(row)
    assert row.kind == "CLIENT_EMAIL"
    assert db.query(ClientEmail).filter_by(client_id=client.id).count() == 1
    assert db.query(Candidate).filter(Candidate.candidateEmail.like(f"%@{domain}")).count() == 0
    assert (row.extracted.get("candidate") or {}).get("email") is None, "the client's address is not the candidate's"
    assert db.query(MailboxIntakeMessage).filter_by(id=row.id).one().status == "PROCESSED"


# ---- repairing the candidates already on file (CEO 2026-12-09: "fix all the candidates") ----------

def _candidate(db, **fields):
    candidate = Candidate(candidateID=f"CAN-{uid()}", candidateEmail=f"c{uid()}@gmail.com", candidatePassword="x",
                          tenant_id=1, **fields)
    db.add(candidate)
    db.commit()
    return candidate


def test_a_screen_upload_is_read_and_repairs_a_heading_name_without_overwriting_typed_fields(db, ceo):
    from app.models.candidate import CandidateEducationForm, CandidateExperienceForm
    from app.models.candidate_resume_parsed import CandidateResumeParsed
    from app.services.candidate_resume_intake import read_resume_file

    candidate = _candidate(db, candidateFirstName="Professional", candidateLastName="Summary",
                           candidateJobTitle="Recruiter (typed)")
    filled = read_resume_file(db, candidate, "Parbeen_Kumar.pdf", _pdf(PARBEEN))
    db.commit()
    db.refresh(candidate)
    assert (candidate.candidateFirstName, candidate.candidateLastName) == ("Parbeen", "Kumar")
    assert candidate.candidateJobTitle == "Recruiter (typed)", "what a person typed stays"
    assert candidate.candidateCurrentLocation == "Gurgaon, Haryana" and candidate.candidateExperience == "12 years"
    assert {"Experience", "Education", "Certifications", "Skills", "Name", "Location"} <= set(filled)
    assert db.query(CandidateExperienceForm).filter_by(candidateID=candidate.candidateID).count() == 2
    assert db.query(CandidateEducationForm).filter_by(candidateID=candidate.candidateID).count() == 2
    assert db.query(CandidateResumeParsed).filter_by(candidate_id=candidate.candidateID).one().raw_text


def test_the_hourly_job_reads_resumes_never_read_and_records_a_scan_once(db, ceo):
    from reportlab.pdfgen import canvas

    from app.models.candidate import CandidateExperienceForm
    from app.models.candidate_resume_parsed import CandidateResumeParsed
    from app.models.document import CandidateDocument
    from app.services import candidate_resume_intake as intake

    good = _candidate(db, candidateFirstName="Resume", candidateLastName="")
    scan = _candidate(db, candidateFirstName="Asha", candidateLastName="Rao")
    blank = io.BytesIO()
    canvas.Canvas(blank).save()
    files = {}
    for candidate, name, content in ((good, "cv.pdf", _pdf(PARBEEN)), (scan, "scan.pdf", blank.getvalue())):
        document = CandidateDocument(candidate_id=candidate.candidateID, document_type="resume", original_filename=name,
                                     stored_filename=name, file_size=len(content), file_extension=".pdf",
                                     sharepoint_file_id=f"sp-{uid()}", uploaded_by=candidate.candidateID)
        db.add(document)
        db.flush()
        files[document.id] = content
    db.commit()
    with patch.object(intake, "_stored_resume_bytes", side_effect=lambda d: files[d.id]):
        first = intake.run_resume_refresh_job(db)
        again = intake.run_resume_refresh_job(db)
    assert first["first_read"] >= 1 and first["unreadable"] >= 1 and first["failed"] == 0
    assert again["first_read"] == 0 and again["unreadable"] == 0, "a resume is fetched once"
    db.refresh(good)
    assert (good.candidateFirstName, good.candidateLastName) == ("Parbeen", "Kumar")
    assert db.query(CandidateExperienceForm).filter_by(candidateID=good.candidateID).count() == 2
    assert db.query(CandidateResumeParsed).filter_by(candidate_id=scan.candidateID).one().raw_text is None
    db.refresh(scan)
    assert (scan.candidateFirstName, scan.candidateLastName) == ("Asha", "Rao")
