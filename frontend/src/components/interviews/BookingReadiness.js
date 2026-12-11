// #709 (CEO 2026-12-10): the schedule form says what stands in the way of booking this round before anyone picks a
// time -- the 90-day rejection, an archived candidate, no email, a closed job and, for an L1, the 5+ years, the
// screening call, the identity check (Aadhaar and PAN) and a second upcoming L1. The server decides (the booking
// refuses with the same list); this only shows it.
import { useEffect, useState } from "react";
import { getBookingReadiness } from "../../services/api/interviews";

export default function BookingReadiness({ candidateId, level, jobId }) {
  const [state, setState] = useState({ loading: false, data: null, error: "" });

  useEffect(() => {
    if (!candidateId || !level) {
      setState({ loading: false, data: null, error: "" });
      return undefined;
    }
    let alive = true;
    setState({ loading: true, data: null, error: "" });
    getBookingReadiness({ candidateId, level, jobId })
      .then((data) => alive && setState({ loading: false, data, error: "" }))
      .catch((err) => alive && setState({ loading: false, data: null, error: err.message }));
    return () => {
      alive = false;
    };
  }, [candidateId, level, jobId]);

  if (!level) return null;
  if (state.loading) {
    return <div className="md:col-span-2 text-xs text-gray-500">Checking the requirements for this round…</div>;
  }
  if (state.error) {
    return (
      <div role="alert" className="md:col-span-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
        The requirements could not be checked ({state.error}). Booking still checks them.
      </div>
    );
  }
  const data = state.data;
  if (!data) return null;
  const identity = data.identity_required && data.identity?.status
    ? ` Identity check: ${data.identity.status.toLowerCase()}, ${data.identity.score}/100.`
    : "";
  if (data.ready) {
    return (
      <div role="status" className="md:col-span-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
        Every requirement for this round is met.{identity}
      </div>
    );
  }
  return (
    <div role="alert" className="md:col-span-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
      <div className="font-semibold">This round can&apos;t be booked yet:</div>
      <ul className="mt-1 list-disc space-y-0.5 pl-4">
        {data.blockers.map((b) => (
          <li key={b.rule}>{b.message}</li>
        ))}
      </ul>
    </div>
  );
}
