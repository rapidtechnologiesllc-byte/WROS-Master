// S-237/HRMS-0208 Opportunity Pipeline (Kanban) + S-236 create form.
// Doc calls for drag-and-drop; this app has no drag-and-drop library
// anywhere else, so stage moves happen via a per-card "Move to" select
// instead -- same end result (opportunities.stage updates, logged via
// the transition endpoint) without a new UI dependency.
//
// 2026-08-06: wired 3 previously-orphaned wrappers (working backend +
// api/ function, never imported by any screen):
//  - listOpportunities (GET /opportunities) as a flat, filterable List
//    view alongside the Kanban -- the Kanban (getPipeline) already
//    shows every opportunity grouped by stage, so this isn't a new
//    dataset, it's a sortable/filterable table cut of the same data
//    (filter by stage or by client), which the board can't do.
//  - getOpportunityRevenueRollup (GET /opportunities/:id/revenue-rollup)
//    on a new click-through detail panel (no detail view existed at
//    all before -- Kanban cards and list rows were dead ends).
//  - createRoleDemandFromOpportunity (POST /opportunities/:id/role-demand)
//    as a "Create Role Demand" form inside that same detail panel,
//    shown once the contract is signed (CONTRACT / ACTIVE).
import { useEffect, useMemo, useState, useCallback } from "react";
import { TrendingUp, Plus, LayoutGrid, List as ListIcon, X } from "lucide-react";
import { Card, Button, Input, Select, Table } from "../components/ui";
import { listClients, createClient } from "../services/api/clients";
import {
  getPipeline,
  listOpportunities,
  createOpportunity,
  transitionOpportunityStage,
  getStageRules,
  getOpportunityRevenueRollup,
  createRoleDemandFromOpportunity,
  listEligibleOpportunityOwners,
  listClientOwners, createUpcomingRole, listUpcomingRoles,
} from "../services/api/opportunities";
import { useSoftRefresh } from "../utils/softRefresh";

// Stage-based win probability -- mirrors app.services.opportunity_service.
// STAGE_PROBABILITY. Display-only: the server is the source of truth and
// computes/stores the real value on create/transition; this just lets the
// create form show what will be assigned instead of a manual input.
const STAGE_PROBABILITY_PREVIEW = {
  QUALIFICATION: 10, PROSPECT: 25, PROPOSAL: 50,
  NEGOTIATION: 75, CONTRACT: 100, ACTIVE: 100, LOST: 0,
};

// Shared with backend PIPELINE_STATUSES - single source of truth
// Must match app/models/opportunity.py and app/models/client.py

const formatUsdCents = (cents) =>
  cents == null
    ? "—"
    : `$${(cents / 100).toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 })}`;

const emptyRole = {
  title: "", description: "", skills: "", client_description: "", positions: "1", work_location: "REMOTE",
  location: "", employment_type: "FULLTIME", min_experience_years: "", target_start: "", likelihood_pct: "",
  auto_outreach: true,
};

// What is missing from a role before it can open its job, or "" (the server checks the same)
const roleProblem = (form) => {
  const skills = form.skills.split(",").map((s) => s.trim()).filter(Boolean);
  if (!form.title.trim() || !form.description.trim() || !skills.length || !form.client_description.trim()) {
    return "Role, what the work is, skills and how candidates hear the client described are required.";
  }
  return "";
};

const rolePayload = (form) => ({
  title: form.title, description: form.description,
  skills: form.skills.split(",").map((s) => s.trim()).filter(Boolean), client_description: form.client_description,
  positions: parseInt(form.positions || "1", 10), work_location: form.work_location, location: form.location,
  employment_type: form.employment_type,
  min_experience_years: form.min_experience_years === "" ? null : parseFloat(form.min_experience_years),
  target_start: form.target_start || null,
  likelihood_pct: form.likelihood_pct === "" ? null : parseInt(form.likelihood_pct, 10),
  auto_outreach: form.auto_outreach,
});

// The role a piece of work needs: the same fields for a new opportunity and for adding a role later
function RoleFields({ form, set }) {
  return (
    <>
      <Input label="Role" value={form.title} onChange={set("title")} placeholder="BillingCenter Developer" />
      <Input label="What the work is" value={form.description} onChange={set("description")}
        placeholder="Configure and extend BillingCenter for an inception" />
      <Input label="Skills (comma separated)" value={form.skills} onChange={set("skills")}
        placeholder="Guidewire BillingCenter, Gosu" />
      <Input label="How candidates hear the client described" value={form.client_description}
        onChange={set("client_description")} placeholder="a mid-size P&C carrier" />
      <div className="grid grid-cols-2 gap-2">
        <Input label="Positions" type="number" value={form.positions} onChange={set("positions")} />
        <Input label="Min experience (yrs)" type="number" value={form.min_experience_years} onChange={set("min_experience_years")} />
        <Select label="Work location" value={form.work_location} onChange={set("work_location")} options={["REMOTE", "HYBRID", "ONSITE"]} />
        <Input label="Location" value={form.location} onChange={set("location")} placeholder="needed unless remote" />
        <Select label="Employment" value={form.employment_type} onChange={set("employment_type")} options={["FULLTIME", "CONTRACT"]} />
        <Input label="Expected start" type="date" value={form.target_start} onChange={set("target_start")} />
        <Input label="Likelihood (%)" type="number" value={form.likelihood_pct} onChange={set("likelihood_pct")} />
      </div>
      <label className="flex items-center gap-2 text-xs text-gray-700">
        <input type="checkbox" checked={form.auto_outreach}
          onChange={(e) => set("auto_outreach")(e.target.checked)} />
        Email matched candidates automatically
      </label>
    </>
  );
}

