"""#791: an unknown external sender becomes a candidate, unless their email matches a client."""
import pytest

from app.services.thunder_mail import mail_poll_service as poll


def _message(name="Ana Rao", subject="Re: role"):
    return {"subject": subject, "from": {"emailAddress": {"name": name, "address": "ana@example.org"}}}


@pytest.fixture
def stubs(monkeypatch):
    calls = {"created": []}
    import app.core.mail_domains as md
    import app.core.tenant_context as tc
    import app.services.candidate_creation_wrapper as cw
    import app.services.candidate_service as cs
    import app.services.client_email_log_service as cl
    import app.core.email_policy as ep

    monkeypatch.setattr(md, "own_domains", lambda db, tenant_id=None: {"blitzenx.com"})
    monkeypatch.setattr(tc, "sole_tenant_id", lambda db: 1)
    monkeypatch.setattr(cl, "match_clients", lambda db, addresses, tenant_id=None: [])
    monkeypatch.setattr(cs, "find_duplicate_candidate", lambda db, **kw: (None, None))
    monkeypatch.setattr(ep, "non_person_emails", lambda: set())
    monkeypatch.setattr(poll, "is_auto_message", lambda subject, headers: False)
    monkeypatch.setattr(cw, "queue_candidate_creation",
                        lambda db, **kw: calls["created"].append(kw) or {"message_id": "m1"})
    return calls


def test_an_unknown_external_sender_becomes_a_candidate(stubs):
    assert poll._new_candidate_from_sender(None, _message(), {}, "ana@example.org") is True
    created = stubs["created"][0]
    assert (created["email"], created["first_name"], created["last_name"], created["tenant_id"]) == (
        "ana@example.org", "Ana", "Rao", 1)
    assert created["source"] == poll.MAILBOX_CANDIDATE_SOURCE


def test_a_sender_from_a_client_domain_never_becomes_a_candidate(stubs, monkeypatch):
    import app.services.client_email_log_service as cl

    monkeypatch.setattr(cl, "match_clients", lambda db, addresses, tenant_id=None: ["client-1"])
    assert poll._new_candidate_from_sender(None, _message(), {}, "ana@acme.com") is False
    assert stubs["created"] == []


def test_an_existing_candidate_is_not_created_again(stubs, monkeypatch):
    import app.services.candidate_service as cs

    monkeypatch.setattr(cs, "find_duplicate_candidate", lambda db, **kw: (object(), "email"))
    assert poll._new_candidate_from_sender(None, _message(), {}, "ana@example.org") is False
    assert stubs["created"] == []


def test_our_own_domain_is_never_a_candidate(stubs):
    assert poll._new_candidate_from_sender(None, _message(), {}, "staff@blitzenx.com") is False
    assert stubs["created"] == []


def test_an_automatic_message_is_never_a_candidate(stubs, monkeypatch):
    monkeypatch.setattr(poll, "is_auto_message", lambda subject, headers: True)
    assert poll._new_candidate_from_sender(None, _message(), {}, "ana@example.org") is False
    assert stubs["created"] == []


def test_a_sender_without_a_full_name_is_left_for_review(stubs):
    assert poll._new_candidate_from_sender(None, _message(name="ana"), {}, "ana@example.org") is False
    assert poll._new_candidate_from_sender(None, _message(name="ana@example.org"), {}, "ana@example.org") is False
    assert stubs["created"] == []
