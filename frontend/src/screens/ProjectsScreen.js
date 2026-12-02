// HRMS-0801 (Project Lifecycle) + HRMS-0804 (Milestones) + HRMS-0805
// (Unfilled Roles) + HRMS-0806 (Revenue Estimate, "not a finance
// figure") + S-358/HRMS-0519 (SI Partner Engagement Tagging -- required
import AllocationForm from "../components/AllocationForm";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { FolderKanban, RefreshCw, Flag, Users, TrendingUp, CheckCircle2, Pencil } from "lucide-react";
import { Card, Button, Input, Select } from "../components/ui";
import cx from "../utils/cx";
import {
  createProject,
  getProjects,
  transitionProjectStatus,
  createMilestone,
  getMilestones,
  completeMilestone,
  getUnfilledRoles,
  getExpectedRevenue,
  getProjectBudget,
  decideBudgetAlert,
  getProjectOptions,
  updateProject,
} from "../services/api/projects";
import { listClients } from "../services/api/clients";
import { searchUsers } from "../services/api/users";
import { lineTypeLabel } from "../utils/lineType";
import { useSoftRefresh } from "../utils/softRefresh";

const STATUS_STYLES = {
  PLANNING: "border-gray-200 bg-gray-50 text-gray-800",
  ACTIVE: "border-emerald-200 bg-emerald-50 text-emerald-800",
  ON_HOLD: "border-amber-200 bg-amber-50 text-amber-800",
  COMPLETED: "border-blue-200 bg-blue-50 text-blue-800",
  CLOSED: "border-gray-300 bg-gray-100 text-gray-600",
};

// Billing types, business types, status transitions, currencies per delivery engine and the
// project managers all come from GET /projects/options (the backend's own lists).
const humanize = (value) => (value ? value.replace(/_/g, " ") : "");

const currenciesFor = (options, engine) =>
  options?.currencies_by_engine?.[engine] || options?.currencies_by_engine?.CORE || [];

const managerOptions = (options) => [
  { value: "", label: "No project manager" },
  ...(options?.managers || []).map((m) => ({ value: m.user_id, label: m.name ? `${m.name} (${m.email})` : m.email })),
];

// Dates, billing type and project manager: shared by the create and edit forms. Dates make the
// fixed-bid burn rate computable; the manager owns delivery.
function ProjectPlanFields({ options, values, onChange }) {
  return (
    <>
      <Input label="Start date" type="date" value={values.startDate} onChange={(v) => onChange({ startDate: v })} />
      <Input label="End date" type="date" value={values.endDate} onChange={(v) => onChange({ endDate: v })} />
      <Select
        label="Billing type"
        value={values.billingType}
        onChange={(v) => onChange({ billingType: v })}
        options={(options?.billing_types || []).map((b) => ({ value: b, label: humanize(b) }))}
      />
      <Select
        label="Project manager"
        value={values.managerUserId}
        onChange={(v) => onChange({ managerUserId: v })}
        options={managerOptions(options)}
      />
    </>
  );
}

const planError = (values) =>
  values.startDate && values.endDate && values.endDate < values.startDate
    ? "End date must be on or after the start date."
    : "";

const EMPTY_PLAN = { startDate: "", endDate: "", billingType: "", managerUserId: "" };