function CreateOpportunityForm({ clients, onCancel, onCreated, reloadClients }) {
  // Every opportunity is recorded with the role it needs, so recruiting starts the day it is recorded (CEO 2026-11-09)
  const [role, setRole] = useState(emptyRole);
  const setRoleField = (field) => (value) => setRole((r) => ({ ...r, [field]: value }));
  const [clientId, setClientId] = useState("");
  const [revenueValue, setRevenueValue] = useState("");
  const [accountManagerId, setAccountManagerId] = useState(""); // Account manager
  const [clientOwnerId, setClientOwnerId] = useState(""); // Client owner (from users list)
  const [expectedCloseDate, setExpectedCloseDate] = useState("");
  const [service, setService] = useState("");
  const [module, setModule] = useState("");
  const [clientType, setClientType] = useState("");
  const [pricingModel, setPricingModel] = useState("");
  const [users, setUsers] = useState([]);
  const [clientOwners, setClientOwners] = useState([]);
  const [loadingUsers, setLoadingUsers] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [addingClient, setAddingClient] = useState(false);
  const [newClientWebsite, setNewClientWebsite] = useState("");

  const serviceOptions = [
    "Consulting & Advisory",
    "System Integration",
    "System Implementation & Managed Services",
    "QA & Testing",
    "Data Migration",
    "Cloud Migration",
    "Analytics and Insights",
    "Digital Experiences",
    "Staff Augmentation",
    "Others",
  ];

  const moduleOptions = [
    "PolicyCenter",
    "ClaimsCenter",
    "BillingCenter",
    "InsuranceSuite",
    "InsuranceNow",
    "PricingCenter",
    "UnderwritingCenter",
    "Jutro Digital",
    "Data and Analytics",
    "ProNavigator",
    "Guidewire Marketplace accelerators",
    "Others",
  ];

  const clientTypeOptions = [
    "Personal lines",
    "Commercial lines",
    "Specialty lines",
    "Others",
  ];

  const pricingModelOptions = [
    "FTE-based",
    "Transaction-based",
    "Per policy",
    "Outcome based/profit and risk sharing",
    "Rebadge of Carrier FTEs",
    "Monetization of Carrier Assets",
    "Time and Material (T&M)",
    "Fixed Bid",
    "As-a-Service/Managed service",
    "Service-as-a-software",
    "Others",
  ];

  useEffect(() => {
    const loadUsers = async () => {
      try {
        setLoadingUsers(true);
        // 2026-08-12 -- Avinash: Owner dropdown should only list people
        // with actual access to Opportunity Pipeline (revenue.view),
        // not the entire employee roster. Also fixes the earlier
        // "undefined undefined" bug (Opportunity.owner_employee_id is a
        // real FK to employees.id, not users.UserID).
        const employeeList = await listEligibleOpportunityOwners();
        setUsers(employeeList || []);

        // Default the owner to the person recording the opportunity, when they are an employee
        const me = (employeeList || []).find((e) => e.is_current_user);
        if (me) setAccountManagerId((prev) => prev || String(me.id));
      } catch (err) {
        console.error("Failed to load employees:", err);
      } finally {
        setLoadingUsers(false);
      }
    };
    loadUsers();
  }, []);

  useEffect(() => {
    const loadClientOwners = async () => {
      try {
        const owners = await listClientOwners();
        setClientOwners(owners || []);
        const me = (owners || []).find((u) => u.is_current_user);
        if (me) setClientOwnerId((prev) => prev || me.id);
      } catch (err) {
        console.error("Failed to load client owners:", err);
        setError(`Could not load client owners: ${err.message}`);
      }
    };
    loadClientOwners();
  }, []);

  // A client's own Client Owner is the default Client Owner of its opportunities (when they may sell)
  useEffect(() => {
    const ownerId = clients.find((c) => c.id === clientId)?.client_owner_user_id;
    if (ownerId && clientOwners.some((u) => u.id === ownerId)) setClientOwnerId(ownerId);
  }, [clientId, clients, clientOwners]);

  const handleAddClient = async () => {
    if (!newClientWebsite.trim()) {
      setError("Website is required to create a prospect client.");
      return;
    }
    try {
      const created = await createClient({
        company_name: newClientWebsite.trim(),
        website: newClientWebsite.trim(),
        line_type: "SPECIALITY",
        billing_currency: "USD",
      });
      await reloadClients();
      setClientId(created.id);
      setAddingClient(false);
      setNewClientWebsite("");
      setError("");
    } catch (err) {
      setError(err.message || "Failed to add prospect client.");
    }
  };

  const handleSave = async () => {
    if (!clientId) {
      setError("Client is required.");
      return;
    }
    if (!clientOwnerId) {
      setError("Client Owner is required.");
      return;
    }
    if (!service) {
      setError("Service is required.");
      return;
    }
    if (!module) {
      setError("Guidewire Module is required.");
      return;
    }
    if (!clientType) {
      setError("Client Type is required.");
      return;
    }
    if (!pricingModel) {
      setError("Pricing Model is required.");
      return;
    }
    const usdCents = Math.round(parseFloat(revenueValue || "0") * 100);
    if (!usdCents || usdCents <= 0) {
      setError("Revenue value must be a positive number.");
      return;
    }
    const missing = roleProblem(role);
    if (missing) {
      setError(`The role this opportunity needs: ${missing}`);
      return;
    }
    setSaving(true);
    setError("");
    try {
      await createOpportunity({
        client_id: clientId,
        revenue_value_usd_cents: usdCents,
        owner_employee_id: accountManagerId || null,
        client_owner_id: clientOwnerId || null,
        expected_close_date: expectedCloseDate || null,
        stage: "QUALIFICATION",
        service: service,
        guidewire_module: module,
        client_type: clientType,
        pricing_model: pricingModel,
        role: rolePayload(role),
      });
      onCreated();
    } catch (err) {
      setError(err.message || "Failed to create opportunity.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mb-4 rounded-2xl border border-gray-200 bg-gray-50 p-4">
      <div className="mb-3 text-sm font-semibold text-gray-900">New opportunity</div>
      {error ? <div className="mb-3 text-xs text-rose-700">{error}</div> : null}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div>
          <Select
            label="Client"
            value={clientId}
            onChange={setClientId}
            options={[
              { label: "Select client", value: "", disabled: true },
              ...clients.map((c) => ({ label: c.company_name, value: c.id })),
            ]}
          />
          {addingClient ? (
            <div className="mt-1 flex gap-1">
              <input
                className="w-full rounded-lg border px-2 py-1 text-xs"
                placeholder="Website (e.g. acme.com)"
                value={newClientWebsite}
                onChange={(e) => setNewClientWebsite(e.target.value)}
              />
              <Button variant="secondary" onClick={handleAddClient}>Add</Button>
            </div>
          ) : (
            <button
              type="button"
              className="mt-1 text-xs font-semibold text-bx-orange"
              onClick={() => setAddingClient(true)}
            >
              + New prospect
            </button>
          )}
        </div>
        <Select
          label="Account Manager"
          value={accountManagerId}
          onChange={setAccountManagerId}
          options={[
            { label: users.length ? "No account manager" : "No employees with pipeline access", value: "" },
            ...users.map((u) => ({ label: `${u.first_name} ${u.last_name}`, value: u.id })),
          ]}
          disabled={loadingUsers}
        />
        <Input label="Revenue Value (USD)" value={revenueValue} onChange={setRevenueValue} placeholder="500000" />
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 mt-3">
        <Select
          label="Client Owner *"
          value={clientOwnerId}
          onChange={setClientOwnerId}
          options={[
            { label: "Select client owner", value: "", disabled: true },
            ...clientOwners.map((u) => ({ label: u.name, value: u.id })),
          ]}
          disabled={loadingUsers}
        />
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 mt-3">
        <Input
          label="Expected Close Date"
          type="date"
          value={expectedCloseDate}
          onChange={setExpectedCloseDate}
        />
        <div>
          <div className="mb-1 text-xs font-semibold text-gray-700">Win Probability</div>
          <div className="rounded-xl border bg-gray-100 px-3 py-2 text-sm text-gray-600">
            {STAGE_PROBABILITY_PREVIEW.QUALIFICATION}%
          </div>
          <div className="mt-1 text-[11px] text-gray-500">
            System-generated from stage — updates automatically as this opportunity moves through the pipeline.
          </div>
        </div>
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 mt-3">
        <Select
          label="Service"
          value={service}
          onChange={setService}
          options={[
            { label: "Select service", value: "", disabled: true },
            ...serviceOptions.map((s) => ({ label: s, value: s })),
          ]}
        />
        <Select
          label="Guidewire Module"
          value={module}
          onChange={setModule}
          options={[
            { label: "Select module", value: "", disabled: true },
            ...moduleOptions.map((m) => ({ label: m, value: m })),
          ]}
        />
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 mt-3">
        <Select
          label="Client Type"
          value={clientType}
          onChange={setClientType}
          options={[
            { label: "Select client type", value: "", disabled: true },
            ...clientTypeOptions.map((ct) => ({ label: ct, value: ct })),
          ]}
        />
        <Select
          label="Pricing Model"
          value={pricingModel}
          onChange={setPricingModel}
          options={[
            { label: "Select pricing model", value: "", disabled: true },
            ...pricingModelOptions.map((pm) => ({ label: pm, value: pm })),
          ]}
        />
      </div>
      <div className="mt-4 space-y-2 rounded-xl border border-gray-200 bg-white p-3">
        <div className="text-sm font-semibold text-gray-900">The role it needs *</div>
        <div className="text-[11px] text-gray-500">
          Creating the opportunity opens this job and starts recruiting at once; add more roles later from the opportunity.
        </div>
        <RoleFields form={role} set={setRoleField} />
      </div>
      <div className="mt-3 flex gap-2">
        <Button onClick={handleSave} disabled={saving}>
          {saving ? "Saving…" : "Create and start recruiting"}
        </Button>
        <Button variant="ghost" onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

// Where each stage may move next and which stages are won, as the server enforces them
function useStageRules() {
  const [rules, setRules] = useState({ stages: [], transitions: {}, won: [] });
  const [rulesError, setRulesError] = useState("");
  useEffect(() => {
    getStageRules()
      .then((r) => setRules(r || { stages: [], transitions: {}, won: [] }))
      .catch((err) => {
        console.error("[OpportunityPipeline] stage rules failed:", err);
        setRulesError(`Could not load stage rules: ${err.message}`);
      });
  }, []);
  return { ...rules, rulesError };
}

function OpportunityCard({ opportunity, onMoved, onOpenDetail }) {
  const { transitions, rulesError } = useStageRules();
  const [moving, setMoving] = useState(false);
  const [moveError, setMoveError] = useState("");
  const [dragActive, setDragActive] = useState(false);

  const handleMove = async (newStage) => {
    if (!newStage || newStage === opportunity.stage) return;
    setMoving(true);
    setMoveError("");
    try {
      await transitionOpportunityStage(opportunity.id, { new_stage: newStage });
      onMoved();
    } catch (err) {
      setMoveError(err.message || "Could not move opportunity.");
    } finally {
      setMoving(false);
    }
  };

  const handleDragStart = (e) => {
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("opportunityId", opportunity.id);
    e.dataTransfer.setData("opportunityStage", opportunity.stage);
  };

  const nextStages = transitions[opportunity.stage] || [];

  return (
    <div
      className={`mb-2 cursor-grab rounded-xl border border-gray-200 bg-white p-3 shadow-sm transition ${
        dragActive ? "border-bx-orange bg-orange-50" : "hover:border-gray-400"
      }`}
      draggable
      onDragStart={handleDragStart}
      onDragEnter={() => setDragActive(true)}
      onDragLeave={() => setDragActive(false)}
      onClick={() => onOpenDetail(opportunity)}
    >
      <div className="text-sm font-semibold text-gray-900">{opportunity.client_name}</div>
      <div className="mt-1 text-xs text-gray-600">
        {formatUsdCents(opportunity.revenue_value_usd_cents)} · {opportunity.probability_pct}% ·{" "}
        {formatUsdCents(opportunity.weighted_forecast_usd_cents)} weighted
      </div>
      {opportunity.owner_name ? (
        <div className="mt-1 text-xs text-gray-500">Owner: {opportunity.owner_name}</div>
      ) : null}
      {opportunity.expected_close_date ? (
        <div className="mt-1 text-xs text-gray-500">Close: {opportunity.expected_close_date}</div>
      ) : null}
      {opportunity.job_count === 0 && opportunity.stage !== "LOST" ? (
        <div className="mt-1 rounded-lg border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] text-amber-800">
          No role yet: open it and add the role it needs before it can move on.
        </div>
      ) : null}
      {moveError ? (
        <div className="mt-1 rounded-lg border border-rose-200 bg-rose-50 px-2 py-1 text-[11px] text-rose-700">
          {moveError}
        </div>
      ) : null}
      {rulesError ? <div className="mt-1 text-[11px] text-rose-700">{rulesError}</div> : null}
      {nextStages.length ? (
        <select
          className="mt-2 w-full rounded-lg border bg-white px-2 py-1 text-xs"
          value=""
          disabled={moving}
          onClick={(e) => e.stopPropagation()}
          onChange={(e) => handleMove(e.target.value)}
        >
          <option value="" disabled>
            Move to…
          </option>
          {nextStages.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      ) : null}
    </div>
  );
}

// Click-through detail panel for a single opportunity -- previously no
// such view existed anywhere (Kanban cards and list rows were dead
// ends). Surfaces the revenue rollup (GET .../revenue-rollup) and, once
// WON, a form to spin up the role demand (POST .../role-demand).
const OUTREACH_TONE = { SENT: "text-emerald-700", QUEUED: "text-blue-700", SKIPPED: "text-gray-500", FAILED: "text-rose-700" };

// Roles the client is about to need, raised before the contract (CEO 2026-11-02: hiring takes 60-90
// days). Saving one opens a potential job and starts recruiting at once; Thunder writes to each
// matched candidate personally and never names the client.
function UpcomingRolesSection({ opportunityId }) {
  const [roles, setRoles] = useState(null);
  const [error, setError] = useState("");
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState(emptyRole);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const set = (field) => (value) => setForm((f) => ({ ...f, [field]: value }));

  useEffect(() => {
    let cancelled = false;
    listUpcomingRoles(opportunityId)
      .then((data) => { if (!cancelled) setRoles(data.roles || []); })
      .catch((err) => {
        console.error("[UpcomingRoles] Failed to load upcoming roles:", err);
        if (!cancelled) setError(`Could not load upcoming roles: ${err.message}`);
      });
    return () => { cancelled = true; };
  }, [opportunityId]);

  const save = async () => {
    setFormError("");
    const missing = roleProblem(form);
    if (missing) {
      setFormError(missing);
      return;
    }
    setSaving(true);
    try {
      const data = await createUpcomingRole(opportunityId, rolePayload(form));
      setRoles(data.roles || []);
      setForm(emptyRole);
      setAdding(false);
    } catch (err) {
      setFormError(err.message || "Could not save the role.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mt-4">
      <div className="mb-1 flex items-center justify-between">
        <div className="text-xs font-semibold uppercase text-gray-500">Upcoming roles</div>
        {!adding ? <Button variant="ghost" onClick={() => setAdding(true)}><Plus className="h-4 w-4" /> Add role</Button> : null}
      </div>
      <div className="mb-2 text-[11px] text-gray-500">
        Roles the client is about to need. Saving one opens the job now and starts recruiting; matched
        candidates get a personal email that never names the client.
      </div>
      {error ? <div className="text-xs text-rose-700">{error}</div> : null}
      {adding ? (
        <div className="mb-3 space-y-2 rounded-xl border border-gray-200 bg-gray-50 p-3">
          {formError ? <div className="text-xs text-rose-700">{formError}</div> : null}
          <RoleFields form={form} set={set} />
          <div className="flex gap-2">
            <Button onClick={save} disabled={saving}>{saving ? "Opening the job…" : "Save and start recruiting"}</Button>
            <Button variant="ghost" onClick={() => { setAdding(false); setFormError(""); }} disabled={saving}>Cancel</Button>
          </div>
        </div>
      ) : null}
      {roles === null && !error ? <div className="text-xs text-gray-500">Loading…</div> : null}
      {roles && roles.length === 0 && !adding ? <div className="text-xs text-gray-400">No upcoming roles yet.</div> : null}
      <div className="space-y-2">
        {(roles || []).map((role) => (
          <div key={role.job_id} className="rounded-xl border bg-white p-3 text-xs text-gray-700">
            <div className="flex items-baseline justify-between gap-2">
              <span className="font-semibold text-gray-900">{role.title} × {role.positions}</span>
              <span className="text-gray-500">{role.confirmation_status === "POTENTIAL" ? "Potential" : "Confirmed"}{role.likelihood_pct != null ? ` · ${role.likelihood_pct}%` : ""}</span>
            </div>
            <div className="mt-0.5 text-gray-500">
              {role.skills.join(", ")}{role.target_start ? ` · start ${role.target_start}` : ""} · shown as "{role.client_description}"
            </div>
            <div className="mt-1">
              {role.outreach.length === 0
                ? (role.auto_outreach ? "Ranking candidates; personal emails go out as matches are found." : "Automatic emails are off.")
                : `${role.outreach.filter((o) => o.status === "SENT").length} emailed, ${role.outreach.filter((o) => o.status === "QUEUED").length} queued, ${role.outreach.filter((o) => o.status === "SKIPPED").length} skipped`}
            </div>
            {role.outreach.slice(0, 8).map((o) => (
              <div key={o.candidate_id} className="mt-1 border-t pt-1">
                <span className="font-medium text-gray-900">{o.candidate_name}</span>{" "}
                <span className={OUTREACH_TONE[o.status] || "text-gray-500"}>{o.status.toLowerCase()}</span>
                {o.why_fit ? <span className="text-gray-500"> · {o.why_fit}</span> : null}
                {o.note ? <span className="text-gray-400"> · {o.note}</span> : null}
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

function OpportunityDetailPanel({ opportunity, onClose, onRoleDemandCreated }) {
  const { won } = useStageRules();
  const [rollup, setRollup] = useState(null);
  const [rollupLoading, setRollupLoading] = useState(true);
  const [rollupError, setRollupError] = useState("");

  const [form, setForm] = useState({
    job_title: "",
    required_skills: "",
    min_experience_years: "",
    work_location: "",
    quantity: "1",
    duration_hours: "",
    billing_rate_usd_cents: "",
  });
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const [created, setCreated] = useState(null);

  useEffect(() => {
    let cancelled = false;
    setRollupLoading(true);
    setRollupError("");
    getOpportunityRevenueRollup(opportunity.id)
      .then((data) => {
        if (!cancelled) setRollup(data);
      })
      .catch((err) => {
        if (!cancelled) setRollupError(err.message || "Failed to load revenue rollup.");
      })
      .finally(() => {
        if (!cancelled) setRollupLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [opportunity.id]);

  const set = (field) => (value) => setForm((f) => ({ ...f, [field]: value }));

  // S-240: Real-time revenue potential calculation (billing_rate * duration_hours * quantity)
  const revenuePotentialUsdCents = useMemo(() => {
    const rate = Math.round(parseFloat(form.billing_rate_usd_cents || "0") * 100);
    const duration = parseInt(form.duration_hours || "0", 10);
    const qty = parseInt(form.quantity || "1", 10);
    if (!rate || !duration || !qty) return null;
    return rate * duration * qty;
  }, [form.billing_rate_usd_cents, form.duration_hours, form.quantity]);

  const handleCreateRoleDemand = async () => {
    setFormError("");
    if (!form.job_title.trim() || !form.required_skills.trim() || !form.work_location.trim()) {
      setFormError("Job title, required skills, and work location are required.");
      return;
    }
    const minExperienceYears = parseFloat(form.min_experience_years || "0");
    const quantity = parseInt(form.quantity || "0", 10);
    const durationHours = parseInt(form.duration_hours || "0", 10);
    const billingRateUsdCents = Math.round(parseFloat(form.billing_rate_usd_cents || "0") * 100);
    if (!quantity || quantity <= 0) {
      setFormError("Quantity must be a positive number.");
      return;
    }
    if (!billingRateUsdCents || billingRateUsdCents <= 0) {
      setFormError("Billing rate must be a positive number.");
      return;
    }
    setSaving(true);
    try {
      const demand = await createRoleDemandFromOpportunity(opportunity.id, {
        job_title: form.job_title,
        required_skills: form.required_skills,
        min_experience_years: minExperienceYears,
        work_location: form.work_location,
        quantity,
        duration_hours: durationHours,
        billing_rate_usd_cents: billingRateUsdCents,
      });
      setCreated(demand);
      onRoleDemandCreated?.();
      // Roll-up now includes this new demand's revenue -- refresh it.
      getOpportunityRevenueRollup(opportunity.id).then(setRollup).catch(() => {});
    } catch (err) {
      setFormError(err.message || "Failed to create role demand.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/30" onClick={onClose}>
      <div
        className="h-full w-full max-w-md overflow-y-auto bg-white p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <div className="text-sm font-semibold text-gray-900">{opportunity.client_name}</div>
          <button className="text-gray-400 hover:text-gray-700" onClick={onClose}>
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="space-y-1 rounded-xl border bg-gray-50 p-3 text-xs text-gray-700">
          <div>
            Stage: <span className="font-semibold text-gray-900">{opportunity.stage}</span>
          </div>
          <div>
            Revenue Value: <span className="font-semibold">{formatUsdCents(opportunity.revenue_value_usd_cents)}</span>
          </div>
          <div>
            Win Probability: <span className="font-semibold">{opportunity.probability_pct}%</span>
          </div>
          <div>
            Weighted Forecast: <span className="font-semibold">{formatUsdCents(opportunity.weighted_forecast_usd_cents)}</span>
          </div>
          {opportunity.owner_name ? <div>Owner: <span className="font-semibold">{opportunity.owner_name}</span></div> : null}
          {opportunity.client_owner_name ? <div>Client Owner: <span className="font-semibold">{opportunity.client_owner_name}</span></div> : null}
          {opportunity.expected_close_date ? (
            <div>Expected Close: <span className="font-semibold">{opportunity.expected_close_date}</span></div>
          ) : null}
        </div>

        <div className="mt-4">
          <div className="mb-1 text-xs font-semibold uppercase text-gray-500">Revenue Rollup</div>
          {rollupLoading ? (
            <div className="text-xs text-gray-500">Loading…</div>
          ) : rollupError ? (
            <div className="text-xs text-rose-700">{rollupError}</div>
          ) : (
            <div className="rounded-xl border bg-white p-3 text-xs text-gray-700">
              Role Demand Revenue:{" "}
              <span className="font-semibold text-gray-900">
                {formatUsdCents(rollup?.role_demand_revenue_usd_cents)}
              </span>
              <div className="mt-1 text-[11px] text-gray-500">
                Sum of billing revenue across role demand created from this opportunity.
              </div>
            </div>
          )}
        </div>

        {opportunity.stage !== "LOST" ? <UpcomingRolesSection opportunityId={opportunity.id} /> : null}

        {won.includes(opportunity.stage) ? (
          <div className="mt-4 rounded-xl border border-gray-200 bg-gray-50 p-3">
            <div className="mb-2 text-xs font-semibold uppercase text-gray-500">Create Role Demand</div>
            {formError ? <div className="mb-2 text-xs text-rose-700">{formError}</div> : null}
            {created ? (
              <div className="mb-2 rounded-lg border border-emerald-200 bg-emerald-50 p-2 text-xs text-emerald-800">
                Created "{created.job_title}" — status {created.status}, headcount {created.headcount}
                {created.revenue_potential_usd_cents != null
                  ? `, revenue potential ${formatUsdCents(created.revenue_potential_usd_cents)}`
                  : ""}
                .
              </div>
            ) : null}
            <div className="space-y-2">
              <Input label="Job Title" value={form.job_title} onChange={set("job_title")} placeholder="Senior Guidewire Developer" />
              <Input
                label="Required Skills"
                value={form.required_skills}
                onChange={set("required_skills")}
                placeholder="Guidewire PolicyCenter, Java"
              />
              <div className="grid grid-cols-2 gap-2">
                <Input label="Min Experience (yrs)" value={form.min_experience_years} onChange={set("min_experience_years")} placeholder="5" />
                <Input label="Quantity" value={form.quantity} onChange={set("quantity")} placeholder="1" />
              </div>
              <Input label="Work Location" value={form.work_location} onChange={set("work_location")} placeholder="REMOTE, ONSITE or HYBRID" />
              <div className="grid grid-cols-2 gap-2">
                <Input label="Duration (hours)" value={form.duration_hours} onChange={set("duration_hours")} placeholder="2080" />
                <Input label="Billing Rate (USD/hr)" value={form.billing_rate_usd_cents} onChange={set("billing_rate_usd_cents")} placeholder="85" />
              </div>
            </div>
            {revenuePotentialUsdCents != null ? (
              <div className="mt-2 rounded-lg bg-blue-50 border border-blue-200 p-2">
                <div className="text-xs text-blue-700">
                  <span className="font-semibold">Revenue Potential:</span> {formatUsdCents(revenuePotentialUsdCents)}
                </div>
              </div>
            ) : null}
            <Button className="mt-3" onClick={handleCreateRoleDemand} disabled={saving}>
              {saving ? "Creating…" : "Create Role Demand"}
            </Button>
          </div>
        ) : (
          <div className="mt-4 text-xs text-gray-500">
            Role demands are raised once the contract is signed: move the opportunity to CONTRACT
            (its client must belong to a business unit). That creates the project the demand staffs.
          </div>
        )}
      </div>
    </div>
  );
}

export default function OpportunityPipelineScreen() {
  const [viewMode, setViewMode] = useState("kanban");
  const [columns, setColumns] = useState([]);
  const [clients, setClients] = useState([]);
  const [loading, setLoading] = useState(true);
  const [showCreate, setShowCreate] = useState(false);
  const [selectedOpportunity, setSelectedOpportunity] = useState(null);

  // Flat/filterable list view -- GET /opportunities (listOpportunities),
  // a genuinely different cut from the Kanban's GET /opportunities/pipeline:
  // filter by stage or client instead of seeing everything grouped.
  const [listStage, setListStage] = useState("");
  const [listClientId, setListClientId] = useState("");
  const [listRows, setListRows] = useState([]);
  const [loadError, setLoadError] = useState("");
  const { stages } = useStageRules();
  const [listLoading, setListLoading] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      // Each load stands alone: a missing permission for one must not blank the other
      const [pipeline, clientList] = await Promise.allSettled([getPipeline(), listClients()]);
      const problems = [];
      if (pipeline.status === "fulfilled") setColumns(pipeline.value?.columns || []);
      else problems.push(`pipeline: ${pipeline.reason?.message}`);
      if (clientList.status === "fulfilled") setClients(clientList.value?.clients || []);
      else problems.push(`clients: ${clientList.reason?.message}`);
      if (problems.length) {
        console.error("[OpportunityPipeline] load failed:", problems);
        setLoadError(`Could not load ${problems.join("; ")}`);
      } else {
        setLoadError("");
      }
    } finally {
      setLoading(false);
    }
  };
  useSoftRefresh(load);

  const loadList = useCallback(async () => {
    setListLoading(true);
    try {
      const data = await listOpportunities({
        stage: listStage || undefined,
        clientId: listClientId || undefined,
      });
      setListRows(data?.opportunities || []);
    } catch (err) {
      console.error("Failed to load opportunity list:", err);
    } finally {
      setListLoading(false);
    }
  }, [listStage, listClientId]);

  useEffect(() => {
    load();
  }, []);

  useEffect(() => {
    if (viewMode === "list") {
      loadList();
    }
  }, [viewMode, loadList]);

  const refreshAll = () => {
    load();
    if (viewMode === "list") loadList();
  };

  const handleDragOver = (e) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
  };

  const handleDrop = async (e, targetStage) => {
    e.preventDefault();
    const opportunityId = e.dataTransfer.getData("opportunityId");
    const sourceStage = e.dataTransfer.getData("opportunityStage");

    if (sourceStage === targetStage || !opportunityId) return;

    try {
      await transitionOpportunityStage(opportunityId, { new_stage: targetStage });
      load();
    } catch (err) {
      console.error("Failed to move opportunity:", err);
      setLoadError(err.message || "Could not move the opportunity.");
    }
  };

  const listTableRows = listRows.map((o) => ({
    client_name: o.client_name || "—",
    stage: o.stage,
    revenue: formatUsdCents(o.revenue_value_usd_cents),
    probability: `${o.probability_pct}%`,
    weighted: formatUsdCents(o.weighted_forecast_usd_cents),
    owner: o.owner_name || "—",
    client_owner: o.client_owner_name || "—",
    close_date: o.expected_close_date || "—",
    actions: (
      <Button variant="ghost" onClick={() => setSelectedOpportunity(o)}>
        View
      </Button>
    ),
  }));

  return (
    <div className="space-y-4 p-6">
      {loadError ? (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">{loadError}</div>
      ) : null}
      <Card
        title="Opportunity Pipeline"
        subtitle="Revenue Visibility Engine -- pipeline value, win probability, and weighted forecast per stage."
        icon={<TrendingUp className="h-4 w-4" />}
        right={
          <div className="flex items-center gap-2">
            <div className="flex overflow-hidden rounded-xl border">
              <button
                className={`flex items-center gap-1 px-3 py-1.5 text-xs font-semibold ${
                  viewMode === "kanban" ? "bg-gray-900 text-white" : "bg-white text-gray-600"
                }`}
                onClick={() => setViewMode("kanban")}
              >
                <LayoutGrid className="h-3.5 w-3.5" /> Kanban
              </button>
              <button
                className={`flex items-center gap-1 px-3 py-1.5 text-xs font-semibold ${
                  viewMode === "list" ? "bg-gray-900 text-white" : "bg-white text-gray-600"
                }`}
                onClick={() => setViewMode("list")}
              >
                <ListIcon className="h-3.5 w-3.5" /> List
              </button>
            </div>
            <Button onClick={() => setShowCreate((v) => !v)}>
              <Plus className="h-4 w-4" /> New Opportunity
            </Button>
          </div>
        }
      >
        {showCreate ? (
          <CreateOpportunityForm
            clients={clients}
            onCancel={() => setShowCreate(false)}
            onCreated={() => {
              setShowCreate(false);
              refreshAll();
            }}
            reloadClients={load}
          />
        ) : null}

        {viewMode === "kanban" ? (
          loading ? (
            <div className="py-8 text-center text-sm text-gray-500">Loading pipeline…</div>
          ) : (
            <div className="grid grid-cols-1 gap-3 overflow-x-auto sm:grid-cols-5">
              {columns.map((col) => (
                <div
                  key={col.stage}
                  className="min-w-[220px] rounded-2xl border bg-gray-50 p-3 transition"
                  onDragOver={handleDragOver}
                  onDrop={(e) => handleDrop(e, col.stage)}
                >
                  <div className="mb-2 flex items-center justify-between">
                    <div className="text-xs font-bold uppercase text-gray-700">{col.stage}</div>
                    <div className="text-xs font-semibold text-gray-900">
                      {formatUsdCents(col.total_revenue_usd_cents)}
                    </div>
                  </div>
                  <div className="mb-2 text-[11px] text-gray-500">
                    Weighted: {formatUsdCents(col.total_weighted_forecast_usd_cents)}
                  </div>
                  <div className="text-[11px] text-gray-400 mb-2">
                    {col.opportunities.length} {col.opportunities.length === 1 ? "opportunity" : "opportunities"}
                  </div>
                  {col.opportunities.length === 0 ? (
                    <div className="py-4 text-center text-xs text-gray-400">No opportunities</div>
                  ) : (
                    col.opportunities.map((o) => (
                      <OpportunityCard
                        key={o.id}
                        opportunity={o}
                        onMoved={refreshAll}
                        onOpenDetail={setSelectedOpportunity}
                      />
                    ))
                  )}
                </div>
              ))}
            </div>
          )
        ) : (
          <div>
            <div className="mb-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
              <Select
                label="Filter by Stage"
                value={listStage}
                onChange={setListStage}
                options={[{ label: "All stages", value: "" }, ...stages.map((s) => ({ label: s, value: s }))]}
              />
              <Select
                label="Filter by Client"
                value={listClientId}
                onChange={setListClientId}
                options={[
                  { label: "All clients", value: "" },
                  ...clients.map((c) => ({ label: c.company_name, value: c.id })),
                ]}
              />
            </div>
            {listLoading ? (
              <div className="py-8 text-center text-sm text-gray-500">Loading opportunities…</div>
            ) : listTableRows.length === 0 ? (
              <div className="py-8 text-center text-sm text-gray-500">No opportunities match this filter.</div>
            ) : (
              <Table
                columns={[
                  { key: "client_name", header: "Client" },
                  { key: "stage", header: "Stage" },
                  { key: "revenue", header: "Revenue" },
                  { key: "probability", header: "Win %" },
                  { key: "weighted", header: "Weighted" },
                  { key: "owner", header: "Owner" },
                  { key: "client_owner", header: "Client Owner" },
                  { key: "close_date", header: "Expected Close" },
                  { key: "actions", header: "" },
                ]}
                rows={listTableRows}
              />
            )}
          </div>
        )}
      </Card>

      {selectedOpportunity ? (
        <OpportunityDetailPanel
          opportunity={selectedOpportunity}
          onClose={() => setSelectedOpportunity(null)}
          onRoleDemandCreated={refreshAll}
        />
      ) : null}
    </div>
  );
}
