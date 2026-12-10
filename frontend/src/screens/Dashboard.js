import {
  BadgeDollarSign,
  Briefcase,
  Calendar,
  LayoutDashboard,
  Plus,
  Search,
  Users,
} from "lucide-react";
import { useEffect, useState } from "react";
import { getCandidateSummary } from "../services/api/candidates";
import { Button, Card, StatusBadge } from "../components/ui";
import { useNavigate } from "react-router-dom";
import LinkedInActivityTable from "../components/LinkedInActivityTable";
import { ROUTES } from "../utils/Routes";
import { hasPermission } from "../utils/permissionsRoleTemplate";

function StatCard({ title, value, icon, onClick }) {
  return (
    <button
      onClick={onClick}
      className="rounded-2xl border bg-white p-5 text-left shadow-sm transition hover:shadow"
    >
      <div className="flex items-center justify-between">
        <div className="text-xs font-semibold text-gray-600">{title}</div>
        <div className="text-gray-700">{icon}</div>
      </div>
      <div className="mt-2 text-3xl font-extrabold tracking-tight">{value}</div>
    </button>
  );
}

export default function Dashboard({
  jobs,
  interviews,
  offers = [],
  onGo,
}) {
  const navigate = useNavigate();

  // Home renders this for roles without a dashboard of their own (authority.home_dashboard)

  // The server has already scoped these to what this person may see (a function that sees every
  // business unit included), so the counts match the lists behind them.
  const openJobs = jobs.filter(
    (j) => j.status === "Open" || j.status === "Public",
  ).length;
  // In the pipeline: not archived, not rejected; counted on the server (#650)
  const [inPipeline, setInPipeline] = useState(null);
  const [countError, setCountError] = useState("");
  useEffect(() => {
    let live = true;
    getCandidateSummary()
      .then((r) => live && setInPipeline(r.in_pipeline))
      .catch((err) => {
        console.error("[Dashboard] candidate count failed:", err);
        if (live) setCountError(err.message || "could not load");
      });
    return () => {
      live = false;
    };
  }, []);
  const scheduled = interviews.filter((i) => i.status === "Scheduled").length;
  const pendingOffers = offers.filter(
    (o) => o.offer_status === "Pending",
  ).length;
  const latestOffer = offers.length ? offers[offers.length - 1] : null;

  return (
    <div className="space-y-4">
      <Card title="Dashboard" icon={<LayoutDashboard className="h-4 w-4" />} />
      {countError && (
        <p className="text-sm text-rose-700">Candidates in pipeline could not be counted: {countError}</p>
      )}

      <div className="grid gap-4 md:grid-cols-3">
        <StatCard
          title="Open Jobs"
          value={String(openJobs)}
          icon={<Briefcase className="h-4 w-4" />}
          onClick={() => navigate("/jobs")}
        />
        <StatCard
          title="Candidates in Pipeline"
          value={countError ? "—" : inPipeline === null ? "…" : String(inPipeline)}
          icon={<Users className="h-4 w-4" />}
          onClick={() => navigate("/candidates")}
        />
        <StatCard
          title="Interviews Scheduled"
          value={String(scheduled)}
          icon={<Calendar className="h-4 w-4" />}
        />
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <Card
          title="Quick actions"
          icon={<LayoutDashboard className="h-4 w-4" />}
        >
          <div className="flex flex-wrap gap-2">
            {hasPermission("candidates", "create") && (
              <Button onClick={() => navigate("/candidates/create")}>
                <Plus className="h-4 w-4" /> Add New Candidate
              </Button>
            )}
            <Button variant="secondary" onClick={() => navigate("/candidates")}>
              <Search className="h-4 w-4" /> Search Candidate
            </Button>
            {hasPermission("jobs", "create") && (
              <Button variant="secondary" onClick={() => navigate("/jobs/create")}>
                <Plus className="h-4 w-4" /> Create Job
              </Button>
            )}
          </div>
        </Card>

        <Card
          title="Offer snapshot"
          icon={<BadgeDollarSign className="h-4 w-4" />}
        >
          <div className="flex items-center justify-between">
            <div>
              <div className="text-sm font-semibold text-gray-900">
                {pendingOffers ? `${pendingOffers} pending` : "No offers"}
              </div>
              {latestOffer ? (
                <>
                  <div className="mt-1 text-xs text-gray-600">
                    Latest:{" "}
                    <span className="font-semibold">
                      {latestOffer.position}
                    </span>
                  </div>
                  <div className="mt-1 text-xs text-gray-600">
                    Salary:{" "}
                    <span className="font-semibold">
                      ${String(latestOffer.salary || 0)}
                    </span>
                  </div>
                </>
              ) : null}
            </div>
            {latestOffer ? (
              <StatusBadge status={latestOffer.offer_status} />
            ) : null}
          </div>
          <Button
            variant="secondary"
            className="mt-3 w-full"
            onClick={() => navigate(ROUTES.OFFERS_LISTING)}
          >
            Manage Offers
          </Button>
        </Card>
      </div>

      <LinkedInActivityTable />
    </div>
  );
}
