"""Recruitment vs Workforce, delivery PR 3: the one-time migration (docs/RECRUITMENT_VS_WORKFORCE_DESIGN.md 4-5).

Every client demand with external hiring on it (applications, hiring panels, offers, or employees still
PRE_JOINING) gets one linked hiring requisition, and its hiring rows move there; delivery rows (submissions,
allocations, invoices, work orders, onboarding) stay. A client demand whose hires all completed gets a closed
historical requisition so time-to-hire keeps its rounds. Then earmarks and allocation links are backfilled.

Every change is one row in the migration_moves ledger (run_id, seq, op, table, key, column, old, new, the whole row for
a delete), so reverse(run_id) restores the tables exactly. A dry run does all of it inside a transaction that is
rolled back, and returns the report the CEO approves before the real run (section 5).

Preconditions (fails fast, changes nothing): no job without a tenant, no UNCLASSIFIED job, the tenant's Thunder and
Flash paused (settings.THUNDER_ENABLED / FLASH_MISSIONS_ENABLED off, or the caller confirms).
"""
import json
import logging
import uuid
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from app.models.requisition_links import MigrationMove  # noqa: F401  (the ledger)

logger = logging.getLogger(__name__)
SCHEMA = "app_schema"


class MigrationRefused(RuntimeError):
    pass


# hiring rows that move from the demand to its requisition: (table, job column)
MOVE = [
    ("candidate_job_applications", "job_id"), ("offers", "job_id"), ("offer_letters", "job_id"),
    ("candidates", "job_id"), ("hiring_pipelines", "job_id"), ("candidate_rejections", "job_id"),
    ("candidate_job_scores", "job_id"), ("candidate_job_flags", "job_id"), ("hiring_manager_validations", "job_id"),
    ("ats_scores", "job_id"), ("candidate_opportunity_watches", "matched_job_id"), ("role_outreach", "job_id"),
    ("outreach_sequences", "demand_id"), ("sourcing_alerts", "demand_id"), ("demand_gap_scores", "demand_id"),
    ("sub_vendor_requests", "demand_id"), ("job_search_matches", "job_id"),
]
# tables keyed by the job (one row per job): re-keyed to the requisition; a collision ledgers and removes the old row
REKEY = [("upcoming_roles", "job_id")]
# panel-bound rows move with their panel
WITH_PANEL = [("interview_round_verdicts", "job_id"), ("interview_rehire_reviews", "job_id")]


class _Ledger:
    def __init__(self, db: Session, run_id: str):
        self.db, self.run_id, self.seq = db, run_id, 0

    def _add(self, **values) -> None:
        self.seq += 1
        self.db.add(MigrationMove(run_id=self.run_id, seq=self.seq, **values))

    def update(self, tenant_id, table: str, pk: Dict, column: str, old, new) -> None:
        where = " AND ".join(f'"{k}" = :pk_{k}' for k in pk)
        self.db.execute(text(f'UPDATE {SCHEMA}."{table}" SET "{column}" = :new WHERE {where}'),
                        {"new": new, **{f"pk_{k}": v for k, v in pk.items()}})
        self._add(tenant_id=tenant_id, op="UPDATE", table_name=table, pk=json.dumps(pk, default=str),
                  column_name=column, old_value=None if old is None else str(old),
                  new_value=None if new is None else str(new))

    def insert(self, tenant_id, table: str, pk: Dict, row: Dict) -> None:
        self._add(tenant_id=tenant_id, op="INSERT", table_name=table, pk=json.dumps(pk, default=str),
                  row_after=json.loads(json.dumps(row, default=str)))

    def delete(self, tenant_id, table: str, pk: Dict, row: Dict) -> None:
        where = " AND ".join(f'"{k}" = :pk_{k}' for k in pk)
        self.db.execute(text(f'DELETE FROM {SCHEMA}."{table}" WHERE {where}'), {f"pk_{k}": v for k, v in pk.items()})
        self._add(tenant_id=tenant_id, op="DELETE", table_name=table, pk=json.dumps(pk, default=str),
                  row_before=json.loads(json.dumps(row, default=str)))


def _tables(db: Session) -> Dict[str, List[str]]:
    insp = inspect(db.get_bind())
    return {t: [c["name"] for c in insp.get_columns(t, schema=SCHEMA)] for t in insp.get_table_names(schema=SCHEMA)}


def _pk(db: Session, table: str) -> List[str]:
    return inspect(db.get_bind()).get_pk_constraint(table, schema=SCHEMA)["constrained_columns"]


