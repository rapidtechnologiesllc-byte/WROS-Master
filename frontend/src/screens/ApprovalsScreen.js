// #801 -- Approvals: the candidate emails Thunder proposes, held until Flash approves or rejects them.
// Each proposal shows the candidate signal it is based on. The body is shown as text, never as HTML.
import React, { useCallback, useEffect, useState } from "react";
import {
  approveThunderApproval,
  listThunderApprovals,
  rejectThunderApproval,
} from "../services/api/thunderApprovals";

export const bodyAsText = (html) => {
  if (!html) return "";
  const doc = new DOMParser().parseFromString(html, "text/html");
  return (doc.body.textContent || "").replace(/\n{3,}/g, "\n\n").trim();
};

export default function ApprovalsScreen() {
  const [status, setStatus] = useState("PENDING");
  const [approvals, setApprovals] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await listThunderApprovals(status);
      setApprovals(data?.approvals || []);
    } catch (err) {
      setError(err?.message || "Could not load approvals.");
    } finally {
      setLoading(false);
    }
  }, [status]);

  useEffect(() => {
    load();
  }, [load]);

  const decide = async (approval, action) => {
    setBusyId(approval.id);
    setError("");
    try {
      if (action === "approve") await approveThunderApproval(approval.id);
      else await rejectThunderApproval(approval.id);
      await load();
    } catch (err) {
      setError(err?.message || `Could not ${action} this email.`);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="p-6 max-w-4xl mx-auto">
      <div className="flex items-center justify-between mb-4">
        <h1 className="text-xl font-semibold text-gray-900">Email approvals</h1>
        <select
          className="border rounded-lg px-3 py-1.5 text-sm"
          value={status}
          onChange={(e) => setStatus(e.target.value)}
          aria-label="Filter by status"
        >
          <option value="PENDING">Waiting for approval</option>
          <option value="APPROVED">Approved</option>
          <option value="REJECTED">Rejected</option>
        </select>
      </div>

      {error && <div className="mb-3 rounded-lg bg-red-50 text-red-700 text-sm px-3 py-2">{error}</div>}
      {loading && <div className="text-sm text-gray-500">Loading…</div>}
      {!loading && approvals.length === 0 && (
        <div className="text-sm text-gray-500">No emails in this list.</div>
      )}

      <div className="space-y-4">
        {approvals.map((a) => (
          <div key={a.id} className="bg-white border rounded-2xl shadow-sm p-5">
            <div className="flex items-start justify-between gap-4">
              <div>
                <div className="text-xs text-gray-500">
                  Candidate {a.candidate_id} · step {a.step} · proposed {a.proposed_at || "—"}
                </div>
                <div className="font-semibold text-gray-900 mt-1">{a.subject || "(no subject)"}</div>
              </div>
              <span className="text-xs rounded-full bg-gray-100 px-2 py-1 text-gray-700">{a.status}</span>
            </div>

            <div className="mt-3 text-xs">
              <div className="text-gray-500">Based on</div>
              <div className="text-gray-800">{a.signal || "No signal recorded"}</div>
            </div>

            <pre className="mt-3 whitespace-pre-wrap text-sm text-gray-800 bg-gray-50 rounded-lg p-3">
              {bodyAsText(a.body_html)}
            </pre>

            {a.status === "PENDING" && (
              <div className="mt-3 flex gap-2">
                <button
                  type="button"
                  disabled={busyId === a.id}
                  onClick={() => decide(a, "approve")}
                  className="rounded-lg bg-emerald-600 text-white text-sm px-4 py-1.5 disabled:opacity-50"
                >
                  Approve and send
                </button>
                <button
                  type="button"
                  disabled={busyId === a.id}
                  onClick={() => decide(a, "reject")}
                  className="rounded-lg border text-sm px-4 py-1.5 disabled:opacity-50"
                >
                  Reject
                </button>
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
