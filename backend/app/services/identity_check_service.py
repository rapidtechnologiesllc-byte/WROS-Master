"""The identity check before an L1 interview (#709, CEO 2026-12-10).

"Candidate status interview but system has not verified his Aadhaar card, PAN card to make sure name matches and he
is genuine -- the score thing." A candidate in India, added on or after IDENTITY_CHECK_REQUIRED_FROM, must pass it
before an L1 is booked (l1_readiness). Candidates already in the pipeline before that date are not asked.

Rules first, AI only to read a card image:
- the Aadhaar number typed in the portal must pass UIDAI's Verhoeff checksum; the PAN must be a person's PAN
  (AAAPA9999A, fourth letter P) whose fifth letter is the surname's initial;
- the name typed for each card must match the profile's name;
- the card itself is read (a PDF's text, else the image through the AI model) and must show the same number and the
  profile's date of birth. A card the AI cannot read counts once HR has looked at it and marked it Verified on the
  Documents tab (and fails if HR rejected it).

Each check carries points (100 in all). PASS needs IDENTITY_PASS_SCORE and no mismatch; a mismatch is FAIL whatever
the score; anything missing is INCOMPLETE with what to provide. No identity number is stored by this module: card
reads keep the last four digits and a hash to compare with the typed number.
"""
import base64
import hashlib
import io
import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.models.candidate import Candidate, CandidateAadharForm, CandidatePanForm
from app.models.candidate_identity_check import CandidateIdentityCheck
from app.models.document import CandidateDocument

logger = logging.getLogger(__name__)

