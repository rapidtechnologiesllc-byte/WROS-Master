"""#681: when neither the resume nor the profile gives a candidate's total experience, Thunder asks for it, and the
reply fills the profile, months included, so the 5-year rule can be checked without a recruiter. Rules only."""
from app.services import ai_conversation_service as conv
from tests import factories as f

ASKED = [{"field": "candidateExperience", "label": "Years of Experience", "source": "candidate"}]


def test_experience_is_asked_only_when_the_profile_and_resume_lack_it(db):
    candidate = f.candidate(db)
    candidate.candidateExperience, candidate.total_experience_months = None, None
    assert "candidateExperience" in [m["field"] for m in conv.get_missing_fields(candidate, db)]
    candidate.total_experience_months = 96  # read from the resume
    assert "candidateExperience" not in [m["field"] for m in conv.get_missing_fields(candidate, db)]


def test_a_plain_reply_gives_the_years_and_an_unclear_one_does_not():
    assert conv.parse_labelled_answers("Hi, I have 8+ years of experience in Guidewire.", ASKED) == \
        {"candidateExperience": "8"}
    assert conv.parse_labelled_answers("Years of Experience - 9", ASKED) == {"candidateExperience": "9"}
    assert conv.parse_labelled_answers("5 years Java, 3 years .NET experience", ASKED) == {}
    assert conv.parse_labelled_answers("Thanks, I will call you tomorrow", ASKED) == {}


def test_the_answer_fills_the_profile_and_the_months(db):
    candidate = f.candidate(db)
    candidate.candidateExperience, candidate.total_experience_months = None, None
    db.flush()
    assert conv.merge_fields_to_db(candidate.candidateID, {"candidateExperience": "7.5"}, db)["updated"] == \
        ["candidateExperience"]
    assert candidate.candidateExperience == "7.5 years" and candidate.total_experience_months == 90
    assert conv.merge_fields_to_db(candidate.candidateID, {"candidateExperience": "300"}, db)["skipped"] == \
        ["candidateExperience"]
