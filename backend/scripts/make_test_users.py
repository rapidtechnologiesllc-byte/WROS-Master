"""Creates the four local test users (employee, manager, BU head, partner) in the local wros_dev database.
Idempotent: an existing user keeps its password from backend/test_users.local (git-ignored)."""
import json, os, secrets, uuid
from datetime import date

from app.core.database import SessionLocal
from app.core.security import get_password_hash
from app.models.business_unit import BusinessUnit, BusinessUnitLocationHead
from app.models.employee import Employee
from app.models.org_structure import Department
from app.models.role_template import RoleTemplate
from app.models.user import Users

TENANT = 1
BU_ID = 6
COMPANY_ID = "01dc36b2-8d8d-4577-a90a-036e20a460f4"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "test_users.local")
PEOPLE = [
    ("partner", "WROS Test Partner", "Partner Tester", "wros.partner@test.com", "Partner"),
    ("bu_head", "WROS Test BU Head", "BU Head Tester", "wros.buhead@test.com", "BU Head"),
    ("manager", "WROS Test Manager", "Manager Tester", "wros.manager@test.com", "Manager"),
    ("employee", "WROS Test Employee", "Employee Tester", "wros.employee@test.com", "Associate"),
    ("finance", "WROS Test Employee", "Finance Tester", "wros.finance@test.com", "Associate"),
    ("it", "WROS Test Employee", "IT Tester", "wros.it@test.com", "Associate"),
]

db = SessionLocal()
saved = json.load(open(OUT)) if os.path.exists(OUT) else {}
hr = db.query(Department.id).filter(Department.tenant_id == TENANT, Department.name == "HR").first()
finance = db.query(Department.id).filter(Department.tenant_id == TENANT, Department.name == "Finance").first()
it_admin = db.query(Department.id).filter(Department.tenant_id == TENANT, Department.name == "IT Admin").first()
ids = {}
for key, role_name, display, email, _ in PEOPLE:
    role = db.query(RoleTemplate).filter(RoleTemplate.tenant_id == TENANT, RoleTemplate.name == role_name).first()
    user = db.query(Users).filter(Users.UserEmail == email).first()
    password = saved.get(key, {}).get("password") or secrets.token_urlsafe(12)
    if user is None:
        user = Users(UserID=f"U-{uuid.uuid4().hex[:12]}", UserName=display, UserEmail=email, UserRole=role_name,
                     UserPassword=get_password_hash(password), tenant_id=TENANT, role_template_id=role.id,
                     business_unit_id=BU_ID,
                     department_id=(hr[0] if key in ("manager", "employee") and hr else
                                    finance[0] if key == "finance" and finance else
                                    it_admin[0] if key == "it" and it_admin else None))
        db.add(user)
    else:
        user.UserPassword = get_password_hash(password)
        user.role_template_id = role.id
        user.business_unit_id = BU_ID
        user.terminated_at = None
    db.flush()
    ids[key] = user.UserID
    saved[key] = {"role": role_name, "email": email, "password": password}

bu = db.query(BusinessUnit).filter(BusinessUnit.id == BU_ID).first()
bu.partner_user_id = ids["partner"]
if not db.query(BusinessUnitLocationHead).filter_by(business_unit_id=BU_ID, company_id=COMPANY_ID).first():
    db.add(BusinessUnitLocationHead(tenant_id=TENANT, business_unit_id=BU_ID, company_id=COMPANY_ID,
                                    head_user_id=ids["bu_head"]))

for key, manager_key in (("manager", "bu_head"), ("employee", "manager")):
    email = next(p[3] for p in PEOPLE if p[0] == key)
    emp = db.query(Employee).filter(Employee.email == email).first()
    if emp is None:
        emp = Employee(tenant_id=TENANT, first_name=next(p[2] for p in PEOPLE if p[0] == key).split()[0],
                       last_name="Tester", email=email, joining_date=date(2025, 1, 6), wros_user_id=ids[key],
                       bu_id=BU_ID, company_id=COMPANY_ID, status="ACTIVE",
                       reporting_manager_user_id=ids[manager_key])
        db.add(emp)
    else:
        emp.wros_user_id, emp.bu_id, emp.company_id = ids[key], BU_ID, COMPANY_ID
        emp.reporting_manager_user_id = ids[manager_key]
db.commit()
with open(OUT, "w") as f:
    json.dump({"note": "LOCAL TEST LOGINS for wros_dev only. Git-ignored (*.local). Never use in production.",
               **saved}, f, indent=2)
print("created/updated:", {k: v["email"] for k, v in saved.items() if isinstance(v, dict)})
db.close()
