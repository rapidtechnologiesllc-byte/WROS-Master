"""#738: a candidate reply comes to Flash; Flash drops the details acknowledgement when nothing is left to ask."""
from app.services.flash_details_instruction import ASK, NOTHING, drops_details_ack
from app.services.thunder_mail.cadence_service import DETAILS
from app.services.message_handlers.thunder_inbound_email_handler import STOP_INTENTS


def test_nothing_left_to_ask_drops_the_details_acknowledgement():
    assert drops_details_ack("INTERESTED", DETAILS + "-1", {"action": NOTHING}, STOP_INTENTS) is True


def test_items_still_missing_keep_the_details_acknowledgement():
    assert drops_details_ack("INTERESTED", DETAILS + "-1", {"action": ASK}, STOP_INTENTS) is False


def test_stop_intents_are_never_asked_again_by_this_rule():
    assert drops_details_ack("UNSUBSCRIBE", DETAILS + "-1", {"action": NOTHING}, STOP_INTENTS) is False


def test_other_acknowledgements_are_not_dropped():
    assert drops_details_ack("INTERESTED", "HOLDING", {"action": NOTHING}, STOP_INTENTS) is False
    assert drops_details_ack("INTERESTED", None, {"action": NOTHING}, STOP_INTENTS) is False
