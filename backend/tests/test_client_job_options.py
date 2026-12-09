"""Reported issue #1 (2026-12-03): the job form's client dropdown was empty for someone allowed to create jobs. The
form's list needs job-create permission, not client-view, and keeps the business-unit scope."""
import uuid
from unittest.mock import patch

from app.models.client import Client
from tests.scope_fixtures import ApiClient
from tests.test_mailbox_forward_intake import ceo, db  # noqa: F401  (fixtures)


def test_job_options_lists_the_callers_clients_without_client_view(db, ceo):
    name = f"Acme {uuid.uuid4().hex[:6]}"
    db.add(Client(company_name=name, tenant_id=ceo.tenant_id, status="ACTIVE"))
    db.flush()
    seen = []

    def allowed(_db, _user_id, resource, action, _tenant):
        seen.append((resource, action))
        return (resource, action) == ("jobs", "create")

    api = ApiClient(db)
    try:
        with patch("app.core.dependencies.RoleTemplatePermissionService.has_permission", side_effect=allowed):
            response = api.get(ceo, "/api/v1/clients/job-options")
    finally:
        api.close()
    assert response.status_code == 200, response.text
    assert name in [c["company_name"] for c in response.json()["clients"]]
    assert ("clients", "view") not in seen
