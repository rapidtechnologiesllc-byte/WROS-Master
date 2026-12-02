// A forwarded email the system could not file on its own: what it was read as, and the choices for it
// (best guess first). Picking one does the work -- creates the candidate, files the email on a record,
// opens the job form prefilled, or turns it into a help desk ticket -- and closes the task.
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button, Input, Select } from "./ui";
import { getTaskEmail, resolveTaskEmail, searchTaskEmailTargets } from "../services/api/tasks";

const TICKET_IMPACTS = ["INDIVIDUAL", "DEPARTMENT", "MULTIPLE_DEPARTMENTS", "ORG_WIDE"];
const TICKET_URGENCIES = ["LOW", "MODERATE", "CRITICAL"];
const CANDIDATE_FIELDS = [["first_name", "First name"], ["last_name", "Last name"], ["email", "Email"], ["phone", "Phone"]];

const DONE_MESSAGES = {
  candidate_queued: "The candidate is being created; the resume and the email are added to their profile in a minute.",
  processed: "Done: the email is filed on the record.",
  ticket_opened: (r) => `Opened help desk ticket #${r.ticket_id}.`,
  set_aside: "Set aside. Nothing more to do.",
  ignored: "Set aside: the address is one of our own, so it is not a candidate.",
  needs_review: (r) => `Partly done: ${r.reason} A new task (#${r.task_id}) says what is left.`,
};

