// Client Management -- add/edit client details. Flagged as a real gap
// 2026-08-05 (Avinash: "we need to be able to add and edit client
// details not seeing it in UI") -- no client CRUD UI existed anywhere
// before this. BU attribution is never editable here (locked to the
// creating user's own BU server-side, see POST /clients).
//
// 2026-08-06 redesign, confirmed directly with Avinash while testing
// live: Line Type (Direct/Specialty) replaces Client Type on create;
// Industry dropped; Country is a dropdown; Website is a required dedup
// key.
//
// 2026-08-07: Hiring Manager / Timesheet Approver contacts moved OFF
// the create form per Avinash's live-testing feedback (real JobDiva
// client record shown as reference: contacts are their own tab, not a
// field that blocks creating the company). Contacts are now captured
// after creation, in the client detail view -- see ClientContactsPanel
// contact (enforced server-side, unchanged).
import { useEffect, useState, useMemo } from "react";
import { Building2, Plus, Pencil, Users, X } from "lucide-react";
import { Card, Button, Input, Select, Table } from "../components/ui";
import {
  listClients, createClient, updateClient, getClient, getClientHistory, createClientUpdate,
  getClientContacts, addClientContact, listAccountManagerOptions,
} from "../services/api/clients";
import { getClientInvestmentPosition } from "../services/api/expenses";
import { listBusinessUnits } from "../services/api/rbac";
import { getHrMe } from "../services/api/users";
import { apiRequest } from "../services/api/client";
import { BillingSetupPanel, WorkOrdersPanel } from "../components/ClientBillingTabs";
import { LINE_TYPE_OPTIONS, lineTypeLabel } from "../utils/lineType";
import { useSoftRefresh } from "../utils/softRefresh";

// Our companies (Users & Access Control > Companies): BX-US, BX-IN
const COMPANIES_PATH = "/api/v1/api/admin/users-access-control/delivery-centers";

const CONTACT_ROLE_TYPES = [
  "HIRING_MANAGER", "TIMESHEET_APPROVER", "TECHNICAL_PANEL", "PROCUREMENT", "ACCOUNTS", "PRIMARY",
];

const formatUsdCents = (cents) =>
  cents == null
    ? "—"
    : `$${(cents / 100).toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 })}`;

const CLIENT_TIERS = ["PLATINUM", "GOLD", "SILVER", "STANDARD"];
// Shared with Opportunity.stage - single source of truth
// Must match backend PIPELINE_STATUSES in app/models/opportunity.py and app/models/client.py
const PIPELINE_STATUSES = ["QUALIFICATION", "PROSPECT", "PROPOSAL", "NEGOTIATION", "CONTRACT", "ACTIVE", "LOST"];
const CLIENT_STATUSES = PIPELINE_STATUSES;  // Client.status uses same values as Opportunity.stage
const BILLING_CURRENCIES = ["USD", "INR", "GBP", "EUR", "CAD", "AUD"];
const COUNTRIES = [
  "United States", "India", "United Kingdom", "Canada", "Australia",
  "Germany", "France", "Ireland", "Singapore", "United Arab Emirates",
  "Netherlands", "Mexico", "Philippines", "Other",
];

const emptyForm = {
  company_name: "",
  company_short_name: "",
  country: "",
  line_type: "CORE",
  website: "",
  tier: "STANDARD",
  billing_currency: "USD",
  business_unit_id: "",
  contracting_company_id: "",
  account_manager_user_id: "",
  client_owner_user_id: "",
  notes: "",
};

// The edit form's values from a full client record (GET /clients/:id)
const toFormValues = (full) => ({
  id: full.id,
  company_name: full.company_name || "",
  company_short_name: full.company_short_name || "",
  country: full.country || "",
  line_type: full.line_type || "CORE",
  website: full.website || "",
  tier: full.tier || "STANDARD",
  billing_currency: full.billing_currency || "USD",
  business_unit_id: full.business_unit_id ? String(full.business_unit_id) : "",
  contracting_company_id: full.contracting_company_id || "",
  account_manager_user_id: full.account_manager_user_id || "",
  client_owner_user_id: full.client_owner_user_id || "",
  status: full.status || "PROSPECT",
  notes: full.notes || "",
  payment_terms_days: full.payment_terms_days ?? 30,
  requires_client_timesheet_approval: Boolean(full.requires_client_timesheet_approval),
});

