"""The standard help desk ticket templates every organisation starts with (CEO 2026-12-01: onboarding,
offboarding, timesheet issue, project assignment, roll-off and the rest, so every ticket of a kind reads
the same). Seed data only: db_contract._initialize_ticket_templates adds each missing one to every
organisation once; admins own them afterwards (ticket_templates table).

A template is either
- split: `steps` grouped by owner. The ticket becomes one parent ticket plus ONE TASK PER OWNER, each
  holding only that owner's steps and grouped under the ticket (CEO 2026-12-01: unique per person, not
  one task for everybody). Owners: a function name (its round-robin picks the person), REPORTING_MANAGER
  or BU_HEAD of the person the ticket is about, or IT (the asset-owning function, settings.ASSET_OWNER_FUNCTION).
- or `checklist`: one team works the ticket itself.
`subject` says who it is about: OFFER (the prospect from an accepted offer) or EMPLOYEE.
`triggers` lists the lifecycle events that raise it automatically (app.services.ticket_automation).

Each template: code, name, group, category (a help desk category), function (None = IT), impact, urgency,
title ({field} placeholders), fields, subject, triggers, and steps or checklist.
fields: {"key", "label", "type": text|textarea|date|number|select|yesno, "required", "options"?}."""

REPORTING_MANAGER = "REPORTING_MANAGER"
BU_HEAD = "BU_HEAD"
IT = "IT"
ACCOUNT_OWNER = "ACCOUNT_OWNER"  # the client's account owner (Client.client_owner_user_id)
PARTNER = "PARTNER"  # the partner of the business unit the work sits in


def _f(key, label, kind="text", required=False, options=None):
    field = {"key": key, "label": label, "type": kind, "required": required}
    if options:
        field["options"] = list(options)
    return field


def _laptop_fields(when):
    """The laptop specification a person needs to order or set up a laptop. Shown only when `when` holds."""
    return [
        {"key": "screen_size", "label": "Screen size", "type": "select", "required": False,
         "options": ['13"', '14"', '15.6"', '16"'], "when": when},
        {"key": "processor", "label": "Processor", "type": "select", "required": False,
         "options": ["Intel Core i5", "Intel Core i7", "AMD Ryzen 7", "Apple M-series", "As per standard"], "when": when},
        {"key": "ram", "label": "RAM", "type": "select", "required": False,
         "options": ["8 GB", "16 GB", "32 GB", "64 GB"], "when": when},
        {"key": "storage", "label": "Storage", "type": "select", "required": False,
         "options": ["256 GB SSD", "512 GB SSD", "1 TB SSD"], "when": when},
        {"key": "os", "label": "Operating system", "type": "select", "required": False,
         "options": ["Windows 11", "macOS", "Linux (Ubuntu)"], "when": when},
        {"key": "software", "label": "Software to install (apps, licences, VPN, client tools)", "type": "textarea",
         "required": False, "when": when},
    ]


def _steps(owner, *items):
    return [{"owner": owner, "item": item} for item in items]


NOTES = _f("details", "Details", "textarea")

