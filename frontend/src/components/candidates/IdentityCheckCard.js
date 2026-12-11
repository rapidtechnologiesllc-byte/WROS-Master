// #709 (CEO 2026-12-10): the candidate's identity check on the Documents tab -- the Aadhaar and PAN they gave,
// matched to the profile's name and date of birth, with the score out of 100 and what is wrong or missing. An L1
// can only be booked once it passes (candidates in India added from the rule's start date). A card the AI could not
// read counts once HR opens it here and marks it Verified.
import { useCallback, useEffect, useState } from "react";
import { getIdentityCheck, rerunIdentityCheck } from "../../services/api/documents";

const CHECK_LABELS = {
  aadhaar_number_valid: "Aadhaar number is a valid number",
  pan_number_valid: "PAN is a person's PAN",
  pan_surname_initial: "PAN matches the surname",
  aadhaar_name: "Name on Aadhaar matches the profile",
  pan_name: "Name on PAN matches the profile",
  aadhar_card_number: "Aadhaar card shows the same number",
  aadhar_card_dob: "Aadhaar card shows the profile's date of birth",
  pan_card_number: "PAN card shows the same number",
  pan_card_dob: "PAN card shows the profile's date of birth",
};

const STATUS_STYLE = {
  PASS: "border-emerald-200 bg-emerald-50 text-emerald-800",
  FAIL: "border-red-200 bg-red-50 text-red-800",
  INCOMPLETE: "border-amber-200 bg-amber-50 text-amber-900",
};

export default function IdentityCheckCard({ candidateId, refreshKey }) {
  const [check, setCheck] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(
    async (again = false) => {
      if (!candidateId) return;
      setBusy(true);
      setError("");
      try {
        setCheck(again ? await rerunIdentityCheck(candidateId) : await getIdentityCheck(candidateId));
      } catch (err) {
        setError(`The identity check could not be ${again ? "run" : "loaded"}: ${err.message}`);
      } finally {
        setBusy(false);
      }
    },
    [candidateId],
  );

  useEffect(() => {
    load(false);
  }, [load, refreshKey]);

  const status = check?.status;
  return (
    <div className={`rounded-xl border px-4 py-3 text-sm ${STATUS_STYLE[status] || "border-gray-200 bg-white text-gray-700"}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold">
          Identity check (Aadhaar and PAN)
          {status ? `: ${status === "PASS" ? "passed" : status.toLowerCase()}, ${check.score}/100` : ""}
          {check && !check.required ? " — not needed for this candidate's L1" : ""}
        </div>
        <button
          type="button"
          onClick={() => load(true)}
          disabled={busy}
          className="rounded-lg border border-current px-3 py-1 text-xs font-semibold disabled:opacity-60"
        >
          {busy ? "Checking…" : "Check again"}
        </button>
      </div>
      {error ? (
        <div role="alert" className="mt-2 text-red-700">
          {error}
        </div>
      ) : null}
      {check?.reasons?.length ? (
        <ul className="mt-2 list-disc space-y-0.5 pl-5">
          {check.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      ) : null}
      {check?.checks && Object.keys(check.checks).length ? (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs font-semibold">How the score is made</summary>
          <ul className="mt-1 space-y-0.5 text-xs">
            {Object.entries(check.checks).map(([key, item]) => (
              <li key={key}>
                {item.result === "pass" ? "✓" : item.result === "fail" ? "✗" : "–"} {CHECK_LABELS[key] || key}:{" "}
                {item.points}/{item.of}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
