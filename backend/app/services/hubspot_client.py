"""
HubSpot CRM client (API v3/v4) for the WROS pipeline sync.

Authentication is a HubSpot developer app over OAuth2. The app's client id, client secret and a
refresh token come from the environment (HUBSPOT_CLIENT_ID, HUBSPOT_CLIENT_SECRET,
HUBSPOT_REFRESH_TOKEN). The client exchanges the refresh token for a short-lived access token,
keeps it in memory only, refreshes it before it expires, and retries once after a 401.
No secret or token is logged or stored in the database.
"""
import logging
import os
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, Iterable, List, Optional

import requests

logger = logging.getLogger(__name__)

HUBSPOT_API = "https://api.hubapi.com"
TOKEN_PATH = "/oauth/v1/token"
CREDENTIAL_ENVS = ("HUBSPOT_CLIENT_ID", "HUBSPOT_CLIENT_SECRET", "HUBSPOT_REFRESH_TOKEN")
REFRESH_MARGIN_SECONDS = 60  # refresh this long before the access token expires
PIPELINE_ID = "default"  # the "Sales Pipeline" in the BlitzenX portal
PAGE_SIZE = 100          # HubSpot's maximum for list and batch endpoints

DEAL_PROPERTIES = ["dealname", "dealstage", "amount", "pipeline", "closedate", "hubspot_owner_id",
                   "hs_lastmodifieddate"]
# HubSpot's default association type ids (deal -> company, deal -> contact), per the v4 association API.
DEAL_TO_COMPANY_ASSOCIATION = {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 5}
RATE_LIMIT_RETRY_SECONDS = 10  # one retry after a 429; HubSpot's burst window is 10 seconds
COMPANY_PROPERTIES = ["name", "domain", "industry", "country"]
CONTACT_PROPERTIES = ["firstname", "lastname", "email", "jobtitle", "phone"]
# Activity object types synced from HubSpot, with the property holding each one's title or body.
ACTIVITY_TYPES = {
    "calls": ["hs_call_title", "hs_call_body", "hs_timestamp"],
    "emails": ["hs_email_subject", "hs_email_text", "hs_timestamp"],
    "meetings": ["hs_meeting_title", "hs_meeting_body", "hs_timestamp"],
    "notes": ["hs_note_body", "hs_timestamp"],
    "tasks": ["hs_task_subject", "hs_task_body", "hs_timestamp"],
}


class HubSpotError(RuntimeError):
    """HubSpot answered with an error, or could not be reached."""


@dataclass(frozen=True)
class OAuthCredentials:
    client_id: str
    client_secret: str = field(repr=False)
    refresh_token: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "OAuthCredentials":
        values = {name: os.getenv(name, "") for name in CREDENTIAL_ENVS}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise HubSpotError(
                f"HubSpot is not configured: set {', '.join(missing)} (a HubSpot developer app's OAuth2 credentials)."
            )
        return cls(client_id=values["HUBSPOT_CLIENT_ID"], client_secret=values["HUBSPOT_CLIENT_SECRET"],
                   refresh_token=values["HUBSPOT_REFRESH_TOKEN"])