def _rows(db: Session, table: str, column: str, value) -> List[Dict]:
    return [dict(r._mapping) for r in db.execute(text(f'SELECT * FROM {SCHEMA}."{table}" WHERE "{column}" = :v'),
                                                 {"v": value})]


def preconditions(db: Session, *, flash_thunder_paused: bool) -> None:
    from app.models.job_kind import UNCLASSIFIED, JobKind
    from app.models.user import Jobs

    problems = []
    if db.query(Jobs).filter(Jobs.tenant_id.is_(None)).count():
        problems.append("jobs without a tenant")
    unclassified = db.query(JobKind).filter(JobKind.kind == UNCLASSIFIED).count()
    if unclassified:
        problems.append(f"{unclassified} job(s) still UNCLASSIFIED (classify them in Admin -> System -> Job Kinds)")
    missing = db.execute(text(f"SELECT count(*) FROM {SCHEMA}.jobs j LEFT JOIN {SCHEMA}.job_kinds k "
                              f'ON k.job_id = j."jobID" WHERE k.job_id IS NULL')).scalar()
    if missing:
        problems.append(f"{missing} job(s) with no kind")
    if not flash_thunder_paused:
        problems.append("Thunder and Flash must be paused for the run")
    if problems:
        raise MigrationRefused("; ".join(problems))


def _external_hiring(db: Session, job_id: str, tables: Dict) -> Dict[str, int]:
    counts = {}
    for table, column in (("candidate_job_applications", "job_id"), ("interview_panels", "job_id"),
                          ("offers", "job_id"), ("offer_letters", "job_id")):
        if table in tables and column in tables[table]:
            n = db.execute(text(f'SELECT count(*) FROM {SCHEMA}."{table}" WHERE "{column}" = :j'), {"j": job_id}).scalar()
            if n:
                counts[table] = n
    return counts


def _pre_joining(db: Session, job_id: str) -> int:
    return db.execute(text(f"SELECT count(*) FROM {SCHEMA}.employees e JOIN {SCHEMA}.candidates c "
                           f'ON c."candidateID" = e.candidate_id WHERE c.job_id = :j AND e.status = \'PRE_JOINING\''),
                      {"j": job_id}).scalar() or 0


def _panel_is_client_round(db: Session, panel: Dict, demand_id: str) -> Optional[bool]:
    """True: a client round (the candidate was already an employee and submitted to this demand when the panel was
    made); False: a hiring round; None: unclear (manual review)."""
    row = db.execute(text(
        f"SELECT e.joining_date, (SELECT min(s.created_at) FROM {SCHEMA}.submissions s WHERE s.demand_id = :d "
        f"AND s.candidate_id = :c) AS submitted FROM {SCHEMA}.employees e WHERE e.candidate_id = :c"),
        {"d": demand_id, "c": panel["candidate_id"]}).first()
    if row is None or row.joining_date is None:
        return False
    created = panel.get("created_at")
    if created is None:
        return None
    if row.joining_date <= created.date() and row.submitted is not None and row.submitted <= created:
        return True
    if row.submitted is not None and row.submitted <= created:
        return None  # submitted before the panel, but not yet joined then: unclear
    return False


def _new_requisition(db: Session, ledger: _Ledger, demand, *, historical: bool) -> str:
    from app.models.job_kind import REQUISITION, JobKind
    from app.models.user import Jobs

    job_id = str(uuid.uuid4())
    req = Jobs(jobID=job_id, tenant_id=demand.tenant_id, business_unit_id=demand.business_unit_id,
               jobTitle=demand.jobTitle, jobDescription=demand.jobDescription, jobSkills=demand.jobSkills,
               jobExperience=demand.jobExperience, jobLocation=demand.jobLocation, noOfPositions=demand.noOfPositions,
               demand_status="FILLED" if historical else ("OPEN" if demand.demand_status in ("OPEN", "IN_PROGRESS")
                                                            else "CANCELLED"),
               jobStatus="closed" if historical else demand.jobStatus)
    db.add(req)
    db.flush()
    kind = db.get(JobKind, job_id)
    kind.kind, kind.classified_by, kind.evidence = REQUISITION, "migration", f"split from client role {demand.jobID}"
    ledger.insert(demand.tenant_id, "jobs", {"jobID": job_id}, {"jobID": job_id, "from_demand": demand.jobID})
    ledger.insert(demand.tenant_id, "job_kinds", {"job_id": job_id}, {"job_id": job_id})
    from app.models.requisition_links import RequisitionDemand

    link = RequisitionDemand(tenant_id=demand.tenant_id, requisition_job_id=job_id, demand_job_id=demand.jobID,
                             headcount=max(1, demand.noOfPositions or 1), linked_by="migration")
    db.add(link)
    db.flush()
    ledger.insert(demand.tenant_id, "requisition_demands", {"id": link.id}, {"id": link.id})
    return job_id


