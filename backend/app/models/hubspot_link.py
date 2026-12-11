"""
HubSpot sync bookkeeping.

HubSpotLink maps one HubSpot object (deal, company, contact, call, email, meeting, note, task)
to the WROS row it was synced into. It is what makes a sync idempotent: a re-run finds the link
and updates the row instead of creating a duplicate.

HubSpotSyncRun records each run: its counts and every issue it could not resolve (a deal with no
amount, a won deal waiting for confirmation, a stage move blocked by a business rule). Issues are
stored, never dropped, so the sales team can see exactly what does not match HubSpot and why.

Both tables are new tables (no columns added to existing tables), per the project convention.
"""
from sqlalchemy import Column, DateTime, Integer, String, Text, UniqueConstraint, func

from app.models.base import Base


class HubSpotLink(Base):
    __tablename__ = "hubspot_links"
    __table_args__ = (
        UniqueConstraint("hubspot_object_type", "hubspot_id", name="uq_hubspot_links_object"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    hubspot_object_type = Column(String(40), nullable=False)
    hubspot_id = Column(String(64), nullable=False)
    local_type = Column(String(40), nullable=False, index=True)
    local_id = Column(String(512), nullable=False, index=True)
    last_synced_at = Column(DateTime, nullable=False, server_default=func.now())


class HubSpotDealState(Base):
    """The last values both systems agreed on for one linked deal.

    A field changed on one side since this baseline is that side's change; a field changed on both
    sides is a conflict, resolved by last change. Each side's baseline is only moved when that side
    actually agrees, so a blocked or failed write is retried on the next run instead of lost.
    """
    __tablename__ = "hubspot_deal_states"

    opportunity_id = Column(String(512), primary_key=True)
    hubspot_deal_id = Column(String(64), nullable=False, unique=True)
    hs_stage = Column(String(64), nullable=True)        # raw HubSpot dealstage id
    hs_amount_cents = Column(Integer, nullable=True)
    hs_close_date = Column(String(10), nullable=True)   # YYYY-MM-DD
    wros_stage = Column(String(20), nullable=True)
    wros_amount_cents = Column(Integer, nullable=True)
    wros_close_date = Column(String(10), nullable=True)  # YYYY-MM-DD
    updated_at = Column(DateTime, nullable=False, server_default=func.now())


class HubSpotSyncRun(Base):
    __tablename__ = "hubspot_sync_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    started_at = Column(DateTime, nullable=False, server_default=func.now())
    finished_at = Column(DateTime, nullable=True)
    # RUNNING while in progress; SUCCEEDED when every deal synced; PARTIAL when some deals raised
    # an issue (the rest still synced); FAILED when HubSpot could not be read at all.
    status = Column(String(20), nullable=False, default="RUNNING")
    counts_json = Column(Text, nullable=False, default="{}")
    issues_json = Column(Text, nullable=False, default="[]")
    error = Column(Text, nullable=True)
