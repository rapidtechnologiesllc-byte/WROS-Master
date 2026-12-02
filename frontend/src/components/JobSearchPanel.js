// A job's boolean search (open requirements P906/P907, CEO 2026-11-16): the search the recruiter agent runs for the
// job, written by the system from the job's skills and editable by a recruiter (who can go back to the system's
// version). The search is edited as rows, as JobDiva lays it out: each requirement, its parts and their names, and
// the names left out. The boolean text is shown beside the rows. The candidates it found sit below, with the selected
// candidate's match, credibility, where they matched and outreach.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Button, TextArea } from "./ui";
import { BooleanSearchHelp, FoundWhere } from "./BooleanSearchHelp";
import {
  getJobSearchCriteria, listJobSearchMatches, resetJobSearchCriteria, runJobSearchNow, saveJobSearchCriteria,
  saveJobSearchRows,
} from "../services/api/jobSearch";
import { hasPermission } from "../utils/permissionsRoleTemplate";

const STATUS_LABELS = {
  CAPTURED: "Found, not contacted yet",
  CONTACTED: "Outreach sent",
  SKIPPED: "Not contacted",
};
const FILTERS = [
  { key: "all", label: "All" },
  { key: "CAPTURED", label: STATUS_LABELS.CAPTURED },
  { key: "CONTACTED", label: STATUS_LABELS.CONTACTED },
  { key: "SKIPPED", label: STATUS_LABELS.SKIPPED },
];
const when = (value) => (value ? new Date(value).toLocaleString() : "—");

// Splits text at a word that sits outside quotes and brackets: "a" OR "b" -> ['"a"', '"b"'].
function splitTop(text, word) {
  const parts = [];
  let depth = 0, quoted = false, current = "";
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === '"') quoted = !quoted;
    if (!quoted && ch === "(") depth += 1;
    if (!quoted && ch === ")") depth -= 1;
    if (!quoted && depth === 0 && text.slice(i, i + word.length + 2) === ` ${word} `) {
      parts.push(current.trim());
      current = "";
      i += word.length + 1;
      continue;
    }
    current += ch;
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

// True when the first "(" closes at the very end: "(a OR b)" yes, "(a) AND (b)" no.
function isWrapped(text) {
  if (!text.startsWith("(") || !text.endsWith(")")) return false;
  let depth = 0, quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === '"') quoted = !quoted;
    if (quoted) continue;
    if (ch === "(") depth += 1;
    if (ch === ")") {
      depth -= 1;
      if (depth === 0 && i < text.length - 1) return false;
    }
  }
  return true;
}

const unwrap = (text) => (isWrapped(text) ? text.slice(1, -1).trim() : text.trim());
const unquote = (text) => text.trim().replace(/^"|"$/g, "");

// The boolean search as its parts. Each requirement must match (AND); a requirement is one or more parts (a product
// skill is its family AND its product); each part matches any one of its names (OR); NOT (...) lists who is left out.
export function parseCriteria(query) {
  if (!query) return { requirements: [], excluded: [] };
  let body = query;
  let excluded = [];
  const notAt = query.indexOf(" NOT (");
  if (notAt > 0) {
    // the parser writes the exclusion as "x AND NOT (...)": the AND before it is not a requirement
    body = query.slice(0, notAt).replace(/\s+AND\s*$/, "");
    excluded = query.slice(notAt + 6, query.lastIndexOf(")")).split(" OR ").map(unquote);
  }
  const requirements = splitTop(body, "AND").map((group) =>
    splitTop(unwrap(group), "AND").map((part) => splitTop(unwrap(part), "OR").map(unquote)));
  return { requirements, excluded };
}

// The search as rows, from the server's rows when there are any, else from its text.
function rowsFrom(criteria) {
  if (criteria.structure) return JSON.parse(JSON.stringify(criteria.structure));
  const parsed = parseCriteria(criteria.query);
  return { joiner: "AND", requirements: parsed.requirements.map((parts) => ({ parts })), excluded: parsed.excluded };
}

