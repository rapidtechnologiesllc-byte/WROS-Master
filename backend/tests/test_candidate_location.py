"""#734 (CEO 2026-12-11): a Canadian with no location was emailed a time in IST and asked for Aadhaar. Where a candidate
is comes from the profile, the resume, LinkedIn, the phone, else Thunder asks them; no time is quoted until it is
known, and the Aadhaar/PAN check is for candidates in India only."""
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.candidate import Candidate
from app.models.candidate_history import CandidateHistory
from app.models.candidate_resume_parsed import CandidateResumeParsed
from app.models.task import Task
from app.models.tenant import Tenant
from app.services import candidate_location, candidate_timezone as zones
from app.services.delivery_errors import DeliveryDeferred
from app.services.document_collection_service import _infer_country_code
from app.services.thunder_mail import candidate_notices
from tests.test_thunder_email_loop import db  # noqa: F401 -- savepoint session


class Search:
    def __init__(self, results):
        self.name, self.results, self.queries = "stub", results, []

    def search(self, query):
        self.queries.append(query)
        return self.results


def sources(results=()):
    return SimpleNamespace(search=[Search(list(results))])


@pytest.fixture
def asked(monkeypatch):
    sent = []
    monkeypatch.setattr(candidate_notices, "queue_notice", lambda db, c, kind, ref, **k: sent.append(kind) or "e1")
    return sent


def _person(db, **fields):
    if db.query(Tenant).filter_by(id=1).first() is None:
        db.add(Tenant(id=1, name="test-tenant"))
        db.flush()
    values = dict(tenant_id=1, candidateID=f"CAN-{uuid.uuid4().hex[:10]}", candidatePassword="h",
                  candidateEmail=f"p{uuid.uuid4().hex[:6]}@example.com", candidateFirstName="Sam",
                  candidateLastName="Example", candidateMobile="+14375550100")
    values.update(fields)
    person = Candidate(**values)
    db.add(person)
    db.commit()
    return person


def test_a_canadian_number_with_no_location_is_not_in_india_and_has_no_known_zone(db):
    person = _person(db)
    assert person.timezone == "Asia/Kolkata" and person.timezone_source is None  # only the column default
    assert not zones.known(person) and _infer_country_code(person) == "OTHER"
    assert zones.send_zone(person) == "America/Toronto"  # emails are not timed by IST either
    indian = _person(db, candidateMobile="+919876543210")
    assert (indian.timezone, indian.timezone_source) == ("Asia/Kolkata", zones.PHONE)
    assert _infer_country_code(indian) == "IN"
    in_hyderabad = _person(db, candidateMobile=None, candidateCurrentLocation="Hyderabad")
    assert in_hyderabad.timezone_source == zones.LOCATION and _infer_country_code(in_hyderabad) == "IN"


def test_unknown_location_thunder_asks_and_keeps_a_to_do_for_itself(db, asked):
    person = _person(db)
    assert candidate_location.locate(db, person, sources=sources(), allow=lambda n: True) == "asked"
    task = db.query(Task).filter_by(candidate_id=person.candidateID, category=candidate_location.TASK_CATEGORY).one()
    assert task.status == "NEW" and task.assigned_to_user_id is None and task.title.startswith("Thunder:")
    assert asked == [candidate_notices.LOCATION_QUESTION]
    assert candidate_location.locate(db, person) == "asked" and len(asked) == 1  # asked once


def test_their_reply_settles_it_and_the_to_do_closes(db, asked):
    person = _person(db)
    candidate_location.locate(db, person, sources=sources(), allow=lambda n: True)
    assert candidate_location.from_reply(db, person, "Hi, I am based in Toronto, Canada. Thanks") == "America/Toronto"
    db.expire_all()
    assert (person.timezone, person.timezone_source) == ("America/Toronto", zones.CANDIDATE)
    assert person.candidateCurrentLocation == "Toronto"
    assert db.query(Task).filter_by(candidate_id=person.candidateID,
                                    category=candidate_location.TASK_CATEGORY).one().status == "COMPLETED"
    assert candidate_location.locate(db, person) == "known"


def test_the_resume_header_and_its_linkedin_link_are_used(db, asked):
    person = _person(db)
    db.add(CandidateResumeParsed(tenant_id="1", candidate_id=person.candidateID,
                                 raw_text="Sam Example\nDallas, TX | sam@example.com\nlinkedin.com/in/sam-example-1\n"
                                          "Experience\nAcme, Toronto, Canada"))
    db.commit()
    assert candidate_location.locate(db, person) == "known"
    assert (person.timezone, person.timezone_source) == ("America/Chicago", zones.RESUME)
    assert person.linkedin_url == "https://www.linkedin.com/in/sam-example-1" and asked == []


