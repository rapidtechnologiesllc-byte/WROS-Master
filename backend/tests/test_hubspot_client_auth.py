"""HubSpot OAuth2 client: token exchange, caching, refresh, retry, and failure messages.

The HTTP session is faked, so no test reaches HubSpot."""
import logging

import pytest

from app.services import hubspot_client as hc
from app.services.hubspot_client import HubSpotClient, HubSpotError, OAuthCredentials


class Response:
    def __init__(self, status, body=None, text=""):
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = text or str(self._body)

    def json(self):
        return self._body


class FakeSession:
    """Answers the token endpoint and the API; records every call."""

    def __init__(self, token_responses, api_responses):
        self.token_responses = list(token_responses)
        self.api_responses = list(api_responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if url.endswith(hc.TOKEN_PATH):
            return self.token_responses.pop(0)
        return self.api_responses.pop(0)


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


CREDS = OAuthCredentials(client_id="cid", client_secret="csecret-value", refresh_token="rtoken-value")


def token(access, expires_in=1800, refresh=None):
    body = {"access_token": access, "expires_in": expires_in}
    if refresh:
        body["refresh_token"] = refresh
    return Response(200, body)


def test_missing_credentials_name_every_variable_that_is_unset(monkeypatch):
    for name in hc.CREDENTIAL_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HUBSPOT_CLIENT_ID", "cid")

    with pytest.raises(HubSpotError) as err:
        hc.client_from_env()

    assert "HUBSPOT_CLIENT_SECRET" in str(err.value) and "HUBSPOT_REFRESH_TOKEN" in str(err.value)
    assert "HUBSPOT_CLIENT_ID" not in str(err.value)


def test_credentials_never_show_their_secrets_in_repr():
    shown = repr(CREDS)
    assert "csecret-value" not in shown and "rtoken-value" not in shown


def test_the_first_call_exchanges_the_refresh_token_then_reuses_the_access_token():
    session = FakeSession([token("access-1")], [Response(200, {"results": []}), Response(200, {"results": []})])
    client = HubSpotClient(CREDS, session=session, clock=Clock())

    client._request("GET", "/crm/v3/objects/deals")
    client._request("GET", "/crm/v3/objects/deals")

    token_calls = [c for c in session.calls if c[1].endswith(hc.TOKEN_PATH)]
    assert len(token_calls) == 1
    assert token_calls[0][2]["data"]["grant_type"] == "refresh_token"
    api_auth = [c[2]["headers"]["Authorization"] for c in session.calls if not c[1].endswith(hc.TOKEN_PATH)]
    assert api_auth == ["Bearer access-1", "Bearer access-1"]


def test_an_expiring_access_token_is_refreshed_before_the_next_call():
    clock = Clock()
    session = FakeSession([token("access-1", expires_in=1800), token("access-2")],
                          [Response(200, {}), Response(200, {})])
    client = HubSpotClient(CREDS, session=session, clock=clock)

    client._request("GET", "/x")
    clock.now += 1800 - hc.REFRESH_MARGIN_SECONDS + 1  # inside the refresh margin
    client._request("GET", "/x")

    assert [c[2]["headers"]["Authorization"] for c in session.calls if c[1].endswith("/x")] == [
        "Bearer access-1", "Bearer access-2"]


def test_a_rejected_access_token_is_refreshed_once_and_the_call_retried():
    session = FakeSession([token("stale"), token("fresh")], [Response(401, {}), Response(200, {"ok": True})])
    client = HubSpotClient(CREDS, session=session, clock=Clock())

    assert client._request("GET", "/x") == {"ok": True}
    assert [c[2]["headers"]["Authorization"] for c in session.calls if c[1].endswith("/x")] == [
        "Bearer stale", "Bearer fresh"]


def test_a_second_rejection_after_refresh_is_reported_not_retried_forever():
    session = FakeSession([token("a"), token("b")], [Response(401, {}), Response(401, {})])
    client = HubSpotClient(CREDS, session=session, clock=Clock())

    with pytest.raises(HubSpotError, match="401"):
        client._request("GET", "/x")
    assert len([c for c in session.calls if c[1].endswith("/x")]) == 2


def test_a_failed_token_exchange_is_reported_and_never_echoes_the_secret():
    session = FakeSession([Response(400, {}, text='{"error":"invalid_grant"}')], [])
    client = HubSpotClient(CREDS, session=session, clock=Clock())

    with pytest.raises(HubSpotError) as err:
        client._request("GET", "/x")

    assert "invalid_grant" in str(err.value)
    assert "csecret-value" not in str(err.value) and "rtoken-value" not in str(err.value)


def test_a_rotated_refresh_token_is_used_and_logged_without_its_value(caplog):
    caplog.set_level(logging.WARNING)
    session = FakeSession([token("a", refresh="rtoken-rotated")], [Response(200, {})])
    client = HubSpotClient(CREDS, session=session, clock=Clock())

    client._request("GET", "/x")

    assert client._credentials.refresh_token == "rtoken-rotated"
    assert "HUBSPOT_REFRESH_TOKEN" in caplog.text
    assert "rtoken-rotated" not in caplog.text


def test_a_token_response_without_an_access_token_is_reported():
    session = FakeSession([Response(200, {"expires_in": 1800})], [])
    client = HubSpotClient(CREDS, session=session, clock=Clock())

    with pytest.raises(HubSpotError, match="without an access token"):
        client._request("GET", "/x")