def run(db: Session, *, dry_run: bool, flash_thunder_paused: bool) -> Dict:
    """Run the migration (dry_run: everything, then rolled back). Returns the report."""
    from app.models.job_kind import CLIENT_DEMAND, JobKind
    from app.models.requisition_links import SubmissionClientRound
    from app.models.user import Jobs

    preconditions(db, flash_thunder_paused=flash_thunder_paused)
    MigrationMove.__table__.create(db.get_bind(), checkfirst=True)
    savepoint = db.begin_nested() if dry_run else None  # a dry run undoes only its own work
    run_id = str(uuid.uuid4())
    ledger = _Ledger(db, run_id)
    tables = _tables(db)
    report = {"run_id": run_id, "dry_run": dry_run, "started_at": datetime.utcnow().isoformat(),
              "counts_before": {}, "split": [], "historical": [], "review": [], "collisions": [],
              "client_rounds": 0, "moved": {}, "earmarks": 0, "allocation_links": 0, "allocation_unmatched": []}
    for table, _ in MOVE + REKEY + WITH_PANEL + [("interview_panels", "job_id")]:
        if table in tables:
            report["counts_before"][table] = db.execute(text(f'SELECT count(*) FROM {SCHEMA}."{table}"')).scalar()

    demands = (db.query(Jobs).join(JobKind, JobKind.job_id == Jobs.jobID).filter(JobKind.kind == CLIENT_DEMAND)
               .order_by(Jobs.jobCreatedAt).all())
    for demand in demands:
        hiring = _external_hiring(db, demand.jobID, tables)
        pre_joining = _pre_joining(db, demand.jobID)
        if not hiring and not pre_joining:
            continue
        panels = _rows(db, "interview_panels", "job_id", demand.jobID) if "interview_panels" in tables else []
        verdicts = {p["id"]: _panel_is_client_round(db, p, demand.jobID) for p in panels}
        unclear = [pid for pid, v in verdicts.items() if v is None]
        if unclear:
            report["review"].append({"job_id": demand.jobID, "title": demand.jobTitle,
                                     "reason": f"{len(unclear)} panel(s) neither clearly hiring nor client rounds"})
            continue
        open_hiring = pre_joining or demand.demand_status in ("OPEN", "IN_PROGRESS", "DRAFT", "ON_HOLD")
        historical = not open_hiring
        req_id = _new_requisition(db, ledger, demand, historical=historical)
        (report["historical"] if historical else report["split"]).append(
            {"demand_id": demand.jobID, "requisition_id": req_id, "title": demand.jobTitle, "hiring": hiring,
             "pre_joining": pre_joining})
        for panel in panels:
            if verdicts[panel["id"]]:
                db.add(SubmissionClientRound(panel_id=panel["id"], tenant_id=demand.tenant_id, submission_id=db.execute(
                    text(f"SELECT id FROM {SCHEMA}.submissions WHERE demand_id = :d AND candidate_id = :c "
                         "ORDER BY created_at LIMIT 1"), {"d": demand.jobID, "c": panel["candidate_id"]}).scalar()))
                ledger.insert(demand.tenant_id, "submission_client_rounds", {"panel_id": panel["id"]},
                              {"panel_id": panel["id"]})
                report["client_rounds"] += 1
                continue
            ledger.update(demand.tenant_id, "interview_panels", {"id": panel["id"]}, "job_id", demand.jobID, req_id)
            report["moved"]["interview_panels"] = report["moved"].get("interview_panels", 0) + 1
            for table, column in WITH_PANEL:
                if table in tables and "panel_id" in tables[table]:
                    for row in db.execute(text(f'SELECT * FROM {SCHEMA}."{table}" WHERE panel_id = :p AND "{column}" = :d'),
                                          {"p": panel["id"], "d": demand.jobID}):
                        row = dict(row._mapping)
                        pk = {k: row[k] for k in _pk(db, table)}
                        ledger.update(demand.tenant_id, table, pk, column, demand.jobID, req_id)
                        report["moved"][table] = report["moved"].get(table, 0) + 1
        for table, column in MOVE:
            if table not in tables or column not in tables[table]:
                continue
            keys = _pk(db, table)
            for row in _rows(db, table, column, demand.jobID):
                ledger.update(demand.tenant_id, table, {k: row[k] for k in keys}, column, demand.jobID, req_id)
                report["moved"][table] = report["moved"].get(table, 0) + 1
        for table, column in REKEY:
            if table not in tables:
                continue
            for row in _rows(db, table, column, demand.jobID):
                taken = db.execute(text(f'SELECT 1 FROM {SCHEMA}."{table}" WHERE "{column}" = :r'), {"r": req_id}).first()
                if taken:
                    ledger.delete(demand.tenant_id, table, {column: demand.jobID}, row)
                    report["collisions"].append({"table": table, "job_id": demand.jobID})
                else:
                    ledger.update(demand.tenant_id, table, {column: demand.jobID}, column, demand.jobID, req_id)
                    report["moved"][table] = report["moved"].get(table, 0) + 1
        db.flush()

    _backfill(db, ledger, report)
    report["moves"] = ledger.seq
    report["finished_at"] = datetime.utcnow().isoformat()
    if savepoint is not None:
        savepoint.rollback()
    else:
        db.commit()
    return report


