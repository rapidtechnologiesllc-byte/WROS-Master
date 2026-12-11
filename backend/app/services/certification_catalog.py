"""One record per certificate (CEO 2026-12-10, #667): "we want to know how much in our DB we have with the same, not
allow the user to put the pseudo of the same certification saying gw Associate".

A candidate's certification is linked to its entry in the catalogue (certifications), the same catalogue employees
use, and stored under the catalogue's exact name.

search()    type-ahead: every word typed starts a word of the name, issuer, code or an alias ("gw assoc" finds
            "Guidewire ... Associate"), with how many candidates and employees hold each
resolve()   the catalogue entry for what a person picked or typed: the picked id; else the same name; else, when
            nothing in the catalogue is close, a new entry. A name close to an existing one is refused with
            "Did you mean ...?". Guidewire certificates come only from the Guidewire list once it is loaded.
match()     the entry for a name read from a resume: an exact (normalised) match only, never a new entry
link_unlinked()  links existing free-text rows that match exactly; the rest stay for review
"""
import logging
import re
import uuid
from difflib import SequenceMatcher
from typing import Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.candidate_profile_extras import CandidateCertification
from app.models.certification import Certification, EmployeeCertification

logger = logging.getLogger(__name__)

# how people shorten words in certificate names
ABBREVIATIONS = {"gw": "guidewire", "pc": "policycenter", "bc": "billingcenter", "cc": "claimcenter",
                 "aws": "aws", "az": "azure", "config": "configuration", "dev": "developer"}
# words that never tell one certificate from another
NOISE = {"certified", "certification", "certificate", "cert", "certifications", "exam", "the", "of", "in", "and", "-"}
CLOSE = 0.88  # SequenceMatcher ratio above which two names are the same certificate written differently
GUIDEWIRE = "guidewire"


class CertificationRefused(ValueError):
    """The name can't be saved as written; the message says what to pick instead."""


def words(text: Optional[str]) -> List[str]:
    tokens = re.findall(r"[a-z0-9+#.]+", (text or "").lower())
    return [ABBREVIATIONS.get(t, t) for t in tokens if t not in NOISE]


def normalised(text: Optional[str]) -> str:
    return " ".join(words(text))


def _visible(tenant_id):
    return or_(Certification.tenant_id == tenant_id, Certification.tenant_id.is_(None))


def _searchable(cert: Certification) -> List[str]:
    return words(" ".join(filter(None, (cert.cert_name, cert.issuer, cert.cert_code, (cert.aliases or "").replace(",", " ")))))


def _all_names(cert: Certification) -> List[str]:
    return [cert.cert_name] + [a.strip() for a in (cert.aliases or "").split(",") if a.strip()]


def holders(db: Session, ids: List[str]) -> Dict[str, Dict[str, int]]:
    counts = {i: {"candidates": 0, "employees": 0} for i in ids}
    if not ids:
        return counts
    for cert_id, n in db.query(CandidateCertification.certification_id,
                               func.count(func.distinct(CandidateCertification.candidate_id))).filter(
            CandidateCertification.certification_id.in_(ids)).group_by(CandidateCertification.certification_id):
        counts[cert_id]["candidates"] = n
    for cert_id, n in db.query(EmployeeCertification.certification_id,
                               func.count(func.distinct(EmployeeCertification.employee_id))).filter(
            EmployeeCertification.certification_id.in_(ids)).group_by(EmployeeCertification.certification_id):
        counts[cert_id]["employees"] = n
    return counts


def _entry(cert: Certification, counts: Dict[str, int]) -> Dict:
    return {"id": cert.id, "name": cert.cert_name, "issuer": cert.issuer, "level": cert.level,
            "guidewire_level": cert.guidewire_level, "candidates": counts["candidates"], "employees": counts["employees"]}


def search(db: Session, tenant_id, query: str, limit: int = 25) -> List[Dict]:
    wanted = words(query)
    certs = db.query(Certification).filter(_visible(tenant_id)).order_by(Certification.cert_name).all()
    found = [c for c in certs if all(any(w.startswith(t) for w in _searchable(c)) for t in wanted)][:limit]
    counts = holders(db, [c.id for c in found])
    return [_entry(c, counts[c.id]) for c in found]


