// Picks the employee or candidate a ticket is about from a search, so the ticket is linked to the record
// (its Related to column, its steps' links) instead of carrying a typed name.
import { useEffect, useState } from "react";
import { Input } from "./ui";
import { searchTicketPeople } from "../services/api/tickets";

export default function PersonPicker({ label = "Person", value, onChange }) {
  const [q, setQ] = useState(value?.label || "");
  const [results, setResults] = useState([]);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open || value) return undefined;
    let live = true;
    const timer = setTimeout(() => {
      searchTicketPeople(q)
        .then((rows) => { if (live) { setResults(rows); setError(""); } })
        .catch((err) => { if (live) setError(`Could not search people: ${err.message}`); });
    }, 250);
    return () => { live = false; clearTimeout(timer); };
  }, [q, open, value]);

  if (value) {
    return (
      <div className="flex items-end gap-2">
        <div className="flex-1">
          <div className="mb-1 text-xs font-semibold text-gray-700">{label}</div>
          <div className="rounded-xl border border-bx-border bg-gray-50 px-3 py-2 text-sm">
            {value.label} <span className="text-xs text-gray-500">({value.kind === "employee" ? "employee" : "candidate"})</span>
          </div>
        </div>
        <button type="button" className="pb-2 text-xs text-gray-500 underline" onClick={() => { onChange(null); setQ(""); }}>
          Change
        </button>
      </div>
    );
  }
  return (
    <div className="space-y-2">
      <Input label={`${label} (search by name or email)`} value={q} onChange={(v) => { setQ(v); setOpen(true); }} />
      {error ? <div className="text-xs text-rose-700">{error}</div> : null}
      {open && q.trim() ? (
        <div className="max-h-48 overflow-y-auto rounded-lg border">
          {results.length === 0 ? (
            <div className="p-2 text-xs text-gray-500">No employee or candidate matches "{q}".</div>
          ) : results.map((r) => (
            <button key={`${r.kind}-${r.id}`} type="button"
                    onClick={() => onChange({ kind: r.kind, id: r.id, label: r.label })}
                    className="block w-full px-3 py-1.5 text-left text-sm hover:bg-bx-light">
              {r.label} <span className="text-xs text-gray-500">{r.detail} · {r.kind}</span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}