def _backfill(db: Session, ledger: _Ledger, report: Dict) -> None:
    """Step 4: earmarks for hires still on the bench; allocation links where exactly one placed submission matches."""
    from app.models.employee import Employee
    from app.models.employee_allocation import EmployeeAllocation
    from app.models.requisition_links import AllocationSubmission, RequisitionDemand
    from app.models.submission import Submission
    from app.services.requisition_service import earmark_hire

    from app.models.candidate import Candidate

    for link in db.query(RequisitionDemand).filter(RequisitionDemand.linked_by == "migration").all():
        hires = (db.query(Employee).join(Candidate, Candidate.candidateID == Employee.candidate_id)
                 .filter(Candidate.job_id == link.requisition_job_id, Employee.status == "BENCH").all())
        for employee in hires:
            for made in earmark_hire(db, employee, link.requisition_job_id):
                ledger.insert(made.tenant_id, "employee_earmarks", {"id": made.id}, {"id": made.id})
                report["earmarks"] += 1
    linked = {a for (a,) in db.query(AllocationSubmission.allocation_id)}
    for allocation in db.query(EmployeeAllocation).filter(EmployeeAllocation.demand_id.isnot(None)).all():
        if allocation.id in linked:
            continue
        employee = db.get(Employee, allocation.employee_id)
        matches = (db.query(Submission).filter(Submission.demand_id == allocation.demand_id,
                                               Submission.candidate_id == getattr(employee, "candidate_id", None),
                                               Submission.status == "PLACED").all() if employee is not None else [])
        if len(matches) == 1:
            db.add(AllocationSubmission(allocation_id=allocation.id, tenant_id=allocation.tenant_id,
                                        submission_id=matches[0].id, existing_placement="no"))
            ledger.insert(allocation.tenant_id, "allocation_submissions", {"allocation_id": allocation.id},
                          {"allocation_id": allocation.id})
            report["allocation_links"] += 1
        else:
            report["allocation_unmatched"].append({"allocation_id": allocation.id, "placed_submissions": len(matches)})
    db.flush()


def reverse(db: Session, run_id: str) -> int:
    """Undo a run from its ledger, newest move first. Returns how many moves were undone."""
    moves = db.query(MigrationMove).filter(MigrationMove.run_id == run_id).order_by(MigrationMove.seq.desc()).all()
    for move in moves:
        pk = json.loads(move.pk)
        where = " AND ".join(f'"{k}" = :pk_{k}' for k in pk)
        params = {f"pk_{k}": v for k, v in pk.items()}
        if move.op == "UPDATE":
            db.execute(text(f'UPDATE {SCHEMA}."{move.table_name}" SET "{move.column_name}" = :old WHERE {where}'),
                       {"old": move.old_value, **params})
        elif move.op == "INSERT":
            db.execute(text(f'DELETE FROM {SCHEMA}."{move.table_name}" WHERE {where}'), params)
        elif move.op == "DELETE" and move.row_before:
            cols = list(move.row_before)
            db.execute(text(f'INSERT INTO {SCHEMA}."{move.table_name}" ({", ".join(chr(34) + c + chr(34) for c in cols)}) '
                            f'VALUES ({", ".join(":" + c for c in cols)})'), move.row_before)
    db.commit()
    return len(moves)
