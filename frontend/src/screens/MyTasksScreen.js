// S-434 -- org-wide Task Dashboard.
// Two-layer ranking (per Avinash's 2026-08-04 correction): everything
// due today or overdue is unconditionally on this list regardless of
// Priority (no blended score could bury a Low-priority due-today
// task); Priority only orders within that guaranteed set. Upcoming
// Urgent tasks (not due today) show separately, never mixed in.
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { AlertCircle, CheckCircle, X } from "lucide-react";
import { Card, Button, Input, Select } from "../components/ui";
import {
  approveTaskReplyDraft, assignTask, completeTask, reopenTask, withdrawTask, confirmUrgentTask, createTask, discardTaskReplyDraft, getMyDayTasks,
  getScheduledTasks, getTask, getTaskOptions, getTaskReplyDraft, getUpcomingUrgentTasks,
} from "../services/api/tasks";
import { getAssignees } from "../services/api/tasks";
import EmailTaskActions from "../components/EmailTaskActions";
import PersonPicker from "../components/PersonPicker";
import ItemLines from "../components/ItemLines";
import TaskHistory from "../components/TaskHistory";
import TaskUpdateModal from "../components/TaskUpdateModal";
import ExpenseReviewModal from "../components/ExpenseReviewModal";
import { SubmitFeedbackModal } from "./tabs/InterviewsTab";
import { getFeedbackForm, markCandidateNoShow, submitInterviewFeedback } from "../services/api/interviews";
import { ROUTES } from "../utils/Routes";
import { hasPermission } from "../utils/permissionsRoleTemplate";
import { canRaiseTickets } from "../utils/screenAccess";
import { connectOutlook, disconnectOutlook, getOutlookStatus } from "../services/api/msgraph";
import { createTicket, createTicketFromTemplate, getTicketCategories, getTicketTemplates } from "../services/api/tickets";
import { useSoftRefresh } from "../utils/softRefresh";

const TICKET_IMPACTS = ["INDIVIDUAL", "DEPARTMENT", "MULTIPLE_DEPARTMENTS", "ORG_WIDE"];
const TICKET_URGENCIES = ["LOW", "MODERATE", "CRITICAL"];
const TASK_PRIORITIES = ["LOW", "MEDIUM", "HIGH", "URGENT"];

const PRIORITY_STYLES = {
  URGENT: "bg-red-100 text-red-800 border-red-300",
  HIGH: "bg-amber-100 text-amber-800 border-amber-300",
  MEDIUM: "bg-bx-orange/10 text-bx-orange border-bx-orange/30",
  LOW: "bg-gray-100 text-gray-600 border-gray-200",
};

function isOverdue(task, now) {
  return task.due_date && new Date(task.due_date) < now && task.status !== "COMPLETED";
}

// The task itself (CEO 2026-11-02: "click on the task shouldnt open candidate but the exact step or the
// task and what has to be done on it"): what is needed, who it is about, the email behind it and, when
// the system drafted an answer, that reply to approve (edit first if needed) or discard.
const SUBMIT_FEEDBACK = "SUBMIT_FEEDBACK";
const REVIEW_EXPENSE = "REVIEW_EXPENSE";
const OPEN_FINANCE = "OPEN_FINANCE";

// The same form as the candidate's Interviews tab; submitting it is what closes the task.
function TaskFeedbackModal({ task, onClose, onDone }) {
  const [form, setForm] = useState(null);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let live = true;
    getFeedbackForm(task.interview_id)
      .then((data) => { if (live) setForm(data); })
      .catch((err) => { if (live) setNotice(err?.message || "Could not open this interview."); });
    return () => { live = false; };
  }, [task.interview_id]);

  const submit = async (values) => {
    try {
      setLoading(true);
      setNotice("");
      await submitInterviewFeedback({
        interviewId: task.interview_id,
        interviewerId: values.interviewerId,
        technicalScore: Number(values.technical_score),
        communicationScore: Number(values.communication_score),
        problemSolvingScore: Number(values.problem_solving_score),
        cultureFitScore: Number(values.culture_fit_score),
        comments: values.comments.trim(),
        recommendation: values.recommendation,
      });
      onDone("Feedback submitted. The task is closed.");
    } catch (err) {
      setNotice(err?.message || "Could not submit the feedback.");
      setLoading(false);
    }
  };

  const noShow = async () => {
    try {
      setLoading(true);
      setNotice("");
      await markCandidateNoShow(task.interview_id);
      onDone("Recorded. We emailed the candidate to reschedule and the task is closed.");
    } catch (err) {
      setNotice(err?.message || "Could not record that.");
      setLoading(false);
    }
  };

  if (!form && !notice) return null;
  return (
    <SubmitFeedbackModal
      interview={form || { id: task.interview_id }}
      panelMembers={form?.panel_members || []}
      loggedInInterviewerId={task.assigned_to_user_id}
      loading={loading}
      notice={notice}
      noticeType="error"
      onClose={onClose}
      onSubmit={submit}
      onNoShow={noShow}
    />
  );
}

