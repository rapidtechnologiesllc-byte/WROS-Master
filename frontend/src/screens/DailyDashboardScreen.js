// #728 -- Daily management dashboard: effort and results per recruiter, where to help, HR pending.
import { useEffect, useState } from "react";
import Card from "../components/ui/Card";
import { getDailyDashboard } from "../services/api/dailyDashboard";

const fmtAge = (days) => `${days} day${days === 1 ? "" : "s"}`;

export default function DailyDashboardScreen() {
  const [day, setDay] = useState("");
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    getDailyDashboard(day || undefined)
      .then((res) => { if (!cancelled) setData(res); })
      .catch((err) => { if (!cancelled) setError(err.message || "Could not load the daily dashboard."); });
    return () => { cancelled = true; };
  }, [day]);

  if (error) return <div className="text-sm text-red-600">{error}</div>;
  if (!data) return <div className="text-sm text-gray-500">Loading the daily dashboard…</div>;

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3">
        <label className="text-sm text-gray-700" htmlFor="daily-day">Day</label>
        <input id="daily-day" type="date" value={day || data.day} onChange={(e) => setDay(e.target.value)}
          className="rounded-lg border border-gray-200 px-2 py-1 text-sm" />
      </div>

      <Card title="Recruiters: effort and results" subtitle="Results: day, last 7 days, last 30 days">
        <table className="min-w-full text-sm">
          <thead><tr className="text-left text-gray-500">
            <th className="py-2 px-3">Recruiter</th><th className="py-2 px-3">Day pts</th>
            <th className="py-2 px-3">Week pts</th><th className="py-2 px-3">Month pts</th>
            <th className="py-2 px-3">Active time (day)</th><th className="py-2 px-3">Actions</th>
          </tr></thead>
          <tbody>
            {data.table.map((r) => (
              <tr key={r.recruiter_id} className="border-t">
                <td className="py-2 px-3">{r.name}</td>
                <td className="py-2 px-3">{r.day_points}</td>
                <td className="py-2 px-3">{r.week_points}</td>
                <td className="py-2 px-3">{r.month_points}</td>
                <td className={`py-2 px-3 ${r.low_effort ? "text-red-600 font-semibold" : ""}`}>
                  {Math.round(r.active_minutes / 6) / 10} h{r.low_effort ? " (below 4 h)" : ""}
                </td>
                <td className="py-2 px-3">{r.actions}</td>
              </tr>
            ))}
            {data.table.length === 0 && (
              <tr><td colSpan={6} className="py-6 text-center text-gray-400">No recruiter activity in this window.</td></tr>
            )}
          </tbody>
        </table>
        <div className="mt-3 text-xs text-gray-600">
          Leaders: day {data.leaders.day.names.join(", ") || "none"} · week {data.leaders.week.names.join(", ") || "none"}
          {" "}· month {data.leaders.month.names.join(", ") || "none"}
        </div>
      </Card>

      <Card title="Where to help" subtitle="Open roles with no movement in 7 days, and candidates past their stage SLA">
        <ul className="space-y-1 text-sm">
          {data.help.idle_roles.map((r) => (
            <li key={`role-${r.job_id}`}>Role <b>{r.title}</b> — no movement; owner {r.owner_name}</li>
          ))}
          {data.help.stuck_candidates.map((r) => (
            <li key={`cand-${r.candidate_id}-${r.stage}`}>
              Candidate {r.candidate_id} in {r.stage} for {fmtAge(r.days_in_stage)} (SLA {r.sla_days}); owner {r.owner_name}
            </li>
          ))}
          {data.help.idle_roles.length === 0 && data.help.stuck_candidates.length === 0 && (
            <li className="text-gray-400">Nothing to help with.</li>
          )}
        </ul>
      </Card>

      <Card title="HR pending" subtitle="Pre-onboarding and onboarding, by age in the stage">
        <ul className="space-y-1 text-sm">
          {data.hr_pending.map((r) => (
            <li key={`hr-${r.candidate_id}`}>Candidate {r.candidate_id} in {r.stage} for {fmtAge(r.days_in_stage)}</li>
          ))}
          {data.hr_pending.length === 0 && <li className="text-gray-400">Nothing pending with HR.</li>}
        </ul>
      </Card>
    </div>
  );
}
