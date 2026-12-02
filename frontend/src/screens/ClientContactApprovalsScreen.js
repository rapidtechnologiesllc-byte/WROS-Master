// Client contact approvals (client contact confidentiality, step 2; CEO 2026-11-27/28): a message to a client's
// contacts sent by someone who is not the client's account manager, client owner, its Partner or the CEO waits here.
// Those people approve or reject it; "approve for this purpose from now on" adds a standing approval (never for
// invoices, payment reminders or statements: those need an approval every time). The person who sent it sees their own
// held messages here, with the contact's address masked.
import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Card } from "../components/ui";
import {
  approveHeldMessage, listHeldMessages, rejectHeldMessage,
} from "../services/api/clientContactApprovals";
import cx from "../utils/cx";
import { useSoftRefresh } from "../utils/softRefresh";

const STATUS_LABELS = { PENDING: "Waiting", RELEASED: "Approved", REJECTED: "Rejected", EXPIRED: "Expired" };
const STATUS_STYLES = {
  PENDING: "bg-amber-50 text-amber-700",
  RELEASED: "bg-emerald-50 text-emerald-700",
  REJECTED: "bg-rose-50 text-rose-700",
  EXPIRED: "bg-gray-100 text-gray-600",
};

const when = (value) => (value ? new Date(value).toLocaleString() : "");
const words = (value) => (value || "").replace(/_/g, " ").toLowerCase();

function Decide({ message, onDone }) {
  const [reason, setReason] = useState("");
  const [standing, setStanding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const run = async (action) => {
    setBusy(true);
    setError("");
    try {
      const result = action === "approve"
        ? await approveHeldMessage(message.id, standing, reason)
        : await rejectHeldMessage(message.id, reason);
      onDone(result);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-3 rounded-lg border bg-gray-50 p-3">
      {error ? <div className="mb-2 text-xs text-rose-700">{error}</div> : null}
      <textarea
        className="w-full rounded-lg border px-2 py-1.5 text-sm"
        rows={2}
        placeholder="Reason (optional)"
        value={reason}
        onChange={(e) => setReason(e.target.value)}
      />
      {!message.standing_allowed ? (
        <div className="mt-1 text-xs text-gray-500">
          {message.financial ? "Financial messages need an approval every time." : "This kind of message needs an approval every time."}
        </div>
      ) : (
        <label className="mt-1 flex items-center gap-2 text-xs text-gray-700">
          <input type="checkbox" checked={standing} onChange={(e) => setStanding(e.target.checked)} />
          Approve {words(message.purpose)} messages to these contacts from now on
        </label>
      )}
      <div className="mt-2 flex gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => run("approve")}
          className="rounded-lg bg-emerald-600 px-3 py-1.5 text-sm text-white disabled:opacity-50"
        >
          Approve and send
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => run("reject")}
          className="rounded-lg border border-rose-300 px-3 py-1.5 text-sm text-rose-700 disabled:opacity-50"
        >
          Reject
        </button>
      </div>
    </div>
  );
}

export default function ClientContactApprovalsScreen() {
  const [params] = useSearchParams();
  const [messages, setMessages] = useState([]);
  const [filter, setFilter] = useState("PENDING");
  const [selected, setSelected] = useState(params.get("id"));
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await listHeldMessages(filter);
      setMessages(data.held_messages || []);
      setError("");
    } catch (err) {
      setError(`Could not load the held messages: ${err.message}`);
    } finally {
      setLoading(false);
    }
  }, [filter]);
  useSoftRefresh(load);

  useEffect(() => {
    load();
  }, [load]);

  const decided = (result) => {
    setNotice(result.status === "RELEASED" ? `Approved: ${result.outcome}.`
      : result.status === "PENDING" ? `Approved for your client; waiting for ${result.waiting_for_clients} more.`
        : result.reason ? `Not sent: ${result.reason}.` : "Rejected.");
    setSelected(null);
    load();
  };

  return (
    <Card
      title="Client contact approvals"
      subtitle="Messages to a client's contacts from anyone but its account manager, client owner, Partner or the CEO wait here for approval."
    >
      <div className="px-5 py-4">
        {error ? <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</div> : null}
        {notice ? <div className="mb-3 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-700">{notice}</div> : null}
        <select
          className="mb-3 w-52 rounded-lg border px-2 py-1.5 text-sm"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        >
          <option value="">All</option>
          {Object.entries(STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        {loading ? <div className="text-sm text-gray-500">Loading...</div> : null}
        {!loading && messages.length === 0 ? (
          <div className="text-sm text-gray-500">Nothing here.</div>
        ) : null}
        <div className="space-y-2">
          {messages.map((m) => (
            <div
              key={m.id}
              className={cx("rounded-lg border p-3", selected === m.id && "border-orange-300 bg-orange-50")}
            >
              <button type="button" className="w-full text-left" onClick={() => setSelected(selected === m.id ? null : m.id)}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className={cx("rounded px-2 py-0.5 text-xs", STATUS_STYLES[m.status])}>{STATUS_LABELS[m.status] || m.status}</span>
                  <span className="text-sm font-medium text-gray-900">
                    {words(m.purpose)} {words(m.channel)} to {m.clients.map((c) => c.name).join(", ")}
                  </span>
                  {m.financial ? <span className="rounded bg-violet-50 px-2 py-0.5 text-xs text-violet-700">Financial</span> : null}
                </div>
                <div className="mt-1 text-xs text-gray-600">
                  From {m.requested_by} · {when(m.created_at)} · To {m.recipients.join(", ")}
                </div>
                {m.reason ? <div className="mt-1 text-xs text-gray-500">{m.reason}</div> : null}
                {m.status === "PENDING" && m.expires_at ? (
                  <div className="mt-1 text-xs text-gray-500">Expires {when(m.expires_at)} if nobody decides.</div>
                ) : null}
              </button>
              {selected === m.id && m.can_decide ? <Decide message={m} onDone={decided} /> : null}
              {selected === m.id && !m.can_decide && m.status === "PENDING" ? (
                <div className="mt-2 text-xs text-gray-500">Waiting for the client's account manager, client owner, its Partner or the CEO.</div>
              ) : null}
            </div>
          ))}
        </div>
      </div>
    </Card>
  );
}
