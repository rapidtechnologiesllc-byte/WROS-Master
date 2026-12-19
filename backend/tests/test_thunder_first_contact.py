"""#726: before Thunder first writes to someone it researches them (notes, history, people like them and what
made those answer) and names the open role of their kind; the first email waits for the AI rather than spend
the first impression on a stock template."""
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.models.candidate import Candidate
from app.models.candidate_history import CandidateHistory
from app.models.internal_note import InternalNote
from app.models.thunder_email import ThunderEmailMessage
from app.models.user import Jobs
from app.services.delivery_errors import DeliveryDeferred
from app.services.thunder_mail import ai_composer, cadence_service as cadence, first_contact
from tests.test_thunder_email_loop import FakeMailbox, _send, db, world  # noqa: F401 -- shared fixtures


def test_a_business_analyst_is_not_offered_an_architect_role():
    assert not first_contact.role_fits("Guidewire Business Analysy", "Guidewire BillingCenter Architect")
    assert first_contact.role_fits("Guidewire Business Analyst", "Guidewire BillingCenter BA")
    assert first_contact.role_fits("", "Guidewire BillingCenter Architect")  # unknown never blocks


def _ba(db, world):
    person = world.candidate
    person.candidateJobTitle, person.candidateSkills = "Guidewire Business Analyst", "Guidewire, BillingCenter, Agile"
    person.candidateCurrentLocation, person.candidateExperience = "Atlanta, Georgia, United States", "11 years"
    person.job_id, world.state.job_id = None, None
    db.add(Jobs(tenant_id=1, jobTitle="Guidewire BillingCenter Architect", jobDescription="d", jobStatus="active",
                jobSkills="Guidewire, BillingCenter", jobExperience="10", jobLocation="Remote"))
    db.add(InternalNote(candidate_id=person.candidateID, content="Might fit the BillingCenter BA role",
                        created_by_id="U-1", created_by_name="A recruiter"))
    db.commit()
    return person


def test_matching_skips_a_role_of_another_kind(db, world):
    person = _ba(db, world)
    assert all("Architect" not in job.jobTitle for job in cadence.matching_open_jobs(db, person))
    db.add(Jobs(tenant_id=1, jobTitle="Guidewire BillingCenter Business Analyst", jobDescription="d",
                jobStatus="active", jobSkills="Guidewire, BillingCenter", jobExperience="8", jobLocation="Remote"))
    db.commit()
    assert cadence.matching_open_jobs(db, person, limit=1)[0].jobTitle == "Guidewire BillingCenter Business Analyst"


def _alike(db, title, replied, skills="Guidewire, BillingCenter"):
    other = Candidate(tenant_id=1, candidateID=f"CAN-{uuid.uuid4().hex[:10]}", candidatePassword="h",
                      candidateEmail=f"o{uuid.uuid4().hex[:6]}@example.com", candidateFirstName="Other",
                      candidateJobTitle=title, candidateSkills=skills,
                      candidateCurrentLocation="Dallas, Texas, United States", candidateExperience="9")
    db.add(other)
    db.flush()
    out = ThunderEmailMessage(id=str(uuid.uuid4()), tenant_id=1, candidate_id=other.candidateID, direction="OUT",
                              status="SENT", cadence_seq=1, step="1", mailbox="t@bx.com", sent_at=datetime.utcnow(),
                              body_text=f"note to {title} replied={replied}")
    db.add(out)
    db.flush()
    if replied:
        db.add(ThunderEmailMessage(id=str(uuid.uuid4()), tenant_id=1, candidate_id=other.candidateID,
                                   direction="IN", status="PROCESSED", cadence_seq=1, step="1-in", mailbox="t@bx.com",
                                   intent="INTERESTED", credited_out_id=out.id, received_at=datetime.utcnow()))


def test_the_brief_reads_the_notes_and_learns_from_people_like_them(db, world):
    person = _ba(db, world)
    _alike(db, "Guidewire Business Analyst", True)
    _alike(db, "Senior Business Analyst", False)
    _alike(db, "Java Developer", True, skills="Java, Spring")  # another kind of role, other skills: not alike
    db.commit()
    brief = first_contact.build(db, person)
    prompt = brief.prompt()
    assert "Might fit the BillingCenter BA role" in prompt
    assert "do not say 'following up'" in prompt
    assert (brief.compared, brief.replied, brief.positive) == (2, 1, 1)
    assert brief.winners and "replied=True" in brief.winners[0] and "replied=False" in brief.silent[0]


def test_the_first_email_names_the_role_and_goes_on_the_timeline(db, world):
    person = _ba(db, world)
    db.add(Jobs(tenant_id=1, jobTitle="Guidewire BillingCenter Business Analyst", jobDescription="d",
                jobStatus="active", jobSkills="Guidewire, BillingCenter", jobExperience="8", jobLocation="Remote"))
    world.state.next_step = "DETAILS-1"
    db.commit()
    seen = {}

    def compose(*args, brief="", **kwargs):
        seen["brief"] = brief
        return None

    mailbox = FakeMailbox()
    with patch.object(ai_composer, "compose", side_effect=compose):
        result, _ = _send(db, world, "DETAILS-1", mailbox)
    assert result["status"] == "sent" and result["variant"] == "details_first_v2"
    html = next(iter(mailbox.drafts.values()))["html"]
    assert "Guidewire BillingCenter Business Analyst" in html and "Architect" not in html
    assert "Might fit the BillingCenter BA role" in seen["brief"]
    research = db.query(CandidateHistory).filter_by(candidateID=person.candidateID, event_type="Thunder Research").one()
    assert "role named: Guidewire BillingCenter Business Analyst" in research.note


def test_the_first_email_waits_for_the_ai_then_the_template_goes(db, world):
    _ba(db, world)
    world.state.next_step = "DETAILS-1"
    db.commit()
    with patch.object(ai_composer, "available", return_value=True), \
            patch.object(ai_composer, "compose", return_value=None):
        with pytest.raises(DeliveryDeferred, match="waiting for the AI"):
            _send(db, world, "DETAILS-1", FakeMailbox())
        out = db.query(ThunderEmailMessage).filter_by(candidate_id=world.candidate.candidateID,
                                                      step="DETAILS-1").one()
        out.created_at = datetime.utcnow() - timedelta(hours=25)
        db.commit()
        result, _ = _send(db, world, "DETAILS-1", FakeMailbox())
    assert result["status"] == "sent"

pytestmark = pytest.mark.usefixtures("flash_approves")  # #801: these tests cover the send path after Flash approves