def test_linkedin_is_found_by_name_only_when_one_profile_matches(db):
    from app.services.thunder_mail import profile_research

    person = _person(db)
    one = sources([{"link": "https://www.linkedin.com/in/sam-example-9", "title": "Sam Example - Analyst | LinkedIn"},
                   {"link": "https://www.linkedin.com/in/someone-else", "title": "Someone Else | LinkedIn"}])
    assert profile_research.find_linkedin(db, person, one, lambda n: True)
    assert person.linkedin_url == "https://www.linkedin.com/in/sam-example-9"
    other = _person(db)
    two = sources([{"link": "https://www.linkedin.com/in/sam-example-9", "title": "Sam Example | LinkedIn"},
                   {"link": "https://www.linkedin.com/in/sam-example-2", "title": "Sam Example | LinkedIn"}])
    assert not profile_research.find_linkedin(db, other, two, lambda n: True) and other.linkedin_url is None


def test_an_invite_waits_for_the_location_then_goes(db, asked, monkeypatch):
    from app.services.message_handlers import send_pipeline_email_handler as handler

    person = _person(db)
    monkeypatch.setattr(candidate_location, "locate", lambda db_, c, **k: "known" if zones.known(c) else "asked")
    with pytest.raises(DeliveryDeferred, match="location"):
        handler._wait_for_location(db, SimpleNamespace(kind="INTERVIEW_INVITE"), person)
    handler._wait_for_location(db, SimpleNamespace(kind="CANDIDATE_LOCATION_QUESTION"), person)  # no time quoted
    person.timezone, person.timezone_source = "America/Toronto", zones.CANDIDATE
    db.commit()
    handler._wait_for_location(db, SimpleNamespace(kind="INTERVIEW_INVITE"), person)


def test_an_unknown_zone_is_not_quoted_in_the_location_question(db):
    person = _person(db)
    subject, body = candidate_notices.TEMPLATES[candidate_notices.LOCATION_QUESTION]["subject"], \
        candidate_notices.TEMPLATES[candidate_notices.LOCATION_QUESTION]["body"]
    assert "city and country" in body and "Asia/Kolkata" not in body and subject


def test_a_parsed_resume_fills_the_profiles_location_and_linkedin(db):
    from app.services.candidate_resume_intake import fill_empty_sections

    person = _person(db)
    filled = fill_empty_sections(db, person, {"location": "Toronto, ON",
                                              "linkedin_url": "https://www.linkedin.com/in/sam-example-1"})
    db.commit()
    assert "Location" in filled and "LinkedIn" in filled
    assert person.candidateCurrentLocation == "Toronto, ON" and person.linkedin_url.endswith("/sam-example-1")
    assert (person.timezone, person.timezone_source) == ("America/Toronto", zones.RESUME)
    kept = _person(db, candidateCurrentLocation="Dallas, TX", linkedin_url="https://www.linkedin.com/in/own")
    assert fill_empty_sections(db, kept, {"location": "Toronto, ON", "linkedin_url": "https://x/in/y"}) == []


def test_every_field_and_entry_missing_from_the_profile_is_added_from_the_resume(db):
    """CEO 2026-12-11: "it has to check for every single field on the profile like certifications, licenses ...
    experience all and every field" -- not only sections that are empty."""
    from app.models.candidate import CandidateExperienceForm
    from app.models.candidate_profile_extras import CandidateCertification, CandidateLicense
    from app.services.candidate_resume_intake import fill_empty_sections

    person = _person(db, candidateMobile=None, candidateJobTitle="Typed title")
    db.add(CandidateCertification(candidate_id=person.candidateID, name="Guidewire PolicyCenter"))
    db.add(CandidateExperienceForm(candidateID=person.candidateID, company_name="Acme", job_title="Analyst"))
    db.commit()
    parsed = {"phone": "+1 437 555 0100", "current_title": "Resume title", "total_experience_years": 9,
              "skills": ["Guidewire", "SQL"],
              "certifications": [{"name": "Guidewire PolicyCenter"}, {"name": "AWS Solutions Architect"}],
              "licenses": [{"name": "PMP"}],
              "work_history": [{"employer": "Acme", "title": "Analyst"}, {"employer": "Globex", "title": "Lead"}]}
    filled = fill_empty_sections(db, person, parsed)
    db.commit()
    assert {"Phone", "Experience (years)", "Skills", "Certifications", "Licenses & designations",
            "Experience"} <= set(filled)
    assert person.candidateJobTitle == "Typed title"  # what a person typed stays
    names = sorted(c.name for c in db.query(CandidateCertification).filter_by(candidate_id=person.candidateID))
    assert names == ["AWS Solutions Architect", "Guidewire PolicyCenter"]  # the missing one added, no duplicate
    assert db.query(CandidateLicense).filter_by(candidate_id=person.candidateID).count() == 1
    assert db.query(CandidateExperienceForm).filter_by(candidateID=person.candidateID).count() == 2
    assert fill_empty_sections(db, person, parsed) == []  # a second read adds nothing


def test_our_employee_is_located_by_their_company_not_asked(db, asked):
    from app.models.location import Location
    from tests import factories

    person = _person(db, candidateMobile=None)
    company = Location(tenant_id=1, name=f"co-{uuid.uuid4().hex[:6]}", city="Dallas", state="TX", country="USA")
    db.add(company)
    db.flush()
    factories.employee(db, candidate_id=person.candidateID, company_id=company.id)
    db.commit()
    assert candidate_location.locate(db, person) == "known" and asked == []
    assert (person.timezone, person.timezone_source) == ("America/Chicago", zones.LOCATION)