PASS, FAIL, INCOMPLETE = "PASS", "FAIL", "INCOMPLETE"
CARD_READ_RETRY = timedelta(minutes=30)  # a card the AI could not read is tried again after this long
TITLES = {"mr", "mrs", "ms", "miss", "dr", "shri", "sri", "smt", "kumari", "km", "md", "mohd"}
# UIDAI Verhoeff tables (the Aadhaar number's last digit is a Verhoeff check digit)
_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
      [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
      [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
      [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
      [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
      [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]
PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
AADHAAR_IN_TEXT = re.compile(r"(?<!\d)([2-9]\d{3})\s?(\d{4})\s?(\d{4})(?!\d)")
PAN_IN_TEXT = re.compile(r"(?<![A-Z])([A-Z]{5}[0-9]{4}[A-Z])(?![A-Z0-9])")
DOB_IN_TEXT = re.compile(r"(\d{2})[/\-.](\d{2})[/\-.](\d{4})")
YOB_IN_TEXT = re.compile(r"year\s+of\s+birth\D{0,12}(\d{4})", re.I)


# --------------------------------------------------------------------------- rules

def aadhaar_valid(number: Optional[str]) -> bool:
    """12 digits, not starting with 0 or 1, and a correct Verhoeff check digit."""
    digits = re.sub(r"\s", "", number or "")
    if not re.fullmatch(r"[2-9]\d{11}", digits):
        return False
    check = 0
    for i, ch in enumerate(reversed(digits)):
        check = _D[check][_P[i % 8][int(ch)]]
    return check == 0


def pan_valid(pan: Optional[str]) -> bool:
    """A PAN in the AAAPA9999A form issued to a person (fourth letter P)."""
    pan = (pan or "").strip().upper()
    return bool(PAN_RE.match(pan)) and pan[3] == "P"


def name_tokens(name: Optional[str]) -> List[str]:
    return [t for t in re.sub(r"[^a-z ]", " ", (name or "").lower()).split() if t not in TITLES]


def names_match(a: Optional[str], b: Optional[str]) -> bool:
    """Same person's name: every part of the shorter name is in the longer one, in any order (an initial matches a
    part starting with it), and at least one full part matches."""
    ta, tb = name_tokens(a), name_tokens(b)
    if not ta or not tb:
        return False
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    pool, full = list(long_), False
    for token in short:
        hit = next((p for p in pool if p == token), None) or next(
            (p for p in pool if (len(token) == 1 and p.startswith(token)) or (len(p) == 1 and token.startswith(p))),
            None)
        if hit is None:
            return False
        full = full or (hit == token and len(token) > 1)
        pool.remove(hit)
    return full


def profile_name(candidate: Candidate) -> str:
    return " ".join(filter(None, [candidate.candidateFirstName, candidate.candidateMiddleName,
                                  candidate.candidateLastName]))


def _surname_initial(candidate: Candidate, name_on_pan: Optional[str]) -> Optional[str]:
    last = (candidate.candidateLastName or "").strip() or (name_tokens(name_on_pan) or [""])[-1]
    return last[:1].upper() or None


def _number_hash(number: Optional[str]) -> Optional[str]:
    clean = re.sub(r"\s", "", number or "").upper()
    return hashlib.sha256(clean.encode()).hexdigest() if clean else None


def identity_required(candidate: Candidate) -> bool:
    """The check applies to candidates in India added on or after IDENTITY_CHECK_REQUIRED_FROM (CEO: future
    candidates only). Other countries have no ID rule yet (#709)."""
    from app.core.config import settings
    from app.services.document_collection_service import _infer_country_code

    if _infer_country_code(candidate) != "IN" or candidate.candidateCreatedAt is None:
        return False
    start = datetime.strptime(settings.IDENTITY_CHECK_REQUIRED_FROM, "%Y-%m-%d").date()
    return candidate.candidateCreatedAt.date() >= start


# --------------------------------------------------------------------------- reading the card

def _parse_card_text(text: str, kind: str) -> Dict[str, Any]:
    found: Dict[str, Any] = {}
    number = AADHAAR_IN_TEXT.search(text) if kind == "aadhar" else PAN_IN_TEXT.search(text.upper())
    if number:
        found["number"] = "".join(number.groups())
    dob = DOB_IN_TEXT.search(text)
    if dob:
        day, month, year = dob.groups()
        found["date_of_birth"] = f"{year}-{month}-{day}"
    else:
        yob = YOB_IN_TEXT.search(text)
        if yob:
            found["year_of_birth"] = int(yob.group(1))
    return found  # the name is not taken from free text (it is checked on the typed name); nothing else is kept


def _ask_model(content: bytes, mime: str, kind: str) -> Dict[str, Any]:
    """Read a card image (or a scanned PDF) with the AI model: {number, name, date_of_birth, year_of_birth}."""
    import requests

    from app.core.gemini_model import gemini_headers, gemini_model_url, raise_for_gemini

    card = "Aadhaar card" if kind == "aadhar" else "PAN card"
    prompt = (f"This should be an Indian {card}. Reply with JSON only: {{\"is_{kind}_card\": true/false, "
              "\"number\": the card number with no spaces or null, \"name\": the holder's name or null, "
              "\"date_of_birth\": \"YYYY-MM-DD\" or null, \"year_of_birth\": a 4-digit year or null}.")
    body = {"contents": [{"parts": [{"text": prompt},
                                    {"inline_data": {"mime_type": mime, "data": base64.b64encode(content).decode()}}]}],
            "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"}}
    resp = requests.post(gemini_model_url(), headers=gemini_headers(os.getenv("GEMINI_API_KEY", "")), json=body,
                         timeout=40)
    raise_for_gemini(resp)
    text = resp.json().get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
    data = json.loads(text)
    if data.get(f"is_{kind}_card") is False:
        raise ValueError(f"the file is not a {card}")
    return {k: data.get(k) for k in ("number", "name", "date_of_birth", "year_of_birth") if data.get(k)}


def _load(doc: CandidateDocument) -> bytes:
    from app.services.sharepoint_service import download_file

    return download_file(f"{doc.sharepoint_folder_path}/{doc.stored_filename}")


def read_card(doc: CandidateDocument, kind: str, loader: Optional[Callable] = None,
              model: Optional[Callable] = None) -> Dict[str, Any]:
    """What the card shows, masked for storage: {last4, number_hash, name, date_of_birth, year_of_birth, source}
    or {error}. A PDF with text is read by rules; an image or scan goes to the AI model."""
    loader, model = loader or _load, model or _ask_model
    read_at = datetime.utcnow().isoformat()
    try:
        content = loader(doc)
        ext = (doc.file_extension or "").lower()
        found: Dict[str, Any] = {}
        if ext == ".pdf":
            from pypdf import PdfReader

            try:
                text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(content)).pages)
            except Exception as exc:  # an encrypted e-Aadhaar: read the image instead
                logger.info(f"[IdentityCheck] document {doc.id}: PDF text not readable ({exc})")
                text = ""
            if text.strip():
                found = _parse_card_text(text, kind)
                found["source"] = "text"
        if not found.get("number"):
            mime = doc.mime_type or ("application/pdf" if ext == ".pdf" else "image/jpeg")
            found = {**model(content, mime, kind), "source": "ai"}
        number = re.sub(r"\s", "", str(found.get("number") or "")).upper()
        if not number:
            return {"error": "no card number could be read", "read_at": read_at}
        return {"last4": number[-4:], "number_hash": _number_hash(number), "name": found.get("name"),
                "date_of_birth": found.get("date_of_birth"),
                "year_of_birth": found.get("year_of_birth"), "source": found["source"], "read_at": read_at}
    except Exception as exc:
        logger.error(f"[IdentityCheck] document {doc.id} ({kind}) could not be read: {exc}", exc_info=True)
        return {"error": str(exc)[:300], "read_at": read_at}


# --------------------------------------------------------------------------- the check

def _latest_document(db: Session, candidate_id: str, kind: str, linked_id: Optional[int]) -> Optional[CandidateDocument]:
    query = db.query(CandidateDocument).filter(CandidateDocument.candidate_id == candidate_id,
                                               CandidateDocument.is_deleted.isnot(True))
    if linked_id:
        linked = query.filter(CandidateDocument.id == linked_id).first()
        if linked is not None:
            return linked
    return query.filter(CandidateDocument.document_type == kind).order_by(
        CandidateDocument.uploaded_at.desc(), CandidateDocument.id.desc()).first()


def _inputs(db: Session, candidate: Candidate):
    aadhaar = db.query(CandidateAadharForm).filter(CandidateAadharForm.candidateID == candidate.candidateID).first()
    pan = db.query(CandidatePanForm).filter(CandidatePanForm.candidateID == candidate.candidateID).first()
    aadhaar_doc = _latest_document(db, candidate.candidateID, "aadhar", aadhaar.document_id if aadhaar else None)
    pan_doc = _latest_document(db, candidate.candidateID, "pan", pan.document_id if pan else None)
    return aadhaar, pan, aadhaar_doc, pan_doc


def _fingerprint(candidate: Candidate, aadhaar, pan, aadhaar_doc, pan_doc) -> str:
    parts = [profile_name(candidate), str(candidate.candidateDateOfBirth),
             _number_hash(aadhaar.aadhar) if aadhaar else "", aadhaar.name_in_aadhar if aadhaar else "",
             _number_hash(pan.pan) if pan else "", pan.name_in_pan if pan else "",
             *[f"{d.id}:{d.is_verified}" if d else "" for d in (aadhaar_doc, pan_doc)]]
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _card_read(row: CandidateIdentityCheck, doc: CandidateDocument, kind: str, loader, model) -> Dict[str, Any]:
    cached = (row.card_reads or {}).get(str(doc.id))
    if cached and not cached.get("error"):
        return cached
    if cached and cached.get("read_at") and \
            datetime.utcnow() - datetime.fromisoformat(cached["read_at"]) < CARD_READ_RETRY:
        return cached
    read = read_card(doc, kind, loader, model)
    row.card_reads = {**(row.card_reads or {}), str(doc.id): read}
    return read


def _parse_date(value) -> Optional[date]:
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date() if value else None
    except ValueError:
        return None


def run_identity_check(db: Session, candidate: Candidate, *, loader: Optional[Callable] = None,
                       model: Optional[Callable] = None, force: bool = False) -> CandidateIdentityCheck:
    """Check (or re-use a check of the same inputs) and store the result. Flushes; the caller commits."""
    from app.core.config import settings

    aadhaar, pan, aadhaar_doc, pan_doc = _inputs(db, candidate)
    row = db.query(CandidateIdentityCheck).filter(CandidateIdentityCheck.candidate_id == candidate.candidateID).first()
    if row is None:
        row = CandidateIdentityCheck(candidate_id=candidate.candidateID, status=INCOMPLETE, score=0, reasons=[],
                                     checks={}, card_reads={})
        db.add(row)
    fingerprint = _fingerprint(candidate, aadhaar, pan, aadhaar_doc, pan_doc)
    unread = any(d is not None and (row.card_reads or {}).get(str(d.id), {}).get("error") is not None
                 for d in (aadhaar_doc, pan_doc))
    if not force and row.fingerprint == fingerprint and row.status in (PASS, FAIL, INCOMPLETE) and not unread:
        return row

    checks: Dict[str, Dict[str, Any]] = {}
    mismatches: List[str] = []
    missing: List[str] = []
    name = profile_name(candidate)
    profile_dob = candidate.candidateDateOfBirth

    def score(key: str, of: int, ok: Optional[bool], points: Optional[int] = None) -> None:
        checks[key] = {"of": of, "points": (of if points is None else points) if ok else 0,
                       "result": "pass" if ok else ("unknown" if ok is None else "fail")}

    # 1. the numbers the candidate typed
    if not aadhaar or not aadhaar.aadhar:
        missing.append("the Aadhaar number (candidate portal, Aadhaar section)")
        score("aadhaar_number_valid", 15, None)
    else:
        ok = aadhaar_valid(aadhaar.aadhar)
        score("aadhaar_number_valid", 15, ok)
        if not ok:
            mismatches.append("the Aadhaar number is not a valid Aadhaar number (its check digit is wrong)")
    if not pan or not pan.pan:
        missing.append("the PAN (candidate portal, PAN section)")
        score("pan_number_valid", 10, None)
        score("pan_surname_initial", 5, None)
    else:
        ok = pan_valid(pan.pan)
        score("pan_number_valid", 10, ok)
        if not ok:
            mismatches.append("the PAN is not a valid PAN for a person")
        initial = _surname_initial(candidate, pan.name_in_pan)
        score("pan_surname_initial", 5, bool(initial) and pan.pan.strip().upper()[4:5] == initial)

    # 2. the names typed for each card against the profile
    for key, form, field, label in (("aadhaar_name", aadhaar, "name_in_aadhar", "Aadhaar"),
                                    ("pan_name", pan, "name_in_pan", "PAN")):
        typed = getattr(form, field, None) if form else None
        if not typed:
            missing.append(f"the name as printed on the {label} card")
            score(key, 15, None)
            continue
        ok = names_match(typed, name)
        score(key, 15, ok)
        if not ok:
            mismatches.append(f"the name on the {label} card ({typed}) does not match the profile ({name})")

    # 3. the cards themselves
    card_dobs: Dict[str, Optional[date]] = {}
    for kind, label, form, number_field, doc, num_pts, dob_pts in (
            ("aadhar", "Aadhaar", aadhaar, "aadhar", aadhaar_doc, 10, 15),
            ("pan", "PAN", pan, "pan", pan_doc, 5, 10)):
        number_key, dob_key = f"{kind}_card_number", f"{kind}_card_dob"
        if doc is None:
            missing.append(f"a copy of the {label} card")
            score(number_key, num_pts, None)
            score(dob_key, dob_pts, None)
            continue
        if (doc.is_verified or "") == "Rejected":
            mismatches.append(f"HR rejected the {label} card copy: a new copy is needed")
            score(number_key, num_pts, False)
            score(dob_key, dob_pts, False)
            continue
        hr_verified = (doc.is_verified or "") == "Verified"
        read = _card_read(row, doc, kind, loader, model)
        if read.get("error"):
            if hr_verified:  # HR looked at the card and confirmed it
                score(number_key, num_pts, True)
                score(dob_key, dob_pts, True)
                continue
            missing.append(f"a readable {label} card copy (it could not be read: {read['error']}); HR can open it "
                           f"on the Documents tab and mark it Verified")
            score(number_key, num_pts, None)
            score(dob_key, dob_pts, None)
            continue
        typed_hash = _number_hash(getattr(form, number_field, None)) if form else None
        number_ok = bool(typed_hash) and read.get("number_hash") == typed_hash
        score(number_key, num_pts, number_ok if typed_hash else None)
        if typed_hash and not number_ok:
            mismatches.append(f"the number on the {label} card (ending {read.get('last4')}) is not the number typed")
        if read.get("name") and not names_match(read["name"], name):
            mismatches.append(f"the name read from the {label} card ({read['name']}) does not match the profile")
        card_dob = _parse_date(read.get("date_of_birth"))
        card_dobs[kind] = card_dob
        if profile_dob and card_dob:
            ok = card_dob == profile_dob
            score(dob_key, dob_pts, ok)
            if not ok:
                mismatches.append(f"the date of birth on the {label} card ({card_dob:%d %b %Y}) is not the "
                                  f"profile's ({profile_dob:%d %b %Y})")
        elif profile_dob and read.get("year_of_birth"):
            ok = int(read["year_of_birth"]) == profile_dob.year
            score(dob_key, dob_pts, ok, points=dob_pts * 2 // 3)
            if not ok:
                mismatches.append(f"the year of birth on the {label} card is not the profile's")
        else:
            score(dob_key, dob_pts, None)
    if profile_dob is None:
        both = [d for d in card_dobs.values() if d]
        if len(both) == 2 and both[0] == both[1]:  # no profile date: the two cards agreeing stands in for it
            for kind, pts in (("aadhar", 15), ("pan", 10)):
                score(f"{kind}_card_dob", pts, True)
        elif len(both) == 2:
            mismatches.append("the Aadhaar and PAN cards show different dates of birth")
        else:
            missing.append("the candidate's date of birth on the profile")

    total = sum(c["points"] for c in checks.values())
    if mismatches:
        status, reasons = FAIL, mismatches + [f"Still missing: {m}" for m in missing]
    elif missing:
        status, reasons = INCOMPLETE, [f"Missing: {m}" for m in missing]
    elif total >= settings.IDENTITY_PASS_SCORE:
        status, reasons = PASS, []
    else:
        status, reasons = FAIL, [f"Identity score {total} is below the {settings.IDENTITY_PASS_SCORE} needed"]
    row.status, row.score, row.reasons, row.checks, row.fingerprint = status, total, reasons, checks, fingerprint
    row.checked_at = datetime.utcnow()
    db.flush()
    logger.info(f"[IdentityCheck] {candidate.candidateID}: {status} {total}/100 {reasons}")
    return row


def summary(row: Optional[CandidateIdentityCheck]) -> Dict[str, Any]:
    if row is None:
        return {"status": None, "score": None, "reasons": [], "checks": {}, "checked_at": None}
    return {"status": row.status, "score": row.score, "reasons": row.reasons or [], "checks": row.checks or {},
            "checked_at": row.checked_at.isoformat() if row.checked_at else None}


def check_in_background(candidate_id: str) -> None:
    """After an upload or a form save (FastAPI background task): run the check in its own session so the card is
    read before anyone books (a failure is logged; the booking runs the check again)."""
    from app.core.database import SessionLocal

    db = SessionLocal()
    try:
        candidate = db.query(Candidate).filter(Candidate.candidateID == candidate_id).first()
        if candidate is not None and identity_required(candidate):
            run_identity_check(db, candidate)
            db.commit()
    except Exception as exc:
        db.rollback()
        logger.error(f"[IdentityCheck] background check for {candidate_id} failed: {exc}", exc_info=True)
    finally:
        db.close()
