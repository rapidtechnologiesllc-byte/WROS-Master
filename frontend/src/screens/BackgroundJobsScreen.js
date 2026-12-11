// Background Jobs (CEO 2026-12-10, #672): everything that runs by itself, with a switch to pause and resume it, e.g.
// timesheet reminders while employee records are cleaned up. A paused job does not run at all until resumed; who
// paused it, when and why are shown. Thunder's own switch is listed first.
import { useCallback, useEffect, useState } from "react";
import { Card } from "../components/ui";
import { getBackgroundJobs, pauseBackgroundJob, resumeBackgroundJob } from "../services/api/backgroundJobs";
import { useSoftRefresh } from "../utils/softRefresh";

const when = (value) => (value ? new Date(`${value}`.endsWith("Z") ? value : `${value}Z`).toLocaleString() : "");

function JobRow({ job, onDone }) {
  const [reason, setReason] = useState("");
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const act = async (step) => {
    setBusy(true);
    setError("");
    try {
      await step();
      setAsking(false);
      setReason("");
      await onDone();
    } catch (err) {
      console.error(`[BackgroundJobs] ${job.name} not changed`, err);
      setError(`Not changed: ${err.message}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <tr className="border-b align-top">
      <td className="px-2 py-2">
        <div className="font-medium text-gray-900">{job.about}</div>
        <div className="text-xs text-gray-500">
          {job.name} · {job.schedule}
          {job.emails_people ? " · emails people" : ""}
          {job.set_up_here ? "" : " · not set to run on this server"}
        </div>
        {job.paused && job.paused_by ? (
          <div className="mt-1 text-xs text-amber-700">
            Paused by {job.paused_by} {when(job.paused_at)}: {job.paused_reason}
          </div>
        ) : null}
      </td>
      <td className="px-2 py-2 text-xs text-gray-600">
        {job.last_started_at ? `${when(job.last_started_at)} · ${job.last_status || ""}` : "Never run"}
        {job.last_error ? <div className="text-rose-700">{job.last_error}</div> : null}
      </td>
      <td className="px-2 py-2 text-right">
        <span className={`mr-2 rounded-full px-2 py-0.5 text-xs font-semibold ${job.paused ? "bg-amber-100 text-amber-800" : "bg-emerald-100 text-emerald-800"}`}>
          {job.paused ? "Paused" : "On"}
        </span>
        {job.paused ? (
          <button type="button" disabled={busy} onClick={() => act(() => resumeBackgroundJob(job.name))}
            className="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50">
            Resume
          </button>
        ) : asking ? (
          <div className="mt-1 flex flex-col items-end gap-1">
            <input className="w-64 rounded-lg border px-2 py-1.5 text-sm" placeholder="Why pause it (kept with it)"
              value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} />
            <div className="flex gap-1">
              <button type="button" disabled={busy} onClick={() => setAsking(false)}
                className="rounded-lg border px-3 py-1.5 text-xs">Keep on</button>
              <button type="button" disabled={busy || reason.trim().length < 3}
                onClick={() => act(() => pauseBackgroundJob(job.name, reason.trim()))}
                className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50">
                Pause
              </button>
            </div>
          </div>
        ) : (
          <button type="button" onClick={() => setAsking(true)}
            className="rounded-lg border border-amber-300 px-3 py-1.5 text-xs font-semibold text-amber-800">
            Pause
          </button>
        )}
        {error ? <div className="mt-1 text-xs text-rose-700">{error}</div> : null}
      </td>
    </tr>
  );
}

export default function BackgroundJobsScreen() {
  const [jobs, setJobs] = useState([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getBackgroundJobs();
      setJobs(data.jobs || []);
      setError("");
    } catch (err) {
      console.error("[BackgroundJobs] not loaded", err);
      setError(`Could not load the background jobs: ${err.message}`);
    } finally {
      setLoading(false);
    }
  }, []);
  useSoftRefresh(load);

  useEffect(() => {
    load();
  }, [load]);

  const paused = jobs.filter((j) => j.paused).length;
  return (
    <Card title="Background jobs"
      subtitle={`Everything that runs by itself. A paused job does not run at all until it is resumed. ${paused} paused.`}>
      <div className="px-5 py-4">
        {error ? <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</div> : null}
        {loading && !jobs.length ? <div className="text-sm text-gray-500">Loading…</div> : (
          <table className="min-w-full text-sm">
            <thead>
              <tr className="border-b text-left text-xs text-gray-500">
                <th className="px-2 py-2">Job</th>
                <th className="px-2 py-2">Last run</th>
                <th className="px-2 py-2 text-right">State</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => <JobRow key={job.name} job={job} onDone={load} />)}
            </tbody>
          </table>
        )}
      </div>
    </Card>
  );
}