const personLabel = (u) => `${u.user_name || u.user_email} (${u.user_email})`;
const EMPTY_TASK = { title: "", priority: "MEDIUM", due_date: "", is_external: false, assigned_to_user_id: "", department_id: "" };
// A template whose title names the person gets a name field, even when its list of fields omits one
const templateFields = (template) => (
  template.title_template.includes("{employee_name}") && !template.fields.some((f) => f.key === "employee_name")
    ? [{ key: "employee_name", label: "Person (name)", type: "text", required: true }, ...template.fields]
    : template.fields
);
const EMPTY_TICKET = {
  title: "", description: "", impact: "INDIVIDUAL", urgency: "MODERATE", category: "", is_external: false,
  assigned_to_user_id: "", department_id: "", template_code: "", fields: {}, about: null,
};

// One field of a ticket template: text, textarea, date, number, select or yes/no
function TemplateField({ field, value, onChange, person, onPerson }) {
  const label = `${field.label}${field.required ? " *" : ""}`;
  if (field.key === "employee_name") {
    return <PersonPicker label={label} value={person} onChange={onPerson} />;
  }
  if (field.type === "lines") {
    return <ItemLines label={label} value={value} onChange={onChange} />;
  }
  if (field.type === "select" || field.type === "yesno") {
    const options = field.type === "yesno" ? ["Yes", "No"] : field.options || [];
    return <Select label={label} value={value || ""} onChange={onChange}
                   options={[{ value: "", label: "Select..." }, ...options.map((o) => ({ value: o, label: o }))]} />;
  }
  if (field.type === "textarea") {
    return (
      <label className="block w-full">
        <div className="mb-1 text-xs font-semibold text-gray-700">{label}</div>
        <textarea className="w-full rounded-xl border border-bx-border bg-white px-3 py-2 text-sm outline-none focus:border-bx-orange"
                  rows={2} value={value || ""} onChange={(e) => onChange(e.target.value)} />
      </label>
    );
  }
  return <Input label={label} type={field.type === "date" ? "date" : field.type === "number" ? "number" : "text"}
                value={value || ""} onChange={onChange} />;
}