function TargetPicker({ taskId, kind, value, onChange }) {
  const [q, setQ] = useState("");
  const [results, setResults] = useState([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    const timer = setTimeout(() => {
      searchTaskEmailTargets(taskId, kind, q)
        .then((rows) => { if (live) { setResults(rows); setError(""); } })
        .catch((err) => { if (live) setError(`Could not search ${kind}s: ${err.message}`); });
    }, 250);
    return () => { live = false; clearTimeout(timer); };
  }, [taskId, kind, q]);

  return (
    <div className="space-y-2">
      <Input label={`Find the ${kind}`} value={q} placeholder="Name, email or ID" onChange={setQ} />
      {error ? <div className="text-xs text-rose-700">{error}</div> : null}
      <div className="max-h-48 overflow-y-auto rounded-lg border">
        {results.length === 0 ? (
          <div className="p-2 text-xs text-gray-500">No {kind} matches.</div>
        ) : results.map((r) => (
          <button key={r.id} type="button" onClick={() => onChange(r.id)}
                  className={`block w-full px-3 py-1.5 text-left text-sm hover:bg-bx-light ${value === r.id ? "bg-bx-orange/10 font-semibold" : ""}`}>
            {r.label} <span className="text-xs text-gray-500">{r.detail}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

export default function EmailTaskActions({ task, categories, people, functions, onDone }) {
  const navigate = useNavigate();
  const [email, setEmail] = useState(undefined);
  const [choice, setChoice] = useState("");
  const [targetId, setTargetId] = useState("");
  const [candidate, setCandidate] = useState({});
  const [ticket, setTicket] = useState({ category: "", impact: "INDIVIDUAL", urgency: "MODERATE", assigned_to_user_id: "", department_id: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState("");

  useEffect(() => {
    let live = true;
    getTaskEmail(task.id)
      .then((data) => {
        if (!live) return;
        setEmail(data);
        if (data) {
          setCandidate(data.candidate || {});
          setTicket((t) => ({ ...t, title: data.subject || "" }));
          const first = data.actions.find((a) => a.recommended && a.allowed) || data.actions.find((a) => a.allowed);
          setChoice(first?.action || "");
        }
      })
      .catch((err) => { if (live) { setEmail(null); setError(`Could not load the email: ${err.message}`); } });
    return () => { live = false; };
  }, [task.id]);

  if (email === undefined) return <div className="mb-4 text-sm text-gray-500">Loading the email…</div>;
  if (!email) return error ? <div className="mb-3 text-sm text-rose-700">{error}</div> : null;
  if (!email.open) {
    return <div className="mb-4 rounded-lg border bg-gray-50 p-3 text-sm text-gray-600">This email was already handled: {email.reason || email.status}.</div>;
  }

  const picked = email.actions.find((a) => a.action === choice);

  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      const result = await resolveTaskEmail(task.id, {
        action: choice,
        target_id: picked?.target ? targetId : null,
        candidate: choice === "CREATE_CANDIDATE" ? candidate : null,
        ticket: choice === "OPEN_TICKET" ? ticket : null,
      });
      if (result.status === "open_job_form") {
        navigate(result.link);
        return;
      }
      const message = DONE_MESSAGES[result.status];
      setDone(typeof message === "function" ? message(result) : message || "Done.");
      onDone();
    } catch (err) {
      setError(err.message || "That did not work.");
    } finally {
      setBusy(false);
    }
  };

  if (done) return <div className="mb-4 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{done}</div>;

  const categoryOptions = [{ value: "", label: "Select category..." },
    ...[...new Set(categories.map((c) => c.category))].map((c) => ({ value: c, label: c }))];
  const ready = choice && (!picked?.target || targetId) && (choice !== "OPEN_TICKET" || ticket.category);

  return (
    <div className="mb-4 rounded-xl border border-bx-orange/40 bg-bx-orange/5 p-3">
      <div className="mb-2 text-xs font-semibold uppercase text-gray-700">What should happen with this email?</div>
      <div className="mb-3 flex flex-wrap gap-2">
        {email.actions.filter((a) => a.allowed).map((a) => (
          <button key={a.action} type="button" onClick={() => { setChoice(a.action); setTargetId(""); setError(""); }}
                  className={`rounded-full border px-3 py-1.5 text-xs font-semibold transition ${choice === a.action
                    ? "border-bx-orange bg-bx-orange text-white" : "border-bx-border bg-white text-gray-700 hover:bg-bx-light"}`}>
            {a.label}{a.recommended ? " (suggested)" : ""}
          </button>
        ))}
      </div>

      {choice === "CREATE_CANDIDATE" ? (
        <div className="mb-3 grid grid-cols-2 gap-2">
          {CANDIDATE_FIELDS.map(([key, label]) => (
            <Input key={key} label={label} value={candidate[key] || ""} onChange={(v) => setCandidate({ ...candidate, [key]: v })} />
          ))}
          {email.resume ? <div className="col-span-2 text-xs text-gray-500">The resume {email.resume} is attached to their profile.</div> : null}
        </div>
      ) : null}

      {picked?.target ? (
        <div className="mb-3"><TargetPicker taskId={task.id} kind={picked.target} value={targetId} onChange={setTargetId} /></div>
      ) : null}

      {choice === "CREATE_JOB" ? (
        <div className="mb-3 text-xs text-gray-600">The job form opens with the email filled in; saving the job files this email on it.</div>
      ) : null}

      {choice === "OPEN_TICKET" ? (
        <div className="mb-3 space-y-2">
          <Input label="Ticket title" value={ticket.title || ""} onChange={(v) => setTicket({ ...ticket, title: v })} />
          <div className="flex flex-wrap gap-2">
            <Select label="Category" value={ticket.category} options={categoryOptions}
                    onChange={(v) => setTicket({ ...ticket, category: v,
                      department_id: categories.find((c) => c.category === v)?.department_id || "" })} />
            <Select label="Function" value={ticket.department_id} onChange={(v) => setTicket({ ...ticket, department_id: v })}
                    options={[{ value: "", label: "No function" }, ...functions]} />
            <Select label="Impact" value={ticket.impact} onChange={(v) => setTicket({ ...ticket, impact: v })}
                    options={TICKET_IMPACTS.map((v) => ({ value: v, label: v.replace(/_/g, " ") }))} />
            <Select label="Urgency" value={ticket.urgency} onChange={(v) => setTicket({ ...ticket, urgency: v })} options={TICKET_URGENCIES} />
          </div>
          <Select label="Assign to" value={ticket.assigned_to_user_id} onChange={(v) => setTicket({ ...ticket, assigned_to_user_id: v })}
                  options={[{ value: "", label: ticket.department_id ? "Next in the function (round-robin)" : "Me" },
                    ...people.map((u) => ({ value: u.user_id, label: `${u.user_name || u.user_email} (${u.user_email})` }))]} />
        </div>
      ) : null}

      {error ? <div className="mb-2 text-sm text-rose-700">{error}</div> : null}
      <Button onClick={submit} disabled={busy || !ready}>{busy ? "Working…" : picked?.label || "Choose an option"}</Button>
    </div>
  );
}
