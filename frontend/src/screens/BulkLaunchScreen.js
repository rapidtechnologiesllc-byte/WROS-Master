// S-074/HRMS-0474 -- Bulk Candidate Engagement Launch. Step 1 imports an .xlsx/.csv export of any size in
// the background (#632): the screen follows its progress; imported candidates start with Thunder off.
import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { bulkEngage, bulkImportCsv, getBulkJobStatus, getImportHistory, getImportJob, cancelBulkImportJob } from "../services/api/bulkEngagement";

const ACTIVE = ["QUEUED", "PROCESSING"];
const isImportFile = (name) => /\.(xlsx|csv)$/i.test(name || "");

export default function BulkLaunchScreen() {
  const [file, setFile] = useState(null);
  const [importResult, setImportResult] = useState(null);
  const [importing, setImporting] = useState(false);
  const [importHistory, setImportHistory] = useState([]);  // NEW: Store import history
  const [job, setJob] = useState(null);
  const [launching, setLaunching] = useState(false);
  const [actionError, setActionError] = useState(null);
  const pollRef = useRef(null);
  const fileInputRef = useRef(null);

  // NEW: Load ongoing imports on component mount and auto-refresh
  useEffect(() => {
    const loadOngoingImports = async () => {
      try {
        const jobs = await getImportHistory();
        setImportHistory(jobs || []);
        setImportResult((current) => (current ? (jobs || []).find((j) => j.id === current.id) || current : current));
      } catch (err) {
        console.error("Failed to load import history:", err);
      }
    };

    // Load immediately
    loadOngoingImports();

    // Also refresh import history every 3 seconds to show updated counts in history
    const historyRefreshInterval = setInterval(loadOngoingImports, 3000);

    return () => {
      clearInterval(historyRefreshInterval);
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, []);

  const handleFileSelect = (selected) => {
    if (!selected) return;
    if (!isImportFile(selected.name)) {
      setActionError("The file must be .xlsx or .csv.");
      return;
    }
    setFile(selected);
    setImportResult(null);
    setActionError(null);
  };

  const handleCancelImport = async (jobId) => {
    try {
      await cancelBulkImportJob(jobId);
      setActionError(null);

      // Refresh import history (including completed/cancelled jobs)
      const jobs = await getImportHistory();
      setImportHistory(jobs || []);
    } catch (err) {
      console.error("Error cancelling import:", err);
      setActionError(err?.message || "Failed to cancel import");
    }
  };

  const handleImport = async () => {
    if (!file) return;

    setImporting(true);
    try {
      // The server stores the file and imports it in the background; the history refresh (every 3 s)
      // keeps this import's progress current.
      const started = await bulkImportCsv(file);
      setImportResult(started);
      setImportResult(await getImportJob(started.id).catch(() => started));
      setActionError(null);
    } catch (err) {
      setActionError(err?.message || "The import could not start.");
    } finally {
      setImporting(false);
    }
  };

  const pollJob = (jobId) => {
    pollRef.current = setInterval(async () => {
      try {
        const status = await getBulkJobStatus(jobId);
        setJob(status);
        if (status.status === "COMPLETED") {
          clearInterval(pollRef.current);
        }
      } catch (err) {
        // a failed poll is retried on the next tick, and shown so a persistent failure is visible
        setActionError(`Could not refresh the launch status: ${err.message}`);
      }
    }, 5000);
  };

  const handleLaunch = async () => {
    if (!importResult?.candidate_ids?.length) return;
    setLaunching(true);
    try {
      const launch = await bulkEngage(importResult.candidate_ids);
      setJob({ bulk_job_id: launch.bulk_job_id, status: "QUEUED", total_count: launch.total_candidates, success_count: 0, failed_count: 0, skipped_count: 0, errors: [] });
      setActionError(null);
      pollJob(launch.bulk_job_id);
    } catch (err) {
      setActionError(err?.message || "Failed to launch bulk engagement.");
    } finally {
      setLaunching(false);
    }
  };

  const processedCount = job ? job.success_count + job.failed_count + job.skipped_count : 0;

  return (
    <div className="space-y-5">
      {actionError && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700 flex items-center justify-between">
          <span>{actionError}</span>
          <button onClick={() => setActionError(null)} className="text-rose-700 hover:text-rose-900">
            <X className="h-4 w-4" />
          </button>
        </div>
      )}
      {/* Step 1: Import */}
      <div className="rounded-2xl border bg-white p-5 shadow-sm">
        <h3 className="mb-1 text-sm font-semibold text-gray-900">1. Import candidates (.xlsx or .csv)</h3>
        <p className="mb-3 text-xs text-gray-500">
          Any export with a name and an email column (title rows above the header are fine). Duplicates are skipped;
          imported candidates start with Thunder off.
        </p>
        <div
          onClick={() => fileInputRef.current?.click()}
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => {
            e.preventDefault();
            handleFileSelect(e.dataTransfer.files?.[0]);
          }}
          className="cursor-pointer rounded-xl border-2 border-dashed border-gray-300 p-8 text-center text-sm text-gray-500 hover:border-blue-400"
        >
          {file ? file.name : "Drop an .xlsx or .csv here, or click to upload"}
          <input
            ref={fileInputRef}
            type="file"
            accept=".xlsx,.csv"
            className="hidden"
            onChange={(e) => handleFileSelect(e.target.files?.[0])}
          />
        </div>
        <div className="mt-3 flex justify-end">
          <button
            onClick={handleImport}
            disabled={!file || importing}
            className="rounded-lg bg-bx-navy px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
          >
            {importing ? "Uploading..." : "Import"}
          </button>
        </div>

        {importResult && <ImportProgress job={importResult} />}
      </div>

      {importResult?.status === "COMPLETED" && importResult?.candidate_ids?.length > 0 && (
        <div className="rounded-2xl border bg-white p-5 shadow-sm">
          <h3 className="mb-3 text-sm font-semibold text-gray-900">2. Launch</h3>
          {!job ? (
            <button
              onClick={handleLaunch}
              disabled={launching}
              className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
            >
              {launching ? "Launching..." : `Launch Thunder for ${importResult.candidate_ids.length} new candidates`}
            </button>
          ) : (
            <div className="space-y-3">
              <div className="h-3 w-full overflow-hidden rounded-full bg-gray-100">
                <div className="h-full bg-blue-500 transition-all" style={{ width: `${(processedCount / job.total_count) * 100}%` }} />
              </div>
              <div className="text-sm text-gray-700">
                {job.status === "COMPLETED" ? "Completed" : "Engaging candidates"}: {processedCount} of {job.total_count}
                {" — "}Success: {job.success_count} · Failed: {job.failed_count} · Skipped: {job.skipped_count}
              </div>
              {job.status === "COMPLETED" && job.errors.length > 0 && (
                <div>
                  <h4 className="text-xs font-semibold text-gray-700">Failed candidates</h4>
                  <ul className="mt-1 rounded-lg border border-red-200 bg-red-50 p-2 text-xs text-red-700">
                    {job.errors.map((e, i) => (
                      <li key={i}>{e.candidate_id}: {e.reason}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {importHistory.length > 0 && (
        <div className="rounded-2xl border bg-white p-5 shadow-sm">
          <h3 className="mb-3 text-sm font-semibold text-gray-900">Imports</h3>
          <div className="max-h-96 space-y-2 overflow-y-auto">
            {importHistory.map((historyJob) => (
              <div key={historyJob.id} className="rounded-lg border border-gray-200 bg-gray-50 p-3 text-xs">
                <div className="flex items-start justify-between gap-4">
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-semibold text-gray-900">{historyJob.file_name}</div>
                    <div className="mt-1 text-gray-600">
                      {historyJob.created_by_name ? `${historyJob.created_by_name} · ` : ""}
                      {historyJob.created_at ? new Date(historyJob.created_at).toLocaleString() : ""}
                    </div>
                    <ImportProgress job={historyJob} compact />
                  </div>
                  {ACTIVE.includes(historyJob.status) && (
                    <button
                      onClick={() => handleCancelImport(historyJob.id)}
                      className="rounded bg-red-100 px-2 py-1 font-semibold text-red-700 hover:bg-red-200"
                    >
                      Cancel
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

const STATUS_STYLE = {
  QUEUED: "bg-yellow-100 text-yellow-700",
  PROCESSING: "bg-blue-100 text-blue-700",
  COMPLETED: "bg-green-100 text-green-700",
  CANCELLED: "bg-gray-100 text-gray-700",
  FAILED: "bg-red-100 text-red-700",
};

// One import's progress: the bar, the counts, why rows (or the whole file) were not imported
function ImportProgress({ job, compact = false }) {
  const total = job.total_rows || 0;
  const pct = total ? Math.round(((job.processed || 0) / total) * 100) : 0;
  return (
    <div className={compact ? "mt-2 space-y-1" : "mt-4 space-y-2"}>
      <div className="flex items-center gap-2 text-xs text-gray-700">
        <span className={`rounded px-2 py-0.5 font-semibold ${STATUS_STYLE[job.status] || ""}`}>{job.status}</span>
        <span>
          {total ? `${(job.processed || 0).toLocaleString()} of ${total.toLocaleString()} rows` : "Reading the file..."}
          {" · "}New: <b>{(job.imported || 0).toLocaleString()}</b> · Duplicates skipped: <b>{(job.duplicates || 0).toLocaleString()}</b>
          {" · "}Not imported: <b>{(job.errors_count || 0).toLocaleString()}</b>
        </span>
      </div>
      {ACTIVE.includes(job.status) && (
        <div className="h-2 w-full overflow-hidden rounded-full bg-gray-100">
          <div className="h-full bg-blue-500 transition-all" style={{ width: `${pct}%` }} />
        </div>
      )}
      {job.failure && <div className="text-xs text-red-700">{job.failure}</div>}
      {!compact && job.error_rows?.length > 0 && (
        <ul className="max-h-48 overflow-y-auto rounded-lg border border-red-200 bg-red-50 p-2 text-xs text-red-700">
          {job.error_rows.map((e, i) => (
            <li key={i}>Row {e.row}{e.email ? ` (${e.email})` : ""}: {e.reason}</li>
          ))}
          {job.errors_count > job.error_rows.length && <li>…and {job.errors_count - job.error_rows.length} more</li>}
        </ul>
      )}
    </div>
  );
}
