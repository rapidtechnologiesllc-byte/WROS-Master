"""Dated resume versions: each file is a version, and a later one is compared with the one before (#resume versions)."""
from datetime import datetime

import pytest

from app.models.candidate_resume_version import CandidateResumeVersion
from app.services import resume_versions
from tests.factories import candidate
from tests.scope_fixtures import ApiClient

ROLE_ONE = {"employer": "Acme", "title": "Recruiter", "start_date": "2020-01"}
ROLE_TWO = {"employer": "Globex", "title": "Senior Recruiter", "start_date": "2024-03"}


def _snapshot(**fields):
    base = {"full_name": "Test Person", "current_title": "Recruiter", "current_employer": "Acme",
            "total_experience_years": 4, "work_history": [ROLE_ONE], "education": [{"degree": "BSc"}],
            "skills": ["Sourcing", "Excel"], "certifications": []}
    base.update(fields)
    return base


def test_the_same_text_is_the_same_resume_whatever_the_spacing_or_case():
    assert resume_versions.text_hash("Recruiter at Acme\n  4 years") == \
        resume_versions.text_hash("recruiter at acme 4 years")
    assert resume_versions.compare({}, {}, same_text=True) == {"same_resume": True, "changes": []}


def test_a_changed_resume_lists_what_changed_in_career_details():
    changed = resume_versions.compare(
        _snapshot(),
        _snapshot(current_title="Senior Recruiter", current_employer="Globex", total_experience_years=6,
                  work_history=[ROLE_ONE, ROLE_TWO], skills=["Sourcing", "Excel", "Python"],
                  certifications=[{"name": "SHRM-CP"}]),
        same_text=False)
    assert changed["same_resume"] is False
    assert "Title: Recruiter → Senior Recruiter" in changed["changes"]
    assert "Experience: 4 → 6 years" in changed["changes"]
    assert "New job: Senior Recruiter at Globex" in changed["changes"]
    assert "Skill added: Python" in changed["changes"]
    assert changed["jobs_removed"] == []
    assert any(c.startswith("Certification added: SHRM-CP") for c in changed["changes"])


def test_only_wording_changed_is_said_so():
    same_career = resume_versions.compare(_snapshot(), _snapshot(), same_text=False)
    assert same_career["same_resume"] is False
    assert same_career["changes"] == [
        "The wording changed; the jobs, title, skills, education and certifications are the same"]


def test_versions_are_listed_newest_first_and_each_is_compared_with_the_one_before(db):
    person = candidate(db, tenant_id=1)
    earlier = CandidateResumeVersion(tenant_id="1", candidate_id=person.candidateID, file_name="old.pdf",
                                     uploaded_at=datetime(2026, 12, 1), text_hash=resume_versions.text_hash("a"),
                                     snapshot=_snapshot())
    later = CandidateResumeVersion(tenant_id="1", candidate_id=person.candidateID, file_name="new.pdf",
                                   uploaded_at=datetime(2026, 12, 9), text_hash=resume_versions.text_hash("b"),
                                   snapshot=_snapshot(skills=["Sourcing", "Excel", "Python"]))
    copy = CandidateResumeVersion(tenant_id="1", candidate_id=person.candidateID, file_name="copy.pdf",
                                  uploaded_at=datetime(2026, 12, 10), text_hash=resume_versions.text_hash("b"),
                                  snapshot=_snapshot(skills=["Sourcing", "Excel", "Python"]))
    db.add_all([earlier, later, copy])
    db.commit()

    listed = resume_versions.list_versions(db, person.candidateID)["versions"]
    assert [v["file_name"] for v in listed] == ["copy.pdf", "new.pdf", "old.pdf"]
    assert listed[0]["latest"] is True and listed[0]["compared_with_previous"]["same_resume"] is True
    assert listed[1]["compared_with_previous"]["changes"] == ["Skill added: Python"]
    assert listed[2]["first"] is True and listed[2]["compared_with_previous"] is None


@pytest.fixture
def api(db):
    client = ApiClient(db)
    yield client
    client.close()


def test_the_versions_endpoint_serves_own_tenant_and_hides_others(db, api):
    from tests.scope_fixtures import two_bu_world

    world = two_bu_world(db)
    db.commit()
    own = candidate(db, tenant_id=1)
    other = candidate(db, tenant_id=2)
    db.add(CandidateResumeVersion(tenant_id="1", candidate_id=own.candidateID, file_name="cv.pdf",
                                  uploaded_at=datetime(2026, 12, 9), text_hash=resume_versions.text_hash("x"),
                                  snapshot=_snapshot()))
    db.commit()
    seen = api.get(world.org_user, f"/api/v1/candidates/{own.candidateID}/resume-versions")
    assert seen.status_code == 200, seen.text
    assert seen.json()["versions"][0]["file_name"] == "cv.pdf"
    hidden = api.get(world.org_user, f"/api/v1/candidates/{other.candidateID}/resume-versions")
    assert hidden.status_code == 404
