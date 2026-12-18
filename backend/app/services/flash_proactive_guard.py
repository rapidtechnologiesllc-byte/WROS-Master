"""Flash's own next steps (#738, CEO 2026-12-17): low-risk steps only.

Flash may send reminders on its own. It may never book a call or interview, make or send an offer, or change a
candidate's or a job's status without a person. Anything outside ALLOWED_STEPS is refused, and the refusal is recorded.
"""
from typing import Callable, Dict

# The only steps Flash may take alone. Each one only sends a reminder or a request for information.
ALLOWED_STEPS = frozenset({"remind_missing_feedback", "remind_missing_details"})

# Steps that always need a person (listed so a refusal names the reason)
HUMAN_ONLY = frozenset({"book_interview", "book_call", "send_offer", "change_status", "close_job", "reject_candidate"})


class StepRefused(Exception):
    """A step Flash may not take alone."""


def require_allowed(step: str) -> None:
    if step in ALLOWED_STEPS:
        return
    reason = "needs a person" if step in HUMAN_ONLY else "is not on Flash's list of own steps"
    raise StepRefused(f"Flash will not {step.replace('_', ' ')} on its own: it {reason}.")


def run_own_step(step: str, handlers: Dict[str, Callable[[], None]]) -> bool:
    """Run one of Flash's own steps. Returns False (and does nothing) when the step is refused."""
    try:
        require_allowed(step)
    except StepRefused:
        return False
    handler = handlers.get(step)
    if handler is None:
        return False
    handler()
    return True