class HubSpotClient:
    def __init__(self, credentials: OAuthCredentials, session: Optional[requests.Session] = None,
                 clock: Callable[[], float] = time.time):
        self._credentials = credentials
        self._session = session or requests.Session()
        self._clock = clock
        self._access_token: Optional[str] = None
        self._expires_at = 0.0

    def _fetch_access_token(self) -> None:
        """Exchanges the refresh token for a new access token. Secrets never appear in error messages."""
        creds = self._credentials
        try:
            response = self._session.request(
                "POST", f"{HUBSPOT_API}{TOKEN_PATH}", timeout=30,
                data={"grant_type": "refresh_token", "client_id": creds.client_id,
                      "client_secret": creds.client_secret, "refresh_token": creds.refresh_token},
            )
        except requests.RequestException as exc:
            raise HubSpotError(f"HubSpot unreachable: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise HubSpotError(f"HubSpot token refresh failed ({response.status_code}): {response.text[:300]}")
        body = response.json()
        if "access_token" not in body:
            raise HubSpotError("HubSpot token refresh answered without an access token")
        self._access_token = body["access_token"]
        self._expires_at = self._clock() + float(body.get("expires_in", 0))
        rotated = body.get("refresh_token")
        if rotated and rotated != creds.refresh_token:
            # HubSpot issued a new refresh token. This process keeps using it, but the stored
            # HUBSPOT_REFRESH_TOKEN is now stale and must be updated before the next restart.
            logger.warning("HubSpot rotated the refresh token: update HUBSPOT_REFRESH_TOKEN in the environment.")
            self._credentials = replace(creds, refresh_token=rotated)

    def _send(self, method: str, url: str, force_refresh: bool = False, **kwargs) -> requests.Response:
        if force_refresh or not self._access_token or self._clock() >= self._expires_at - REFRESH_MARGIN_SECONDS:
            self._fetch_access_token()
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self._access_token}"}
        return self._session.request(method, url, timeout=30, headers=headers, **kwargs)

    def _request(self, method: str, path: str, **kwargs) -> Dict[str, Any]:
        url = f"{HUBSPOT_API}{path}"
        try:
            response = self._send(method, url, **kwargs)
            if response.status_code == 401:
                # The access token was rejected (revoked or expired early): refresh once and retry.
                response = self._send(method, url, force_refresh=True, **kwargs)
            if response.status_code == 429:
                # Burst limit hit: wait out the window once, then try again.
                time.sleep(RATE_LIMIT_RETRY_SECONDS)
                response = self._send(method, url, **kwargs)
        except requests.RequestException as exc:
            raise HubSpotError(f"HubSpot unreachable: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            # Body is HubSpot's error text; the token is never part of it.
            raise HubSpotError(f"HubSpot {response.status_code} on {path}: {response.text[:300]}")
        return response.json()

    def _paged(self, path: str, params: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
        after = None
        while True:
            query = dict(params, limit=PAGE_SIZE)
            if after:
                query["after"] = after
            body = self._request("GET", path, params=query)
            yield from body.get("results", [])
            after = (body.get("paging") or {}).get("next", {}).get("after")
            if not after:
                return

    def pipeline_deals(self) -> List[Dict[str, Any]]:
        """Every deal in the sales pipeline, with its associated company and contact IDs."""
        deals = self._paged(
            "/crm/v3/objects/deals",
            {"properties": ",".join(DEAL_PROPERTIES), "associations": "companies,contacts"},
        )
        return [d for d in deals if (d.get("properties") or {}).get("pipeline") == PIPELINE_ID]

    def _batch_read(self, object_type: str, ids: List[str], properties: List[str]) -> Dict[str, Dict[str, Any]]:
        found: Dict[str, Dict[str, Any]] = {}
        unique = sorted(set(ids))
        for start in range(0, len(unique), PAGE_SIZE):
            chunk = unique[start:start + PAGE_SIZE]
            body = self._request(
                "POST", f"/crm/v3/objects/{object_type}/batch/read",
                json={"properties": properties, "inputs": [{"id": i} for i in chunk]},
            )
            for item in body.get("results", []):
                found[str(item["id"])] = item
        return found

    def update_deal(self, deal_id: str, properties: Dict[str, str]) -> None:
        """Writes the given deal properties. Only the properties passed are changed."""
        self._request("PATCH", f"/crm/v3/objects/deals/{deal_id}", json={"properties": properties})

    def create_deal(self, properties: Dict[str, str], company_id: str) -> str:
        """Creates a deal associated with a company and returns the new HubSpot deal id."""
        body = {
            "properties": properties,
            "associations": [{
                "to": {"id": company_id},
                "types": [DEAL_TO_COMPANY_ASSOCIATION],
            }],
        }
        return str(self._request("POST", "/crm/v3/objects/deals", json=body)["id"])

    def companies(self, ids: List[str]) -> Dict[str, Dict[str, Any]]:
        return self._batch_read("companies", ids, COMPANY_PROPERTIES)

    def contacts(self, ids: List[str]) -> Dict[str, Dict[str, Any]]:
        return self._batch_read("contacts", ids, CONTACT_PROPERTIES)

    def deal_activities(self, deal_ids: List[str]) -> List[Dict[str, Any]]:
        """Calls, emails, meetings, notes and tasks attached to the given deals.

        Each returned activity carries the deal IDs it is attached to, so the caller can
        attach it to the right opportunity.
        """
        activity_to_deals: Dict[tuple, set] = {}
        for start in range(0, len(deal_ids), PAGE_SIZE):
            chunk = deal_ids[start:start + PAGE_SIZE]
            for kind in ACTIVITY_TYPES:
                body = self._request(
                    "POST", f"/crm/v4/associations/deals/{kind}/batch/read",
                    json={"inputs": [{"id": i} for i in chunk]},
                )
                for row in body.get("results", []):
                    deal_id = str(row["from"]["id"])
                    for link in row.get("to", []):
                        activity_to_deals.setdefault((kind, str(link["toObjectId"])), set()).add(deal_id)

        activities: List[Dict[str, Any]] = []
        by_kind: Dict[str, List[str]] = {}
        for kind, activity_id in activity_to_deals:
            by_kind.setdefault(kind, []).append(activity_id)
        for kind, ids in by_kind.items():
            for activity_id, item in self._batch_read(kind, ids, ACTIVITY_TYPES[kind]).items():
                activities.append({
                    "object_type": kind,
                    "hubspot_id": activity_id,
                    "properties": item.get("properties") or {},
                    "deal_ids": sorted(activity_to_deals[(kind, activity_id)]),
                })
        return activities


def client_from_env() -> HubSpotClient:
    return HubSpotClient(OAuthCredentials.from_env())