function TaskPanel({ task, people, categories, functions, onClose, onNavigate, onComplete, onLogUpdate, onSubmitFeedback, onChanged }) {
  const [draft, setDraft] = useState(undefined);
  const [full, setFull] = useState(false); // full screen, or the side panel
  const [reason, setReason] = useState("");
  // Reassign target: "u:<user id>" for a person, "f:<function id>" for a function (round-robin)
  const [target, setTarget] = useState("");
  const reassign = () => {
    const [kind, id] = [target.slice(0, 1), target.slice(2)];
    return act(
      () => assignTask(task.id, kind === "f" ? { departmentId: id, reason } : { assignedToUserId: id, reason }),
      kind === "f" ? "Reassigned to the function; the next person in round-robin has it and was emailed."
                   : "Reassigned. They have been emailed.");
  };
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState("");

  useEffect(() => {
    let cancelled = false;
    getTaskReplyDraft(task.id)
      .then((data) => { if (!cancelled) { setDraft(data); setText(data?.text || ""); } })
      .catch((err) => {
        console.error("[TaskPanel] Failed to load the drafted reply:", err);
        if (!cancelled) { setDraft(null); setError(`Could not load the drafted reply: ${err.message}`); }
      });
    return () => { cancelled = true; };
  }, [task.id]);

  const act = async (fn, message) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      setDone(message);
      setDraft(null);
      onChanged();
    } catch (err) {
      setError(err.message || "That did not work.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/30" onClick={onClose}>
      <div className={`h-full w-full overflow-y-auto bg-white p-5 shadow-xl ${full ? "" : "max-w-xl"}`} onClick={(e) => e.stopPropagation()}>
        <div className="mb-3 flex items-start justify-between gap-3">
          <div>
            <div className="text-xs text-gray-500">Task #{task.id} · {task.priority}{task.due_date ? ` · due ${new Date(task.due_date).toLocaleString()}` : ""}</div>
            <h2 className="text-base font-semibold text-gray-900">{task.title}</h2>
            {task.related_name ? (
              <div className="mt-1 text-sm text-gray-600">
                About {task.related_kind ? task.related_kind.toLowerCase() : ""}{" "}
                {task.related_link ? (
                  <button className="text-blue-600 hover:underline" onClick={() => onNavigate({ ...task, link: task.related_link })}>
                    {task.related_name}
                  </button>
                ) : task.related_name}
              </div>
            ) : null}
          </div>
          <div className="flex items-center gap-3"><button className="text-xs font-semibold text-gray-500 hover:text-gray-800" onClick={() => setFull((v) => !v)}>{full ? "Restore" : "Maximize"}</button><button className="text-gray-400 hover:text-gray-700" onClick={onClose} aria-label="Close"><X className="h-5 w-5" /></button></div>
        </div>

        {done ? <div className="mb-3 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{done}</div> : null}
        {error ? <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</div> : null}

        {draft ? (
          <div className="mb-4 rounded-xl border border-blue-200 bg-blue-50 p-3">
            <div className="mb-1 text-xs font-semibold uppercase text-blue-800">
              Drafted reply · {draft.composed_by === "claude" ? "written by Claude" : "written from the job record"}
            </div>
            {draft.their_email ? (
              <div className="mb-2 rounded-lg bg-white p-2 text-xs text-gray-600 whitespace-pre-wrap">
                <span className="font-semibold text-gray-800">Their email: </span>{draft.their_email.slice(0, 1200)}
              </div>
            ) : null}
            <div className="mb-1 text-xs text-gray-600">Subject: {draft.subject}</div>
            <textarea
              className="h-48 w-full rounded-lg border border-gray-300 p-2 text-sm focus:border-bx-orange focus:outline-none"
              value={text}
              onChange={(e) => setText(e.target.value)}
              disabled={busy}
            />
            <div className="mt-1 text-[11px] text-gray-500">Greeting, your name and the opt-out line are added when it is sent.</div>
            <div className="mt-2 flex gap-2">
              <Button onClick={() => act(() => approveTaskReplyDraft(task.id, text), "Approved. Thunder sends it in the candidate's thread and closes this task.")} disabled={busy || !text.trim()}>
                {busy ? "Sending…" : "Approve and send"}
              </Button>
              <Button variant="ghost" onClick={() => act(() => discardTaskReplyDraft(task.id), "Draft discarded.")} disabled={busy}>Discard draft</Button>
            </div>
          </div>
        ) : draft === undefined ? (
          <div className="mb-4 text-sm text-gray-500">Loading…</div>
        ) : null}

        <div className="mb-1 text-xs font-semibold uppercase text-gray-500">What this is about</div>
        <div className="mb-4 whitespace-pre-wrap rounded-lg border bg-gray-50 p-3 text-sm text-gray-700">
          {task.description || "No details were recorded on this task."}
        </div>

        <TaskHistory taskId={task.id} />

        {task.status !== "COMPLETED" && task.category === "MAILBOX_INTAKE" ? (
          <EmailTaskActions task={task} people={people} categories={categories} functions={functions} onDone={onChanged} />
        ) : null}

        {task.status !== "COMPLETED" && (task.link || task.candidate_id) && !task.system_action ? (
          <div className="mb-4">
            <Button onClick={() => { onNavigate(task); onClose(); }}>Go and do it</Button>
          </div>
        ) : null}

        {task.status !== "COMPLETED" ? (
          <div className="mb-4 flex items-end gap-2">
            <Select label="Reassign to" value={target} onChange={setTarget}
                    options={[{ value: "", label: "Choose a person or a function..." },
                      ...people.map((u) => ({ value: `u:${u.user_id}`, label: `Person: ${personLabel(u)}` })),
                      ...functions.map((f) => ({ value: `f:${f.value}`, label: `Function (round-robin): ${f.label}` }))]} />
            <Button variant="ghost" disabled={busy || !target || target === `u:${task.assigned_to_user_id}`}
                    onClick={reassign}>
              Reassign
            </Button>
          </div>
        ) : null}

        {task.status !== "COMPLETED" && task.status !== "CANCELLED" ? (
          <div className="mb-4 space-y-2">
            <Input label="Reason (kept on the task's history)" value={reason} onChange={setReason} />
            <Button variant="ghost" disabled={busy || reason.trim().length < 3}
                    onClick={() => act(() => withdrawTask(task.id, reason.trim()), "Withdrawn. Its open steps are withdrawn with it.")}>
              Withdraw
            </Button>
          </div>
        ) : null}

        {task.status === "CANCELLED" ? (
          <div className="mb-4 space-y-2 rounded-lg border bg-gray-50 p-3">
            <div className="text-sm text-gray-600">This task was withdrawn.</div>
            <Input label="Reason to reopen" value={reason} onChange={setReason} />
            <Button variant="ghost" disabled={busy || reason.trim().length < 3}
                    onClick={() => act(() => reopenTask(task.id, reason.trim()), "Reopened.")}>
              Reopen
            </Button>
          </div>
        ) : null}

        {task.status !== "COMPLETED" && task.system_action === SUBMIT_FEEDBACK ? (
          <Button variant="ghost" onClick={() => { onSubmitFeedback(task); onClose(); }}>Submit feedback</Button>
        ) : task.status !== "COMPLETED" ? (
          <div className="flex gap-2">
            <Button variant="ghost" onClick={() => onLogUpdate(task)}>Log update</Button>
            <Button variant="ghost" onClick={() => { onComplete(task.id); onClose(); }}>Mark complete</Button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

function TaskRow({ task, now, onComplete, onConfirmUrgent, onNavigate, onLogUpdate, onSubmitFeedback, onOpen, functionNames = {} }) {
  const overdue = isOverdue(task, now);
  return (
    <tr className="border-b border-bx-border last:border-0">
      <td className="py-2 px-3 text-xs text-gray-500">#{task.id}</td>
      <td className="py-2 px-3">
        <button
          onClick={() => onOpen(task)}
          className="text-sm font-medium text-blue-600 hover:underline cursor-pointer text-left"
        >
          {task.title}
        </button>
        {task.priority_challenged && (
          <div className="mt-1 text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-bx px-2 py-1 inline-flex items-center gap-2">
            Thunder: {task.priority_challenge_note}
            <button
              className="underline font-medium"
              onClick={() => onConfirmUrgent(task.id)}
            >
              Confirm Urgent anyway
            </button>
          </div>
        )}
      </td>
      <td className="py-2 px-3 text-sm">
        {task.related_name ? (
          <div>
            {task.related_link ? (
              <button className="text-left text-blue-600 hover:underline" onClick={() => onNavigate({ ...task, link: task.related_link })}>
                {task.related_name}
              </button>
            ) : (
              <span className="text-gray-800">{task.related_name}</span>
            )}
            <div className="text-[11px] uppercase tracking-wide text-gray-400">{task.related_kind}</div>
          </div>
        ) : (
          <span className="text-xs text-gray-400">--</span>
        )}
      </td>
      <td className="py-2 px-3 text-sm text-gray-700">{task.assigned_to_name || <span className="text-xs text-gray-400">Unassigned</span>}</td>
      <td className="py-2 px-3">
        <span className={`inline-block text-xs font-semibold px-2 py-0.5 rounded-bx border ${PRIORITY_STYLES[task.priority] || ""}`}>
          {task.priority}
        </span>
      </td>
      <td className={`py-2 px-3 text-sm ${overdue || task.is_escalated ? "text-red-600 font-semibold" : "text-gray-600"}`}>
        {task.due_date ? new Date(task.due_date).toLocaleString() : "--"}
        {task.is_escalated && <span className="ml-1 text-[10px] uppercase tracking-wide">escalated</span>}
      </td>
      <td className="py-2 px-3 text-xs text-gray-500">{task.department_id ? functionNames[task.department_id] || "Retired function" : "--"}</td>
      <td className="py-2 px-3 text-xs text-gray-500">{task.is_external ? "Yes" : "No"}</td>
      <td className="py-2 px-3 whitespace-nowrap">
        {task.status !== "COMPLETED" && task.system_action === SUBMIT_FEEDBACK && (
          <button className="text-xs font-semibold text-bx-orange hover:underline" onClick={() => onSubmitFeedback(task)}>
            Submit feedback
          </button>
        )}
        {task.status !== "COMPLETED" && task.system_action === OPEN_FINANCE && (
          <button className="text-xs font-semibold text-bx-orange hover:underline" onClick={() => onOpen(task)}>
            Open in Finance
          </button>
        )}
        {task.status !== "COMPLETED" && task.system_action === REVIEW_EXPENSE && (
          <button className="text-xs font-semibold text-bx-orange hover:underline" onClick={() => onOpen(task)}>
            Review expense
          </button>
        )}
        {task.status !== "COMPLETED" && !task.system_action && (
          <div className="flex flex-col items-start gap-1">
            <button
              className="text-xs font-semibold text-bx-orange hover:underline"
              onClick={() => onLogUpdate(task)}
            >
              Log update
            </button>
            <button
              className="text-xs font-semibold text-emerald-700 hover:underline"
              onClick={() => onComplete(task.id)}
            >
              Mark complete
            </button>
          </div>
        )}
      </td>
    </tr>
  );
}

// Outlook mail capture: emails with known candidates/employees are logged
// to their History (subject, direction, time, link -- never the body).
function OutlookConnection({ onError }) {
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);

  const refresh = () => getOutlookStatus().then(setStatus).catch(() => setStatus({ linked: false }));
  useEffect(() => {
    refresh();
  }, []);

  const connect = async () => {
    setBusy(true);
    try {
      await connectOutlook();
    } catch (err) {
      onError(err.message || "Could not start the Microsoft sign-in.");
      setBusy(false);
    }
  };

  const disconnect = async () => {
    setBusy(true);
    try {
      await disconnectOutlook();
      await refresh();
    } catch (err) {
      onError(err.message || "Could not disconnect Outlook.");
    } finally {
      setBusy(false);
    }
  };

  if (!status) return null;
  if (!status.linked) {
    return (
      <div className="flex items-center gap-2 text-xs text-gray-600">
        {status.last_error && <span className="text-amber-700">{status.last_error}</span>}
        <Button variant="secondary" onClick={connect} disabled={busy}>Connect Outlook</Button>
      </div>
    );
  }
  return (
    <div className="flex flex-col items-end text-xs text-gray-600">
      <span>
        Outlook: <span className="font-semibold text-gray-800">{status.account_email || "connected"}</span>
        {status.last_synced_at && ` · last sync ${new Date(status.last_synced_at).toLocaleString()}`}
        <button className="ml-2 underline hover:text-gray-900" onClick={disconnect} disabled={busy}>Disconnect</button>
      </span>
      {status.mail_access === false && status.last_error && (
        <span className="mt-1 text-amber-700">{status.last_error}</span>
      )}
    </div>
  );
}

export default function MyTasksScreen() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [tasks, setTasks] = useState([]);
  const [upcoming, setUpcoming] = useState([]);
  const [scheduled, setScheduled] = useState([]);
  const [updatingTask, setUpdatingTask] = useState(null);
  const [feedbackTask, setFeedbackTask] = useState(null);
  const [openTask, setOpenTask] = useState(null);
  const [reviewTask, setReviewTask] = useState(null);
  const [loading, setLoading] = useState(true);
  const [showCreate, setShowCreate] = useState(false);
  const [mode, setMode] = useState("TASK"); // TASK | TICKET
  const [form, setForm] = useState(EMPTY_TASK);
  const [ticketForm, setTicketForm] = useState(EMPTY_TICKET);
  // #742: every employee can raise a ticket (CEO 2026-12-11); the form is offered on the right its endpoints check
  const ticketsAllowed = canRaiseTickets();
  const [people, setPeople] = useState([]);
  const [functions, setFunctions] = useState([]);
  const [templates, setTemplates] = useState([]);
  const [categories, setCategories] = useState([]);
  const [actionError, setActionError] = useState(null);
  const [actionSuccess, setActionSuccess] = useState(null);
  const now = new Date();

  const load = async () => {
    try {
      const [daily, urgentUpcoming, followUps] = await Promise.all([
        getMyDayTasks(), getUpcomingUrgentTasks(), getScheduledTasks(),
      ]);
      setTasks(daily || []);
      setUpcoming(urgentUpcoming || []);
      setScheduled(followUps || []);
    } catch (err) {
      console.error("Could not load your tasks:", err);
    } finally {
      setLoading(false);
    }
  };
  useSoftRefresh(load);

  useEffect(() => {
    const outlook = searchParams.get("outlook");
    if (outlook === "connected") {
      setActionSuccess("Outlook connected. Emails with candidates and employees will appear on their History within 15 minutes.");
    } else if (outlook === "error") {
      setActionError(`Outlook was not connected: ${searchParams.get("reason") || "Microsoft sign-in failed"}`);
    }
    if (outlook) setSearchParams({}, { replace: true });
  }, [searchParams, setSearchParams]);

  // Task emails link here with ?task=<id> when the task has no record of its own: open that task
  useEffect(() => {
    const taskId = Number(searchParams.get("task"));
    if (!taskId || loading) return;
    const found = [...tasks, ...upcoming, ...scheduled].find((t) => t.id === taskId);
    setSearchParams({}, { replace: true });
    const open = (task) => {
      if (task.system_action === REVIEW_EXPENSE) setReviewTask(task);
      else if (task.system_action === OPEN_FINANCE) navigate(task.link);
      else setOpenTask(task);
    };
    if (found) open(found);
    // Not on today's lists (a ticket due later, a completed task): fetch it on its own
    else getTask(taskId).then(open).catch((err) => setActionError(`Task #${taskId} could not be opened: ${err.message}`));
  }, [searchParams, setSearchParams, loading, tasks, upcoming, scheduled, navigate]);

  useEffect(() => {
    load();
    if (ticketsAllowed) {
      getTicketCategories().then(setCategories).catch((err) => setActionError(`Could not load help desk categories: ${err.message}`));
      getTicketTemplates()
        .then((rows) => setTemplates(rows || []))
        .catch((err) => setActionError(`Could not load the ticket templates: ${err.message}`));
    }
    getTaskOptions()
      .then((opts) => setFunctions(opts?.functions || []))
      .catch((err) => setActionError(`Could not load the functions: ${err.message}`));
    getAssignees()
      .then((rows) => setPeople(rows))
      .catch((err) => setActionError(`Could not load the people list: ${err.message}`));
  }, [ticketsAllowed]);

  const handleComplete = async (taskId) => {
    try {
      await completeTask(taskId);
      setActionSuccess(`Task #${taskId} completed.`);
      load();
    } catch {
      setActionError("Could not complete task.");
    }
  };

  // An expense task opens its review; any other task its panel
  const openOrReview = (task) => {
    if (task.system_action === REVIEW_EXPENSE) setReviewTask(task);
    else if (task.system_action === OPEN_FINANCE) navigate(task.link);
    else setOpenTask(task);
  };

  const handleConfirmUrgent = async (taskId) => {
    try {
      await confirmUrgentTask(taskId);
      setActionSuccess("Urgent confirmed.");
      load();
    } catch {
      setActionError("Could not confirm.");
    }
  };

  const handleUpdateSaved = (saved) => {
    setUpdatingTask(null);
    setActionSuccess(
      saved?.follow_up_task_id
        ? `Update saved. Next action added as task #${saved.follow_up_task_id}.`
        : "Update saved."
    );
    load();
  };

  const handleNavigateTask = (task) => {
    // The task's own deep link wins (an in-app path set by whoever raised the task).
    if (task.link) {
      navigate(task.link);
      return;
    }
    // Tasks raised before links existed: open the record the task is linked to; the title is
    // only a fallback hint.
    const title = task.title || "";
    const isInterviewTask = Boolean(task.interview_id) || title.includes("Submit feedback") || title.includes("Interview");
    if (isInterviewTask && task.candidate_id) {
      // Interviews (schedule, panel, feedback) live on the candidate's Interview tab
      navigate(`/candidates/${task.candidate_id}?tab=interview`);
    } else if (title.includes("Submit Offer")) {
      navigate(ROUTES.OFFERS_LISTING);
    } else if (title.includes("Timesheet")) {
      navigate("/my-timesheet");
    } else if (task.candidate_id) {
      // Profile has the notes, history trail and stage bar for this candidate
      navigate(`/candidates/${task.candidate_id}`);
    } else if (title.includes("Review candidate") || isInterviewTask) {
      navigate("/candidates");
    } else if (title.startsWith("LinkedIn:")) {
      // Candidate record not created yet: work the item in the pipeline
      navigate("/candidates?view=linkedin");
    } else {
      // No record behind it (e.g. a forwarded email): the task itself is the work -- open it
      setUpdatingTask(task);
    }
  };

  const handleCreate = async (e) => {
    e.preventDefault();
    if (!form.title.trim()) return;
    try {
      const created = await createTask({
        title: form.title,
        priority: form.priority,
        due_date: form.due_date ? new Date(form.due_date).toISOString() : null,
        is_external: form.is_external,
        assigned_to_user_id: form.assigned_to_user_id || null, // empty = me, or the function's round-robin
        department_id: form.department_id || null,
      });
      if (created?.priority_challenged) {
        setActionError(`Thunder: ${created.priority_challenge_note}`);
      } else {
        setActionSuccess(`Task #${created.id} created.`);
      }
      setForm(EMPTY_TASK);
      setShowCreate(false);
      load();
    } catch (err) {
      setActionError(`Could not create the task: ${err.message}`);
    }
  };

  const handleCreateTicket = async (e) => {
    e.preventDefault();
    if (!ticketForm.template_code && (!ticketForm.title.trim() || !ticketForm.category)) return;
    try {
      const routing = { assigned_to_user_id: ticketForm.assigned_to_user_id || null, department_id: ticketForm.department_id || null };
      const created = ticketForm.template_code
        ? await createTicketFromTemplate({
          template_code: ticketForm.template_code, fields: ticketForm.fields, impact: ticketForm.impact,
          urgency: ticketForm.urgency, is_external: ticketForm.is_external, ...routing,
          about_employee_id: ticketForm.about?.kind === "employee" ? ticketForm.about.id : null,
          about_candidate_id: ticketForm.about?.kind === "candidate" ? ticketForm.about.id : null,
        })
        : await createTicket({ ...ticketForm, ...routing });
      const owner = people.find((u) => u.user_id === created.assigned_to_user_id);
      setActionSuccess(`Ticket #${created.id} created and assigned to ${owner ? personLabel(owner) : "you"}.`);
      setTicketForm(EMPTY_TICKET);
      setShowCreate(false);
      load();
    } catch (err) {
      setActionError(`Could not create the ticket: ${err.message}`);
    }
  };

  const categoryOptions = [
    { value: "", label: "Select category..." },
    ...[...new Set(categories.map((c) => c.category))].map((c) => ({ value: c, label: c })),
  ];
  const peopleOptions = people.map((u) => ({ value: u.user_id, label: personLabel(u) }));
  const functionOptions = [{ value: "", label: "No function" }, ...functions];
  const functionNames = Object.fromEntries(functions.map((f) => [f.value, f.label]));
  // Picking a category fills in the function its route sends tickets to (it can be changed)
  const template = templates.find((t) => t.code === ticketForm.template_code);
  const templateOptions = [{ value: "", label: "Blank ticket (describe it yourself)" },
    ...templates.map((t) => ({ value: t.code, label: `${t.group_name}: ${t.name}` }))];
  // A template sets the category, function, impact and urgency (all can still be changed) and its fields
  const pickTemplate = (code) => {
    const t = templates.find((x) => x.code === code);
    setTicketForm(t ? { ...ticketForm, template_code: code, fields: {}, about: null, category: t.category,
      department_id: t.department_id || "", impact: t.impact, urgency: t.urgency }
      : { ...ticketForm, template_code: "", fields: {}, about: null });
  };
  const pickCategory = (category) => {
    const route = categories.find((c) => c.category === category);
    setTicketForm({ ...ticketForm, category, department_id: route?.department_id || "" });
  };

  return (
    <div className="p-6 max-w-5xl mx-auto">
      {/* Action Error Banner */}
      {actionError && (
        <div className="mb-6 p-4 bg-red-50 border border-red-200 rounded-lg">
          <div className="flex items-start gap-3">
            <AlertCircle className="w-5 h-5 text-red-600 flex-shrink-0 mt-0.5" />
            <div className="flex-1">
              <p className="text-red-700 text-sm font-medium">{actionError}</p>
            </div>
            <button
              onClick={() => setActionError(null)}
              className="text-red-600 hover:text-red-800 flex-shrink-0"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>
      )}

      {/* Action Success Banner */}
      {actionSuccess && (
        <div className="mb-6 p-4 bg-green-50 border border-green-200 rounded-lg">
          <div className="flex items-start gap-3">
            <CheckCircle className="w-5 h-5 text-green-600 flex-shrink-0 mt-0.5" />
            <div className="flex-1">
              <p className="text-green-700 text-sm font-medium">{actionSuccess}</p>
            </div>
            <button
              onClick={() => setActionSuccess(null)}
              className="text-green-600 hover:text-green-800 flex-shrink-0"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>
      )}

      <div className="flex items-center justify-between mb-4">
        <div>
          <p className="text-sm text-gray-500">Due today, overdue or with no due date -- guaranteed on this list regardless of priority.</p>
        </div>
        <div className="flex items-center gap-4">
          <OutlookConnection onError={setActionError} />
          {/* Hiring Manager Review opens from here, not the menu (CEO 2026-11-09) */}
          {hasPermission("candidate-review", "view") || hasPermission("rehire-approval", "view") ? (
            <Button variant="ghost" onClick={() => navigate("/hm-review")}>Hiring Manager Review</Button>
          ) : null}
          <Button onClick={() => setShowCreate((s) => !s)}>+ New Task</Button>
        </div>
      </div>

      {showCreate && (
        <Card bodyClassName="px-5 py-5" title={mode === "TASK" ? "New Task" : "New Help Desk Ticket"}>
          <div className="mb-4 flex gap-2 text-xs font-semibold">
            <button
              type="button"
              className={`px-3 py-1.5 rounded-full border transition ${mode === "TASK" ? "bg-bx-orange text-white border-bx-orange" : "bg-white text-gray-600 border-bx-border hover:bg-bx-light"}`}
              onClick={() => setMode("TASK")}
            >
              Task
            </button>
            {ticketsAllowed && (
              <button
                type="button"
                className={`px-3 py-1.5 rounded-full border transition ${mode === "TICKET" ? "bg-bx-orange text-white border-bx-orange" : "bg-white text-gray-600 border-bx-border hover:bg-bx-light"}`}
                onClick={() => setMode("TICKET")}
              >
                Help Desk Ticket
              </button>
            )}
          </div>

          {mode === "TASK" || !ticketsAllowed ? (
            <form onSubmit={handleCreate} className="space-y-3">
              <Input label="Task title" value={form.title} onChange={(v) => setForm({ ...form, title: v })} />
              <div className="flex flex-wrap gap-3">
                <Select label="Priority" value={form.priority} onChange={(v) => setForm({ ...form, priority: v })} options={TASK_PRIORITIES} />
                <Input label="Due date" type="datetime-local" value={form.due_date} onChange={(v) => setForm({ ...form, due_date: v })} />
                <Select label="Function" value={form.department_id} onChange={(v) => setForm({ ...form, department_id: v })}
                        options={functionOptions} />
                <Select label="Assign to" value={form.assigned_to_user_id} onChange={(v) => setForm({ ...form, assigned_to_user_id: v })}
                        options={[{ value: "", label: form.department_id ? "Next in the function (round-robin)" : "Me" }, ...peopleOptions]} />
                <label className="flex items-center gap-2 text-sm text-gray-600 self-end pb-2.5">
                  <input
                    type="checkbox"
                    checked={form.is_external}
                    onChange={(e) => setForm({ ...form, is_external: e.target.checked })}
                  />
                  External stakeholder involved
                </label>
              </div>
              <Button type="submit">Create</Button>
            </form>
          ) : (
            <form onSubmit={handleCreateTicket} className="space-y-3">
              <Select label="Type of request" value={ticketForm.template_code} onChange={pickTemplate} options={templateOptions} />
              {template ? (
                <>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    {templateFields(template).filter((f) => !f.when || ticketForm.fields[f.when.key] === f.when.equals).map((f) => (
                      <div key={f.key} className={f.type === "textarea" || f.type === "lines" ? "sm:col-span-2" : ""}>
                        <TemplateField field={f} value={ticketForm.fields[f.key]} person={ticketForm.about}
                                       onPerson={(p) => setTicketForm({ ...ticketForm, about: p,
                                         fields: { ...ticketForm.fields, employee_name: p ? p.label : "" } })}
                                       onChange={(v) => setTicketForm({ ...ticketForm, fields: { ...ticketForm.fields, [f.key]: v } })} />
                      </div>
                    ))}
                  </div>
                  {template.checklist.length ? (
                    <div className="rounded-lg border bg-gray-50 p-3 text-xs text-gray-600">
                      <div className="mb-1 font-semibold text-gray-700">The team will work through:</div>
                      <ul className="list-disc pl-4">{template.checklist.map((item) => <li key={item}>{item}</li>)}</ul>
                    </div>
                  ) : null}
                </>
              ) : (
              <>
              <Input label="What's the issue?" value={ticketForm.title} onChange={(v) => setTicketForm({ ...ticketForm, title: v })} />
              <label className="block">
                <div className="mb-1 text-xs font-semibold text-gray-700">Description (optional)</div>
                <textarea
                  className="w-full rounded-xl border border-bx-border bg-white px-3 py-2 text-sm outline-none focus:border-bx-orange"
                  rows={2}
                  value={ticketForm.description}
                  onChange={(e) => setTicketForm({ ...ticketForm, description: e.target.value })}
                />
              </label>
              </>
              )}
              <div className="flex flex-wrap gap-3">
                {template ? null : (
                  <Select label="Category" value={ticketForm.category} onChange={pickCategory} options={categoryOptions} />
                )}
                <Select label="Function" value={ticketForm.department_id} onChange={(v) => setTicketForm({ ...ticketForm, department_id: v })}
                        options={functionOptions} />
                <Select
                  label="Impact"
                  value={ticketForm.impact}
                  onChange={(v) => setTicketForm({ ...ticketForm, impact: v })}
                  options={TICKET_IMPACTS.map((v) => ({ value: v, label: v.replace(/_/g, " ") }))}
                />
                <Select label="Urgency" value={ticketForm.urgency} onChange={(v) => setTicketForm({ ...ticketForm, urgency: v })} options={TICKET_URGENCIES} />
                <Select label="Assign to" value={ticketForm.assigned_to_user_id}
                        onChange={(v) => setTicketForm({ ...ticketForm, assigned_to_user_id: v })}
                        options={[{ value: "", label: ticketForm.department_id ? "Next in the function (round-robin)" : "Me" }, ...peopleOptions]} />
              </div>
              <p className="text-xs text-gray-500">Priority is derived from Impact + Urgency, not picked directly.</p>
              <Button type="submit">Submit Ticket</Button>
            </form>
          )}
        </Card>
      )}

      {loading ? (
        <p className="text-sm text-gray-500">Loading...</p>
      ) : (
        <>
          <div className="border border-bx-border rounded-bx-lg overflow-hidden mb-6 bg-white shadow-sm">
            <table className="w-full text-left">
              <thead className="bg-bx-light text-xs uppercase text-gray-500">
                <tr>
                  <th className="py-2 px-3">Task #</th>
                  <th className="py-2 px-3">Task</th>
                  <th className="py-2 px-3">Related to</th>
                  <th className="py-2 px-3">Assigned to</th>
                  <th className="py-2 px-3">Priority</th>
                  <th className="py-2 px-3">Due Date</th>
                  <th className="py-2 px-3">Function</th>
                  <th className="py-2 px-3">External</th>
                  <th className="py-2 px-3"></th>
                </tr>
              </thead>
              <tbody>
                {tasks.length === 0 ? (
                  <tr><td colSpan={9} className="py-6 text-center text-sm text-gray-400">Nothing due today. Nice.</td></tr>
                ) : (
                  tasks.map((t) => (
                    <TaskRow key={t.id} task={t} now={now} onComplete={handleComplete} onConfirmUrgent={handleConfirmUrgent} onNavigate={handleNavigateTask} onLogUpdate={setUpdatingTask} onSubmitFeedback={setFeedbackTask} onOpen={openOrReview} functionNames={functionNames} />
                  ))
                )}
              </tbody>
            </table>
          </div>

          {scheduled.length > 0 && (
            <div className="mb-6">
              <h2 className="text-sm font-semibold text-gray-700 mb-2">Scheduled follow-ups (next 30 days)</h2>
              <div className="border border-bx-border rounded-bx-lg overflow-hidden bg-white shadow-sm">
                <table className="w-full text-left">
                  <tbody>
                    {scheduled.map((t) => (
                      <TaskRow key={t.id} task={t} now={now} onComplete={handleComplete} onConfirmUrgent={handleConfirmUrgent} onNavigate={handleNavigateTask} onLogUpdate={setUpdatingTask} onSubmitFeedback={setFeedbackTask} onOpen={openOrReview} functionNames={functionNames} />
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {upcoming.length > 0 && (
            <div>
              <h2 className="text-sm font-semibold text-gray-700 mb-2">Upcoming Urgent (heads-up, not due today)</h2>
              <div className="border border-bx-border rounded-bx-lg overflow-hidden bg-white shadow-sm">
                <table className="w-full text-left">
                  <tbody>
                    {upcoming.map((t) => (
                      <TaskRow key={t.id} task={t} now={now} onComplete={handleComplete} onConfirmUrgent={handleConfirmUrgent} onNavigate={handleNavigateTask} onLogUpdate={setUpdatingTask} onSubmitFeedback={setFeedbackTask} onOpen={openOrReview} functionNames={functionNames} />
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}

      {openTask && (
        <TaskPanel task={openTask} people={people} categories={categories} functions={functions} onClose={() => setOpenTask(null)} onNavigate={handleNavigateTask}
          onComplete={handleComplete} onLogUpdate={setUpdatingTask} onSubmitFeedback={setFeedbackTask} onChanged={load} />
      )}

      {reviewTask && (
        <ExpenseReviewModal expenseId={reviewTask.expense_id} onClose={() => setReviewTask(null)}
          onDone={(message) => { setReviewTask(null); setActionSuccess(message); load(); }} />
      )}

      {feedbackTask && (
        <TaskFeedbackModal task={feedbackTask} onClose={() => setFeedbackTask(null)}
          onDone={(message) => { setFeedbackTask(null); setActionSuccess(message); load(); }} />
      )}

      {updatingTask && (
        <TaskUpdateModal task={updatingTask} onClose={() => setUpdatingTask(null)} onSaved={handleUpdateSaved} />
      )}
    </div>
  );
}
