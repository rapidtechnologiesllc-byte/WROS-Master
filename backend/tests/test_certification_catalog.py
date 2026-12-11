"""CEO 2026-12-10: certifications are one record each, picked as you type (#667), and candidates have a Licenses &
professional designations section (#668)."""
import pytest
from fastapi import HTTPException

from app.api.v1.endpoints.candidates import crud
from app.models.candidate_profile_extras import CandidateCertification, CandidateLicense
from app.models.certification import Certification
from app.schemas.candidate import HrCertificationItem, HrLicenseItem
from app.services import certification_catalog as catalog
from app.services.candidate_resume_intake import fill_empty_sections
from tests import factories as f
from tests.hiring_fixtures import full_access_role
from tests.scope_fixtures import person


@pytest.fixture
def db(test_db_engine):
    """Each test in a savepoint, so the saves (which commit) leave nothing behind."""
    from sqlalchemy.orm import Session

    connection = test_db_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


def cert(db, name, issuer=None, aliases=None):
    row = Certification(cert_name=name, cert_code=f"T-{f.uid()}", issuer=issuer, aliases=aliases, tenant_id=1)
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def gw(db):
    f.tenant(db)
    return cert(db, f"Guidewire InsuranceSuite Developer Associate {f.uid()}", issuer="Guidewire")


@pytest.fixture
def user(db):
    return person(db, full_access_role(db), "Recruiter")


def test_typing_gw_or_guidewire_lists_the_guidewire_certifications_with_their_holders(db, gw):
    db.add(CandidateCertification(candidate_id=f.candidate(db).candidateID, name=gw.cert_name, certification_id=gw.id))
    db.flush()
    for typed in ("guidewire", "gw assoc", "GW InsuranceSuite"):
        found = {o["id"]: o for o in catalog.search(db, 1, typed)}
        assert gw.id in found, typed
    assert found[gw.id]["candidates"] == 1 and found[gw.id]["issuer"] == "Guidewire"


def test_a_shortened_name_is_refused_with_the_listed_one_to_pick(db, gw):
    with pytest.raises(catalog.CertificationRefused) as exc:
        catalog.resolve(db, 1, "gw Associate")
    assert gw.cert_name in str(exc.value) and "Did you mean" in str(exc.value)
    assert catalog.resolve(db, 1, gw.cert_name.upper()).id == gw.id  # the same name, any case: the same record
    assert catalog.resolve(db, 1, "anything", gw.id).id == gw.id  # picked from the list


def test_a_guidewire_certificate_not_on_the_guidewire_list_is_refused(db, gw):
    with pytest.raises(catalog.CertificationRefused):
        catalog.resolve(db, 1, f"Guidewire Cloud Wizard {f.uid()}")


def test_a_certification_nobody_listed_is_added_once_and_reused(db, gw):
    name = f"Snowflake SnowPro Core {f.uid()}"
    first = catalog.resolve(db, 1, name, added_by="Recruiter")
    assert catalog.resolve(db, 1, name.lower()).id == first.id
    assert db.query(Certification).filter(Certification.cert_name == name).count() == 1


def test_saving_a_profile_stores_the_catalogue_record_and_refuses_a_pseudo_name_without_losing_what_was_there(db, gw, user):
    c = f.candidate(db)
    crud.replace_candidate_certifications(c.candidateID, [HrCertificationItem(name="x", certification_id=gw.id)], db, user)
    row = db.query(CandidateCertification).filter_by(candidate_id=c.candidateID).one()
    assert row.certification_id == gw.id and row.name == gw.cert_name and row.organization == "Guidewire"
    with pytest.raises(HTTPException) as exc:
        crud.replace_candidate_certifications(c.candidateID, [HrCertificationItem(name="gw associate")], db, user)
    assert exc.value.status_code == 400
    assert db.query(CandidateCertification).filter_by(candidate_id=c.candidateID).count() == 1


def test_a_resume_links_what_matches_and_never_adds_to_the_catalogue(db, gw):
    c = f.candidate(db)
    before = db.query(Certification).count()
    fill_empty_sections(db, c, {"certifications": [{"name": gw.cert_name.lower()}, {"name": "Some Odd Badge"}],
                                     "licenses": [{"kind": "DESIGNATION", "name": "CPCU", "status": "IN_PROGRESS"}]})
    rows = {r.name: r for r in db.query(CandidateCertification).filter_by(candidate_id=c.candidateID)}
    assert rows[gw.cert_name].certification_id == gw.id and rows["Some Odd Badge"].certification_id is None
    assert db.query(Certification).count() == before
    lic = db.query(CandidateLicense).filter_by(candidate_id=c.candidateID).one()
    assert (lic.kind, lic.name, lic.status) == ("DESIGNATION", "CPCU", "IN_PROGRESS")


def test_existing_free_text_rows_are_linked_when_they_match(db, gw):
    c = f.candidate(db)
    db.add(CandidateCertification(candidate_id=c.candidateID, name=f"  {gw.cert_name.lower()} certification "))
    db.flush()
    catalog.link_unlinked(db)
    row = db.query(CandidateCertification).filter_by(candidate_id=c.candidateID).one()
    assert row.certification_id == gw.id and row.name == gw.cert_name


def test_licenses_are_saved_and_returned_with_the_candidate(db, user):
    c = f.candidate(db)
    crud.replace_candidate_licenses(c.candidateID, [
        HrLicenseItem(kind="LICENSE", name="Property & Casualty", regions="20 states"),
        HrLicenseItem(kind="LICENSE", name="FINRA Series 6 & 63", status="PREVIOUSLY_HELD"),
    ], db, user)
    rows = db.query(CandidateLicense).filter_by(candidate_id=c.candidateID).order_by(CandidateLicense.id).all()
    assert [(r.name, r.regions, r.status) for r in rows] == [
        ("Property & Casualty", "20 states", "ACTIVE"), ("FINRA Series 6 & 63", None, "PREVIOUSLY_HELD")]
    with pytest.raises(HTTPException):
        crud.replace_candidate_licenses(c.candidateID, [HrLicenseItem(name="  ")], db, user)


def test_a_resume_licenses_section_is_read():
    from app.services.resume_parser_slm import ResumeSLM

    text = """Jane Doe
LICENSES & PROFESSIONAL DESIGNATIONS
• Designations: ASLI (Associate in Surplus Lines Insurance) • AINS (Associate in General Insurance) • CRIS
(Construction Risk and Insurance Specialist) • CPCU (in progress)
• Licenses: Surplus Lines Broker • Property & Casualty (20 states) • Life, Accident & Health
• Previously held: FINRA Series 6 & 63
"""
    found = ResumeSLM._section_licenses(ResumeSLM._sections(text)["licenses"])
    by_name = {x["name"]: x for x in found}
    assert len(found) == 8
    assert by_name["CPCU"] == {"kind": "DESIGNATION", "name": "CPCU", "status": "IN_PROGRESS", "regions": None}
    assert by_name["Property & Casualty"]["regions"] == "20 states" and by_name["Property & Casualty"]["kind"] == "LICENSE"
    assert by_name["FINRA Series 6 & 63"]["status"] == "PREVIOUSLY_HELD"
    assert "CRIS (Construction Risk and Insurance Specialist)" in by_name
