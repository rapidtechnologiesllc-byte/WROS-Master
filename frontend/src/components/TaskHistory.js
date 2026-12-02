// The task's history: every event logged about it -- what we sent and what came back (email), notes, updates,
// and calls, texts, chats and meetings people log. Sortable by any column, filterable by kind.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Button, Input, Select } from "./ui";
import { getTaskCommunications, logTaskCommunication } from "../services/api/tasks";

const CHANNELS = [
  ["EMAIL", "Email"], ["CHAT", "Chat"], ["TEAMS", "Teams"], ["SMS", "Text (SMS)"],
  ["WHATSAPP", "WhatsApp"], ["CALL", "Call"], ["IN_PERSON", "In person / meeting"],
];
const KIND_FILTERS = [["ALL", "All events"], ["SENT", "Sent"], ["RECEIVED", "Received"], ["NOTE", "Notes and updates"]];
const COLUMNS = [
  ["at", "When"], ["event", "Event"], ["channel", "Channel"], ["counterpart", "Who"],
  ["details", "What"], ["status", "Status"], ["actor_name", "Logged by"],
];

function eventLabel(item) {
  if (item.kind === "note") return "Note";
  if (item.kind === "update") return "Update";
  if (item.direction === "OUT") return "Sent";
  if (item.direction === "IN") return "Received";
  return "Event";
}

function kindOf(item) {
  if (item.kind === "note" || item.kind === "update") return "NOTE";
  return item.direction === "OUT" ? "SENT" : "RECEIVED";
}

function valueOf(item, key) {
  switch (key) {
    case "at": return item.at || "";
    case "event": return eventLabel(item);
    case "channel": return (item.channel || "").replace("_", " ");
    case "counterpart": return item.counterpart || "";
    case "details": return `${item.subject || ""} ${item.summary || ""}`.trim();
    case "status": return item.status || "";
    case "actor_name": return item.actor_name || "";
    default: return "";
  }
}

export default function TaskHistory({ taskId }) {
  const [items, setItems] = useState(null);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("ALL");
  const [sort, setSort] = useState({ key: "at", dir: "asc" });
  const [logging, setLogging] = useState(false);
  const [form, setForm] = useState({ direction: "OUT", channel: "CALL", counterpart: "", subject: "", summary: "" });
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => getTaskCommunications(taskId)
    .then(setItems)
    .catch((err) => setError(`Could not load the history: ${err.message}`)), [taskId]);
  useEffect(() => { load(); }, [load]);

  const rows = useMemo(() => {
    const kept = (items || []).filter((item) => filter === "ALL" || kindOf(item) === filter);
    const sign = sort.dir === "asc" ? 1 : -1;
    return [...kept].sort((a, b) => {
      const x = valueOf(a, sort.key).toString().toLowerCase();
      const y = valueOf(b, sort.key).toString().toLowerCase();
      return x < y ? -sign : x > y ? sign : 0;
    });
  }, [items, filter, sort]);

  const toggleSort = (key) => setSort((s) => (s.key === key ? { key, dir: s.dir === "asc" ? "desc" : "asc" } : { key, dir: "asc" }));
  const arrow = (key) => (sort.key === key ? (sort.dir === "asc" ? " ▲" : " ▼") : "");

  const save = async () => {
    setBusy(true);
    setError("");
    try {
      await logTaskCommunication(taskId, form);
      setForm({ direction: "OUT", channel: "CALL", counterpart: "", subject: "", summary: "" });
      setLogging(false);
      await load();
    } catch (err) {
      setError(err.message || "Could not log the event.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mb-4">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs font-semibold uppercase text-gray-500">History{items ? ` (${items.length})` : ""}</div>
        <div className="flex items-center gap-2">
          <Select label="" value={filter} onChange={setFilter} options={KIND_FILTERS.map(([value, label]) => ({ value, label }))} />
          <button type="button" className="text-xs font-semibold text-bx-orange hover:underline" onClick={() => setLogging((v) => !v)}>
            {logging ? "Cancel" : "+ Log a call, text, chat or meeting"}
          </button>
        </div>
      </div>
      {error ? <div className="mb-2 text-xs text-rose-700">{error}</div> : null}
      {logging ? (
        <div className="mb-3 space-y-2 rounded-lg border border-gray-200 p-3">
          <div className="grid grid-cols-2 gap-2">
            <Select label="Channel" value={form.channel} onChange={(v) => setForm({ ...form, channel: v })}
              options={CHANNELS.map(([value, label]) => ({ value, label }))} />
            <Select label="Direction" value={form.direction} onChange={(v) => setForm({ ...form, direction: v })}
              options={[{ value: "OUT", label: "We sent it / said it" }, { value: "IN", label: "They sent it / said it" }]} />
          </div>
          <Input label="Who (name, number or address)" value={form.counterpart} onChange={(v) => setForm({ ...form, counterpart: v })} />
          <Input label="Subject (optional)" value={form.subject} onChange={(v) => setForm({ ...form, subject: v })} />
          <label className="block">
            <div className="mb-1 text-xs font-semibold text-gray-700">What was said or agreed *</div>
            <textarea className="w-full rounded-xl border border-bx-border bg-white px-3 py-2 text-sm outline-none focus:border-bx-orange"
              rows={3} value={form.summary} onChange={(e) => setForm({ ...form, summary: e.target.value })} />
          </label>
          <Button onClick={save} disabled={busy || !form.summary.trim()}>{busy ? "Saving..." : "Log it"}</Button>
        </div>
      ) : null}
      {items === null ? (
        <div className="text-xs text-gray-500">Loading...</div>
      ) : rows.length === 0 ? (
        <div className="text-xs text-gray-500">Nothing logged for this filter yet.</div>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-gray-200">
          <table className="w-full text-left text-xs">
            <thead className="bg-gray-50 text-gray-500">
              <tr>
                {COLUMNS.map(([key, label]) => (
                  <th key={key} className="cursor-pointer select-none px-2 py-2 font-semibold hover:text-gray-800"
                    onClick={() => toggleSort(key)}>
                    {label}{arrow(key)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((item) => (
                <tr key={`${item.kind}-${item.id}`} className="border-t border-gray-100 align-top">
                  <td className="whitespace-nowrap px-2 py-2 text-gray-600">{item.at ? new Date(item.at).toLocaleString() : ""}</td>
                  <td className="px-2 py-2 font-medium text-gray-800">{eventLabel(item)}</td>
                  <td className="px-2 py-2 text-gray-600">{(item.channel || "").replace("_", " ").toLowerCase()}</td>
                  <td className="px-2 py-2 text-gray-700">{item.counterpart || "--"}</td>
                  <td className="px-2 py-2 text-gray-700">
                    {item.subject ? <div className="font-medium">{item.subject}</div> : null}
                    {item.summary ? <div className="whitespace-pre-wrap">{item.summary}</div> : null}
                  </td>
                  <td className="px-2 py-2 text-gray-600">{item.status || "--"}</td>
                  <td className="px-2 py-2 text-gray-600">{item.actor_name || "System"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