// The boolean text the rows make. The server writes the stored text; this is the live preview.
const quoteName = (name) => `"${name.replace(/"/g, " ").split(/\s+/).filter(Boolean).join(" ")}"`;
const groupOf = (names) => {
  const quoted = names.map(quoteName);
  return quoted.length === 1 ? quoted[0] : `(${quoted.join(" OR ")})`;
};
export function renderRows(rows) {
  const requirements = rows.requirements
    .map((req) => req.parts.filter((names) => names.length).map(groupOf))
    .filter((parts) => parts.length)
    .map((parts) => (parts.length === 1 ? parts[0] : `(${parts.join(" AND ")})`));
  let text = requirements.join(` ${rows.joiner} `);
  const excluded = rows.excluded.filter(Boolean);
  if (excluded.length) text += ` AND NOT (${excluded.map(quoteName).join(" OR ")})`;
  return text;
}

// A name typed into a row: Enter or Add puts it in, and the box clears.
function NameInput({ placeholder, onAdd }) {
  const [text, setText] = useState("");
  const add = () => {
    if (!text.trim()) return;
    onAdd(text.trim());
    setText("");
  };
  return (
    <span className="inline-flex items-center gap-1">
      <input
        value={text}
        placeholder={placeholder}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }}
        className="w-48 rounded border border-gray-300 px-2 py-0.5 text-xs"
      />
      <button type="button" onClick={add} className="text-xs font-semibold text-blue-700 hover:underline">Add</button>
    </span>
  );
}

const CHIP = "inline-flex items-center gap-1 rounded-full border border-blue-100 bg-blue-50 px-2 py-0.5 text-xs text-blue-800";

// The search as rows. Each requirement must match; a requirement's parts must all match (a product is its family AND
// its product); a part matches any one of its names (OR); names left out are never shown.
function CriteriaRowsEditor({ rows, onChange }) {
  const replaceRequirement = (index, next) =>
    onChange({ ...rows, requirements: rows.requirements.map((r, k) => (k === index ? next : r)) });
  const removeRequirement = (index) =>
    onChange({ ...rows, requirements: rows.requirements.filter((_, k) => k !== index) });
  const addRequirement = () => onChange({ ...rows, requirements: [...rows.requirements, { parts: [[]] }] });
  const setPart = (index, partIndex, names) => {
    const req = rows.requirements[index];
    replaceRequirement(index, { parts: req.parts.map((p, k) => (k === partIndex ? names : p)) });
  };
  const addPart = (index) => replaceRequirement(index, { parts: [...rows.requirements[index].parts, []] });
  const removePart = (index, partIndex) => {
    const req = rows.requirements[index];
    const parts = req.parts.filter((_, k) => k !== partIndex);
    if (parts.length) replaceRequirement(index, { parts });
    else removeRequirement(index);
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 text-xs text-gray-700">
        <span>Requirements</span>
        <select
          value={rows.joiner}
          onChange={(e) => onChange({ ...rows, joiner: e.target.value })}
          className="rounded border border-gray-300 px-2 py-0.5 text-xs"
        >
          <option value="AND">all must match (AND)</option>
          <option value="OR">any may match (OR)</option>
        </select>
      </div>

      {rows.requirements.map((req, i) => (
        <div key={i} className="space-y-2 rounded-xl border border-gray-200 p-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-gray-700">Requirement {i + 1}</span>
            <button type="button" onClick={() => removeRequirement(i)} className="text-xs text-rose-700 hover:underline">
              Remove requirement
            </button>
          </div>
          {req.parts.map((names, j) => (
            <div key={j} className="space-y-1">
              {j > 0 ? <div className="text-[10px] font-semibold text-gray-400">AND</div> : null}
              <div className="flex flex-wrap items-center gap-1">
                {names.map((name, k) => (
                  <span key={`${name}-${k}`} className={CHIP}>
                    {name}
                    <button type="button" aria-label={`Remove ${name}`}
                      onClick={() => setPart(i, j, names.filter((_, n) => n !== k))}
                      className="text-blue-600 hover:text-blue-900">×</button>
                  </span>
                ))}
                {!names.length ? <span className="text-[11px] text-gray-400">any one of these names</span> : null}
                <NameInput placeholder="add a name (any one matches)" onAdd={(v) => setPart(i, j, [...names, v])} />
                {req.parts.length > 1 ? (
                  <button type="button" onClick={() => removePart(i, j)} className="text-xs text-rose-700 hover:underline">
                    Remove part
                  </button>
                ) : null}
              </div>
            </div>
          ))}
          <button type="button" onClick={() => addPart(i)} className="text-xs font-semibold text-blue-700 hover:underline">
            + AND another part (for example the product)
          </button>
        </div>
      ))}
      <button type="button" onClick={addRequirement} className="text-xs font-semibold text-blue-700 hover:underline">
        + Add a requirement
      </button>

      <div className="space-y-1 pt-1">
        <div className="text-xs font-semibold uppercase text-gray-500">Left out (never shown)</div>
        <div className="flex flex-wrap items-center gap-1">
          {rows.excluded.map((name, k) => (
            <span key={`${name}-${k}`} className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-xs text-rose-700">
              {name}
              <button type="button" aria-label={`Stop leaving out ${name}`}
                onClick={() => onChange({ ...rows, excluded: rows.excluded.filter((_, n) => n !== k) })}
                className="hover:text-rose-900">×</button>
            </span>
          ))}
          <NameInput placeholder="leave out a name" onAdd={(v) => onChange({ ...rows, excluded: [...rows.excluded, v] })} />
        </div>
      </div>
    </div>
  );
}

