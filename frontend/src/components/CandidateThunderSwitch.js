// Thunder for this candidate, in the candidate's header. Off stops every automated Thunder message to them.
// Two switches apply: this candidate's own, and the organisation's (the whole of Thunder). When the organisation's
// is off, nothing goes to anyone, and this says so.
import { useEffect, useState } from "react";
import { getCandidateThunderStatus, updateCandidateThunderEnabled } from "../services/api/candidates";
import { getTenantThunderEnabled } from "../services/api/tenant";

export default function CandidateThunderSwitch({ candidateId }) {
  const [enabled, setEnabled] = useState(null);
  const [orgOn, setOrgOn] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!candidateId) return;
    getCandidateThunderStatus(candidateId)
      .then((data) => setEnabled(Boolean(data?.thunder_enabled ?? data?.enabled)))
      .catch((err) => setError(`Could not read Thunder: ${err.message}`));
    getTenantThunderEnabled()
      .then((data) => setOrgOn(Boolean(data?.thunder_enabled)))
      .catch(() => setOrgOn(true));
  }, [candidateId]);

  const flip = async () => {
    setBusy(true);
    setError("");
    try {
      await updateCandidateThunderEnabled(candidateId, !enabled);
      setEnabled(!enabled);
    } catch (err) {
      setError(`Could not change Thunder: ${err.message}`);
    } finally {
      setBusy(false);
    }
  };

  if (enabled === null && !error) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <span className="font-semibold text-gray-700">Thunder</span>
      <button type="button" role="switch" aria-checked={!!enabled} disabled={busy || enabled === null}
        onClick={flip}
        className={`relative inline-flex h-5 w-9 items-center rounded-full transition disabled:opacity-50 ${enabled ? "bg-emerald-500" : "bg-gray-300"}`}>
        <span className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition ${enabled ? "translate-x-4" : "translate-x-0.5"}`} />
      </button>
      <span className={enabled ? "text-emerald-700" : "text-rose-700"}>{enabled ? "On" : "Off"}</span>
      {!orgOn ? <span className="rounded bg-amber-50 px-2 py-0.5 text-amber-800">off for the whole organisation</span> : null}
      {error ? <span className="text-rose-700">{error}</span> : null}
    </div>
  );
}