def match(db: Session, tenant_id, name: Optional[str]) -> Optional[Certification]:
    """The catalogue entry whose name or alias is the same certificate as `name` (same words), else None."""
    key = normalised(name)
    if not key:
        return None
    for cert in db.query(Certification).filter(_visible(tenant_id)).all():
        if any(normalised(n) == key for n in _all_names(cert)):
            return cert
    return None


def _close(db: Session, tenant_id, name: str) -> List[Certification]:
    """Entries that are probably the same certificate written another way: nearly the same words, or every word
    typed is part of the entry's name ("gw associate" -> "Guidewire InsuranceSuite Developer Associate")."""
    key, typed = normalised(name), set(words(name))
    close = []
    for cert in db.query(Certification).filter(_visible(tenant_id)).all():
        for other in _all_names(cert):
            theirs = normalised(other)
            if SequenceMatcher(None, key, theirs).ratio() >= CLOSE or (typed and typed <= set(theirs.split())):
                close.append(cert)
                break
    return close


def _has_guidewire_list(db: Session, tenant_id) -> bool:
    return db.query(Certification.id).filter(_visible(tenant_id), func.lower(Certification.issuer) == GUIDEWIRE).first() is not None


def resolve(db: Session, tenant_id, name: Optional[str], certification_id: Optional[str] = None, *,
            added_by: Optional[str] = None) -> Certification:
    """The catalogue entry for a certification a person picked or typed. Adds a new entry only when nothing close
    exists. Raises CertificationRefused with the entries to pick instead."""
    if certification_id:
        cert = db.query(Certification).filter(Certification.id == certification_id, _visible(tenant_id)).first()
        if cert is None:
            raise CertificationRefused("That certification is not in the catalogue any more; pick it again from the list.")
        return cert
    if not normalised(name):
        raise CertificationRefused("A certification needs a name.")
    same = match(db, tenant_id, name)
    if same is not None:
        return same
    close = _close(db, tenant_id, name)
    if close:
        names = "; ".join(c.cert_name for c in close[:5])
        raise CertificationRefused(f"'{name.strip()}' looks like a certification already in the list. Did you mean: {names}? "
                                   f"Pick it from the list.")
    if GUIDEWIRE in words(name) and _has_guidewire_list(db, tenant_id):
        raise CertificationRefused(f"'{name.strip()}' is not a Guidewire certification on the Guidewire list. Type "
                                   f"'guidewire' and pick it from the list.")
    cert = Certification(id=str(uuid.uuid4()), tenant_id=tenant_id, cert_name=name.strip()[:512],
                         cert_code=f"C-{uuid.uuid4().hex[:10].upper()}", level="Foundation",
                         description=f"Added from a candidate profile{f' by {added_by}' if added_by else ''}"[:512])
    db.add(cert)
    db.flush()
    logger.info(f"[CertCatalog] added '{cert.cert_name}' to the catalogue")
    return cert


def link_unlinked(db: Session, batch: int = 5000) -> Dict[str, int]:
    """Link existing free-text candidate certifications that match a catalogue entry exactly; idempotent."""
    from app.models.candidate import Candidate

    linked = left = 0
    rows = db.query(CandidateCertification, Candidate.tenant_id).join(
        Candidate, Candidate.candidateID == CandidateCertification.candidate_id).filter(
        CandidateCertification.certification_id.is_(None)).limit(batch).all()
    cache: Dict[tuple, Optional[Certification]] = {}
    for row, tenant_id in rows:
        key = (tenant_id, normalised(row.name))
        if key not in cache:
            cache[key] = match(db, tenant_id, row.name)
        cert = cache[key]
        if cert is None:
            left += 1
            continue
        row.certification_id, row.name = cert.id, cert.cert_name[:255]
        linked += 1
    db.commit()
    logger.info(f"[CertCatalog] linked {linked} candidate certifications to the catalogue; {left} left for review")
    return {"linked": linked, "left": left}