// The read-only view of a search (for people who cannot edit it).
function CriteriaView({ query }) {
  const { requirements, excluded } = parseCriteria(query);
  return (
    <div className="space-y-2">
      <div className="text-xs font-semibold uppercase text-gray-500">Every requirement must match</div>
      {requirements.map((parts, i) => (
        <div key={i} className="space-y-1">
          {i > 0 ? <div className="text-[10px] font-semibold text-gray-400">AND</div> : null}
          {parts.map((names, j) => (
            <div key={j} className="flex flex-wrap items-center gap-1">
              {j > 0 ? <span className="text-[10px] font-semibold text-gray-400">AND</span> : null}
              <span className="rounded-full bg-blue-50 px-2 py-0.5 text-xs font-semibold text-blue-800">{names[0]}</span>
              {names.slice(1).map((name) => (
                <span key={name} className="rounded-full border border-blue-100 px-2 py-0.5 text-xs text-blue-700">{name}</span>
              ))}
            </div>
          ))}
        </div>
      ))}
      {excluded.length ? (
        <>
          <div className="pt-2 text-xs font-semibold uppercase text-gray-500">Left out (never shown)</div>
          <div className="flex flex-wrap gap-1">
            {excluded.map((name) => (
              <span key={name} className="rounded-full bg-rose-50 px-2 py-0.5 text-xs text-rose-700 line-through">{name}</span>
            ))}
          </div>
        </>
      ) : null}
    </div>
  );
}

// Best matches first, then the most credible.
const byRelevance = (a, b) => (b.score - a.score) || ((b.credibility ?? -1) - (a.credibility ?? -1));

function CandidateDetail({ match }) {
  if (!match) {
    return <div className="p-6 text-center text-sm text-gray-500">Select a candidate to see where they matched.</div>;
  }
  return (
    <div className="space-y-4 p-4">
      <div>
        <Link className="text-base font-semibold text-blue-600 hover:underline" to={`/candidates/${match.candidate_id}`}>
          {match.name}
        </Link>
        <div className="text-xs text-gray-500">
          {[match.title, match.location, match.experience_years != null ? `${match.experience_years} yrs` : null]
            .filter(Boolean).join(" · ") || "—"}
        </div>
      </div>
      <div className="grid grid-cols-2 gap-2">
        <div className="rounded-xl bg-blue-50 p-3">
          <div className="text-[11px] font-semibold uppercase text-blue-700">Match</div>
          <div className="text-2xl font-bold text-blue-900">{match.score}%</div>
          <div className="text-[11px] text-blue-700">how well the skills, years and recency fit</div>
        </div>
        <div className="rounded-xl bg-emerald-50 p-3">
          <div className="text-[11px] font-semibold uppercase text-emerald-700">Credibility</div>
          <div className="text-2xl font-bold text-emerald-900">{match.credibility == null ? "—" : `${match.credibility}%`}</div>
          <div className="text-[11px] text-emerald-700">how far the profile can be trusted</div>
        </div>
      </div>
      <div>
        <div className="mb-1 text-xs font-semibold uppercase text-gray-500">Where it matched</div>
        <FoundWhere found={match.found} />
        {match.snippet ? <div className="mt-2 text-xs italic text-gray-500">{match.snippet}</div> : null}
      </div>
      <div>
        <div className="mb-1 text-xs font-semibold uppercase text-gray-500">Outreach</div>
        <div className="text-sm font-semibold text-gray-900">{STATUS_LABELS[match.status] || match.status}</div>
        {match.note ? <div className="text-xs text-gray-500">{match.note}</div> : null}
        {match.contacted_at ? <div className="text-xs text-gray-500">{when(match.contacted_at)}</div> : null}
      </div>
      <div className="rounded-lg bg-gray-50 p-3 text-[11px] text-gray-500">
        Credibility starts at 100%. Points come off for a phone or email shared with another candidate, no contact
        details on the profile, roles that overlap in time, or no role history on file.
      </div>
    </div>
  );
}