function CreateProjectForm({ options, onCreated }) {
  const [open, setOpen] = useState(false);
  const [clientId, setClientId] = useState("");
  const [clientList, setClientList] = useState([]);
  const [name, setName] = useState("");
  const [isBillable, setIsBillable] = useState(true); // false: an internal project, never invoiced
  // Delivery Engine is fully derived from the selected client's own
  // Line Type -- not a separate manual choice. There is no SI Partner
  // field: client_id IS the SI partner (PWC/EY/etc. are just Client
  const [deliveryEngine, setDeliveryEngine] = useState("");
  const [endClient, setEndClient] = useState("");
  const [clientPartner, setClientPartner] = useState("");
  const [clientPartnerSuggestions, setClientPartnerSuggestions] = useState([]);
  const [showClientPartnerSuggestions, setShowClientPartnerSuggestions] = useState(false);
  const [businessType, setBusinessType] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [plan, setPlan] = useState(EMPTY_PLAN);
  const businessTypes = options?.business_types || [];
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    listClients({ activeOnly: true })
      .then((data) => setClientList(data?.clients || []))
      .catch((err) => console.error("Failed to load clients:", err));
  }, [open]);

  const clientOptions = [
    { label: "Select client", value: "", disabled: true },
    ...clientList.map((c) => ({ label: c.company_name, value: c.id })),
  ];

  const currencyOptions = currenciesFor(options, deliveryEngine || "CORE");

  // Selecting a client fully determines Delivery Engine from that
  // client's own Line Type -- Direct or Specialty, no manual choice.
  const handleClientChange = (value) => {
    setClientId(value);
    const matchedClient = clientList.find((c) => c.id === value);
    const engine = matchedClient?.line_type || "";
    setDeliveryEngine(engine);
    const validCurrencies = currenciesFor(options, engine || "CORE");
    if (validCurrencies.length && !validCurrencies.includes(currency)) {
      setCurrency(validCurrencies[0]);
    }
  };

  // Client Partner: typeahead over Partners + the CEO (Super User) --
  // "should be the name of the partner, CEO or who have the sales
  // attribute, not a manual entry." Two role searches merged, since the
  // search endpoint only accepts one permission_role at a time.
  const handleClientPartnerQueryChange = async (value) => {
    setClientPartner(value);
    if (!value.trim() || value.trim().length < 2) {
      setClientPartnerSuggestions([]);
      setShowClientPartnerSuggestions(false);
      return;
    }
    try {
      // Partner / C-level and above, by role template level
      const partners = await searchUsers({ name: value, authority: "partner", limit: 10 });
      const merged = partners?.users || [];
      setClientPartnerSuggestions(merged);
      setShowClientPartnerSuggestions(merged.length > 0);
    } catch (err) {
      console.error("Failed to search Partners/CEO:", err);
      setClientPartnerSuggestions([]);
    }
  };

  const handleSubmit = async () => {
    if (!clientId.trim() || !name.trim()) {
      setError("Client and project name are both required.");
      return;
    }
    if (!deliveryEngine) {
      setError("Selected client has no Line Type set -- fix that in Client Management first.");
      return;
    }
    const datesError = planError(plan);
    if (datesError) {
      setError(datesError);
      return;
    }
    setSaving(true);
    setError("");
    try {
      await createProject({
        client_id: clientId.trim(),
        name: name.trim(),
        currency,
        end_client: deliveryEngine === "SPECIALITY" && endClient.trim() ? endClient.trim() : null,
        client_partner: deliveryEngine === "CORE" && clientPartner.trim() ? clientPartner.trim() : null,
        business_type: deliveryEngine === "CORE" ? businessType || businessTypes[0] || null : null,
        is_billable: isBillable,
        start_date: plan.startDate || null,
        end_date: plan.endDate || null,
        billing_type: plan.billingType || options?.billing_types?.[0],
        manager_user_id: plan.managerUserId || null,
      });
      setClientId("");
      setName("");
      setEndClient("");
      setClientPartner("");
      setDeliveryEngine("");
      setPlan(EMPTY_PLAN);
      setOpen(false);
      onCreated();
    } catch (err) {
      setError(err.message || "Failed to create project.");
    } finally {
      setSaving(false);
    }
  };

  if (!open) {
    return (
      <Button variant="primary" onClick={() => setOpen(true)}>
        <FolderKanban className="h-4 w-4" /> New Project
      </Button>
    );
  }

  return (
    <div className="rounded-2xl border p-4">
      {error ? (
        <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</div>
      ) : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <Select label="Client" value={clientId} onChange={handleClientChange} options={clientOptions} />
        <Input label="Project Name" value={name} onChange={setName} placeholder="PolicyCenter Rollout" />
        <label className="flex items-center gap-2 text-xs text-gray-700">
          <input type="checkbox" checked={!isBillable} onChange={(e) => setIsBillable(!e.target.checked)} />
          Internal project (non-billable: its time is never invoiced)
        </label>
        <Input label="Delivery Engine" value={deliveryEngine || "Select a client first"} onChange={() => {}} disabled={true} />
        <Select label="Currency" value={currency} onChange={setCurrency} options={currencyOptions} />
        <ProjectPlanFields
          options={options}
          values={{ ...plan, billingType: plan.billingType || options?.billing_types?.[0] || "" }}
          onChange={(change) => setPlan((p) => ({ ...p, ...change }))}
        />
        {deliveryEngine === "SPECIALITY" ? (
          <Input label="End Client (optional)" value={endClient} onChange={setEndClient} placeholder="Staff Augmentation end client" />
        ) : (
          <>
            <Select
              label="Business Type (required for Direct)"
              value={businessType || businessTypes[0] || ""}
              onChange={setBusinessType}
              options={businessTypes.map((b) => ({ value: b, label: humanize(b) }))}
            />
            <div className="relative">
              <Input
                label="Client Partner (optional)"
                value={clientPartner}
                onChange={handleClientPartnerQueryChange}
                placeholder="Type a Partner or CEO name…"
                onFocus={() => setShowClientPartnerSuggestions(clientPartnerSuggestions.length > 0)}
                onBlur={() => setTimeout(() => setShowClientPartnerSuggestions(false), 150)}
              />
              {showClientPartnerSuggestions ? (
                <div className="absolute z-10 mt-1 w-full rounded-lg border border-gray-200 bg-white shadow-lg">
                  {clientPartnerSuggestions.map((u) => (
                    <button
                      key={u.user_id}
                      type="button"
                      className="block w-full px-3 py-2 text-left text-sm hover:bg-gray-50"
                      onClick={() => {
                        setClientPartner(u.user_name || u.user_email);
                        setShowClientPartnerSuggestions(false);
                      }}
                    >
                      {u.user_name} <span className="text-xs text-gray-500">({u.user_email})</span>
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
          </>
        )}
      </div>
      <div className="mt-3 flex gap-2">
        <Button variant="primary" disabled={saving} onClick={handleSubmit}>
          {saving ? "Creating…" : "Create Project"}
        </Button>
        <Button variant="ghost" onClick={() => setOpen(false)}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function ProjectDetailPanel({ project, onChanged }) {
  const [milestones, setMilestones] = useState(null);
  const [unfilledRoles, setUnfilledRoles] = useState(null);
  const [revenue, setRevenue] = useState(null);
  const [budget, setBudget] = useState(null);
  const [bidInput, setBidInput] = useState("");
  const [showMilestoneForm, setShowMilestoneForm] = useState(false);
  const [title, setTitle] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [error, setError] = useState("");

  const load = async () => {
    try {
      const [mRes, uRes, rRes] = await Promise.all([
        getMilestones(project.id),
        getUnfilledRoles(project.id),
        getExpectedRevenue(project.id),
      ]);
      setMilestones(mRes.milestones || []);
      setUnfilledRoles(uRes.roles || []);
      setRevenue(rRes);
    } catch (err) {
      setError(err.message || "Failed to load project details.");
    }
    try {
      setBudget(await getProjectBudget(project.id));
    } catch (err) {
      setError(err.message || "Failed to load the fixed-bid budget.");
    }
  };
  useSoftRefresh(load);

  useEffect(() => {
    load();
    // eslint-disable-next-line
  }, [project.id]);

  const handleAddMilestone = async () => {
    if (!title.trim() || !dueDate) {
      setError("Title and due date are required.");
      return;
    }
    setError("");
    try {
      await createMilestone(project.id, { title: title.trim(), due_date: dueDate });
      setTitle("");
      setDueDate("");
      setShowMilestoneForm(false);
      load();
    } catch (err) {
      setError(err.message || "Failed to add milestone.");
    }
  };

  const handleComplete = async (milestoneId) => {
    try {
      await completeMilestone(project.id, milestoneId);
      load();
    } catch (err) {
      setError(err.message || "Failed to complete milestone.");
    }
  };

  const saveFixedBid = async () => {
    const dollars = Number(bidInput);
    if (!dollars || dollars <= 0) {
      setError("Enter the fixed bid in dollars.");
      return;
    }
    setError("");
    try {
      await updateProject(project.id, { billing_type: "FIXED_BID", fixed_bid_amount_usd_cents: Math.round(dollars * 100) });
      setBidInput("");
      load();
      onChanged?.();
    } catch (err) {
      setError(err.message || "Failed to save the fixed bid.");
    }
  };

  const decide = async (alertId, decision) => {
    setError("");
    try {
      await decideBudgetAlert(project.id, alertId, decision);
      load();
    } catch (err) {
      setError(err.message || "Could not record the decision.");
    }
  };

  const formatUsdCents = (cents) =>
    cents == null ? "—" : `$${(cents / 100).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

  return (
    <div className="mt-3 grid gap-3 border-t pt-3">
      {error ? <div className="text-xs text-rose-700">{error}</div> : null}

      <div>
        <div className="mb-1 text-xs font-semibold text-gray-700">Fixed bid</div>
        {budget && budget.level !== "NO_BUDGET" ? (
          <div className="grid gap-1 text-xs text-gray-700">
            <div>
              {formatUsdCents(budget.total_usd_cents)} of {formatUsdCents(budget.fixed_bid_usd_cents)} used ({budget.percent_used}%)
              {budget.level === "WARNING" ? <span className="ml-2 font-semibold text-amber-700">80% reached</span> : null}
              {budget.level === "OVER" ? <span className="ml-2 font-semibold text-rose-700">Over the fixed bid, escalated to the CEO</span> : null}
            </div>
            <div className="text-gray-500">
              Labour {formatUsdCents(budget.labour_usd_cents)} · Approved expenses {formatUsdCents(budget.expenses_usd_cents)}
              {budget.unpriced_hours > 0 ? ` · ${budget.unpriced_hours} h without a salary on file are not counted` : ""}
            </div>
            {(budget.alerts || []).map((a) => (
              <div key={a.id} className="flex flex-wrap items-center gap-2 rounded border border-amber-200 bg-amber-50 px-2 py-1">
                <span>{a.level}% alert: {a.status.toLowerCase()}</span>
                <span className="text-gray-500">BU Head {a.bu_head_decision || "pending"} · Partner {a.partner_decision || "pending"}</span>
                {a.status === "OPEN" ? (
                  <>
                    <Button variant="ghost" onClick={() => decide(a.id, "APPROVED")}>Approve</Button>
                    <Button variant="ghost" onClick={() => decide(a.id, "REJECTED")}>Reject</Button>
                  </>
                ) : null}
              </div>
            ))}
          </div>
        ) : (
          <div className="text-xs text-gray-500">
            {project.billing_type === "FIXED_BID" ? "No fixed bid set yet." : "Time and materials: no fixed bid."}
          </div>
        )}
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <input
            type="number"
            min="1"
            step="0.01"
            aria-label="Fixed bid in dollars"
            placeholder="Fixed bid (USD)"
            value={bidInput}
            onChange={(e) => setBidInput(e.target.value)}
            className="w-40 rounded border border-gray-300 px-2 py-1 text-xs"
          />
          <Button variant="ghost" onClick={saveFixedBid}>Set as fixed bid</Button>
        </div>
      </div>

      <div>
        <div className="mb-1 flex items-center justify-between">
          <div className="flex items-center gap-1 text-xs font-semibold text-gray-700">
            <Flag className="h-3 w-3" /> Milestones
          </div>
          <Button variant="ghost" onClick={() => setShowMilestoneForm((v) => !v)}>
            {showMilestoneForm ? "Cancel" : "Add"}
          </Button>
        </div>
        {showMilestoneForm ? (
          <div className="mb-2 flex flex-wrap gap-2">
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Milestone title"
              className="rounded-lg border px-2 py-1 text-xs outline-none"
            />
            <input
              type="date"
              value={dueDate}
              onChange={(e) => setDueDate(e.target.value)}
              className="rounded-lg border px-2 py-1 text-xs outline-none"
            />
            <Button variant="secondary" onClick={handleAddMilestone}>
              Save
            </Button>
          </div>
        ) : null}
        {!milestones ? (
          <div className="text-xs text-gray-500">Loading…</div>
        ) : milestones.length === 0 ? (
          <div className="text-xs text-gray-500">No milestones yet.</div>
        ) : (
          <ul className="space-y-1">
            {milestones.map((m) => (
              <li key={m.id} className="flex items-center justify-between rounded-lg border px-2 py-1 text-xs">
                <span>
                  {m.title} · due {m.due_date}
                  {m.is_complete === "COMPLETE" ? ` · completed ${m.completion_date} (delay ${m.delay_days}d)` : ""}
                </span>
                {m.is_complete === "PENDING" ? (
                  <Button variant="ghost" onClick={() => handleComplete(m.id)}>
                    <CheckCircle2 className="h-3 w-3" /> Complete
                  </Button>
                ) : (
                  <span className="text-emerald-700">Done</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div>
        <div className="mb-1 flex items-center gap-1 text-xs font-semibold text-gray-700">
          <Users className="h-3 w-3" /> Unfilled Roles
        </div>
        {!unfilledRoles ? (
          <div className="text-xs text-gray-500">Loading…</div>
        ) : unfilledRoles.length === 0 ? (
          <div className="text-xs text-gray-500">No open headcount gaps.</div>
        ) : (
          <ul className="space-y-1">
            {unfilledRoles.map((r) => (
              <li key={r.demand_id} className="rounded-lg border px-2 py-1 text-xs">
                {r.job_title} · {r.open_positions} open · {r.gap_status}
                {r.days_until_start != null ? ` · ${r.days_until_start}d until start` : ""}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div>
        <div className="mb-1 flex items-center gap-1 text-xs font-semibold text-gray-700">
          <TrendingUp className="h-3 w-3" /> Expected Revenue
        </div>
        {!revenue ? (
          <div className="text-xs text-gray-500">Loading…</div>
        ) : (
          <div className="text-xs text-gray-700">
            {formatUsdCents(revenue.expected_revenue_usd_cents)}
            {revenue.margin_usd_cents != null ? ` · margin ${formatUsdCents(revenue.margin_usd_cents)}` : ""}
            {" · "}
            <span
              className={cx(
                "font-semibold",
                revenue.margin_indicator === "AT_RISK" ? "text-rose-700" : revenue.margin_indicator === "HEALTHY" ? "text-emerald-700" : "text-gray-500",
              )}
            >
              {revenue.margin_indicator}
            </span>
            <div className="mt-1 text-[11px] text-gray-400">{revenue.note}</div>
          </div>
        )}
      </div>
    </div>
  );
}

function EditProjectForm({ project, options, onSaved, onCancel }) {
  const [name, setName] = useState(project.name);
  const [plan, setPlan] = useState({
    startDate: project.start_date || "",
    endDate: project.end_date || "",
    billingType: project.billing_type,
    managerUserId: project.manager_user_id || "",
  });
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  const handleSave = async () => {
    if (!name.trim()) {
      setError("Project name is required.");
      return;
    }
    const datesError = planError(plan);
    if (datesError) {
      setError(datesError);
      return;
    }
    setSaving(true);
    setError("");
    try {
      await updateProject(project.id, {
        name: name.trim(),
        start_date: plan.startDate || null,
        end_date: plan.endDate || null,
        billing_type: plan.billingType,
        manager_user_id: plan.managerUserId || null,
      });
      onSaved();
    } catch (err) {
      setError(err.message || "Failed to save the project.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mt-3 rounded-xl border bg-gray-50 p-3">
      {error ? <div className="mb-2 text-xs text-rose-700">{error}</div> : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <Input label="Project Name" value={name} onChange={setName} />
        <ProjectPlanFields options={options} values={plan} onChange={(change) => setPlan((p) => ({ ...p, ...change }))} />
      </div>
      <div className="mt-3 flex gap-2">
        <Button variant="primary" disabled={saving} onClick={handleSave}>
          {saving ? "Saving…" : "Save"}
        </Button>
        <Button variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function ProjectCard({ project, options, onChanged, focused = false }) {
  const [expanded, setExpanded] = useState(focused);
  const cardRef = useRef(null);
  // /projects?project=<id> (links from allocations) opens that project and scrolls to it
  useEffect(() => {
    if (focused) {
      setExpanded(true);
      cardRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [focused]);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [showAssignModal, setShowAssignModal] = useState(false);
  const nextStatuses = options?.status_transitions?.[project.status] || [];

  const handleTransition = async (status) => {
    setBusy(true);
    setError("");
    try {
      await transitionProjectStatus(project.id, status);
      onChanged();
    } catch (err) {
      setError(err.message || "Failed to change status.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div ref={cardRef} className={cx("rounded-2xl border p-4", focused && "ring-2 ring-bx-orange")}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="font-semibold text-gray-900">{project.name}</div>
          <div className="text-xs text-gray-500">
            {lineTypeLabel(project.delivery_engine)}
            {project.si_partner ? ` · ${project.si_partner}` : ""}
            {project.business_type ? ` · ${humanize(project.business_type)}` : ""} · {humanize(project.billing_type)} · {project.currency}
          </div>
          <div className="text-xs text-gray-500">
            {project.start_date || project.end_date
              ? `${project.start_date || "no start date"} to ${project.end_date || "no end date"}`
              : "No dates set"}
            {" · "}
            {project.manager_name ? `PM: ${project.manager_name}` : "No project manager"}
          </div>
          {project.end_client || project.client_partner ? (
            <div className="text-xs text-gray-400">
              {project.end_client ? `End Client: ${project.end_client}` : ""}
              {project.end_client && project.client_partner ? " · " : ""}
              {project.client_partner ? `Client Partner: ${project.client_partner}` : ""}
            </div>
          ) : null}
        </div>
        <span className={cx("inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold", STATUS_STYLES[project.status])}>
          {project.status}
        </span>
      </div>
      {error ? <div className="mt-2 text-xs text-rose-700">{error}</div> : null}
      <div className="mt-3 flex flex-wrap gap-2">
        {nextStatuses.map((s) => (
          <Button key={s} variant="secondary" disabled={busy} onClick={() => handleTransition(s)}>
            → {s}
          </Button>
        ))}
        <Button variant="secondary" disabled={busy} onClick={() => setEditing((v) => !v)}>
          <Pencil className="h-3 w-3" /> Edit
        </Button>
        <Button variant="secondary" disabled={busy} onClick={() => setShowAssignModal(true)}>
          👥 Assign Employees
        </Button>
        <Button variant="ghost" onClick={() => setExpanded((v) => !v)}>
          {expanded ? "Hide Details" : "View Details"}
        </Button>
      </div>
      {editing ? (
        <EditProjectForm
          project={project}
          options={options}
          onCancel={() => setEditing(false)}
          onSaved={() => {
            setEditing(false);
            onChanged();
          }}
        />
      ) : null}
      {expanded ? <ProjectDetailPanel project={project} onChanged={onChanged} /> : null}
      {showAssignModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <div className="w-full max-w-3xl">
            <AllocationForm
              presetProjectId={project.id}
              onCancel={() => setShowAssignModal(false)}
              onSaved={() => { setShowAssignModal(false); onChanged(); }}
            />
          </div>
        </div>
      )}
    </div>
  );
}

export default function ProjectsScreen() {
  const [searchParams] = useSearchParams();
  const focusedProjectId = searchParams.get("project");
  const [projects, setProjects] = useState([]);
  const [options, setOptions] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const [res, opts] = await Promise.all([getProjects(), getProjectOptions()]);
      setProjects(res?.projects || []);
      setOptions(opts);
    } catch (err) {
      setError(err.message || "Failed to load projects.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  return (
    <div className="grid gap-4">
      <Card
        title="Projects"
        subtitle="Set dates, billing type and a project manager on every project: fixed-bid burn rate and delivery ownership depend on them."
        icon={<FolderKanban className="h-4 w-4" />}
        right={
          <Button variant="ghost" onClick={load} disabled={loading}>
            <RefreshCw className={cx("h-4 w-4", loading ? "animate-spin" : "")} /> Refresh
          </Button>
        }
      >
        {error ? (
          <div className="mb-4 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</div>
        ) : null}

        <div className="mb-4">
          <CreateProjectForm options={options} onCreated={load} />
        </div>

        <div className="grid gap-3">
          {loading ? (
            <div className="py-8 text-center text-sm text-gray-500">Loading…</div>
          ) : projects.length === 0 ? (
            <div className="py-8 text-center text-sm text-gray-500">No projects yet.</div>
          ) : (
            projects.map((p) => <ProjectCard key={p.id} project={p} options={options} onChanged={load} focused={p.id === focusedProjectId} />)
          )}
        </div>
      </Card>
    </div>
  );
}
