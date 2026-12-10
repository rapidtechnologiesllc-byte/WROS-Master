"""
Flash Queue Metrics Reporter - 5-Minute Reporting for Orchestrator

Provides queue health metrics for Flash orchestration engine every 5 minutes.
Reports: queue depth, processing rate, stalled messages, health status.
"""
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_role_template_permission
from app.core.permission_registry import Permissions
from app.models.queue_doctor import QueueDoctorState
from app.services.queue_doctor_service import QueueDoctorService
from app.utils.agent_logger import log_agent_execution as record_agent_run

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/flash", tags=["Flash Queue Metrics"])

STUCK_MINUTES = 60  # a task still PENDING this long after it was due is reported (#676)


def waiting_too_long(db: Session) -> List[Dict[str, Any]]:
    """Every task type with tasks still waiting STUCK_MINUTES after they were due, with the latest reason. Catches a
    handler deferring forever (the Teams meetings waited a day on a wrong setting, #675) for every task type, not one.
    Thunder's tasks are left out while Thunder is deliberately paused."""
    from sqlalchemy import func, or_

    from app.models.channel_queue import ChannelQueueItem
    from app.services.thunder_pause_service import is_thunder_paused

    since = datetime.utcnow() - timedelta(minutes=STUCK_MINUTES)
    rows = (db.query(ChannelQueueItem.type, func.count(ChannelQueueItem.id), func.min(ChannelQueueItem.created_at),
                     func.max(ChannelQueueItem.error))
            .filter(ChannelQueueItem.status == "PENDING", ChannelQueueItem.created_at < since,
                    or_(ChannelQueueItem.scheduled_for.is_(None), ChannelQueueItem.scheduled_for < since),
                    # a task deliberately held until later (send window, cadence, gap) is waiting, not stuck
                    or_(ChannelQueueItem.next_retry_at.is_(None), ChannelQueueItem.next_retry_at < since))
            .group_by(ChannelQueueItem.type).all())
    paused = is_thunder_paused(db)
    return [{"type": kind, "count": count, "oldest": oldest.isoformat() if oldest else None, "reason": reason}
            for kind, count, oldest, reason in rows if not (paused and kind.startswith("thunder_"))]


@router.get(
    "/queue-health-pulse",
    response_model=Dict[str, Any],
    dependencies=[Depends(require_role_template_permission("message-queue", "can_view"))]
)
def get_queue_health_pulse(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """
    5-minute queue health pulse for Flash orchestrator.

    Reports:
    - Queue depth (pending messages)
    - Processing rate (messages/min last 5 min)
    - Error rate (failed / total)
    - Stalled messages
    - Success rate
    - Avg processing time
    """
    try:
        # Phase 4: Get queue health
        health = QueueDoctorService.get_queue_health(db)

        # Detect stalled messages
        stalled = QueueDoctorService.detect_stalled_messages(db, stalled_threshold_minutes=30)

        # Get last 5-minute processing rate
        five_min_ago = datetime.utcnow() - timedelta(minutes=5)
        recent_completed = db.query(QueueDoctorState).filter(
            QueueDoctorState.status == "COMPLETED",
            QueueDoctorState.completed_at >= five_min_ago
        ).count()

        recent_failed = db.query(QueueDoctorState).filter(
            QueueDoctorState.status == "FAILED",
            QueueDoctorState.completed_at >= five_min_ago
        ).count()

        processing_rate_per_min = (recent_completed + recent_failed) / 5.0

        # Current pending
        from app.models.channel_queue import ChannelQueueItem
        pending = db.query(ChannelQueueItem).filter(
            ChannelQueueItem.status == "PENDING"
        ).count()

        stuck = waiting_too_long(db)

        # Compile health report
        report = {
            "timestamp": datetime.utcnow().isoformat(),
            "queue_depth": pending,
            "total_messages_processed": health["total_messages"],
            "completed": health["completed"],
            "failed": health["failed"],
            "stalled_count": len(stalled),
            "success_rate": health["success_rate"],
            "error_rate": (health["failed"] / health["total_messages"] * 100) if health["total_messages"] > 0 else 0,
            "avg_processing_ms": health["avg_processing_ms"],
            "processing_rate_per_min": round(processing_rate_per_min, 2),
            "queue_paused": health["queue_paused"],
            "stuck_waiting": stuck,
            "status": "healthy" if health["success_rate"] > 90 and len(stalled) == 0 and not stuck else "degraded",
        }

        # Write to performance store for Flash tracking
        try:
            record_agent_run(
                db,
                agent_name="MessageQueueWorker",
                action_taken="health_pulse",
                tenant_id="system",
                action_data={
                    "queue_depth": pending,
                    "processing_rate": round(processing_rate_per_min, 2),
                    "stalled_count": len(stalled),
                    "success_rate": health["success_rate"],
                    "error_rate": report["error_rate"],
                }
            )
        except Exception as perf_err:
            logger.warning(f"[Flash] Failed to write performance event: {perf_err}")

        logger.info(f"[Flash] Queue health pulse: {report['status']} (depth={pending}, rate={round(processing_rate_per_min, 2)}/min)")
        return report

    except Exception as e:
        logger.error(f"[Flash] Failed to generate health pulse: {e}", exc_info=True)
        return {
            "timestamp": datetime.utcnow().isoformat(),
            "status": "error",
            "error": str(e),
        }


