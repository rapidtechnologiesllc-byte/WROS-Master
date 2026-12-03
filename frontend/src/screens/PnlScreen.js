// Group & Partner P&L: income, delivery cost, bench cost and approved expenses for a month, for the
// parent company, then each company under it, then by partner, business unit and client. Clicking a partner
// shows every timesheet behind their numbers, from employee and job to invoice and payment.
import { useCallback, useEffect, useState } from "react";
import { BarChart3, RefreshCw } from "lucide-react";
import { Card, Button, Input, Table as WideTable } from "../components/ui";
import { getChainLines, getChainSummary, getPnl } from "../services/api/revenueChain";
import { getCostRateCountries } from "../services/api/financeOperations";
import { apiRequest } from "../services/api/client";
import { useSoftRefresh } from "../utils/softRefresh";

// Many money columns: they scroll inside their card on a narrow window, not the whole page
const Table = (props) => (
  <div className="overflow-x-auto">
    <WideTable {...props} />
  </div>
);

const usd = (cents) =>
  cents == null ? "—" : `$${(cents / 100).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
const pct = (value) => (value == null ? "—" : `${value}%`);

const monthBounds = (month) => {
  const [y, m] = month.split("-").map(Number);
  const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return [`${month}-01`, `${month}-${String(last).padStart(2, "0")}`];
};

// Months are YYYY-MM. A period runs from the first month to the last one, both included.
const addMonths = (month, delta) => {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + delta, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
};
const periodOf = (from, to) => {
  const [start] = monthBounds(from);
  const [, end] = monthBounds(to);
  return [start, end];
};

const MONEY_COLUMNS = [
  { key: "revenue", header: "Income (earned)", cell: (r) => usd(r.revenue_usd_cents ?? r.earned_usd_cents) },
  { key: "collected", header: "Collected", cell: (r) => usd(r.collected_usd_cents) },
  { key: "unbilled", header: "Not yet billed", cell: (r) => usd(r.unbilled_usd_cents) },
  { key: "delivery", header: "Delivery cost", cell: (r) => usd(r.delivery_cost_usd_cents ?? r.cost_usd_cents) },
  // of which contractors supplied by sub-vendors (their vendor invoice, else hours x vendor rate)
  { key: "vendor", header: "of which sub-vendors", cell: (r) => usd(r.vendor_cost_usd_cents) },
  { key: "bench", header: "Bench cost", cell: (r) => usd(r.bench_cost_usd_cents) },
  { key: "overhead", header: "Internal staff (overhead)", cell: (r) => usd(r.overhead_cost_usd_cents) },
  { key: "shared", header: "Corporate share", cell: (r) => usd(r.shared_cost_usd_cents) },
  { key: "htd", header: "HTD training", cell: (r) => usd(r.htd_cost_usd_cents) },
  { key: "expense", header: "Expenses", cell: (r) => usd(r.expense_cost_usd_cents ?? r.expense_usd_cents) },
  // logged but not yet a cost: they count once the manager approves
  { key: "expense_pending", header: "Expenses awaiting approval", cell: (r) => (r.pending_expense_usd_cents == null ? "—" : usd(r.pending_expense_usd_cents)) },
  { key: "margin", header: "Margin", cell: (r) => usd(r.margin_usd_cents) },
  { key: "margin_pct", header: "Margin %", cell: (r) => pct(r.margin_pct) },
];

// A project's margin is its income less the delivery cost of the hours worked on it; bench,
// internal staff and expenses are not attributed to projects (they stay in the org P&L above).
const PROJECT_COLUMNS = [
  { key: "name", header: "Project", cell: (r) => r.name || "No project (cannot invoice)" },
  { key: "hours", header: "Billable hours", cell: (r) => r.billable_hours },
  ...MONEY_COLUMNS.filter((c) => ["revenue", "collected", "unbilled", "delivery", "margin", "margin_pct"].includes(c.key)),
  { key: "complete", header: "Cost known", cell: (r) => (r.cost_data_complete ? "Yes" : "No: salary or cost rate missing") },
];

// The parent company first, then its companies under it: the rows add up to the group's line.
const COMPANY_COLUMNS = [
  {
    key: "name",
    header: "Company",
    cell: (r) => (
      <span className={r.isGroup ? "font-semibold text-gray-900" : "ml-5 inline-block border-l-2 border-gray-200 pl-3"}>
        {r.name}
        {r.company_code ? <span className="ml-2 rounded bg-gray-100 px-1.5 py-0.5 text-xs font-normal text-gray-600">{r.company_code}</span> : null}
        {r.funded_by ? <span className="block text-xs text-gray-500">Costs loaned by {r.funded_by}</span> : null}
      </span>
    ),
  },
  { key: "ic_rev", header: "Intercompany income", cell: (r) => (r.isGroup ? "cancels out" : usd(r.intercompany_revenue_usd_cents)) },
  { key: "ic_cost", header: "Intercompany cost", cell: (r) => (r.isGroup ? "cancels out" : usd(r.intercompany_cost_usd_cents)) },
  { key: "loaned", header: "Lent to others", cell: (r) => (r.isGroup ? "—" : usd(r.loaned_out_usd_cents)) },
  ...MONEY_COLUMNS.filter((c) => !["collected", "unbilled"].includes(c.key)),
];

const groupThenCompanies = (report) => [
  {
    ...report,
    key: "group",
    isGroup: true,
    name: report.group?.name || "All companies",
    company_code: report.group?.company_code,
    pending_expense_usd_cents: report.pending_expenses_usd_cents,
  },
  ...report.by_company,
];

function Tile({ label, value, hint }) {
  return (
    <div className="rounded-2xl border bg-white px-4 py-3">
      <div className="text-xs font-semibold text-gray-500">{label}</div>
      <div className="mt-1 text-lg font-semibold text-gray-900">{value}</div>
      {hint ? <div className="text-xs text-gray-500">{hint}</div> : null}
    </div>
  );
}

export default function PnlScreen() {
  const thisMonth = new Date().toISOString().slice(0, 7);
  const [from, setFrom] = useState(thisMonth);
  const [to, setTo] = useState(thisMonth);
  const [country, setCountry] = useState(""); // "" = every location
  const [report, setReport] = useState(null);
  const [projects, setProjects] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [partner, setPartner] = useState(null);
  const [lines, setLines] = useState([]);
  // every country a location is set up in, not only those with activity this period
  const [countries, setCountries] = useState([]);
  // paid invoices with no matching bank line yet: the cash side of the reconciliation
  const [unmatchedPaid, setUnmatchedPaid] = useState(null);
  useEffect(() => {
    apiRequest("/bank-transactions/unmatched-paid-invoices", { method: "GET" })
      .then((res) => setUnmatchedPaid(Array.isArray(res.data) ? res.data.length : null))
      .catch(() => setUnmatchedPaid(null));
  }, []);
  useEffect(() => {
    getCostRateCountries()
      .then((list) => setCountries(list || []))
      .catch((err) => console.error("[PnlScreen] Could not load the countries:", err));
  }, []);

  const load = useCallback(async () => {
    const [start, end] = periodOf(from, to);
    setLoading(true);
    setError("");
    try {
      const [pnl, byProject] = await Promise.all([
        getPnl(start, end, country),
        getChainSummary(start, end, "project", country),
      ]);
      setReport(pnl);
      setProjects(byProject?.rows || []);
    } catch (err) {
      setError(err.message || "Failed to load the P&L.");
    } finally {
      setLoading(false);
    }
  }, [from, to, country]);
  useSoftRefresh(load);

  const openPartner = async (row) => {
    const [start, end] = periodOf(from, to);
    setPartner(row);
    try {
      const res = await getChainLines(start, end, { partnerUserId: row.key });
      setLines(res?.lines || []);
    } catch (err) {
      setError(err.message || "Failed to load the partner's lines.");
    }
  };

  useEffect(() => {
    load();
    setPartner(null);
    setLines([]);
  }, [load]);

  return (
    <div className="space-y-4">
      <Card
        title={report?.group?.name ? `P&L — ${report.group.name}` : "P&L"}
        subtitle="All companies together. Income is work delivered in the month (billed or approved), costs are delivery, bench (billable staff off projects), internal staff overhead and approved expenses."
        icon={<BarChart3 className="h-4 w-4" />}
        right={
          <div className="flex items-center gap-2">
            <div className="flex flex-wrap items-end gap-2">
              <Input type="month" label="From" value={from} onChange={(v) => setFrom(v > to ? to : v)} />
              <Input type="month" label="To" value={to} onChange={(v) => setTo(v < from ? from : v)} />
              {[
                ["Month", 0],
                ["Quarter", 2],
                ["Year", null],
              ].map(([label, back]) => (
                <button
                  key={label}
                  type="button"
                  onClick={() => {
                    setTo(thisMonth);
                    setFrom(back === null ? `${thisMonth.slice(0, 4)}-01` : addMonths(thisMonth, -back));
                  }}
                  className="rounded-lg border border-gray-300 px-3 py-2 text-xs font-semibold text-gray-700 hover:bg-gray-50"
                >
                  This {label.toLowerCase()}
                </button>
              ))}
            </div>
            <select className="rounded-xl border bg-white px-2 py-2 text-sm" value={country}
              onChange={(e) => setCountry(e.target.value)} aria-label="Country">
              <option value="">All countries</option>
              {countries.map((c) => <option key={c.code} value={c.code}>{c.name} ({c.code})</option>)}
            </select>
            <Button variant="ghost" onClick={load} disabled={loading}>
              <RefreshCw className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"} /> Refresh
            </Button>
          </div>
        }
      >
        {error ? (
          <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</div>
        ) : null}
        {report ? (
          <>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              <Tile label="Income" value={usd(report.revenue_usd_cents)} hint={`${usd(report.collected_usd_cents)} collected`} />
              <Tile
                label="Total cost"
                value={usd(report.total_cost_usd_cents)}
                hint={`delivery ${usd(report.delivery_cost_usd_cents)} (sub-vendors ${usd(report.vendor_cost_usd_cents)}, ${usd(report.vendor_paid_usd_cents)} paid) · bench ${usd(report.bench_cost_usd_cents)} · internal staff ${usd(report.overhead_cost_usd_cents)} · HTD training ${usd(report.htd_cost_usd_cents)} · expenses ${usd(report.expense_cost_usd_cents)}`}
              />
              <Tile label="Margin" value={usd(report.margin_usd_cents)} hint={pct(report.margin_pct)} />
              <Tile
                label="Waiting"
                value={usd(report.pending_approval_usd_cents)}
                hint={`timesheets awaiting approval · ${usd(report.pending_expenses_usd_cents)} expenses awaiting manager`}
              />
            </div>
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
              <Tile label="Gross profit" value={usd(report.revenue_usd_cents - report.delivery_cost_usd_cents)}
                hint="income less delivery cost (staff on projects and sub-vendors)" />
              <Tile label="EBITDA" value={report.cost_data_complete ? usd(report.margin_usd_cents) : "—"}
                hint={report.cost_data_complete ? `${pct(report.margin_pct)} of income, before depreciation, interest and tax`
                  : "not shown until every cost is complete"} />
              <Tile label="Net profit" value="—"
                hint="needs depreciation, interest and tax, which are not recorded yet" />
              <Tile label="Cash position" value={usd(report.collected_usd_cents)}
                hint={`collected (cash basis) of ${usd(report.revenue_usd_cents)} earned (accrual); ${usd(report.revenue_usd_cents - report.collected_usd_cents)} still owed by clients`} />
            </div>
            <div className="rounded-xl border border-gray-200 bg-white px-4 py-3 text-sm text-gray-700">
              <span className="font-semibold">Bank reconciliation:</span>{" "}
              {unmatchedPaid == null ? "not available" : unmatchedPaid === 0
                ? "every paid invoice is matched to a bank line" : `${unmatchedPaid} paid invoice(s) not yet matched to a bank line`}
              {" "}· open the Bank Reconciliation tab to match them.
            </div>
            {!report.cost_data_complete ? (
              <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                Cost is incomplete: {report.missing_cost_employee_ids.length} employee(s) have no salary or their business
                unit has no cost-rate config, so margin isn't shown. Add them and this fills in.
              </div>
            ) : null}
          </>
        ) : null}
      </Card>

      {report?.by_company?.length ? (
        <Card
          title="By company"
          subtitle="The group, then each company's own P&L: income on the clients it contracts, cost of the people it employs, intercompany charges, and its Corporate share by its own headcount. The companies add up to the group."
        >
          <Table columns={COMPANY_COLUMNS} rows={groupThenCompanies(report)} />
        </Card>
      ) : null}

      {report?.company_loans?.length ? (
        <Card
          title="Loans between companies"
          subtitle="Costs one company pays for another. They sit on the borrower's P&L, not the lender's, and count once at the parent. The total is what has been lent so far; repayments are not recorded here yet."
        >
          <Table
            columns={[
              { key: "company", header: "Borrower", cell: (r) => r.company },
              { key: "lender", header: "Lender", cell: (r) => r.lender },
              { key: "period", header: "This period", cell: (r) => (r.cost_data_complete ? usd(r.period_usd_cents) : "—") },
              { key: "to_date", header: "Total lent", cell: (r) => (r.cost_data_complete ? usd(r.to_date_usd_cents) : "Needs cost rates or salaries") },
            ]}
            rows={report.company_loans}
          />
        </Card>
      ) : null}

      {report?.by_cost_object?.length ? (
        <Card title="Corporate cost by function" subtitle="Corporate staff, shared functions and org-wide leaders. Each business unit carries a share in proportion to its employee headcount, shown as Corporate share below.">
          <div className="grid gap-2 sm:grid-cols-3">
            {(report.org_staff_by_function || []).map((row) => (
              <div key={row.name} className="rounded-xl border p-3">
                <div className="text-xs text-gray-500">{row.name}</div>
                <div className="text-lg font-semibold">{usd(row.cost_usd_cents)}</div>
              </div>
            ))}
            {!(report.org_staff_by_function || []).length ? <div className="text-sm text-gray-500">No corporate cost in this period.</div> : null}
          </div>
        </Card>
      ) : null}

      {report?.by_cost_object ? (
        <Card title="By cost object (business unit x location)"
          subtitle="Each day's cost is charged to the business unit and location the person sat in that day.">
          <Table columns={[{ key: "name", header: "Cost object", cell: (r) => r.name }, ...MONEY_COLUMNS]}
            rows={report.by_cost_object} />
        </Card>
      ) : null}

      {report ? (
        <Card title="By partner" subtitle="Click a partner to see every timesheet behind their numbers.">
          <Table
            columns={[
              {
                key: "name",
                header: "Partner",
                cell: (r) => (
                  <button className="font-semibold text-blue-700 hover:underline" onClick={() => openPartner(r)}>
                    {r.key === "UNASSIGNED" ? "Unassigned" : r.name || r.key}
                  </button>
                ),
              },
              ...MONEY_COLUMNS,
            ]}
            rows={report.by_partner}
          />
        </Card>
      ) : null}

      {partner ? (
        <Card title={`${partner.key === "UNASSIGNED" ? "Unassigned" : partner.name || partner.key}: candidate to cash`}>
          {lines.length === 0 ? (
            <div className="py-6 text-center text-sm text-gray-500">No timesheets this month.</div>
          ) : (
            <Table
              columns={[
                { key: "week", header: "Week", cell: (r) => r.week_starting_date },
                { key: "employee", header: "Employee", cell: (r) => r.employee_name },
                { key: "job", header: "Job", cell: (r) => r.job_title },
                { key: "project", header: "Project", cell: (r) => r.project_name || "—" },
                { key: "client", header: "Client", cell: (r) => r.client_name },
                { key: "hours", header: "Hours", cell: (r) => r.billable_hours },
                { key: "timesheet", header: "Timesheet", cell: (r) => r.timesheet_status },
                { key: "invoice", header: "Invoice", cell: (r) => r.invoice_status || "not invoiced" },
                { key: "earned", header: "Income", cell: (r) => usd(r.earned_usd_cents) },
                { key: "cost", header: "Cost", cell: (r) => usd(r.cost_usd_cents) },
                { key: "margin", header: "Margin", cell: (r) => usd(r.margin_usd_cents) },
                { key: "flags", header: "Needs attention", cell: (r) => (r.flags || []).join(", ") || "—" },
              ]}
              rows={lines}
            />
          )}
        </Card>
      ) : null}

      {report ? (
        <>
          <Card title="By business unit">
            <Table
              columns={[{ key: "name", header: "Business unit", cell: (r) => r.name || "Unassigned" }, ...MONEY_COLUMNS]}
              rows={report.by_business_unit}
            />
          </Card>
          <Card
            title="By project"
            subtitle="Income and delivery cost of the work booked to each project this month (by timesheet week). Bench, internal staff and expenses stay in the org totals above."
          >
            {projects.length === 0 ? (
              <div className="py-6 text-center text-sm text-gray-500">No project work this month.</div>
            ) : (
              <Table columns={PROJECT_COLUMNS} rows={projects} />
            )}
          </Card>
          <Card title="By client">
            <Table
              columns={[{ key: "name", header: "Client", cell: (r) => r.name || r.key }, ...MONEY_COLUMNS]}
              rows={report.by_client}
            />
          </Card>
        </>
      ) : null}
    </div>
  );
}
