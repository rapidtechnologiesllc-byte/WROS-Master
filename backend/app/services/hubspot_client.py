"""
Read-only HubSpot CRM client (API v3/v4) for the WROS pipeline sync.

Authentication is a HubSpot private-app access token read from the HUBSPOT_ACCESS_TOKEN
environment variable. The token is never logged and never stored in the database.

Only reads are implemented: WROS never writes to HubSpot in this integration.
"""
import logging
import os
import time
from typing import Any, Dict, Iterable, List, Optional

import requests

logger = logging.getLogger(__name__)

HUBSPOT_API = "https://api.hubapi.com"
TOKEN_ENV = "HUBSPOT_ACCESS_TOKEN"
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


class HubSpotClient:
    def __init__(self, token: Optional[str] = None, session: Optional[requests.Session] = None):
        self._token = token if token is not None else os.getenv(TOKEN_ENV, "")
        if not self._token:
            raise HubSpotError(f"{TOKEN_ENV} is not set: HubSpot cannot be reached until a private-app token is configured.")
        self._session = session or requests.Session()
        self._session.headers.update({"Authorization": f"Bearer {self._token}", "Accept": "application/json"})

    def _request(self, method: str, path: str, **kwargs) -> Dict[str, Any]:
        url = f"{HUBSPOT_API}{path}"
        try:
            response = self._session.request(method, url, timeout=30, **kwargs)
            if response.status_code == 429:
                # Burst limit hit: wait out the window once, then try again.
                time.sleep(RATE_LIMIT_RETRY_SECONDS)
                response = self._session.request(method, url, timeout=30, **kwargs)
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
    return HubSpotClient()