function ClientForm({ mode, initial, onCancel, onSaved, businessUnits = [], companies = [] }) {
  const [form, setForm] = useState(initial || emptyForm);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [users, setUsers] = useState([]);

  useEffect(() => {
    // Account manager choices = users from Users & Access Control
    listAccountManagerOptions()
      .then((list) => setUsers(list))
      .catch((err) => {
        console.error("[ClientForm] Failed to load users:", err);
        setError(`Could not load the user list: ${err.message}`);
      });
  }, []);

  // Default the Business Unit to the logged-in user's own BU. A user with no
  // BU (e.g. a corporate admin) must pick one explicitly - never guess.
  useEffect(() => {
    if (mode !== "create" || !businessUnits?.length) return;
    let cancelled = false;
    getHrMe()
      .then((me) => {
        const myBu = me?.business_unit_id;
        const exists = businessUnits.some((bu) => String(bu.business_unit_id || bu.id) === String(myBu));
        if (!cancelled && myBu && exists) {
          setForm((f) => (f.business_unit_id ? f : { ...f, business_unit_id: String(myBu) }));
        }
      })
      .catch((err) => console.error("[ClientForm] Failed to load current user's business unit:", err));
    return () => { cancelled = true; };
  }, [mode, businessUnits]);

  const userChoices = useMemo(() => (Array.isArray(users) ? users : []).map(u => ({
    label: u.user_name ? `${u.user_name} (${u.user_email})` : u.user_email,
    value: String(u.user_id)
  })), [users]);
  const userOptions = useMemo(() => [
    { label: "Select Account Manager", value: "", disabled: true }, ...userChoices,
  ], [userChoices]);
  // Client Owner: who owns the relationship; on create, blank means whoever adds the client
  const ownerOptions = useMemo(() => [
    { label: mode === "create" ? "Me (whoever adds the client)" : "No client owner", value: "" }, ...userChoices,
  ], [userChoices, mode]);

  const set = (field) => (value) => setForm((f) => ({ ...f, [field]: value }));

  const handleSave = async () => {
    if (!form.company_name?.trim()) {
      setError("Company name is required.");
      return;
    }
    if (!form.business_unit_id) {
      setError("Business Unit is required.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      if (mode === "edit") {
        const { company_name, company_short_name, country, line_type, website, tier, billing_currency, business_unit_id, notes, account_manager_user_id, client_owner_user_id, contracting_company_id, status } = form;
        const terms = Number(form.payment_terms_days);
        if (!Number.isInteger(terms) || terms < 0) {
          setError("Payment terms must be a whole number of days.");
          return;
        }
        await updateClient(form.id, {
          company_name, company_short_name, country, line_type, website, tier, billing_currency, business_unit_id, notes, account_manager_user_id: account_manager_user_id || null,
          client_owner_user_id: client_owner_user_id || null,
          contracting_company_id: contracting_company_id || "",
          ...(status ? { status } : {}),
          payment_terms_days: terms,
          requires_client_timesheet_approval: Boolean(form.requires_client_timesheet_approval),
        });
      } else {
        await createClient({
          company_name: form.company_name,
          line_type: form.line_type,
          country: form.country || null,
          website: form.website,
          billing_currency: form.billing_currency,
          business_unit_id: Number(form.business_unit_id),
          company_short_name: form.company_short_name || null,
          tier: form.tier || null,
          notes: form.notes || null,
          account_manager_user_id: form.account_manager_user_id || null,
          client_owner_user_id: form.client_owner_user_id || null,
          contracting_company_id: form.contracting_company_id || null,
        });
      }
      onSaved();
    } catch (err) {
      setError(err.message || "Failed to save client.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mb-4 rounded-2xl border border-gray-200 bg-gray-50 p-4">
      <div className="mb-3 text-sm font-semibold text-gray-900">
        {mode === "edit" ? "Edit client" : "Add client"}
      </div>
      {error ? <div className="mb-3 text-xs text-rose-700">{error}</div> : null}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Input label="Company Name *" value={form.company_name} onChange={set("company_name")} />
        <Input label="Short Name" value={form.company_short_name || ""} onChange={set("company_short_name")} />
        <Input label="Website" value={form.website || ""} onChange={set("website")} placeholder="e.g. builders.com (optional)" />
        <Select label="Country" value={form.country} onChange={set("country")} options={COUNTRIES} />
        <Select label="Line Type *" value={form.line_type} onChange={set("line_type")} options={LINE_TYPE_OPTIONS} />
        <Select label="Business Unit *" value={form.business_unit_id} onChange={set("business_unit_id")} options={[
          { label: "Select Business Unit", value: "", disabled: true },
          ...businessUnits.map(bu => ({
            label: bu.name,
            value: String(bu.business_unit_id || bu.id)
          }))
        ]} />
        <Select label="Contracting Company" value={form.contracting_company_id || ""} onChange={set("contracting_company_id")} options={[
          { label: companies.length ? "Select company" : "No companies yet (Users & Access Control > Companies)", value: "" },
          ...companies.map(c => ({ label: c.name, value: c.id })),
        ]} />
        <Select label="Tier" value={form.tier} onChange={set("tier")} options={CLIENT_TIERS} />
        <Select label="Billing Currency" value={form.billing_currency} onChange={set("billing_currency")} options={BILLING_CURRENCIES} />
        <Select label="Client Owner" value={form.client_owner_user_id || ""} onChange={set("client_owner_user_id")} options={ownerOptions} />
        <Select label="Account Manager" value={form.account_manager_user_id || ""} onChange={set("account_manager_user_id")} options={userOptions} />
        {mode === "edit" && (
          <Select label="Status" value={form.status || "PROSPECT"} onChange={set("status")} options={CLIENT_STATUSES} />
        )}
        {mode === "edit" && (
          <Input label="Payment terms (days)" type="number" value={String(form.payment_terms_days ?? "")} onChange={set("payment_terms_days")} />
        )}
      </div>
      {mode === "edit" && (
        <label className="mt-3 flex items-center gap-2 text-sm text-gray-800">
          <input
            type="checkbox"
            checked={Boolean(form.requires_client_timesheet_approval)}
            onChange={(e) => set("requires_client_timesheet_approval")(e.target.checked)}
          />
          The client approves its own timesheets before they are invoiced
        </label>
      )}

      {mode === "create" ? (
        <div className="mt-3 text-xs text-gray-500">
          Contacts (Hiring Manager, Timesheet Approver, etc.) and website can be added/updated after creation.
        </div>
      ) : null}

      <div className="mt-3 flex gap-2">
        <Button onClick={handleSave} disabled={saving}>
          {saving ? "Saving…" : "Save"}
        </Button>
        <Button variant="ghost" onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

export default function ClientManagementScreen() {
  const [clients, setClients] = useState([]);
  const [loading, setLoading] = useState(true);
  const [showAdd, setShowAdd] = useState(false);
  const [detailClient, setDetailClient] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [investmentPosition, setInvestmentPosition] = useState(null);
  const [investmentPositionError, setInvestmentPositionError] = useState("");
  const [contacts, setContacts] = useState([]);
  const [contactsLoading, setContactsLoading] = useState(false);
  const [contactsError, setContactsError] = useState("");
  const [businessUnits, setBusinessUnits] = useState([]);
  const [companies, setCompanies] = useState([]);

  const load = async () => {
    setLoading(true);
    try {
      const data = await listClients({ activeOnly: false });
      setClients(data?.clients || []);
    } catch (err) {
      console.error("Failed to load clients:", err);
    } finally {
      setLoading(false);
    }
  };
  useSoftRefresh(load);

  useEffect(() => {
    load();
    // Fetch ALL organization business units for dropdown
    listBusinessUnits()
      .then((res) => {
        setBusinessUnits(res.business_units || res || []);
      })
      .catch((err) => console.error("Failed to load business units:", err));
    apiRequest(COMPANIES_PATH)
      .then((res) => setCompanies(res.data?.delivery_centers || []))
      .catch((err) => console.error("[ClientManagement] Failed to load companies:", err));
  }, []);

  const handleSaved = () => {
    setShowAdd(false);
    load();
  };

  const loadContacts = async (clientId) => {
    setContactsLoading(true);
    setContactsError("");
    try {
      const data = await getClientContacts(clientId);
      setContacts(data?.contacts || []);
    } catch (err) {
      setContactsError(err.message || "Failed to load contacts.");
    } finally {
      setContactsLoading(false);
    }
  };

  const handleRowClick = async (c) => {
    setDetailError("");
    setInvestmentPosition(null);
    setInvestmentPositionError("");
    setContacts([]);
    setContactsError("");
    setDetailClient({ id: c.id, company_name: c.company_name });
    setDetailLoading(true);
    try {
      const full = await getClient(c.id);
      setDetailClient(full);
    } catch (err) {
      setDetailError(err.message || "Failed to load client details.");
    } finally {
      setDetailLoading(false);
    }
    try {
      const position = await getClientInvestmentPosition(c.id);
      setInvestmentPosition(position);
    } catch (err) {
      setInvestmentPositionError(err.message || "Failed to load investment position.");
    }
    loadContacts(c.id);
  };

  // Billing setup changed the client: show the saved values
  const reloadDetail = async (clientId) => {
    try {
      setDetailClient(await getClient(clientId));
    } catch (err) {
      setDetailError(err.message || "Failed to reload client details.");
    }
  };

  const handleCloseDetail = () => {
    setDetailClient(null);
    setInvestmentPosition(null);
    setInvestmentPositionError("");
    setDetailError("");
    setContacts([]);
    setContactsError("");
  };

  const rows = clients.map((c) => ({
    company_name: (
      <button
        type="button"
        onClick={() => handleRowClick(c)}
        className="text-left font-medium text-blue-700 hover:underline"
      >
        {c.company_name}
      </button>
    ),
    business_unit: c.business_unit_name || "—",
    contracting_company: c.contracting_company_name || "—",
    client_owner: c.client_owner_name || "—",
    status: (
      <span className="rounded-full bg-gray-100 px-2 py-0.5 text-xs font-semibold text-gray-700">
        {c.status}
      </span>
    ),
    actions: (
      <Button variant="ghost" onClick={() => handleRowClick(c)} disabled={detailLoading && detailClient?.id === c.id}>
        <Pencil className="h-4 w-4" /> {detailLoading && detailClient?.id === c.id ? "Loading…" : "Edit"}
      </Button>
    ),
  }));

  return (
    <div className="space-y-4 p-6">
      <Card
        subtitle="Add and edit client accounts. The Business Unit defaults to your own and can be changed from the Business Units list."
        icon={<Building2 className="h-4 w-4" />}
        right={
          <Button
            onClick={() => {
              setShowAdd((v) => !v);
            }}
          >
            <Plus className="h-4 w-4" /> Add Client
          </Button>
        }
      >
        {showAdd ? (
          <ClientForm mode="create" onCancel={() => setShowAdd(false)} onSaved={handleSaved} businessUnits={businessUnits} companies={companies} />
        ) : null}

        {loading ? (
          <div className="py-8 text-center text-sm text-gray-500">Loading clients…</div>
        ) : (
          <Table
            columns={[
              { key: "company_name", header: "Company" },
              { key: "business_unit", header: "Business Unit" },
              { key: "contracting_company", header: "Contracting company" },
              { key: "client_owner", header: "Client Owner" },
              { key: "status", header: "Status" },
              { key: "actions", header: "" },
            ]}
            rows={rows}
          />
        )}
      </Card>

      {detailClient ? (
        <ClientDetailModal
          client={detailClient}
          loading={detailLoading}
          error={detailError}
          investmentPosition={investmentPosition}
          investmentPositionError={investmentPositionError}
          contacts={contacts}
          contactsLoading={contactsLoading}
          contactsError={contactsError}
          onContactAdded={() => loadContacts(detailClient.id)}
          onClientChanged={() => { reloadDetail(detailClient.id); load(); }}
          onClose={handleCloseDetail}
          businessUnits={businessUnits}
          companies={companies}
        />
      ) : null}
    </div>
  );
}

function ClientContactsPanel({ clientId, contacts, loading, error, onContactAdded }) {
  const emptyContact = { name: "", email: "", phone: "", role_type: "HIRING_MANAGER" };
  const [showAdd, setShowAdd] = useState(false);
  const [form, setForm] = useState(emptyContact);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");

  const set = (field) => (value) => setForm((f) => ({ ...f, [field]: value }));

  const handleAdd = async () => {
    if (!form.name.trim() || !form.email.trim()) {
      setSaveError("Name and email are required.");
      return;
    }
    setSaving(true);
    setSaveError("");
    try {
      await addClientContact(clientId, {
        name: form.name.trim(), email: form.email.trim(),
        phone: form.phone.trim() || null, role_type: form.role_type,
      });
      setForm(emptyContact);
      setShowAdd(false);
      onContactAdded();
    } catch (err) {
      setSaveError(err.message || "Failed to add contact.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mt-4 border-t pt-4">
      <div className="mb-2 flex items-center justify-between">
        <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-gray-500">
          <Users className="h-3.5 w-3.5" />
          Contacts
        </div>
        <Button variant="ghost" onClick={() => setShowAdd((v) => !v)}>
          <Plus className="h-4 w-4" /> Add Contact
        </Button>
      </div>

      {showAdd ? (
        <div className="mb-3 rounded-xl border border-gray-200 bg-gray-50 p-3">
          {saveError ? <div className="mb-2 text-xs text-rose-700">{saveError}</div> : null}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <Input label="Name *" value={form.name} onChange={set("name")} />
            <Input label="Email *" value={form.email} onChange={set("email")} />
            <Input label="Phone" value={form.phone} onChange={set("phone")} />
            <Select label="Role" value={form.role_type} onChange={set("role_type")} options={CONTACT_ROLE_TYPES} />
          </div>
          <div className="mt-2 flex gap-2">
            <Button onClick={handleAdd} disabled={saving}>{saving ? "Saving…" : "Save Contact"}</Button>
            <Button variant="ghost" onClick={() => setShowAdd(false)} disabled={saving}>Cancel</Button>
          </div>
        </div>
      ) : null}

      {loading ? (
        <div className="text-sm text-gray-400">Loading contacts…</div>
      ) : error ? (
        <div className="text-sm text-rose-700">{error}</div>
      ) : contacts.length === 0 ? (
        <div className="text-sm text-gray-400">No contacts yet.</div>
      ) : (
        <div className="space-y-2">
          {contacts.map((c) => (
            <div key={c.id} className="rounded-xl border border-gray-100 bg-gray-50 p-3">
              <div className="flex items-center justify-between">
                <div className="text-sm font-medium text-gray-900">{c.name}</div>
                <span className="rounded-full bg-gray-200 px-2 py-0.5 text-xs font-semibold text-gray-700">
                  {c.role_type.replace(/_/g, " ")}
                </span>
              </div>
              <div className="mt-0.5 text-xs text-gray-500">
                {c.email}{c.phone ? ` · ${c.phone}` : ""}
              </div>
              {c.details_visible === false ? (
                <div className="mt-0.5 text-xs text-gray-400">
                  Contact details are visible to the account manager, the client owner, the business unit's Partner
                  and the CEO. A message you send to this contact waits for their approval in{" "}
                  <a className="text-orange-600 underline" href="/client-contact-approvals">Client contact approvals</a>.
                </div>
              ) : null}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function ClientDetailModal({
  client, loading, error, investmentPosition, investmentPositionError,
  contacts, contactsLoading, contactsError, onContactAdded, onClientChanged, onClose,
  businessUnits = [], companies = [],
}) {
  const [tab, setTab] = useState("details");
  const [editing, setEditing] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [selectedBU, setSelectedBU] = useState(String(client?.business_unit_id || ""));
  const [selectedAccountManager, setSelectedAccountManager] = useState(String(client?.account_manager_user_id || ""));
  const [buSaving, setBuSaving] = useState(false);
  const [amSaving, setAmSaving] = useState(false);
  const [users, setUsers] = useState([]);

  useEffect(() => {
    // Load users for account manager and client owner dropdowns
    listAccountManagerOptions()
      .then((list) => setUsers(list))
      .catch((err) => console.error("[ClientDetailModal] Failed to load users:", err));
  }, []);

  useEffect(() => {
    setSelectedBU(String(client?.business_unit_id || ""));
    setSelectedAccountManager(String(client?.account_manager_user_id || ""));
    // The modal mounts with a list-row stub before the full record arrives,
    // so re-sync when the saved values land, not only when the id changes.
  }, [client?.id, client?.account_manager_user_id, client?.business_unit_id]);

  const userOptions = useMemo(() => {
    const options = [
      { label: "Select Account Manager", value: "", disabled: true },
      ...(Array.isArray(users) ? users : []).map(u => ({
        label: u.user_name ? `${u.user_name} (${u.user_email})` : u.user_email,
        value: String(u.user_id)
      })),
    ];
    // Keep a saved AM visible even if they are no longer an active user
    const savedId = client?.account_manager_user_id;
    if (savedId && !options.some((o) => o.value === String(savedId))) {
      options.push({ label: client?.account_manager_name || savedId, value: String(savedId) });
    }
    return options;
  }, [users, client?.account_manager_user_id, client?.account_manager_name]);

  const handleBUChange = async (buId) => {
    setSelectedBU(buId);
    if (!client?.id) return;

    setBuSaving(true);
    setSaveError("");
    try {
      await updateClient(client.id, { business_unit_id: buId ? Number(buId) : null });
      onClientChanged();
    } catch (err) {
      console.error("Failed to update business unit:", err);
      setSaveError(`Business unit not saved: ${err.message}`);
      setSelectedBU(String(client.business_unit_id || ""));
    } finally {
      setBuSaving(false);
    }
  };

  const handleAccountManagerChange = async (amId) => {
    setSelectedAccountManager(amId);
    if (!client?.id) return;

    setAmSaving(true);
    setSaveError("");
    try {
      await updateClient(client.id, { account_manager_user_id: amId || null });
      onClientChanged();
    } catch (err) {
      console.error("Failed to update account manager:", err);
      setSaveError(`Account manager not saved: ${err.message}`);
      setSelectedAccountManager(String(client.account_manager_user_id || ""));
    } finally {
      setAmSaving(false);
    }
  };

  const statusColors = {
    "ACTIVE": "bg-emerald-50 text-emerald-700 border-emerald-200",
    "INACTIVE": "bg-gray-50 text-gray-700 border-gray-200",
    "PENDING": "bg-amber-50 text-amber-700 border-amber-200",
  };

  const getStatusBadge = (status) => {
    const colors = statusColors[status] || "bg-gray-50 text-gray-700 border-gray-200";
    return (
      <span className={`inline-flex rounded-full border px-3 py-1 text-sm font-semibold ${colors}`}>
        {status}
      </span>
    );
  };

  const FieldGroup = ({ label, children }) => (
    <div>
      <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-gray-500">{label}</div>
      <div className="space-y-2">{children}</div>
    </div>
  );

  const FieldRow = ({ label, value }) => (
    <div className="flex justify-between gap-4 rounded-lg bg-gray-50 px-4 py-3 hover:bg-gray-100 transition">
      <span className="text-sm text-gray-600">{label}</span>
      <span className="text-sm font-medium text-gray-900">
        {value === undefined || value === null || value === "" ? "—" : String(value)}
      </span>
    </div>
  );

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 p-4" onClick={onClose}>
      <div
        className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-3xl bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="sticky top-0 z-20 border-b border-gray-200 bg-white px-8 py-6 rounded-t-3xl">
          <div className="flex items-start justify-between gap-4">
            <div className="flex-1">
              <div className="flex items-center gap-3 mb-2">
                <Building2 className="h-6 w-6 text-blue-600" />
                <h2 className="text-2xl font-bold text-gray-900">{client.company_name}</h2>
              </div>
              <div className="mt-2">{getStatusBadge(client.status)}</div>
              <div className="mt-4 flex gap-1">
                {[["details", "Details"], ["billing", "Billing setup"], ["work-orders", "Work Orders"], ["history", "History"]].map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => { setTab(key); setEditing(false); }}
                    className={`rounded-lg px-3 py-1.5 text-sm font-semibold ${tab === key ? "bg-gray-900 text-white" : "text-gray-600 hover:bg-gray-100"}`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <div className="flex items-center gap-2">
              {!editing && !loading && !error ? (
                <Button variant="ghost" onClick={() => { setTab("details"); setEditing(true); }}>
                  <Pencil className="h-4 w-4" /> Edit details
                </Button>
              ) : null}
              <button type="button" onClick={onClose} className="text-gray-400 hover:text-gray-600 transition">
                <X className="h-6 w-6" />
              </button>
            </div>
          </div>
        </div>

        {/* Content */}
        <div className="px-8 py-6 space-y-8">
          {loading ? (
            <div className="py-12 text-center text-sm text-gray-500">Loading client details…</div>
          ) : error ? (
            <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">{error}</div>
          ) : editing ? (
            <ClientForm
              mode="edit"
              initial={toFormValues(client)}
              onCancel={() => setEditing(false)}
              onSaved={() => { setEditing(false); onClientChanged(); }}
              businessUnits={businessUnits}
              companies={companies}
            />
          ) : tab === "history" ? (
            <ClientHistoryPanel clientId={client.id} />
          ) : tab === "billing" ? (
            <BillingSetupPanel client={client} contacts={contacts} onClientChanged={onClientChanged} />
          ) : tab === "work-orders" ? (
            <WorkOrdersPanel client={client} />
          ) : (
            <>
              {saveError ? (
                <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">{saveError}</div>
              ) : null}
              {/* Company Details */}
              <FieldGroup label="Company Details">
                <FieldRow label="Short Name" value={client.company_short_name} />
                <FieldRow label="Website" value={client.website} />
                <FieldRow label="Country" value={client.country} />
                <FieldRow label="Line Type" value={lineTypeLabel(client.line_type)} />
                <FieldRow label="Contracting Company" value={client.contracting_company_name} />
                <FieldRow label="Client Owner" value={client.client_owner_name} />
                <div>
                  <label className="mb-2 text-xs font-semibold uppercase tracking-wide text-gray-500">Business Unit</label>
                  <Select
                    value={selectedBU}
                    onChange={handleBUChange}
                    options={[
                      { label: "Select Business Unit", value: "", disabled: true },
                      ...businessUnits.map((bu) => ({
                        label: bu.name,
                        value: String(bu.business_unit_id || bu.id),
                      })),
                    ]}
                    disabled={buSaving}
                  />
                  {buSaving && <div className="mt-1 text-xs text-gray-500">Saving...</div>}
                </div>
                <div>
                  <label className="mb-2 text-xs font-semibold uppercase tracking-wide text-gray-500">Account Manager</label>
                  <Select
                    value={selectedAccountManager}
                    onChange={handleAccountManagerChange}
                    options={userOptions}
                    disabled={amSaving}
                  />
                  {amSaving && <div className="mt-1 text-xs text-gray-500">Saving...</div>}
                </div>
              </FieldGroup>

              {/* Billing & Contract */}
              <FieldGroup label="Billing & Contract">
                <FieldRow label="Tier" value={client.tier} />
                <FieldRow label="Billing Currency" value={client.billing_currency} />
                <FieldRow label="Payment Terms (days)" value={client.payment_terms_days} />
                <FieldRow label="Client approves timesheets" value={client.requires_client_timesheet_approval ? "Yes" : "No"} />
                <FieldRow label="Billing Address" value={client.billing_address} />
                <FieldRow label="Contract Start" value={client.contract_start_date} />
                <FieldRow label="Contract End" value={client.contract_end_date} />
                <FieldRow label="NDA Signed" value={client.nda_signed === undefined ? undefined : client.nda_signed ? "Yes" : "No"} />
              </FieldGroup>

              {/* Notes */}
              {client.notes && (
                <FieldGroup label="Notes">
                  <div className="rounded-lg border border-gray-200 bg-gray-50 px-4 py-3">
                    <p className="text-sm text-gray-700 whitespace-pre-wrap">{client.notes}</p>
                  </div>
                </FieldGroup>
              )}

              {/* Investment Position */}
              {!investmentPositionError && investmentPosition && (
                <FieldGroup label="Investment Position">
                  <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
                    <div className="rounded-lg border border-gray-200 bg-gradient-to-br from-blue-50 to-blue-100/50 px-4 py-4 hover:from-blue-100">
                      <div className="text-xs font-semibold text-blue-600">Total Expense</div>
                      <div className="mt-2 text-lg font-bold text-gray-900">{formatUsdCents(investmentPosition.total_expense_usd_cents)}</div>
                    </div>
                    <div className="rounded-lg border border-gray-200 bg-gradient-to-br from-emerald-50 to-emerald-100/50 px-4 py-4 hover:from-emerald-100">
                      <div className="text-xs font-semibold text-emerald-600">Total Revenue</div>
                      <div className="mt-2 text-lg font-bold text-gray-900">{formatUsdCents(investmentPosition.total_revenue_usd_cents)}</div>
                    </div>
                    <div className={`rounded-lg border px-4 py-4 ${investmentPosition.net_position_usd_cents < 0 ? "border-rose-200 bg-gradient-to-br from-rose-50 to-rose-100/50 hover:from-rose-100" : "border-green-200 bg-gradient-to-br from-green-50 to-green-100/50 hover:from-green-100"}`}>
                      <div className={`text-xs font-semibold ${investmentPosition.net_position_usd_cents < 0 ? "text-rose-600" : "text-green-600"}`}>Net Position</div>
                      <div className={`mt-2 text-lg font-bold ${investmentPosition.net_position_usd_cents < 0 ? "text-rose-700" : "text-green-700"}`}>{formatUsdCents(investmentPosition.net_position_usd_cents)}</div>
                    </div>
                    <div className="rounded-lg border border-gray-200 bg-gradient-to-br from-purple-50 to-purple-100/50 px-4 py-4 hover:from-purple-100">
                      <div className="text-xs font-semibold text-purple-600">Breakeven Date</div>
                      <div className="mt-2 text-lg font-bold text-gray-900">{investmentPosition.breakeven_date || "—"}</div>
                    </div>
                    <div className="rounded-lg border border-gray-200 bg-gradient-to-br from-orange-50 to-orange-100/50 px-4 py-4 hover:from-orange-100">
                      <div className="text-xs font-semibold text-orange-600">Expense Records</div>
                      <div className="mt-2 text-lg font-bold text-gray-900">{investmentPosition.expense_count}</div>
                    </div>
                  </div>
                </FieldGroup>
              )}
              {investmentPositionError && (
                <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">{investmentPositionError}</div>
              )}

              {/* Contacts */}
              {!loading && !error ? (
                <div>
                  <div className="mb-4 flex items-center justify-between">
                    <div className="text-xs font-semibold uppercase tracking-wide text-gray-500">Contacts</div>
                  </div>
                  <ClientContactsPanel
                    clientId={client.id}
                    contacts={contacts}
                    loading={contactsLoading}
                    error={contactsError}
                    onContactAdded={onContactAdded}
                  />
                </div>
              ) : null}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

const EMAIL_TONE = {
  OUT: "border-blue-200 bg-blue-50",
  IN: "border-emerald-200 bg-emerald-50",
  TEAM: "border-gray-200 bg-gray-50",
};

// Every change to the client (who, when, old -> new) and every email about it, newest first
const today = () => new Date().toISOString().slice(0, 10);
const emptyStep = { title: "", owner_user_id: "", due_date: "" };

// What the meeting got us and where we are heading next: next steps become tasks for their owners
function MeetingUpdateForm({ clientId, onSaved, onCancel }) {
  const [form, setForm] = useState({ meeting_date: today(), attendees: "", summary: "", decisions: "" });
  const [steps, setSteps] = useState([{ ...emptyStep }]);
  const [users, setUsers] = useState([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const set = (field) => (value) => setForm((f) => ({ ...f, [field]: value }));
  const setStep = (index, field) => (value) => setSteps((all) => all.map((s, i) => (i === index ? { ...s, [field]: value } : s)));

  useEffect(() => {
    listAccountManagerOptions()
      .then((list) => setUsers(Array.isArray(list) ? list : []))
      .catch((err) => {
        console.error("[MeetingUpdate] Failed to load users:", err);
        setError(`Could not load the people list: ${err.message}`);
      });
  }, []);

  const save = async () => {
    setError("");
    const nextSteps = steps.filter((s) => s.title.trim());
    if (!form.summary.trim()) {
      setError("Say what was discussed.");
      return;
    }
    if (nextSteps.some((s) => !s.owner_user_id)) {
      setError("Every next step needs an owner.");
      return;
    }
    setSaving(true);
    try {
      await createClientUpdate(clientId, {
        ...form,
        next_steps: nextSteps.map((s) => ({ title: s.title, owner_user_id: s.owner_user_id, due_date: s.due_date || null })),
      });
      onSaved();
    } catch (err) {
      setError(err.message || "Could not save the update.");
    } finally {
      setSaving(false);
    }
  };

  const owners = [{ label: "Owner", value: "", disabled: true },
    ...users.map((u) => ({ label: u.user_name || u.user_email, value: String(u.user_id) }))];

  return (
    <div className="space-y-2 rounded-xl border border-gray-200 bg-gray-50 p-3">
      {error ? <div className="text-xs text-rose-700">{error}</div> : null}
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        <Input label="Meeting date" type="date" value={form.meeting_date} onChange={set("meeting_date")} />
        <Input label="Who was there" value={form.attendees} onChange={set("attendees")} placeholder="CIO, Head of Billing" />
      </div>
      <Input label="What was discussed *" value={form.summary} onChange={set("summary")}
        placeholder="They want to start a BillingCenter inception" />
      <Input label="What was agreed" value={form.decisions} onChange={set("decisions")}
        placeholder="We staff a BC developer and a BC business analyst" />
      <div className="text-xs font-semibold uppercase text-gray-500">Next steps</div>
      {steps.map((step, index) => (
        <div key={index} className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          <Input label="To do" value={step.title} onChange={setStep(index, "title")} placeholder="Send the inception proposal" />
          <Select label="Owner" value={step.owner_user_id} onChange={setStep(index, "owner_user_id")} options={owners} />
          <Input label="Due" type="date" value={step.due_date} onChange={setStep(index, "due_date")} />
        </div>
      ))}
      <Button variant="ghost" onClick={() => setSteps((all) => [...all, { ...emptyStep }])}>
        <Plus className="h-4 w-4" /> Another next step
      </Button>
      <div className="text-[11px] text-gray-500">
        For roles the client will need, open the client's opportunity and add them under Upcoming roles:
        recruiting starts at once.
      </div>
      <div className="flex gap-2">
        <Button onClick={save} disabled={saving}>{saving ? "Saving…" : "Save update"}</Button>
        <Button variant="ghost" onClick={onCancel} disabled={saving}>Cancel</Button>
      </div>
    </div>
  );
}

function ClientHistoryPanel({ clientId }) {
  const [history, setHistory] = useState(null);
  const [error, setError] = useState("");
  const [adding, setAdding] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setHistory(null);
    setError("");
    getClientHistory(clientId)
      .then((data) => { if (!cancelled) setHistory(data); })
      .catch((err) => {
        console.error("[ClientHistory] Failed to load history:", err);
        if (!cancelled) setError(`Could not load history: ${err.message}`);
      });
    return () => { cancelled = true; };
  }, [clientId, reloadKey]);

  if (error) return <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">{error}</div>;
  if (!history) return <div className="py-8 text-center text-sm text-gray-500">Loading history…</div>;

  return (
    <div className="space-y-3">
      {adding ? (
        <MeetingUpdateForm clientId={clientId} onCancel={() => setAdding(false)}
          onSaved={() => { setAdding(false); setReloadKey((k) => k + 1); }} />
      ) : (
        <Button onClick={() => setAdding(true)}><Plus className="h-4 w-4" /> Add meeting update</Button>
      )}
      <div className="rounded-lg border border-gray-200 bg-gray-50 px-4 py-3 text-xs text-gray-600">
        To log an email you send to this client, put <span className="font-semibold">{history.logging_mailbox}</span> on CC or BCC.
        Emails from the client's contacts, or anyone at the client's website domain, to that mailbox are logged too.
      </div>
      {history.entries.length === 0 ? (
        <div className="py-6 text-center text-sm text-gray-400">No history yet.</div>
      ) : history.entries.map((entry, idx) => (
        <div key={`${entry.kind}-${entry.at}-${idx}`}
          className={`rounded-xl border px-4 py-3 ${entry.kind === "EMAIL" ? EMAIL_TONE[entry.direction] || "" : entry.kind === "UPDATE" ? "border-amber-200 bg-amber-50" : "border-gray-200 bg-white"}`}>
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div className="text-sm font-semibold text-gray-900">{entry.title}</div>
            <div className="text-xs text-gray-500">
              {new Date(entry.at).toLocaleString()}{entry.by ? ` · ${entry.by}` : ""}
            </div>
          </div>
          {entry.lines.map((line) => <div key={line} className="mt-1 text-sm text-gray-700">{line}</div>)}
          {entry.kind === "EMAIL" ? (
            <div className="mt-1 space-y-0.5 text-xs text-gray-600">
              {entry.from_address ? <div>From: {entry.from_address}</div> : null}
              {entry.to_addresses ? <div>To: {entry.to_addresses}</div> : null}
              {entry.cc_addresses ? <div>Cc: {entry.cc_addresses}</div> : null}
              {entry.snippet ? <div className="mt-1 line-clamp-3 whitespace-pre-wrap text-gray-700">{entry.snippet}</div> : null}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}