TEMPLATES = (
    # ---- People lifecycle --------------------------------------------------------------------------
    dict(code="ONBOARDING", name="New joiner onboarding", group="People lifecycle", category="Onboarding",
         function="HR", impact="INDIVIDUAL", urgency="MODERATE", subject="OFFER",
         title="Onboarding: {employee_name} starting {start_date}", triggers=["OFFER_ACCEPTED"],
         fields=[_f("start_date", "Start date", "date", True),
                 _f("work_location", "Work location", "select", True, ("Office", "Remote", "Client site", "Hybrid")),
                 _f("laptop_needed", "Laptop needed", "yesno", True),
                 *_laptop_fields({"key": "laptop_needed", "equals": "Yes"}), NOTES],
         steps=_steps("HR", "Offer signed and joining documents collected", "Background verification complete",
                      "Employee record created", "Induction scheduled for day 1")
         + _steps("Finance", "Payroll and bank details set up", "Cost rate set; bill rate set if billable")
         + _steps("IT", "Email, HRMS and client-system access created",
                  "Laptop and accessories issued and recorded on the asset ledger")
         + _steps(REPORTING_MANAGER, "Day-1 plan and first-week goals ready", "Buddy assigned",
                  "Introduced to the team and the client")
         + _steps(BU_HEAD, "Project / allocation confirmed and billing start date agreed")),
    dict(code="OFFBOARDING", name="Employee exit / offboarding", group="People lifecycle", category="Offboarding",
         function="HR", impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE",
         title="Offboarding: {employee_name}, last day {last_working_day}", triggers=["EXIT_STARTED"],
         fields=[_f("last_working_day", "Last working day", "date", True),
                 _f("reason", "Reason", "select", True, ("Resignation", "Termination", "Contract end", "Retirement",
                                                         "Absconding")),
                 _f("replacement_needed", "Replacement needed", "yesno"), NOTES],
         steps=_steps(REPORTING_MANAGER, "Knowledge transfer planned and done", "Final timesheet approved",
                      "Exit conversation held")
         + _steps(BU_HEAD, "Client informed", "Replacement decided (requisition raised if needed)")
         + _steps("IT", "Laptop and assets returned and recorded", "All system access removed on the last day")
         + _steps("Finance", "Full and final settlement calculated and paid", "Last client hours invoiced")
         + _steps("HR", "Exit recorded on the employee", "Relieving and experience letters issued",
                  "Exit interview recorded")),
    dict(code="TRANSFER", name="Internal transfer (BU, manager or location)", group="People lifecycle",
         category="Employee Changes", function="HR", impact="INDIVIDUAL", urgency="LOW", subject="EMPLOYEE",
         title="Transfer: {employee_name} to {to_unit} from {effective_date}", triggers=["TRANSFER_APPROVED"],
         fields=[_f("from_unit", "From (BU / manager / location)", required=True),
                 _f("to_unit", "To (BU / manager / location)", required=True),
                 _f("effective_date", "Effective date", "date", True), NOTES],
         steps=_steps(REPORTING_MANAGER, "Handover to the new manager done")
         + _steps(BU_HEAD, "Transfer agreed with the receiving BU / manager")
         + _steps("HR", "Org chart, reporting line and BU updated", "Transfer letter issued")
         + _steps("IT", "Access changed for the new team")),
    dict(code="COMPENSATION_CHANGE", name="Compensation change (raise, promotion, bonus)", group="People lifecycle",
         category="Compensation", function="HR", impact="INDIVIDUAL", urgency="LOW", subject="EMPLOYEE",
         title="Compensation change: {employee_name} ({change_type})",
         fields=[_f("change_type", "Change", "select", True, ("Raise", "Promotion", "Bonus", "Correction")),
                 _f("effective_date", "Effective date", "date", True), _f("new_amount", "New amount / bonus", required=True),
                 NOTES],
         steps=_steps(BU_HEAD, "Change approved; margin reviewed if billable")
         + _steps("Finance", "Payroll updated for the effective date")
         + _steps("HR", "Letter issued to the employee", "Employee record updated")),
    dict(code="BACKGROUND_VERIFICATION", name="Background verification", group="People lifecycle",
         category="Background Verification", function="HR", impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE",
         title="BGV: {employee_name} ({check_type})",
         fields=[_f("check_type", "Check", "select", True, ("Full", "Education", "Employment", "Criminal", "Address",
                                                          "Client-mandated")),
                 _f("due_by", "Needed by", "date"), _f("vendor", "Vendor"), NOTES],
         checklist=["Consent form signed", "Documents sent to the vendor", "Report received and reviewed",
                    "Discrepancies resolved or escalated", "Result recorded on the profile"]),

    # ---- Projects, bench and allocation ------------------------------------------------------------
    dict(code="PROJECT_ASSIGNMENT", name="Assign to a project", group="Projects", category="Projects & Allocation",
         function="Project Management", impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE",
         title="Project assignment: {employee_name} to {project} from {start_date}", triggers=["ALLOCATION_STARTED"],
         fields=[_f("project", "Project", required=True), _f("client", "Client"), _f("role", "Role"),
                 _f("start_date", "Start date", "date", True), _f("allocation_percent", "Allocation %", "number"),
                 _f("bill_rate", "Bill rate"), NOTES],
         steps=_steps("Project Management", "Allocation created on the project with bill and cost rates",
                      "Timesheet project available to the employee")
         + _steps("IT", "Client onboarding and system access done")
         + _steps("Finance", "Billing set up for the client")
         + _steps(REPORTING_MANAGER, "Employee briefed on the project and client")),
    dict(code="PROJECT_ROLL_OFF", name="Roll off a project", group="Projects", category="Projects & Allocation",
         function="Project Management", impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE",
         title="Roll-off: {employee_name} from {project} on {roll_off_date}", triggers=["ALLOCATION_ENDED"],
         fields=[_f("project", "Project", required=True), _f("roll_off_date", "Roll-off date", "date", True),
                 _f("reason", "Reason", "select", True, ("Project end", "Client request", "Performance", "Internal move",
                                                         "Employee exit")),
                 _f("next_step", "Next for the employee", "select", True, ("Bench", "New project", "Exit")),
                 _f("replacement_needed", "Replacement needed", "yesno"), NOTES],
         steps=_steps("Project Management", "Allocation end date set on the project")
         + _steps(REPORTING_MANAGER, "Knowledge transfer done", "Final timesheet approved",
                  "Next step planned (bench / new project)")
         + _steps("IT", "Client access removed")
         + _steps("Finance", "Final hours invoiced")
         + _steps(BU_HEAD, "Client informed; replacement requisition raised if needed")),
    dict(code="BENCH", name="Employee on bench: find the next project", group="Projects", category="Projects & Allocation",
         function="Project Management", impact="DEPARTMENT", urgency="MODERATE", subject="EMPLOYEE",
         title="Bench: {employee_name} since {bench_since}", triggers=["BENCHED"],
         fields=[_f("bench_since", "On bench since", "date", True), _f("reason", "Reason", "select", False,
                                                                       ("Project ended", "Between projects", "Other")),
                 NOTES],
         steps=_steps("Project Management", "Open projects and skills matched", "Next allocation proposed within 2 weeks")
         + _steps(BU_HEAD, "Bench cost and plan reviewed")
         + _steps(REPORTING_MANAGER, "Employee's skills and preferences confirmed")),
    dict(code="PROJECT_EXTENSION", name="Extend a project end date", group="Projects", category="Projects & Allocation",
         function="Project Management", impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE",
         title="Extension: {employee_name} on {project} to {new_end_date}",
         fields=[_f("project", "Project", required=True), _f("current_end_date", "Current end date", "date"),
                 _f("new_end_date", "New end date", "date", True), _f("po_updated", "PO / SOW updated", "yesno"), NOTES],
         checklist=["Client confirmation in writing", "PO / SOW extended", "Allocation end date updated",
                    "Visa / work authorisation still valid for the new date"]),
    dict(code="NEW_REQUISITION", name="New hiring requisition", group="Projects", category="Recruitment & Hiring",
         function="Recruitment", impact="DEPARTMENT", urgency="MODERATE",
         title="Requisition: {positions} x {role_title} for {client_project}",
         fields=[_f("role_title", "Role", required=True), _f("client_project", "Client / project", required=True),
                 _f("positions", "Positions", "number", True), _f("location", "Location"),
                 _f("needed_by", "Needed by", "date"), _f("budget", "Budget / bill rate"), NOTES],
         checklist=["Job created and approved", "Job description agreed with the hiring manager", "Sourcing started",
                    "Interview panel named"]),

    # ---- Time, pay and expenses --------------------------------------------------------------------
    dict(code="TIMESHEET_ISSUE", name="Timesheet issue", group="Time and pay", category="Timesheets", function="Finance",
         impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE",
         title="Timesheet issue: {employee_name}, week ending {week_ending}",
         fields=[_f("week_ending", "Week ending", "date", True), _f("project", "Project"),
                 _f("issue", "Issue", "select", True, ("Cannot submit", "Project missing", "Wrong hours submitted",
                                                       "Rejected in error", "Approval stuck", "Client portal mismatch")),
                 NOTES],
         checklist=["Cause found (allocation, approver, portal)", "Timesheet corrected or reopened",
                    "Approved by the right approver", "Invoice checked if already billed"]),
    dict(code="PAYROLL_ISSUE", name="Salary or payslip issue", group="Time and pay", category="Payroll", function="Finance",
         impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE",
         title="Payroll: {employee_name}, {issue} ({pay_period})",
         fields=[_f("pay_period", "Pay period", required=True),
                 _f("issue", "Issue", "select", True, ("Salary not credited", "Wrong amount", "Deductions", "Payslip missing",
                                                       "Tax / TDS", "Bank details change")),
                 _f("amount_difference", "Amount difference"), NOTES],
         checklist=["Payroll register checked", "Cause confirmed", "Correction paid or scheduled", "Employee informed"]),
    dict(code="REIMBURSEMENT", name="Expense reimbursement query", group="Time and pay", category="Expenses & Reimbursement",
         function="Finance", impact="INDIVIDUAL", urgency="LOW", subject="EMPLOYEE",
         title="Reimbursement: {employee_name}, {amount}",
         fields=[_f("expense_date", "Expense date", "date"), _f("amount", "Amount", required=True),
                 _f("expense_reference", "Expense / claim number"), NOTES],
         checklist=["Claim and receipts found", "Approval status checked", "Paid or reason for rejection given"]),
    dict(code="LEAVE_CORRECTION", name="Leave or attendance correction", group="Time and pay",
         category="Leave & Attendance", function="HR", impact="INDIVIDUAL", urgency="LOW", subject="EMPLOYEE",
         title="Leave: {employee_name}, {issue}",
         fields=[_f("dates", "Dates", required=True),
                 _f("issue", "Issue", "select", True, ("Balance wrong", "Leave not approved", "Attendance missing",
                                                       "Holiday calendar", "Leave without pay")), NOTES],
         checklist=["Records checked", "Balance or attendance corrected", "Payroll impact handled"]),
    dict(code="BENEFITS", name="Insurance or benefits", group="Time and pay", category="Benefits & Insurance",
         function="HR", impact="INDIVIDUAL", urgency="LOW", subject="EMPLOYEE", title="Benefits: {employee_name}, {request}",
         fields=[_f("request", "Request", "select", True, ("Health insurance enrolment", "Add a dependent",
                                                           "Insurance claim", "Provident fund", "Gratuity", "401(k)")),
                 NOTES],
         checklist=["Eligibility checked", "Insurer / provider updated", "Employee confirmation sent"]),

    # ---- Documents and immigration -----------------------------------------------------------------
    dict(code="LETTER_REQUEST", name="Letter request", group="Documents", category="Letters & Documents", function="HR",
         impact="INDIVIDUAL", urgency="LOW", subject="EMPLOYEE", title="Letter: {letter_type} for {employee_name}",
         fields=[_f("letter_type", "Letter", "select", True, ("Employment verification", "Salary certificate",
                                                              "Experience", "Relieving", "Address proof", "Visa / travel")),
                 _f("needed_by", "Needed by", "date"), _f("addressed_to", "Addressed to"), NOTES],
         checklist=["Details verified against the employee record", "Letter drafted and signed", "Sent to the employee"]),
    dict(code="IMMIGRATION", name="Immigration or visa", group="Documents", category="Immigration & Visa", function="HR",
         impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE", title="Immigration: {employee_name}, {request}",
         fields=[_f("request", "Request", "select", True, ("H-1B new", "H-1B extension", "H-1B transfer", "Green card",
                                                           "I-9 / E-Verify", "Travel letter", "Other visa")),
                 _f("deadline", "Deadline", "date"), NOTES],
         checklist=["Documents collected", "Attorney engaged", "Filing submitted", "Approval recorded with expiry date"]),
    dict(code="POLICY_QUESTION", name="Policy question", group="Documents", category="Policy Question", function="HR",
         impact="INDIVIDUAL", urgency="LOW", title="Policy question: {topic}",
         fields=[_f("topic", "Topic", required=True), _f("question", "Question", "textarea", True)],
         checklist=["Answered with the policy reference", "FAQ updated if it comes up often"]),

    # ---- IT and assets (function None = IT) --------------------------------------------------------
    dict(code="HARDWARE_REQUEST", name="New laptop or hardware", group="IT", category="Laptop & Hardware", function=None,
         impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE", title="Equipment request for {employee_name}",
         fields=[_f("needed_by", "Needed by", "date"),
                 _f("delivery_address", "Delivery address (full)", "textarea", True),
                 {"key": "items", "label": "Items (one line per item: type, quantity, specification, price)",
                  "type": "lines", "required": True,
                  "line_fields": [
                      {"key": "item", "label": "Item", "type": "select", "options": ["Laptop", "Monitor", "Docking station", "Keyboard / mouse", "Webcam", "Headset", "Phone", "Other"]},
                      {"key": "qty", "label": "Qty", "type": "number"},
                      {"key": "spec", "label": "Specification (screen size, RAM, storage, OS, software, colour)",
                       "type": "textarea"},
                      {"key": "price", "label": "Price (USD)", "type": "text"}]},
                 NOTES],
         checklist=["Approved", "Issued from stock or ordered", "Recorded on the asset ledger against the employee",
                    "Delivered and acknowledged"]),
    dict(code="HARDWARE_FAULT", name="Laptop or hardware fault", group="IT", category="Laptop & Hardware", function=None,
         impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE", title="Hardware fault: {asset_tag} ({employee_name})",
         fields=[_f("asset_tag", "Asset tag / serial", required=True), _f("issue", "What is wrong", "textarea", True),
                 _f("can_work", "Can still work", "yesno")],
         checklist=["Diagnosed", "Repaired, replaced or sent for warranty", "Loaner issued if needed", "Asset ledger updated"]),
    dict(code="ASSET_RETURN", name="Asset return or collection", group="IT", category="Laptop & Hardware", function=None,
         impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE", title="Asset return: {employee_name} by {return_date}",
         fields=[_f("assets", "Assets", required=True), _f("return_date", "Return by", "date", True),
                 _f("pickup_address", "Pickup address"), NOTES],
         checklist=["Courier / pickup arranged", "Received and inspected", "Data wiped", "Asset ledger updated",
                    "Clearance given for settlement"]),
    dict(code="ACCESS_REQUEST", name="Access request", group="IT", category="Access & Accounts", function=None,
         impact="INDIVIDUAL", urgency="MODERATE", subject="EMPLOYEE", title="Access: {system} for {employee_name}",
         fields=[_f("system", "System", "select", True, ("Email", "VPN", "HRMS", "Client system", "Shared drive",
                                                         "Code repository", "Other")),
                 _f("access_level", "Access level"), _f("approver", "Approved by"), NOTES],
         checklist=["Approval on record", "Access granted at the least level needed", "Employee confirmed it works"]),
    dict(code="ACCESS_REMOVAL", name="Remove access", group="IT", category="Access & Accounts", function=None,
         impact="INDIVIDUAL", urgency="CRITICAL", subject="EMPLOYEE", title="Remove access: {employee_name} from {effective_date}",
         fields=[_f("systems", "Systems", required=True), _f("effective_date", "Effective", "date", True), NOTES],
         checklist=["Every listed system revoked", "Mailbox forwarded or archived", "Shared passwords rotated",
                    "Done on the effective date"]),
    dict(code="PASSWORD_RESET", name="Password reset or account locked", group="IT", category="Access & Accounts",
         function=None, impact="INDIVIDUAL", urgency="CRITICAL", subject="EMPLOYEE",
         title="Locked out: {employee_name} ({system})", fields=[_f("system", "System", required=True)],
         checklist=["Identity confirmed", "Reset done (user sets their own password)", "Cause noted if repeated"]),
    dict(code="SOFTWARE_REQUEST", name="Software or license", group="IT", category="Software & Licenses", function=None,
         impact="INDIVIDUAL", urgency="LOW", title="Software: {software} for {users}",
         fields=[_f("software", "Software", required=True), _f("users", "For whom", required=True),
                 _f("business_reason", "Why it is needed", "textarea", True), _f("cost", "Cost")],
         checklist=["Approved", "License bought or assigned", "Installed", "Recorded in the license register"]),

    # ---- Finance and other -------------------------------------------------------------------------
    dict(code="INVOICE_QUERY", name="Client invoice or billing issue", group="Finance", category="Client Billing",
         function="Finance", impact="DEPARTMENT", urgency="MODERATE", title="Invoice: {client}, {invoice_number}",
         fields=[_f("client", "Client", required=True), _f("invoice_number", "Invoice number"),
                 _f("issue", "Issue", "select", True, ("Wrong hours", "Wrong rate", "PO missing", "Payment overdue",
                                                       "Client dispute")), NOTES],
         checklist=["Invoice and timesheets checked", "Credit note or corrected invoice issued", "Client confirmed"]),
    dict(code="VENDOR_PAYMENT", name="Vendor or contractor payment", group="Finance", category="Vendor Payments",
         function="Finance", impact="INDIVIDUAL", urgency="MODERATE", title="Vendor payment: {vendor}, {amount}",
         fields=[_f("vendor", "Vendor / contractor", required=True), _f("invoice_number", "Invoice number"),
                 _f("amount", "Amount", required=True), _f("due_date", "Due date", "date"), NOTES],
         checklist=["Invoice matched to approved timesheets / PO", "Approved", "Paid and remittance sent"]),
    dict(code="SOW_ALERT", name="SOW hours low or SOW ending", group="Projects", category="Projects & Allocation",
         function=None, impact="DEPARTMENT", urgency="CRITICAL", subject="CLIENT",
         title="SOW alert: {client} PO {po_number} -- {alert}", triggers=["SOW_LOW"],
         fields=[_f("client", "Client", required=True), _f("po_number", "PO number", required=True),
                 _f("sow_reference", "SOW reference"), _f("sow_end_date", "SOW end date", "date"),
                 _f("hours_total", "SOW hours total", "number"), _f("hours_used", "SOW hours used", "number"),
                 _f("hours_remaining_pct", "SOW hours remaining (%)", "number"),
                 _f("alert", "Why", "select", True, ("SOW hours below 20%", "SOW ending within 30 days",
                                                     "SOW hours below 20% and SOW ending soon")), NOTES],
         steps=_steps(ACCOUNT_OWNER, "Contact the client about an extension or additional hours",
                      "Confirm the PO covers the hours still to be worked")
         + _steps(PARTNER, "Approve the extension or additional hours",
                  "Agree the commercial terms for the SOW renewal")),
    dict(code="GENERAL", name="Other request", group="Other", category="Other", function="HR", impact="INDIVIDUAL",
         urgency="MODERATE", title="{summary}", fields=[_f("summary", "What do you need", required=True),
                                                        _f("details", "Details", "textarea")],
         checklist=[]),
)