export default function JobSearchPanel({ jobId }) {
  const [criteria, setCriteria] = useState(null);
  const [matches, setMatches] = useState([]);
  const [rows, setRows] = useState(null);
  const [text, setText] = useState("");
  const [editingText, setEditingText] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [filter, setFilter] = useState("all");
  const [selectedId, setSelectedId] = useState(null);
  const canEdit = hasPermission("jobs", "edit");

  const load = useCallback(async () => {
    try {
      const [loaded, found] = await Promise.all([getJobSearchCriteria(jobId), listJobSearchMatches(jobId)]);
      setCriteria(loaded);
      setText(loaded.query);
      setRows(rowsFrom(loaded));
      setMatches(found?.matches || []);
      setError("");
    } catch (err) {
      console.error(`[JobSearchPanel] Failed to load the search for ${jobId}:`, err);
      setError(`Couldn't load this job's search: ${err.message}`);
    }
  }, [jobId]);

  useEffect(() => {
    load();
  }, [load]);

  const visible = useMemo(
    () => matches.filter((m) => filter === "all" || m.status === filter).sort(byRelevance),
    [matches, filter],
  );

  // Keep a candidate selected: the first visible one when nothing (or something filtered out) is selected.
  useEffect(() => {
    if (!visible.length) {
      setSelectedId(null);
    } else if (!visible.some((m) => m.candidate_id === selectedId)) {
      setSelectedId(visible[0].candidate_id);
    }
  }, [visible, selectedId]);

  const act = async (label, call, done) => {
    setBusy(label);
    setError("");
    setNotice("");
    try {
      const result = await call();
      setNotice(done(result));
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  };

  if (!criteria) {
    return <div className="rounded-2xl border bg-white p-6 text-sm text-gray-500 shadow-sm">{error || "Loading…"}</div>;
  }

  const rowsChanged = Boolean(rows) && JSON.stringify(rows) !== JSON.stringify(rowsFrom(criteria));
  const rowsText = rows ? renderRows(rows) : "";
  const rowsUsable = rowsText.length > 0;
  const textChanged = editingText && text.trim() !== criteria.query;
  const changed = rowsChanged || textChanged;
  const selected = visible.find((m) => m.candidate_id === selectedId) || null;

  return (
    <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
      <div className="space-y-3 rounded-2xl border bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm font-semibold text-gray-900">Boolean search for this job</div>
          <div className="text-xs text-gray-500">
            {criteria.edited ? `Edited by ${criteria.edited_by_name || "a recruiter"} ${when(criteria.edited_at)}` : "Written by the system from the job's skills"}
            {" · "}Last run {when(criteria.last_run_at)}
          </div>
        </div>
        <div className="space-y-4">
          <div>
            {canEdit && rows ? (
              <CriteriaRowsEditor rows={rows} onChange={setRows} />
            ) : (
              <CriteriaView query={criteria.boolean_query} />
            )}
          </div>
          <div className="space-y-3">
            <div className="text-xs font-semibold uppercase text-gray-500">The boolean search</div>
            <code className="block whitespace-pre-wrap break-words rounded-lg bg-gray-50 p-2 text-xs text-gray-800">
              {rowsChanged ? rowsText : criteria.query}
            </code>
            <BooleanSearchHelp />
            {criteria.edited ? (
              <div className="text-xs text-gray-500">The system's version: <code className="rounded bg-gray-100 px-1">{criteria.generated_query}</code></div>
            ) : null}
            {canEdit ? (
              <div>
                <button type="button"
                  onClick={() => { setEditingText((v) => !v); setText(criteria.query); }}
                  className="text-xs font-semibold text-blue-700 hover:underline">
                  {editingText ? "Hide the text editor" : "Edit as text"}
                </button>
                {editingText ? (
                  <div className="mt-2 space-y-2">
                    <TextArea label="Search as text" value={text} onChange={setText} rows={3} />
                    <Button disabled={!!busy || !text.trim() || text.trim() === criteria.query}
                      onClick={() => act("savetext", () => saveJobSearchCriteria(jobId, text.trim()),
                        () => "Search saved as text: it is used from the next run.")}>
                      {busy === "savetext" ? "Saving…" : "Save the text"}
                    </Button>
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
        </div>
        {error ? <div className="text-xs text-rose-700">{error}</div> : null}
        {notice ? <div className="text-xs text-emerald-700">{notice}</div> : null}
        {canEdit ? (
          <div className="flex flex-wrap gap-2">
            <Button disabled={!rowsChanged || !!busy || !rowsUsable}
              onClick={() => act("save", () => saveJobSearchRows(jobId, rows), () => "Search saved: it is used from the next run.")}>
              {busy === "save" ? "Saving…" : "Save search"}
            </Button>
            {criteria.edited ? (
              <Button variant="secondary" disabled={!!busy}
                onClick={() => act("reset", () => resetJobSearchCriteria(jobId), () => "Back to the system's version.")}>
                Use the system's version
              </Button>
            ) : null}
            <Button variant="secondary" disabled={!!busy || changed}
              title={changed ? "Save the search first" : undefined}
              onClick={() => act("run", () => runJobSearchNow(jobId),
                (r) => `${r.captured} new candidate${r.captured === 1 ? "" : "s"} found${r.emails_queued ? `, ${r.emails_queued} written to` : ""}.`)}>
              {busy === "run" ? "Searching…" : "Run search now"}
            </Button>
          </div>
        ) : null}
      </div>

      <div className="space-y-4">
        <section className="min-w-0 rounded-2xl border bg-white shadow-sm">
          <div className="flex flex-wrap items-center gap-2 border-b p-3">
            {FILTERS.map((f) => {
              const count = f.key === "all" ? criteria.matches.total : criteria.matches[{ CAPTURED: "captured", CONTACTED: "contacted", SKIPPED: "skipped" }[f.key]];
              const active = filter === f.key;
              return (
                <button key={f.key} type="button" onClick={() => setFilter(f.key)}
                  className={`rounded-full px-3 py-1 text-xs font-semibold ${active ? "bg-blue-600 text-white" : "bg-gray-100 text-gray-700 hover:bg-gray-200"}`}>
                  {f.label} <span className="opacity-75">{count ?? 0}</span>
                </button>
              );
            })}
          </div>
          <div className="max-h-[70vh] overflow-auto">
            <table className="w-full text-left text-sm">
              <thead className="sticky top-0 bg-gray-50 text-xs font-semibold text-gray-700">
                <tr>
                  <th className="px-3 py-2">Candidate</th>
                  <th className="px-3 py-2 text-right">Match</th>
                  <th className="px-3 py-2 text-right">Cred.</th>
                  <th className="px-3 py-2">Outreach</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {visible.map((m) => {
                  const active = m.candidate_id === selectedId;
                  return (
                    <tr key={m.candidate_id} onClick={() => setSelectedId(m.candidate_id)}
                      className={`cursor-pointer ${active ? "bg-blue-50" : "hover:bg-gray-50"}`}>
                      <td className="px-3 py-2">
                        <div className="font-semibold text-gray-900">{m.name}</div>
                        <div className="text-xs text-gray-500">{m.title || "—"}</div>
                      </td>
                      <td className="px-3 py-2 text-right font-semibold text-blue-800">{m.score}%</td>
                      <td className="px-3 py-2 text-right text-emerald-800">{m.credibility == null ? "—" : `${m.credibility}%`}</td>
                      <td className="px-3 py-2 text-xs text-gray-700">{STATUS_LABELS[m.status] || m.status}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {!visible.length ? (
              <div className="py-8 text-center text-sm text-gray-500">
                {matches.length ? "Nobody in this group." : "Nobody found yet: run the search."}
              </div>
            ) : null}
          </div>
        </section>

        <aside className="min-w-0 rounded-2xl border bg-white shadow-sm">
          <CandidateDetail match={selected} />
        </aside>
      </div>
    </div>
  );
}
