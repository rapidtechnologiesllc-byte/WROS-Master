"""Creates the local SUPER USER for validating the UI end to end: its own test role with every module and
resource at full access (view, create, edit, delete), and a login stored in backend/test_users.local
(git-ignored). Local development database only. Idempotent: an existing login keeps its password."""
import json
import os
import secrets
import uuid

from app.contracts.api_contract import MODULES_AND_RESOURCES
from app.core.database import SessionLocal
from app.core.security import get_password_hash
from app.models.role_template import Module, Resource, RoleTemplate, RoleTemplatePermission
from app.models.tenant import Tenant
from app.models.user import Users

TENANT = 1
EMAIL = "superuser.test@test.com"
ROLE_NAME = "WROS Test Super User"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "test_users.local")

db = SessionLocal()
saved = json.load(open(OUT)) if os.path.exists(OUT) else {}
password = saved.get("super_user", {}).get("password") or secrets.token_urlsafe(12)

if db.query(Tenant).filter_by(id=TENANT).first() is None:
    raise SystemExit("tenant 1 missing")

role = db.query(RoleTemplate).filter(RoleTemplate.tenant_id == TENANT, RoleTemplate.name == ROLE_NAME).first()
if role is None:
    role = RoleTemplate(tenant_id=TENANT, name=ROLE_NAME, display_name="Test Super User", hierarchy_level=17,
                        org_level_access=True, enabled=True, is_system=False)
    db.add(role)
    db.flush()

granted = 0
for module_name, resource_names in MODULES_AND_RESOURCES.items():
    module = db.query(Module).filter_by(tenant_id=TENANT, name=module_name).first()
    if module is None:
        module = Module(tenant_id=TENANT, name=module_name, display_name=module_name)
        db.add(module)
        db.flush()
    for resource_name in resource_names:
        resource = db.query(Resource).filter_by(tenant_id=TENANT, name=resource_name).first()
        if resource is None:
            resource = Resource(tenant_id=TENANT, module_id=module.id, name=resource_name,
                                display_name=resource_name)
            db.add(resource)
            db.flush()
        row = db.query(RoleTemplatePermission).filter_by(role_template_id=role.id, resource_id=resource.id).first()
        if row is None:
            db.add(RoleTemplatePermission(role_template_id=role.id, resource_id=resource.id, tenant_id=TENANT,
                                          can_view=True, can_create=True, can_edit=True, can_delete=True))
            granted += 1
        else:
            row.can_view = row.can_create = row.can_edit = row.can_delete = True

user = db.query(Users).filter(Users.UserEmail == EMAIL).first()
if user is None:
    user = Users(UserID=f"U-{uuid.uuid4().hex[:12]}", UserName="Super User Test", UserEmail=EMAIL,
                 UserRole=ROLE_NAME, UserPassword=get_password_hash(password), tenant_id=TENANT,
                 role_template_id=role.id, business_unit_id=6)
    db.add(user)
else:
    user.UserPassword = get_password_hash(password)
    user.role_template_id = role.id
    user.terminated_at = None
db.commit()

saved["super_user"] = {"role": ROLE_NAME, "email": EMAIL, "password": password,
                       "note": "every module and resource, full access (local test only)"}
with open(OUT, "w") as f:
    json.dump({"note": "LOCAL TEST LOGINS for wros_dev only. Git-ignored (*.local). Never use in production.",
               **saved}, f, indent=2)
print(f"super user ready: {EMAIL}; permissions granted this run: {granted}; resources total: "
      f"{sum(len(v) for v in MODULES_AND_RESOURCES.values())}")
db.close()
